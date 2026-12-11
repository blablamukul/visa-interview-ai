from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request
from google.cloud import tasks_v2
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.case_intake.task_auth import CloudTasksOidcVerifier, TaskIdentity
from backend.app.config import Settings
from backend.app.database import get_db
from backend.app.judge.audio import ReportAudioService
from backend.app.judge.evaluator import JudgeEvaluator
from backend.app.judge.providers import ConfiguredJudgeProviderClient
from backend.app.judge.repository import SqlAlchemyJudgeRepository
from backend.app.judge.service import JudgeProcessor
from backend.app.judge.tasks import (
    CloudTasksJudgeDispatcher,
    InlineJudgeDispatcher,
    JudgmentFinalizer,
)
from backend.app.judge.worker import create_judge_worker_router
from backend.app.transcript import CanonicalTranscriptService, GeminiTranscriptModelClient


class JudgeRuntime:
    def __init__(self, *, app: FastAPI, settings: Settings, service_role: str) -> None:
        self._app = app
        self._settings = settings
        self._service_role = service_role
        self._provider_client: ConfiguredJudgeProviderClient | None = None
        self._task_verifier: CloudTasksOidcVerifier | None = None
        self._dispatcher: CloudTasksJudgeDispatcher | InlineJudgeDispatcher | None = None
        self._transcript_model_client: GeminiTranscriptModelClient | None = None

        include_worker = service_role in {"worker", "combined"}
        self._include_dispatcher = service_role in {"api", "realtime", "combined"}
        if include_worker:
            self._provider_client = ConfiguredJudgeProviderClient(
                azure_endpoint=settings.azure_openai_endpoint,
                azure_api_key=settings.azure_openai_api_key,
                google_api_key=settings.google_api_key,
            )
            self._transcript_model_client = GeminiTranscriptModelClient(
                api_key=settings.google_api_key,
            )
            if settings.is_production:
                self._task_verifier = CloudTasksOidcVerifier(
                    audience=settings.worker_oidc_audience or settings.worker_base_url,
                    service_account_email=settings.cloud_tasks_service_account_email,
                    queue_name=settings.cloud_tasks_queue,
                    trust_cloud_run_iam=(
                        settings.case_task_trust_cloud_run_iam or settings.is_production
                    ),
                )
        if self._include_dispatcher and not settings.is_production and service_role == "combined":
            self._dispatcher = InlineJudgeDispatcher(self._process_local)

    async def start(self) -> None:
        if (
            not self._settings.is_production
            or not self._include_dispatcher
            or self._dispatcher is not None
        ):
            return
        self._dispatcher = CloudTasksJudgeDispatcher(
            client_factory=tasks_v2.CloudTasksAsyncClient,
            project_id=self._settings.gcp_project_id,
            location=self._settings.cloud_tasks_location,
            queue=self._settings.cloud_tasks_queue,
            worker_base_url=self._settings.worker_base_url,
            service_account_email=self._settings.cloud_tasks_service_account_email,
            audience=self._settings.worker_oidc_audience or self._settings.worker_base_url,
        )

    def finalizer(self, db: AsyncSession) -> JudgmentFinalizer | None:
        if self._dispatcher is None:
            return None
        return JudgmentFinalizer(
            repository=SqlAlchemyJudgeRepository(db),
            dispatcher=self._dispatcher,
        )

    async def processor_dependency(
        self,
        request: Request,
        db: Annotated[AsyncSession, Depends(get_db)],
    ) -> JudgeProcessor:
        return self._processor(db, request.app.state.resources.recording_storage)

    async def task_identity_dependency(self, request: Request) -> TaskIdentity:
        if self._task_verifier is None:
            raise RuntimeError("Cloud Tasks judge authentication is not configured")
        return await self._task_verifier(request)

    async def close(self) -> None:
        if isinstance(self._dispatcher, InlineJudgeDispatcher):
            await self._dispatcher.close()
        if isinstance(self._dispatcher, CloudTasksJudgeDispatcher):
            await self._dispatcher.close()
        if self._provider_client is not None:
            await self._provider_client.close()
        if self._transcript_model_client is not None:
            await self._transcript_model_client.close()

    def _processor(self, db: AsyncSession, storage: Any) -> JudgeProcessor:
        if self._provider_client is None:
            raise RuntimeError("Judge provider client is not configured")
        if self._transcript_model_client is None:
            raise RuntimeError("Transcript model client is not configured")
        return JudgeProcessor(
            repository=SqlAlchemyJudgeRepository(db),
            evaluator=JudgeEvaluator(self._provider_client),
            audio_service=ReportAudioService(storage),
            transcript_service=CanonicalTranscriptService(
                storage=storage,
                model_client=self._transcript_model_client,
            ),
        )

    async def _process_local(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> object:
        resources = self._app.state.resources
        async with resources.database.session() as db:
            return await self._processor(db, resources.recording_storage).process(
                report_id=report_id,
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            )


def install_judge_runtime(
    app: FastAPI,
    *,
    settings: Settings,
    service_role: str,
) -> JudgeRuntime:
    if hasattr(app.state, "judge_runtime"):
        raise RuntimeError("judge runtime is already installed")
    runtime = JudgeRuntime(app=app, settings=settings, service_role=service_role)
    app.state.judge_runtime = runtime
    if service_role in {"worker", "combined"}:
        app.include_router(
            create_judge_worker_router(
                processor_dependency=runtime.processor_dependency,
                task_identity_dependency=runtime.task_identity_dependency,
            )
        )
    app.openapi_schema = None
    _install_runtime_lifecycle(app, runtime)
    return runtime


def _install_runtime_lifecycle(app: FastAPI, runtime: JudgeRuntime) -> None:
    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        async with previous_lifespan(application):
            try:
                await runtime.start()
                yield
            finally:
                await runtime.close()

    app.router.lifespan_context = lifespan
