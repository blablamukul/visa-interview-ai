from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.interview_sessions import (
    InterviewHistoryCursor,
    InterviewHistoryEntry,
    InterviewHistorySnapshot,
    InterviewSessionSnapshot,
    SqlAlchemyInterviewSessionStatusService,
    create_interview_session_api_router,
)
from backend.app.auth import AuthPrincipal
from backend.app.auth.identity import AuthenticatedIdentity, IdentityRecord
from backend.app.models import InterviewSession, Report


def _identity() -> AuthenticatedIdentity:
    return AuthenticatedIdentity(
        principal=AuthPrincipal(
            uid="firebase-arjun",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        ),
        user=IdentityRecord(
            user_id="user-arjun",
            org_id="org-arjun",
            firebase_uid="firebase-arjun",
            email="arjun.test@visavoice.invalid",
            display_name="Arjun Mehta",
            role="member",
        ),
    )


class SessionStatusService:
    def __init__(self, snapshot: InterviewSessionSnapshot | None) -> None:
        self.snapshot = snapshot
        self.loaded_for: tuple[str, str, str] | None = None

    async def get_for_owner(
        self,
        identity: IdentityRecord,
        session_id: str,
    ) -> InterviewSessionSnapshot | None:
        self.loaded_for = (identity.org_id, identity.user_id, session_id)
        return self.snapshot


class SessionHistoryService:
    def __init__(self) -> None:
        self.loaded_for: list[tuple[str, str, int, InterviewHistoryCursor | None]] = []

    async def list_for_owner(
        self,
        identity: IdentityRecord,
        *,
        limit: int,
        cursor: InterviewHistoryCursor | None,
    ) -> InterviewHistorySnapshot:
        self.loaded_for.append((identity.org_id, identity.user_id, limit, cursor))
        if cursor is not None:
            return InterviewHistorySnapshot(items=(), next_cursor=None)
        return InterviewHistorySnapshot(
            items=(
                InterviewHistoryEntry(
                    session_id="session-arjun-2",
                    session_status="completed",
                    report_status="ready",
                    started_at=datetime(2026, 7, 21, 3, 0, tzinfo=UTC),
                    ended_at=datetime(2026, 7, 21, 3, 4, tzinfo=UTC),
                    persona="Strict officer",
                    duration_ms=240_000,
                    score=84,
                    verdict="approved",
                    report_path="/reports/session-arjun-2",
                    replay_path="/reports/session-arjun-2#transcript",
                ),
            ),
            next_cursor=InterviewHistoryCursor(
                started_at=datetime(2026, 7, 21, 3, 0, tzinfo=UTC),
                session_id="session-arjun-2",
            ),
        )


