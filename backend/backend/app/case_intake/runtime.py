from __future__ import annotations

import inspect
import os
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import google.auth
from fastapi import Depends, FastAPI, HTTPException, Request
from google.cloud import storage as gcs
from google.cloud import tasks_v2
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.dependencies import get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity
from backend.app.case_intake.api import ActorDependency, create_case_intake_api_router
from backend.app.case_intake.claims import ClaimMerger
from backend.app.case_intake.extraction import (
    GeminiStructuredExtractor,
    GoogleGenAIModelClient,
    InvocationRecorder,
    StructuredModelClient,
)
from backend.app.case_intake.repository import (
    SqlAlchemyCaseIntakeRepository,
    SqlAlchemyInvocationRecorder,
)
from backend.app.case_intake.service import (
    CaseActor,
    CaseIntakeRepository,
    CaseIntakeService,
)
from backend.app.case_intake.storage import (
    DocumentStorage,
    GcsDocumentStorage,
    LocalDocumentStorage,
)
from backend.app.case_intake.task_auth import CloudTasksOidcVerifier, TaskIdentity
from backend.app.case_intake.tasks import (
    CloudTasksExtractionDispatcher,
    DisabledExtractionTaskDispatcher,
    InlineExtractionTaskDispatcher,
)
from backend.app.case_intake.validation import DocumentUploadValidator
from backend.app.case_intake.worker import create_case_intake_worker_router
from backend.app.database import get_db
from backend.app.ds160.api import create_ds160_api_router
from backend.app.ds160.service import DS160ModuleService

ServiceRole = Literal["api", "worker", "combined"]
RepositoryFactory = Callable[[AsyncSession], CaseIntakeRepository]
InvocationRecorderFactory = Callable[[AsyncSession], InvocationRecorder]


class CaseIntakeRuntimeMode(StrEnum):
    LOCAL = "local"
    DEPLOYED = "deployed"


