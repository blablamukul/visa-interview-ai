from __future__ import annotations

import hashlib
import json

from google.api_core.exceptions import AlreadyExists
from google.cloud import tasks_v2

from backend.app.case_intake.tasks import (
    CloudTasksExtractionDispatcher,
    InlineExtractionTaskDispatcher,
)


class FakeCloudTasksClient:
    def __init__(self, *, duplicate: bool = False) -> None:
        self.duplicate = duplicate
        self.requests: list[dict] = []

    def queue_path(self, project: str, location: str, queue: str) -> str:
        return f"projects/{project}/locations/{location}/queues/{queue}"

    async def create_task(self, request: dict) -> object:
        self.requests.append(request)
        if self.duplicate:
            raise AlreadyExists("task already exists")
        return object()


async def test_cloud_tasks_dispatcher_creates_deterministic_authenticated_http_task() -> None:
    client = FakeCloudTasksClient()
    dispatcher = CloudTasksExtractionDispatcher(
        client,
        project_id="visa-project",
        location="asia-south1",
        queue="visavoice-worker",
        worker_base_url="https://worker.example.run.app/",
        service_account_email="tasks@visa-project.iam.gserviceaccount.com",
        audience="https://worker.example.run.app/",
    )

    await dispatcher.enqueue("run-123")

    request = client.requests[0]
    assert request["parent"] == (
        "projects/visa-project/locations/asia-south1/queues/visavoice-worker"
    )
    task = request["task"]
    digest = hashlib.sha256(b"run-123").hexdigest()
    assert task["name"].endswith(f"/tasks/case-extraction-{digest}")
    http_request = task["http_request"]
    assert http_request["http_method"] is tasks_v2.HttpMethod.POST
    assert http_request["url"] == (
        "https://worker.example.run.app/internal/tasks/case-document-extraction"
    )
    assert json.loads(http_request["body"]) == {"extraction_run_id": "run-123"}
    assert http_request["oidc_token"] == {
        "service_account_email": "tasks@visa-project.iam.gserviceaccount.com",
        "audience": "https://worker.example.run.app",
    }


async def test_cloud_tasks_dispatcher_treats_duplicate_task_name_as_success() -> None:
    client = FakeCloudTasksClient(duplicate=True)
    dispatcher = CloudTasksExtractionDispatcher(
        client,
        project_id="visa-project",
        location="asia-south1",
        queue="visavoice-worker",
        worker_base_url="https://worker.example.run.app",
        service_account_email="tasks@visa-project.iam.gserviceaccount.com",
    )

    await dispatcher.enqueue("run-123")

    assert len(client.requests) == 1


async def test_inline_dispatcher_awaits_the_same_service_processor() -> None:
    processed: list[str] = []

    async def process(extraction_run_id: str) -> object:
        processed.append(extraction_run_id)
        return object()

    await InlineExtractionTaskDispatcher(process).enqueue("run-local")

    assert processed == ["run-local"]
