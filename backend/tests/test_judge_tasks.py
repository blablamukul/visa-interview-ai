from __future__ import annotations

import hashlib
import json

from google.cloud import tasks_v2

from backend.app.judge.tasks import CloudTasksJudgeDispatcher, JudgmentFinalizer


class FakeCloudTasksClient:
    def __init__(self) -> None:
        self.requests: list[dict] = []

    def queue_path(self, project: str, location: str, queue: str) -> str:
        return f"projects/{project}/locations/{location}/queues/{queue}"

    async def create_task(self, request: dict) -> object:
        self.requests.append(request)
        return object()


async def test_judge_task_client_is_created_only_when_dispatching() -> None:
    client = FakeCloudTasksClient()
    created: list[FakeCloudTasksClient] = []

    def create_client() -> FakeCloudTasksClient:
        created.append(client)
        return client

    dispatcher = CloudTasksJudgeDispatcher(
        client_factory=create_client,
        project_id="visa-project",
        location="asia-south1",
        queue="visavoice-worker",
        worker_base_url="https://worker.example.run.app/",
        service_account_email="tasks@visa-project.iam.gserviceaccount.com",
    )

    assert created == []

    await dispatcher.enqueue(
        report_id="report-1",
        session_id="session-123",
        org_id="org-1",
        user_id="user-1",
    )

    assert created == [client]
    assert len(client.requests) == 1


async def test_judge_task_is_deterministic_authenticated_and_bounded() -> None:
    client = FakeCloudTasksClient()
    dispatcher = CloudTasksJudgeDispatcher(
        client,
        project_id="visa-project",
        location="asia-south1",
        queue="visavoice-worker",
        worker_base_url="https://worker.example.run.app/",
        service_account_email="tasks@visa-project.iam.gserviceaccount.com",
        audience="https://worker.example.run.app/",
    )

    await dispatcher.enqueue(
        report_id="report-1",
        session_id="session-123",
        org_id="org-1",
        user_id="user-1",
    )

    request = client.requests[0]
    task = request["task"]
    digest = hashlib.sha256(b"session-123").hexdigest()
    assert task["name"].endswith(f"/tasks/interview-judge-{digest}")
    assert task["dispatch_deadline"].seconds == 600
    http_request = task["http_request"]
    assert http_request["http_method"] is tasks_v2.HttpMethod.POST
    assert http_request["url"] == "https://worker.example.run.app/internal/tasks/interview-judge"
    assert json.loads(http_request["body"]) == {
        "org_id": "org-1",
        "report_id": "report-1",
        "session_id": "session-123",
        "user_id": "user-1",
    }
    assert http_request["oidc_token"]["audience"] == "https://worker.example.run.app"


class FakeReport:
    id = "report-1"
    task_attempts = 1
    status = "delayed"


class FakeRepository:
    def __init__(self, *, should_enqueue: bool = True) -> None:
        self.should_enqueue = should_enqueue
        self.marked: list[str] = []
        self.delayed: list[str] = []

    async def queue_report(self, **kwargs):
        del kwargs
        return type(
            "QueueResult",
            (),
            {"report": FakeReport(), "should_enqueue": self.should_enqueue},
        )()

    async def retry_report(self, **kwargs):
        del kwargs
        return type(
            "QueueResult",
            (),
            {"report": FakeReport(), "should_enqueue": self.should_enqueue},
        )()

    async def mark_task_enqueued(self, report_id: str, **kwargs) -> None:
        del kwargs
        self.marked.append(report_id)

    async def mark_dispatch_delayed(
        self,
        report_id: str,
        exc: BaseException,
        **kwargs,
    ) -> None:
        del exc, kwargs
        self.delayed.append(report_id)


class FakeDispatcher:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.tasks: list[dict[str, str | None]] = []

    async def enqueue(self, **kwargs) -> None:
        self.tasks.append(kwargs)
        if self.fail:
            raise RuntimeError("queue unavailable")


async def test_finalizer_never_loses_saved_session_when_dispatch_fails() -> None:
    repository = FakeRepository()
    dispatcher = FakeDispatcher(fail=True)
    finalizer = JudgmentFinalizer(repository=repository, dispatcher=dispatcher)

    report_path = await finalizer.finalize(
        session_id="session-123",
        org_id="org-1",
        user_id="user-1",
    )

    assert report_path == "/interview/processing"
    assert dispatcher.tasks == [
        {
            "report_id": "report-1",
            "session_id": "session-123",
            "org_id": "org-1",
            "user_id": "user-1",
        }
    ]
    assert repository.marked == []
    assert repository.delayed == ["report-1"]


async def test_user_retry_uses_a_fresh_task_name_and_returns_to_queued() -> None:
    repository = FakeRepository()
    dispatcher = FakeDispatcher()
    finalizer = JudgmentFinalizer(repository=repository, dispatcher=dispatcher)

    report_path = await finalizer.retry(
        session_id="session-123",
        org_id="org-1",
        user_id="user-1",
    )

    assert report_path == "/interview/processing"
    assert len(dispatcher.tasks) == 1
    retry_task = dispatcher.tasks[0]
    assert {key: value for key, value in retry_task.items() if key != "task_suffix"} == {
        "report_id": "report-1",
        "session_id": "session-123",
        "org_id": "org-1",
        "user_id": "user-1",
    }
    assert str(retry_task["task_suffix"]).startswith("retry-")
    assert repository.marked == ["report-1"]


async def test_each_manual_retry_gets_a_distinct_task_suffix() -> None:
    repository = FakeRepository()
    dispatcher = FakeDispatcher()
    finalizer = JudgmentFinalizer(repository=repository, dispatcher=dispatcher)

    await finalizer.retry(session_id="session-123", org_id="org-1", user_id="user-1")
    await finalizer.retry(session_id="session-123", org_id="org-1", user_id="user-1")

    suffixes = [str(task["task_suffix"]) for task in dispatcher.tasks]
    assert len(suffixes) == 2
    assert suffixes[0] != suffixes[1]