@dataclass(frozen=True, slots=True)
class CaseIntakeRuntimeConfig:
    mode: CaseIntakeRuntimeMode
    google_api_key: str
    gcp_project_id: str = ""
    user_docs_bucket: str = ""
    local_document_dir: Path = Path("output/user-docs")
    cloud_tasks_location: str = ""
    cloud_tasks_queue: str = ""
    cloud_tasks_service_account_email: str = ""
    worker_base_url: str = ""
    worker_oidc_audience: str = ""
    trust_cloud_run_iam: bool = False
    max_upload_bytes: int = 20 * 1024 * 1024
    max_pdf_pages: int = 50

    def __post_init__(self) -> None:
        if self.max_upload_bytes <= 0 or self.max_pdf_pages <= 0:
            raise ValueError("case-intake document limits must be positive")
        if self.mode is CaseIntakeRuntimeMode.DEPLOYED:
            missing = [
                name
                for name, value in (
                    ("GCP_PROJECT_ID", self.gcp_project_id),
                    ("USER_DOCS_BUCKET", self.user_docs_bucket),
                )
                if not value.strip()
            ]
            if missing:
                raise ValueError(
                    f"deployed case-intake configuration is missing: {', '.join(missing)}"
                )

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> CaseIntakeRuntimeConfig:
        env = os.environ if environ is None else environ
        app_env = str(getattr(settings, "app_env", env.get("APP_ENV", "local"))).strip()
        default_mode = (
            CaseIntakeRuntimeMode.DEPLOYED
            if app_env.casefold() in {"prod", "production"}
            else CaseIntakeRuntimeMode.LOCAL
        )
        mode = CaseIntakeRuntimeMode(env.get("CASE_INTAKE_MODE", default_mode.value))
        worker_base_url = (
            str(getattr(settings, "worker_base_url", "") or env.get("WORKER_BASE_URL", ""))
            .strip()
            .rstrip("/")
        )
        audience = (
            str(
                getattr(settings, "worker_oidc_audience", "")
                or env.get("WORKER_OIDC_AUDIENCE", worker_base_url)
            )
            .strip()
            .rstrip("/")
        )
        configured_cloud_run_trust = getattr(
            settings,
            "case_task_trust_cloud_run_iam",
            None,
        )
        trust_override = env.get("CASE_TASK_TRUST_CLOUD_RUN_IAM")
        return cls(
            mode=mode,
            google_api_key=str(
                getattr(settings, "google_api_key", "") or env.get("GOOGLE_API_KEY", "")
            ).strip(),
            gcp_project_id=str(
                getattr(settings, "gcp_project_id", "") or env.get("GCP_PROJECT_ID", "")
            ).strip(),
            user_docs_bucket=str(
                getattr(settings, "user_docs_bucket", "") or env.get("USER_DOCS_BUCKET", "")
            ).strip(),
            local_document_dir=Path(
                getattr(settings, "local_user_docs_dir", "")
                or env.get("LOCAL_USER_DOCS_DIR", "output/user-docs")
            ).expanduser(),
            cloud_tasks_location=str(
                getattr(settings, "cloud_tasks_location", "") or env.get("CLOUD_TASKS_LOCATION", "")
            ).strip(),
            cloud_tasks_queue=str(
                getattr(settings, "cloud_tasks_queue", "") or env.get("CLOUD_TASKS_QUEUE", "")
            ).strip(),
            cloud_tasks_service_account_email=str(
                getattr(settings, "cloud_tasks_service_account_email", "")
                or env.get("CLOUD_TASKS_SERVICE_ACCOUNT_EMAIL", "")
            ).strip(),
            worker_base_url=worker_base_url,
            worker_oidc_audience=audience,
            trust_cloud_run_iam=(
                _env_bool(
                    trust_override,
                    default=(
                        configured_cloud_run_trust is True or mode is CaseIntakeRuntimeMode.DEPLOYED
                    ),
                )
            ),
            max_upload_bytes=_env_int(
                str(getattr(settings, "case_document_max_bytes", "") or "")
                or env.get("CASE_DOCUMENT_MAX_BYTES"),
                default=20 * 1024 * 1024,
            ),
            max_pdf_pages=_env_int(
                str(getattr(settings, "case_document_max_pdf_pages", "") or "")
                or env.get("CASE_DOCUMENT_MAX_PDF_PAGES"),
                default=50,
            ),
        )


class CaseIntakeRuntime:
    """Process-scoped providers that create one session-scoped service per request."""

    def __init__(
        self,
        *,
        config: CaseIntakeRuntimeConfig,
        storage: DocumentStorage,
        model_client: StructuredModelClient,
        deployed_dispatcher: Any,
        task_verifier: CloudTasksOidcVerifier | None,
        repository_factory: RepositoryFactory,
        invocation_recorder_factory: InvocationRecorderFactory,
        owned_resources: tuple[Any, ...] = (),
    ) -> None:
        self.config = config
        self.storage = storage
        self.model_client = model_client
        self._deployed_dispatcher = deployed_dispatcher
        self._task_verifier = task_verifier
        self._repository_factory = repository_factory
        self._invocation_recorder_factory = invocation_recorder_factory
        self._owned_resources = owned_resources
        self._closed = False

    def create_service(self, session: AsyncSession) -> CaseIntakeService:
        repository = self._repository_factory(session)
        extractor = GeminiStructuredExtractor(
            client=self.model_client,
            invocation_recorder=self._invocation_recorder_factory(session),
        )
        if self.config.mode is CaseIntakeRuntimeMode.LOCAL:
            service: CaseIntakeService

            async def process_inline(extraction_run_id: str) -> object:
                return await service.process_extraction(extraction_run_id)

            dispatcher = InlineExtractionTaskDispatcher(process_inline)
        else:
            dispatcher = self._deployed_dispatcher
        service = CaseIntakeService(
            repository=repository,
            storage=self.storage,
            extractor=extractor,
            task_dispatcher=dispatcher,
            validator=DocumentUploadValidator(
                max_bytes=self.config.max_upload_bytes,
                max_pdf_pages=self.config.max_pdf_pages,
            ),
            claim_merger=ClaimMerger(),
        )
        return service

    async def service_dependency(
        self,
        session: Annotated[AsyncSession, Depends(get_db)],
    ) -> CaseIntakeService:
        return self.create_service(session)

    def create_ds160_service(self, session: AsyncSession) -> DS160ModuleService:
        return DS160ModuleService(
            repository=self._repository_factory(session),
            claim_merger=ClaimMerger(),
        )

    async def ds160_service_dependency(
        self,
        session: Annotated[AsyncSession, Depends(get_db)],
    ) -> DS160ModuleService:
        return self.create_ds160_service(session)

    async def task_identity_dependency(self, request: Request) -> TaskIdentity:
        if self._task_verifier is None:
            raise HTTPException(
                status_code=503,
                detail="Cloud Tasks authentication is not configured",
            )
        return await self._task_verifier(request)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for resource in reversed(self._owned_resources):
            await _close_resource(resource)


