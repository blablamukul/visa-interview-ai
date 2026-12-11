import base64
import binascii
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.dependencies import get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity, IdentityRecord
from backend.app.database import get_db
from backend.app.models import InterviewSession, Report, SessionTurn


@dataclass(frozen=True, slots=True)
class InterviewSessionSnapshot:
    session_id: str
    status: str
    end_reason: str | None
    answer_count: int
    started_at: datetime
    ended_at: datetime | None
    report_status: str | None = None
    report_error_code: str | None = None


HistoryVerdict = Literal["approved", "refused_214b"]


@dataclass(frozen=True, slots=True)
class InterviewHistoryCursor:
    started_at: datetime
    session_id: str


@dataclass(frozen=True, slots=True)
class InterviewHistoryEntry:
    session_id: str
    session_status: str
    report_status: str | None
    started_at: datetime
    ended_at: datetime
    persona: str
    duration_ms: int
    score: int | None
    verdict: HistoryVerdict | None
    report_path: str | None
    replay_path: str | None


@dataclass(frozen=True, slots=True)
class InterviewHistorySnapshot:
    items: tuple[InterviewHistoryEntry, ...]
    next_cursor: InterviewHistoryCursor | None


class InterviewSessionStatusService(Protocol):
    async def get_for_owner(
        self,
        identity: IdentityRecord,
        session_id: str,
    ) -> InterviewSessionSnapshot | None: ...

    async def list_for_owner(
        self,
        identity: IdentityRecord,
        *,
        limit: int,
        cursor: InterviewHistoryCursor | None,
    ) -> InterviewHistorySnapshot: ...


class SqlAlchemyInterviewSessionStatusService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_for_owner(
        self,
        identity: IdentityRecord,
        session_id: str,
    ) -> InterviewSessionSnapshot | None:
        row = await self._session.scalar(
            select(InterviewSession).where(
                InterviewSession.id == session_id,
                InterviewSession.org_id == identity.org_id,
                InterviewSession.user_id == identity.user_id,
            )
        )
        if row is None:
            return None
        answer_count = await self._session.scalar(
            select(func.count(SessionTurn.id)).where(
                SessionTurn.session_id == row.id,
                SessionTurn.org_id == identity.org_id,
                SessionTurn.role == "user",
            )
        )
        report = await self._session.scalar(
            select(Report).where(
                Report.session_id == row.id,
                Report.org_id == identity.org_id,
                Report.user_id == identity.user_id,
            )
        )
        return InterviewSessionSnapshot(
            session_id=row.id,
            status=row.status,
            end_reason=row.end_reason,
            answer_count=int(answer_count or 0),
            started_at=row.started_at,
            ended_at=row.ended_at,
            report_status=report.status if report is not None else None,
            report_error_code=report.error_code if report is not None else None,
        )

    async def list_for_owner(
        self,
        identity: IdentityRecord,
        *,
        limit: int,
        cursor: InterviewHistoryCursor | None,
    ) -> InterviewHistorySnapshot:
        report_join = and_(
            Report.session_id == InterviewSession.id,
            Report.org_id == identity.org_id,
            Report.user_id == identity.user_id,
        )
        statement = (
            select(InterviewSession, Report)
            .outerjoin(Report, report_join)
            .where(
                InterviewSession.org_id == identity.org_id,
                InterviewSession.user_id == identity.user_id,
                InterviewSession.session_kind == "interview",
                InterviewSession.ended_at.is_not(None),
            )
        )
        if cursor is not None:
            statement = statement.where(
                or_(
                    InterviewSession.started_at < cursor.started_at,
                    and_(
                        InterviewSession.started_at == cursor.started_at,
                        InterviewSession.id < cursor.session_id,
                    ),
                )
            )
        statement = statement.order_by(
            InterviewSession.started_at.desc(),
            InterviewSession.id.desc(),
        ).limit(limit + 1)
        rows = (await self._session.execute(statement)).all()
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items = tuple(
            _history_entry(session_row, report_row)
            for session_row, report_row in page_rows
            if session_row.ended_at is not None
        )
        next_cursor = None
        if has_more and items:
            last = items[-1]
            next_cursor = InterviewHistoryCursor(
                started_at=last.started_at,
                session_id=last.session_id,
            )
        return InterviewHistorySnapshot(items=items, next_cursor=next_cursor)


class InterviewSessionStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    status: str
    end_reason: str | None
    answer_count: int
    partial: bool
    terminal: bool
    started_at: datetime
    ended_at: datetime | None
    report_status: str | None
    report_path: str | None
    report_ready: bool
    processing_stage: str
    report_error_code: str | None


class InterviewHistoryItemResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    session_status: str
    report_status: str | None
    started_at: datetime
    ended_at: datetime
    persona: str
    duration_ms: int
    score: int | None
    verdict: HistoryVerdict | None
    report_path: str | None
    replay_path: str | None


class InterviewHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[InterviewHistoryItemResponse]
    next_cursor: str | None


ServiceDependency = Callable[
    [],
    InterviewSessionStatusService | Awaitable[InterviewSessionStatusService],
]
IdentityDependency = Callable[
    [],
    AuthenticatedIdentity | Awaitable[AuthenticatedIdentity],
]


async def get_interview_session_status_service(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> InterviewSessionStatusService:
    return SqlAlchemyInterviewSessionStatusService(session)


def create_interview_session_api_router(
    *,
    service_dependency: ServiceDependency = get_interview_session_status_service,
    identity_dependency: IdentityDependency = get_authenticated_identity,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["interview-sessions"])

    @router.get(
        "/interview-sessions",
        response_model=InterviewHistoryResponse,
    )
    async def list_interview_history(
        service: Annotated[InterviewSessionStatusService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        cursor: str | None = None,
    ) -> InterviewHistoryResponse:
        try:
            decoded_cursor = _decode_history_cursor(cursor) if cursor else None
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_history_cursor",
                    "message": "The interview history cursor is invalid.",
                    "retryable": False,
                },
            ) from exc
        snapshot = await service.list_for_owner(
            authenticated.user,
            limit=limit,
            cursor=decoded_cursor,
        )
        return InterviewHistoryResponse(
            items=[
                InterviewHistoryItemResponse.model_validate(item, from_attributes=True)
                for item in snapshot.items
            ],
            next_cursor=(
                _encode_history_cursor(snapshot.next_cursor)
                if snapshot.next_cursor is not None
                else None
            ),
        )

    @router.get(
        "/interview-sessions/{session_id}",
        response_model=InterviewSessionStatusResponse,
    )
    async def get_interview_session_status(
        session_id: str,
        service: Annotated[InterviewSessionStatusService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> InterviewSessionStatusResponse:
        snapshot = await service.get_for_owner(authenticated.user, session_id)
        if snapshot is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "session_not_found",
                    "message": "Interview session not found.",
                    "retryable": False,
                },
            )
        terminal = snapshot.status in {"completed", "partial", "failed"}
        report_status = snapshot.report_status
        report_error_code = snapshot.report_error_code
        if terminal and snapshot.status in {"completed", "partial"} and report_status is None:
            report_status = "delayed"
            report_error_code = "report_not_queued"
        report_ready = report_status == "ready"
        processing_stage = _processing_stage(snapshot.status, report_status)
        return InterviewSessionStatusResponse(
            session_id=snapshot.session_id,
            status=snapshot.status,
            end_reason=snapshot.end_reason,
            answer_count=snapshot.answer_count,
            partial=snapshot.status == "partial",
            terminal=terminal,
            started_at=snapshot.started_at,
            ended_at=snapshot.ended_at,
            report_status=report_status,
            report_path=f"/reports/{snapshot.session_id}" if report_ready else None,
            report_ready=report_ready,
            processing_stage=processing_stage,
            report_error_code=report_error_code,
        )

    return router


