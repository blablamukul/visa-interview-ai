from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.app.case_intake.task_auth import TaskIdentity
from backend.app.judge.repository import JudgeRunInProgressError
from backend.app.judge.service import JudgeProcessingDelayed
from backend.app.judge.worker import create_judge_worker_router

TASK_PAYLOAD = {
    "report_id": "report-1",
    "session_id": "session-1",
    "org_id": "org-1",
    "user_id": "user-1",
}


async def _task_identity() -> TaskIdentity:
    return TaskIdentity(
        email="tasks@example.iam.gserviceaccount.com",
        subject="task-caller",
        audience="https://worker.example",
        queue_name="judge",
        task_name="judge-test",
    )


def _worker_app(processor: object) -> FastAPI:
    app = FastAPI()

    async def processor_dependency() -> object:
        return processor

    app.include_router(
        create_judge_worker_router(
            processor_dependency=processor_dependency,  # type: ignore[arg-type]
            task_identity_dependency=_task_identity,
        )
    )
    return app


async def test_durably_delayed_report_acknowledges_cloud_task() -> None:
    class DelayedProcessor:
        async def process(self, **scope: str) -> object:
            assert scope == TASK_PAYLOAD
            raise JudgeProcessingDelayed(
                report_id=scope["report_id"],
                code="judge_attempts_exhausted",
            )

    app = _worker_app(DelayedProcessor())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/internal/tasks/interview-judge", json=TASK_PAYLOAD)

    assert response.status_code == 200
    assert response.json() == {
        "report_id": "report-1",
        "session_id": "session-1",
        "status": "delayed",
        "error_code": "judge_attempts_exhausted",
    }


async def test_duplicate_terminal_delivery_is_idempotent_success() -> None:
    class TerminalProcessor:
        async def process(self, **scope: str) -> object:
            assert scope == TASK_PAYLOAD
            return SimpleNamespace(id="report-1", session_id="session-1", status="ready")

    app = _worker_app(TerminalProcessor())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/internal/tasks/interview-judge", json=TASK_PAYLOAD)

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


async def test_active_duplicate_delivery_remains_retryable() -> None:
    class BusyProcessor:
        async def process(self, **scope: str) -> object:
            assert scope == TASK_PAYLOAD
            raise JudgeRunInProgressError("already claimed", retry_after_seconds=587)

    app = _worker_app(BusyProcessor())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/internal/tasks/interview-judge", json=TASK_PAYLOAD)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "587"
    assert response.json()["detail"] == {
        "code": "judge_in_progress",
        "retryable": True,
    }


async def test_unpersisted_failure_remains_a_retryable_http_failure() -> None:
    class FailingProcessor:
        async def process(self, **scope: str) -> object:
            assert scope == TASK_PAYLOAD
            raise RuntimeError("database write failed")

    app = _worker_app(FailingProcessor())
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/internal/tasks/interview-judge", json=TASK_PAYLOAD)

    assert response.status_code == 500


async def test_task_scope_is_required_and_extra_fields_are_rejected() -> None:
    app = _worker_app(object())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.post(
            "/internal/tasks/interview-judge",
            json={"session_id": "session-1"},
        )
        extra = await client.post(
            "/internal/tasks/interview-judge",
            json=TASK_PAYLOAD | {"other_org": "org-2"},
        )

    assert missing.status_code == 422
    assert extra.status_code == 422