def create_case_document_storage(
    config: CaseIntakeRuntimeConfig,
    *,
    gcs_client: Any | None = None,
    gcs_credentials: Any | None = None,
) -> DocumentStorage:
    if config.mode is CaseIntakeRuntimeMode.LOCAL:
        return LocalDocumentStorage(
            config.local_document_dir,
            max_preview_bytes=config.max_upload_bytes,
        )
    client = gcs_client
    credentials = gcs_credentials
    if client is None:
        credentials, default_project = google.auth.default(
            scopes=("https://www.googleapis.com/auth/cloud-platform",)
        )
        client = gcs.Client(
            project=config.gcp_project_id or default_project,
            credentials=credentials,
        )
    elif credentials is None:
        credentials = getattr(client, "_credentials", None)
    return GcsDocumentStorage(
        client.bucket(config.user_docs_bucket),
        bucket_name=config.user_docs_bucket,
        signing_credentials=credentials,
    )


def create_structured_model_client(config: CaseIntakeRuntimeConfig) -> StructuredModelClient:
    if not config.google_api_key:
        raise ValueError("GOOGLE_API_KEY is required for case-document extraction")
    return GoogleGenAIModelClient(api_key=config.google_api_key)


def create_sql_invocation_recorder(session: AsyncSession) -> SqlAlchemyInvocationRecorder:
    return SqlAlchemyInvocationRecorder(session)


def create_cloud_tasks_dispatcher(
    config: CaseIntakeRuntimeConfig,
    *,
    client: Any | None = None,
) -> CloudTasksExtractionDispatcher:
    resolved_client = client or tasks_v2.CloudTasksAsyncClient()
    return CloudTasksExtractionDispatcher(
        resolved_client,
        project_id=config.gcp_project_id,
        location=config.cloud_tasks_location,
        queue=config.cloud_tasks_queue,
        worker_base_url=config.worker_base_url,
        service_account_email=config.cloud_tasks_service_account_email,
        audience=config.worker_oidc_audience or config.worker_base_url,
    )


def create_task_identity_verifier(
    config: CaseIntakeRuntimeConfig,
) -> CloudTasksOidcVerifier:
    return CloudTasksOidcVerifier(
        audience=config.worker_oidc_audience or config.worker_base_url,
        service_account_email=config.cloud_tasks_service_account_email,
        queue_name=config.cloud_tasks_queue,
        trust_cloud_run_iam=config.trust_cloud_run_iam,
    )


async def get_authenticated_case_actor(
    authenticated: Annotated[AuthenticatedIdentity, Depends(get_authenticated_identity)],
) -> CaseActor:
    return CaseActor(
        org_id=authenticated.user.org_id,
        user_id=authenticated.user.user_id,
    )