def _history_entry(
    session: InterviewSession,
    report: Report | None,
) -> InterviewHistoryEntry:
    report_document = report.report_json if report is not None else None
    score = _history_score(report_document)
    verdict = _history_verdict(report_document) or _known_verdict(session.announced_verdict)
    report_ready = (
        report is not None and report.status == "ready" and isinstance(report_document, Mapping)
    )
    report_status = report.status if report is not None else None
    if report_status is None and session.status in {"completed", "partial"}:
        report_status = "delayed"
    elif report_status is None and session.status == "failed":
        report_status = "failed"
    report_path = f"/reports/{session.id}" if report_ready else None
    replay_path = f"{report_path}#transcript" if report_path is not None else None
    ended_at = session.ended_at
    if ended_at is None:
        raise ValueError("history entries require an ended interview session")
    duration_ms = session.duration_ms
    if duration_ms is None:
        duration_ms = max(0, round((ended_at - session.started_at).total_seconds() * 1_000))
    return InterviewHistoryEntry(
        session_id=session.id,
        session_status=session.status,
        report_status=report_status,
        started_at=session.started_at,
        ended_at=ended_at,
        persona=_persona_name(session.persona_snapshot, session.persona_id),
        duration_ms=max(0, int(duration_ms)),
        score=score,
        verdict=verdict,
        report_path=report_path,
        replay_path=replay_path,
    )


def _history_score(document: object) -> int | None:
    if not isinstance(document, Mapping):
        return None
    value = document.get("readiness_score")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        return None
    return value


def _history_verdict(document: object) -> HistoryVerdict | None:
    if not isinstance(document, Mapping):
        return None
    verdict = document.get("verdict")
    if not isinstance(verdict, Mapping):
        return None
    return _known_verdict(verdict.get("outcome"))


def _known_verdict(value: object) -> HistoryVerdict | None:
    return value if value in {"approved", "refused_214b"} else None  # type: ignore[return-value]


def _persona_name(snapshot: object, persona_id: str | None) -> str:
    if isinstance(snapshot, Mapping):
        display_name = snapshot.get("display_name")
        if isinstance(display_name, str) and display_name.strip():
            return display_name.strip()
    raw = (persona_id or "Officer").replace("_", " ").replace("-", " ").strip()
    return raw.title() or "Officer"


def _encode_history_cursor(cursor: InterviewHistoryCursor) -> str:
    timestamp = cursor.started_at
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    payload = json.dumps(
        {
            "started_at": timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "session_id": cursor.session_id,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_history_cursor(value: str) -> InterviewHistoryCursor:
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        started_at_raw = payload["started_at"]
        session_id = payload["session_id"]
        if not isinstance(started_at_raw, str) or not isinstance(session_id, str):
            raise ValueError("cursor fields must be strings")
        started_at = datetime.fromisoformat(started_at_raw.replace("Z", "+00:00"))
    except (binascii.Error, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid interview history cursor") from exc
    if started_at.tzinfo is None or not session_id.strip() or len(session_id) > 128:
        raise ValueError("invalid interview history cursor")
    return InterviewHistoryCursor(started_at=started_at, session_id=session_id)


def _processing_stage(session_status: str, report_status: str | None) -> str:
    if session_status not in {"completed", "partial", "failed"}:
        return "sealing"
    if report_status is None or report_status == "queued":
        return "queued"
    if report_status == "deriving":
        return "reviewing"
    if report_status == "judging":
        return "checking_case"
    if report_status == "validating":
        return "preparing_decision"
    return report_status


router = create_interview_session_api_router()


__all__ = [
    "InterviewHistoryCursor",
    "InterviewHistoryEntry",
    "InterviewHistorySnapshot",
    "InterviewSessionSnapshot",
    "create_interview_session_api_router",
    "router",
]
