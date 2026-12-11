from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from urllib.parse import urlparse

from google.api_core.exceptions import AlreadyExists
from google.cloud import tasks_v2
from google.protobuf import duration_pb2

logger = logging.getLogger(__name__)


class JudgeTaskDispatcher(Protocol):
    async def enqueue(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
        task_suffix: str | None = None,
    ) -> None: ...


class ReportQueueRepository(Protocol):
    async def queue_report(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> Any: ...

    async def retry_report(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> Any: ...

    async def mark_task_enqueued(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
    ) -> None: ...

    async def mark_dispatch_delayed(
        self,
        report_id: str,
        exc: BaseException,
        *,
        org_id: str,
        user_id: str,
    ) -> None: ...


class CloudTasksJudgeDispatcher:
    def __init__(
        self,
        client: Any | None = None,
        *,
        client_factory: Callable[[], Any] | None = None,
        project_id: str,
        location: str,
        queue: str,
        worker_base_url: str,
        service_account_email: str,
        audience: str | None = None,
        dispatch_deadline_seconds: int = 600,
    ) -> None:
        required = {
            "project_id": project_id,
            "location": location,
            "queue": queue,
            "worker_base_url": worker_base_url,
            "service_account_email": service_account_email,
        }
        missing = sorted(key for key, value in required.items() if not value.strip())
        if missing:
            raise ValueError(f"Cloud Tasks judge configuration is missing: {', '.join(missing)}")
        parsed = urlparse(worker_base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("worker_base_url must be an absolute HTTPS URL")
        resolved_audience = (audience or worker_base_url).strip().rstrip("/")
        audience_url = urlparse(resolved_audience)
        if audience_url.scheme != "https" or not audience_url.netloc:
            raise ValueError("Cloud Tasks OIDC audience must be an absolute HTTPS URL")
        if not 15 <= dispatch_deadline_seconds <= 1_800:
            raise ValueError("judge task dispatch deadline must be between 15 and 1800 seconds")
        if (client is None) == (client_factory is None):
            raise ValueError("provide exactly one Cloud Tasks client or client factory")
        self._client = client
        self._client_factory = client_factory
        self._parent = tasks_v2.CloudTasksAsyncClient.queue_path(project_id, location, queue)
        self._worker_url = f"{worker_base_url.rstrip('/')}/internal/tasks/interview-judge"
        self._service_account_email = service_account_email.strip()
        self._audience = resolved_audience
        self._dispatch_deadline_seconds = dispatch_deadline_seconds

    async def enqueue(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
        task_suffix: str | None = None,
    ) -> None:
        required = {
            "report_id": report_id,
            "session_id": session_id,
            "org_id": org_id,
            "user_id": user_id,
        }
        missing = sorted(key for key, value in required.items() if not value.strip())
        if missing:
            raise ValueError(f"judge task scope is missing: {', '.join(missing)}")
        digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        suffix = ""
        if task_suffix:
            suffix_digest = hashlib.sha256(task_suffix.encode("utf-8")).hexdigest()[:12]
            suffix = f"-{suffix_digest}"
        task = {
            "name": f"{self._parent}/tasks/interview-judge-{digest}{suffix}",
            "dispatch_deadline": duration_pb2.Duration(seconds=self._dispatch_deadline_seconds),
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": self._worker_url,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps(
                    {
                        "org_id": org_id,
                        "report_id": report_id,
                        "session_id": session_id,
                        "user_id": user_id,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8"),
                "oidc_token": {
                    "service_account_email": self._service_account_email,
                    "audience": self._audience,
                },
            },
        }
        try:
            client = self._client
            if client is None:
                if self._client_factory is None:  # pragma: no cover - constructor invariant
                    raise RuntimeError("Cloud Tasks client factory is unavailable")
                client = self._client_factory()
                self._client = client
            await client.create_task(request={"parent": self._parent, "task": task})
        except AlreadyExists:
            return

    async def close(self) -> None:
        if self._client is None:
            return
        transport = getattr(self._client, "transport", None)
        close = getattr(transport, "close", None)
        if not callable(close):
            return
        result = close()
        if isinstance(result, Awaitable):
            await result


class InlineJudgeDispatcher:
    """Schedule local judgment without holding the WebSocket finalizer open."""

    def __init__(
        self,
        processor: Callable[..., Awaitable[object]],
    ) -> None:
        self._processor = processor
        self._tasks: set[asyncio.Task[object]] = set()

    async def enqueue(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
        task_suffix: str | None = None,
    ) -> None:
        del task_suffix
        task = asyncio.create_task(
            self._processor(
                report_id=report_id,
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            ),
            name=f"judge-{report_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    async def close(self) -> None:
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    def _task_done(self, task: asyncio.Task[object]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error(
                "Local judge task failed error_type=%s",
                type(task.exception()).__name__,
            )


class JudgmentFinalizer:
    def __init__(
        self,
        *,
        repository: ReportQueueRepository,
        dispatcher: JudgeTaskDispatcher,
    ) -> None:
        self._repository = repository
        self._dispatcher = dispatcher

    async def finalize(self, *, session_id: str, org_id: str, user_id: str) -> str:
        queued = await self._repository.queue_report(
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        if queued.should_enqueue:
            try:
                await self._dispatcher.enqueue(
                    report_id=queued.report.id,
                    session_id=session_id,
                    org_id=org_id,
                    user_id=user_id,
                )
            except Exception as exc:
                logger.error(
                    "Judge task dispatch failed session_id=%s error_type=%s",
                    session_id,
                    type(exc).__name__,
                )
                await self._repository.mark_dispatch_delayed(
                    queued.report.id,
                    exc,
                    org_id=org_id,
                    user_id=user_id,
                )
            else:
                await self._repository.mark_task_enqueued(
                    queued.report.id,
                    org_id=org_id,
                    user_id=user_id,
                )
        return "/interview/processing"

    async def retry(self, *, session_id: str, org_id: str, user_id: str) -> str:
        queued = await self._repository.retry_report(
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        if not queued.should_enqueue:
            return (
                f"/reports/{session_id}"
                if queued.report.status == "ready"
                else "/interview/processing"
            )
        task_suffix = f"retry-{uuid.uuid4().hex}"
        try:
            await self._dispatcher.enqueue(
                report_id=queued.report.id,
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
                task_suffix=task_suffix,
            )
        except Exception as exc:
            logger.error(
                "Judge task retry dispatch failed session_id=%s error_type=%s",
                session_id,
                type(exc).__name__,
            )
            await self._repository.mark_dispatch_delayed(
                queued.report.id,
                exc,
                org_id=org_id,
                user_id=user_id,
            )
        else:
            await self._repository.mark_task_enqueued(
                queued.report.id,
                org_id=org_id,
                user_id=user_id,
            )
        return "/interview/processing"