def create_case_intake_runtime(
    config: CaseIntakeRuntimeConfig,
    *,
    dispatch_enabled: bool,
    task_verification_enabled: bool,
    storage: DocumentStorage | None = None,
    model_client: StructuredModelClient | None = None,
    gcs_client: Any | None = None,
    gcs_credentials: Any | None = None,
    cloud_tasks_client: Any | None = None,
    repository_factory: RepositoryFactory = SqlAlchemyCaseIntakeRepository,
    invocation_recorder_factory: InvocationRecorderFactory = create_sql_invocation_recorder,
) -> CaseIntakeRuntime:
    owned: list[Any] = []
    resolved_storage = storage
    if resolved_storage is None:
        resolved_storage = create_case_document_storage(
            config,
            gcs_client=gcs_client,
            gcs_credentials=gcs_credentials,
        )
        if config.mode is CaseIntakeRuntimeMode.DEPLOYED and gcs_client is None:
            bucket_client = getattr(getattr(resolved_storage, "_bucket", None), "client", None)
            if bucket_client is not None:
                owned.append(bucket_client)

    resolved_model_client = model_client or create_structured_model_client(config)
    if model_client is None:
        owned.append(resolved_model_client)

    dispatcher: Any = DisabledExtractionTaskDispatcher()
    if config.mode is CaseIntakeRuntimeMode.DEPLOYED and dispatch_enabled:
        dispatcher = create_cloud_tasks_dispatcher(config, client=cloud_tasks_client)
        if cloud_tasks_client is None:
            transport = getattr(getattr(dispatcher, "_client", None), "transport", None)
            if transport is not None:
                owned.append(transport)

    verifier = None
    if config.mode is CaseIntakeRuntimeMode.DEPLOYED and task_verification_enabled:
        verifier = create_task_identity_verifier(config)

    return CaseIntakeRuntime(
        config=config,
        storage=resolved_storage,
        model_client=resolved_model_client,
        deployed_dispatcher=dispatcher,
        task_verifier=verifier,
        repository_factory=repository_factory,
        invocation_recorder_factory=invocation_recorder_factory,
        owned_resources=tuple(owned),
    )


def install_case_intake_runtime(
    app: FastAPI,
    *,
    config: CaseIntakeRuntimeConfig,
    service_role: ServiceRole,
    actor_dependency: ActorDependency | None = None,
    runtime: CaseIntakeRuntime | None = None,
    **runtime_options: Any,
) -> CaseIntakeRuntime:
    """Install case-intake routes and request-scoped providers on one FastAPI app."""

    if hasattr(app.state, "case_intake_runtime"):
        raise RuntimeError("case-intake runtime is already installed")
    include_api = service_role in {"api", "combined"}
    include_worker = service_role in {"worker", "combined"}
    resolved_actor_dependency = actor_dependency or get_authenticated_case_actor

    resolved_runtime = runtime or create_case_intake_runtime(
        config,
        dispatch_enabled=include_api,
        task_verification_enabled=include_worker,
        **runtime_options,
    )
    app.state.case_intake_runtime = resolved_runtime
    if include_api:
        app.include_router(
            create_case_intake_api_router(
                service_dependency=resolved_runtime.service_dependency,
                actor_dependency=resolved_actor_dependency,
            )
        )
        app.include_router(
            create_ds160_api_router(
                service_dependency=resolved_runtime.ds160_service_dependency,
                actor_dependency=resolved_actor_dependency,
            )
        )
    if include_worker:
        app.include_router(
            create_case_intake_worker_router(
                service_dependency=resolved_runtime.service_dependency,
                task_identity_dependency=resolved_runtime.task_identity_dependency,
            )
        )
    app.openapi_schema = None
    _install_runtime_lifecycle(app, resolved_runtime)
    return resolved_runtime


def _install_runtime_lifecycle(app: FastAPI, runtime: CaseIntakeRuntime) -> None:
    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        async with previous_lifespan(application):
            try:
                yield
            finally:
                await runtime.close()

    app.router.lifespan_context = lifespan


async def _close_resource(resource: Any) -> None:
    close = getattr(resource, "close", None)
    if not callable(close):
        return
    result = close()
    if inspect.isawaitable(result):
        await result


def _env_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"invalid boolean environment value: {value}")


def _env_int(value: str | None, *, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"invalid integer environment value: {value}") from exc
