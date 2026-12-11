from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from urllib.parse import urlparse

from google.api_core.exceptions import AlreadyExists
from google.cloud import tasks_v2

ExtractionProcessor = Callable[[str], Awaitable[object]]


class CloudTasksClient(Protocol):
    def queue_path(self, project: str, location: str, queue: str) -> str: ...

    async def create_task(self, request: dict[str, Any]) -> object: ...


class InlineExtractionTaskDispatcher:
    """Run extraction before returning from upload in local development."""

    def __init__(self, processor: ExtractionProcessor) -> None:
        self._processor = processor

    async def enqueue(self, extraction_run_id: str) -> None:
        await self._processor(extraction_run_id)


class DisabledExtractionTaskDispatcher:
    """Fail closed when a worker-only runtime accidentally tries to enqueue work."""

    async def enqueue(self, extraction_run_id: str) -> None:
        del extraction_run_id
        raise RuntimeError("extraction task dispatch is not configured for this service role")


class CloudTasksExtractionDispatcher:
    """Create deterministic, authenticated Cloud Tasks for extraction runs."""

    def __init__(
        self,
        client: CloudTasksClient,
        *,
        project_id: str,
        location: str,
        queue: str,
        worker_base_url: str,
        service_account_email: str,
        audience: str | None = None,
    ) -> None:
        values = {
            "project_id": project_id,
            "location": location,
            "queue": queue,
            "worker_base_url": worker_base_url,
            "service_account_email": service_account_email,
        }
        missing = [name for name, value in values.items() if not value.strip()]
        if missing:
            raise ValueError(f"Cloud Tasks configuration is missing: {', '.join(missing)}")
        parsed = urlparse(worker_base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("worker_base_url must be an absolute HTTPS URL")
        resolved_audience = (audience or worker_base_url).rstrip("/")
        audience_url = urlparse(resolved_audience)
        if audience_url.scheme != "https" or not audience_url.netloc:
            raise ValueError("Cloud Tasks OIDC audience must be an absolute HTTPS URL")

        self._client = client
        self._parent = client.queue_path(project_id, location, queue)
        self._worker_url = f"{worker_base_url.rstrip('/')}/internal/tasks/case-document-extraction"
        self._service_account_email = service_account_email
        self._audience = resolved_audience

    async def enqueue(self, extraction_run_id: str) -> None:
        if not extraction_run_id.strip():
            raise ValueError("extraction run ID is required")
        task_id = hashlib.sha256(extraction_run_id.encode()).hexdigest()
        task = {
            "name": f"{self._parent}/tasks/case-extraction-{task_id}",
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": self._worker_url,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps(
                    {"extraction_run_id": extraction_run_id},
                    separators=(",", ":"),
                ).encode(),
                "oidc_token": {
                    "service_account_email": self._service_account_email,
                    "audience": self._audience,
                },
            },
        }
        try:
            await self._client.create_task(request={"parent": self._parent, "task": task})
        except AlreadyExists:
            # Deterministic task names make enqueue idempotent after ambiguous client failures.
            return