class _HistoryRows:
    def __init__(self, rows: list[tuple[InterviewSession, Report | None]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[InterviewSession, Report | None]]:
        return self._rows


class _RecordingHistorySession:
    def __init__(self, rows: list[tuple[InterviewSession, Report | None]]) -> None:
        self.rows = rows
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _HistoryRows:
        self.statements.append(statement)
        return _HistoryRows(self.rows)


def test_session_status_is_tenant_scoped_and_reports_real_finalization() -> None:
    service = SessionStatusService(
        InterviewSessionSnapshot(
            session_id="session-arjun",
            status="completed",
            end_reason="client_end",
            answer_count=7,
            started_at=datetime(2026, 7, 20, 3, 0, tzinfo=UTC),
            ended_at=datetime(2026, 7, 20, 3, 4, tzinfo=UTC),
        )
    )
    app = FastAPI()
    app.include_router(
        create_interview_session_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/interview-sessions/session-arjun")

    assert response.status_code == 200
    assert response.json() == {
        "session_id": "session-arjun",
        "status": "completed",
        "end_reason": "client_end",
        "answer_count": 7,
        "partial": False,
        "terminal": True,
        "started_at": "2026-07-20T03:00:00Z",
        "ended_at": "2026-07-20T03:04:00Z",
        "report_status": "delayed",
        "report_path": None,
        "report_ready": False,
        "processing_stage": "delayed",
        "report_error_code": "report_not_queued",
    }
    assert service.loaded_for == ("org-arjun", "user-arjun", "session-arjun")


def test_session_status_hides_sessions_outside_the_authenticated_owner() -> None:
    service = SessionStatusService(None)
    app = FastAPI()
    app.include_router(
        create_interview_session_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/interview-sessions/session-other")

    assert response.status_code == 404
    assert response.json() == {
        "detail": {
            "code": "session_not_found",
            "message": "Interview session not found.",
            "retryable": False,
        }
    }


def test_history_is_owner_scoped_and_returns_server_owned_report_links() -> None:
    service = SessionHistoryService()
    app = FastAPI()
    app.include_router(
        create_interview_session_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        first = client.get("/api/interview-sessions?limit=1")
        cursor = first.json()["next_cursor"]
        second = client.get(
            "/api/interview-sessions",
            params={"limit": 1, "cursor": cursor},
        )

    assert first.status_code == 200
    assert first.json() == {
        "items": [
            {
                "session_id": "session-arjun-2",
                "session_status": "completed",
                "report_status": "ready",
                "started_at": "2026-07-21T03:00:00Z",
                "ended_at": "2026-07-21T03:04:00Z",
                "persona": "Strict officer",
                "duration_ms": 240_000,
                "score": 84,
                "verdict": "approved",
                "report_path": "/reports/session-arjun-2",
                "replay_path": "/reports/session-arjun-2#transcript",
            }
        ],
        "next_cursor": cursor,
    }
    assert second.status_code == 200
    assert second.json() == {"items": [], "next_cursor": None}
    assert service.loaded_for[0] == ("org-arjun", "user-arjun", 1, None)
    assert service.loaded_for[1][:3] == ("org-arjun", "user-arjun", 1)
    assert service.loaded_for[1][3] == InterviewHistoryCursor(
        started_at=datetime(2026, 7, 21, 3, 0, tzinfo=UTC),
        session_id="session-arjun-2",
    )


def test_history_rejects_an_invalid_cursor_before_querying() -> None:
    service = SessionHistoryService()
    app = FastAPI()
    app.include_router(
        create_interview_session_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/interview-sessions?cursor=not-a-cursor")

    assert response.status_code == 400
    assert response.json() == {
        "detail": {
            "code": "invalid_history_cursor",
            "message": "The interview history cursor is invalid.",
            "retryable": False,
        }
    }
    assert service.loaded_for == []


@pytest.mark.asyncio
async def test_sqlalchemy_history_query_scopes_sessions_and_reports_to_owner() -> None:
    started_at = datetime(2026, 7, 20, 3, 0, tzinfo=UTC)
    ended_at = datetime(2026, 7, 20, 3, 3, 42, tzinfo=UTC)
    session_row = InterviewSession(
        id="session-arjun",
        org_id="org-arjun",
        user_id="user-arjun",
        provider="gemini",
        session_kind="interview",
        status="completed",
        started_at=started_at,
        ended_at=ended_at,
        duration_ms=None,
        persona_id="strict_officer",
        persona_version=1,
        persona_snapshot={"display_name": "Strict officer"},
        announced_verdict="approved",
    )
    report_row = Report(
        id="report-arjun",
        org_id="org-arjun",
        user_id="user-arjun",
        session_id=session_row.id,
        status="ready",
        report_json={
            "readiness_score": 91,
            "verdict": {"outcome": "approved"},
        },
    )
    db = _RecordingHistorySession([(session_row, report_row)])
    service = SqlAlchemyInterviewSessionStatusService(db)  # type: ignore[arg-type]

    result = await service.list_for_owner(_identity().user, limit=2, cursor=None)

    assert result == InterviewHistorySnapshot(
        items=(
            InterviewHistoryEntry(
                session_id="session-arjun",
                session_status="completed",
                report_status="ready",
                started_at=started_at,
                ended_at=ended_at,
                persona="Strict officer",
                duration_ms=222_000,
                score=91,
                verdict="approved",
                report_path="/reports/session-arjun",
                replay_path="/reports/session-arjun#transcript",
            ),
        ),
        next_cursor=None,
    )
    sql = str(db.statements[0].compile(compile_kwargs={"literal_binds": True}))
    assert "interview_sessions.org_id = 'org-arjun'" in sql
    assert "interview_sessions.user_id = 'user-arjun'" in sql
    assert "reports.org_id = 'org-arjun'" in sql
    assert "reports.user_id = 'user-arjun'" in sql
    assert "interview_sessions.ended_at IS NOT NULL" in sql
    assert "interview_sessions.started_at DESC, interview_sessions.id DESC" in sql
    assert "LIMIT 3" in sql
