from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.dependencies import get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity
from backend.app.database import get_db
from backend.app.judge.audio import AudioTurn, ReportAudioService
from backend.app.models import InterviewSession, Report, SessionTurn

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/{session_id}")
async def get_report(
    session_id: str,
    authenticated: Annotated[AuthenticatedIdentity, Depends(get_authenticated_identity)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    report = await _owned_report(db, authenticated, session_id)
    if report is None:
        raise _not_found()
    if report.status != "ready" or not isinstance(report.report_json, dict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "report_not_ready",
                "message": "This simulation report is still being prepared.",
                "retryable": report.status != "failed",
                "report_status": report.status,
            },
        )
    return dict(report.report_json)


@router.post("/{session_id}/retry")
async def retry_report(
    session_id: str,
    request: Request,
    authenticated: Annotated[AuthenticatedIdentity, Depends(get_authenticated_identity)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, str]:
    session = (
        await db.execute(
            select(InterviewSession).where(
                InterviewSession.id == session_id,
                InterviewSession.org_id == authenticated.user.org_id,
                InterviewSession.user_id == authenticated.user.user_id,
            )
        )
    ).scalar_one_or_none()
    if session is None:
        raise _not_found()
    if session.status not in {"completed", "partial"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "interview_not_finished",
                "message": "The interview must finish before its report can be retried.",
                "retryable": True,
            },
        )
    runtime = getattr(request.app.state, "judge_runtime", None)
    finalizer = runtime.finalizer(db) if runtime is not None else None
    if finalizer is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "report_retry_unavailable",
                "message": "Report retry is temporarily unavailable.",
                "retryable": True,
            },
        )
    path = await finalizer.retry(
        session_id=session_id,
        org_id=authenticated.user.org_id,
        user_id=authenticated.user.user_id,
    )
    return {"status": "queued" if path == "/interview/processing" else "ready", "path": path}


@router.get("/{session_id}/audio/{audio_ref_id}")
async def get_report_audio(
    session_id: str,
    audio_ref_id: str,
    request: Request,
    authenticated: Annotated[AuthenticatedIdentity, Depends(get_authenticated_identity)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    report = await _owned_report(db, authenticated, session_id)
    if report is None or report.status != "ready" or not isinstance(report.report_json, dict):
        raise _not_found()
    audio_refs = report.report_json.get("audio_refs")
    raw_ref = audio_refs.get(audio_ref_id) if isinstance(audio_refs, dict) else None
    if not isinstance(raw_ref, dict):
        raise _not_found()
    turn_id = raw_ref.get("turn_id")
    start_ms = raw_ref.get("start_ms")
    end_ms = raw_ref.get("end_ms")
    if (
        not isinstance(turn_id, str)
        or isinstance(start_ms, bool)
        or not isinstance(start_ms, int)
        or isinstance(end_ms, bool)
        or not isinstance(end_ms, int)
    ):
        raise _not_found()
    session = (
        await db.execute(
            select(InterviewSession).where(
                InterviewSession.id == session_id,
                InterviewSession.org_id == authenticated.user.org_id,
                InterviewSession.user_id == authenticated.user.user_id,
            )
        )
    ).scalar_one_or_none()
    persisted_turn = (
        await db.execute(
            select(SessionTurn).where(
                SessionTurn.id == turn_id,
                SessionTurn.session_id == session_id,
                SessionTurn.org_id == authenticated.user.org_id,
            )
        )
    ).scalar_one_or_none()
    if session is None or not isinstance(session.recording_manifest, dict):
        raise _not_found()
    turn = (
        AudioTurn(
            turn_id=persisted_turn.id,
            start_ms=persisted_turn.start_ms,
            end_ms=persisted_turn.end_ms,
            track=persisted_turn.audio_track,
            byte_start=persisted_turn.audio_byte_start,
            byte_end=persisted_turn.audio_byte_end,
        )
        if persisted_turn is not None
        else _canonical_audio_turn(session.canonical_transcript, turn_id)
    )
    if turn is None:
        raise _not_found()
    storage = request.app.state.resources.recording_storage
    audio = await ReportAudioService(storage).render_slice(
        manifest=session.recording_manifest,
        turn=turn,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    return Response(
        content=audio.data,
        media_type="audio/wav",
        headers={
            "Cache-Control": "private, max-age=300",
            "Content-Disposition": f'inline; filename="{audio_ref_id}.wav"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def _canonical_audio_turn(
    transcript: dict[str, Any] | None,
    turn_id: str,
) -> AudioTurn | None:
    turns = transcript.get("turns") if isinstance(transcript, dict) else None
    if not isinstance(turns, list):
        return None
    raw = next(
        (turn for turn in turns if isinstance(turn, dict) and turn.get("id") == turn_id),
        None,
    )
    if raw is None:
        return None
    start_ms = raw.get("start_ms")
    end_ms = raw.get("end_ms")
    byte_start = raw.get("audio_byte_start")
    byte_end = raw.get("audio_byte_end")
    track = raw.get("audio_track")
    if (
        isinstance(start_ms, bool)
        or not isinstance(start_ms, int)
        or isinstance(end_ms, bool)
        or not isinstance(end_ms, int)
        or isinstance(byte_start, bool)
        or not isinstance(byte_start, int)
        or isinstance(byte_end, bool)
        or not isinstance(byte_end, int)
        or track not in {"caller", "officer"}
    ):
        return None
    return AudioTurn(
        turn_id=turn_id,
        start_ms=start_ms,
        end_ms=end_ms,
        track=track,
        byte_start=byte_start,
        byte_end=byte_end,
    )


async def _owned_report(
    db: AsyncSession,
    authenticated: AuthenticatedIdentity,
    session_id: str,
) -> Report | None:
    return (
        await db.execute(
            select(Report).where(
                Report.session_id == session_id,
                Report.org_id == authenticated.user.org_id,
                Report.user_id == authenticated.user.user_id,
            )
        )
    ).scalar_one_or_none()


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": "report_not_found",
            "message": "Simulation report not found.",
            "retryable": False,
        },
    )
