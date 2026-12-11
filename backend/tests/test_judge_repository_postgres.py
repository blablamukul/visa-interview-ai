from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.database import Base
from backend.app.judge.repository import JudgeRunInProgressError, SqlAlchemyJudgeRepository
from backend.app.models import InterviewSession, Organization, Report, User
from backend.app.models.base import utcnow

_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set PLANNER_TEST_DATABASE_URL to run isolated PostgreSQL judge tests",
)


@pytest.fixture
async def repository_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    schema = f"judge_test_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(_DATABASE_URL)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _DATABASE_URL,
        connect_args={"server_settings": {"search_path": schema}},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield sessions
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def _seed_reports(repository_sessions: async_sessionmaker[AsyncSession]) -> None:
    async with repository_sessions() as session:
        session.add_all(
            [
                Organization(id="org-1", name="Org One", slug="org-one"),
                Organization(id="org-2", name="Org Two", slug="org-two"),
            ]
        )
        await session.flush()
        session.add_all(
            [
                User(id="user-1", org_id="org-1", firebase_uid="firebase-1"),
                User(id="user-2", org_id="org-2", firebase_uid="firebase-2"),
            ]
        )
        await session.flush()
        session.add_all(
            [
                InterviewSession(
                    id="session-1",
                    org_id="org-1",
                    user_id="user-1",
                    provider="gemini",
                    status="completed",
                    recording_manifest={"format": "pcm_s16le"},
                ),
                InterviewSession(
                    id="session-2",
                    org_id="org-2",
                    user_id="user-2",
                    provider="gemini",
                    status="completed",
                    recording_manifest={"format": "pcm_s16le"},
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                Report(
                    id="report-1",
                    org_id="org-1",
                    user_id="user-1",
                    session_id="session-1",
                    status="queued",
                ),
                Report(
                    id="report-2",
                    org_id="org-2",
                    user_id="user-2",
                    session_id="session-2",
                    status="delayed",
                    error_code="judge_attempts_exhausted",
                    error_detail="Retry available.",
                ),
            ]
        )
        await session.commit()


async def test_claim_is_tenant_scoped_and_terminal_redelivery_is_safe(
    repository_sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_reports(repository_sessions)

    async with repository_sessions() as session:
        repository = SqlAlchemyJudgeRepository(session)
        with pytest.raises(LookupError):
            await repository.claim(
                report_id="report-1",
                session_id="session-1",
                org_id="org-2",
                user_id="user-2",
            )
        with pytest.raises(LookupError):
            await repository.load_work_bundle(
                report_id="report-1",
                session_id="session-1",
                org_id="org-1",
                user_id="user-2",
            )

        claimed = await repository.claim(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )
        assert claimed is not None
        assert claimed.status == "deriving"
        assert claimed.task_attempts == 1

        with pytest.raises(JudgeRunInProgressError) as busy:
            await repository.claim(
                report_id="report-1",
                session_id="session-1",
                org_id="org-1",
                user_id="user-1",
            )
        assert 599 <= busy.value.retry_after_seconds <= 600

    async with repository_sessions() as session:
        report = await session.scalar(select(Report).where(Report.id == "report-1"))
        assert report is not None
        report.started_at = utcnow() - timedelta(seconds=601)
        await session.commit()

    async with repository_sessions() as session:
        repository = SqlAlchemyJudgeRepository(session)
        reclaimed = await repository.claim(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )
        assert reclaimed is not None
        assert reclaimed.task_attempts == 2
        await repository.delay(
            "report-1",
            org_id="org-1",
            user_id="user-1",
            code="judge_processing_failed",
            detail="Unexpected judge processing failure; manual retry is available.",
        )

        redelivery = await repository.claim(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )
        assert redelivery is None
        terminal = await repository.get_report(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )
        assert terminal.status == "delayed"
        assert terminal.task_attempts == 2


async def test_only_manual_retry_requeues_delayed_report_and_dispatch_races_do_not_rewind(
    repository_sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_reports(repository_sessions)

    async with repository_sessions() as session:
        repository = SqlAlchemyJudgeRepository(session)
        duplicate_finalization = await repository.queue_report(
            session_id="session-2",
            org_id="org-2",
            user_id="user-2",
        )
        assert duplicate_finalization.report.status == "delayed"
        assert duplicate_finalization.should_enqueue is False

        retried = await repository.retry_report(
            session_id="session-2",
            org_id="org-2",
            user_id="user-2",
        )
        assert retried.should_enqueue is True
        assert retried.report.status == "queued"
        assert retried.report.error_code is None
        assert retried.report.error_detail is None

        await repository.mark_task_enqueued(
            "report-2",
            org_id="org-2",
            user_id="user-2",
        )
        duplicate_retry = await repository.retry_report(
            session_id="session-2",
            org_id="org-2",
            user_id="user-2",
        )
        assert duplicate_retry.should_enqueue is False

        claimed = await repository.claim(
            report_id="report-2",
            session_id="session-2",
            org_id="org-2",
            user_id="user-2",
        )
        assert claimed is not None and claimed.status == "deriving"

        await repository.mark_task_enqueued(
            "report-2",
            org_id="org-2",
            user_id="user-2",
        )
        await repository.mark_dispatch_delayed(
            "report-2",
            RuntimeError("ambiguous create-task response with token=secret"),
            org_id="org-2",
            user_id="user-2",
        )
        preserved = await repository.get_report(
            report_id="report-2",
            session_id="session-2",
            org_id="org-2",
            user_id="user-2",
        )
        assert preserved.status == "deriving"


async def test_canonical_transcript_and_announced_verdict_survive_commit(
    repository_sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_reports(repository_sessions)
    transcript = {
        "schema_version": "canonical_transcript.v1",
        "session_id": "session-1",
        "engine": {
            "provider": "gemini",
            "model": "gemini-3.6-flash",
            "operation": "interactions.create",
        },
        "turns": [
            {
                "id": "tx-verdict",
                "sequence": 1,
                "role": "officer",
                "transcript": "Your visa is approved.",
                "start_ms": 1_000,
                "end_ms": 1_800,
            }
        ],
        "announced_verdict": {
            "outcome": "approved",
            "turn_id": "tx-verdict",
            "start_ms": 1_000,
            "end_ms": 1_800,
            "transcript": "Your visa is approved.",
        },
        "overlap_segments": [],
    }

    async with repository_sessions() as session:
        repository = SqlAlchemyJudgeRepository(session)
        await repository.mark_transcript_processing(
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )
        processing = await session.scalar(
            select(InterviewSession).where(InterviewSession.id == "session-1")
        )
        assert processing is not None
        assert processing.transcript_status == "processing"
        assert processing.transcript_model == "gemini-3.6-flash"

    async with repository_sessions() as session:
        repository = SqlAlchemyJudgeRepository(session)
        await repository.save_canonical_transcript(
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
            transcript=transcript,
        )

    async with repository_sessions() as session:
        persisted = await session.scalar(
            select(InterviewSession).where(InterviewSession.id == "session-1")
        )
        assert persisted is not None
        assert persisted.transcript_status == "ready"
        assert persisted.transcript_model == "gemini-3.6-flash"
        assert persisted.canonical_transcript == transcript
        assert persisted.announced_verdict == "approved"


async def test_transcript_failure_validation_and_tenant_scope_persist(
    repository_sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_reports(repository_sessions)

    async with repository_sessions() as session:
        repository = SqlAlchemyJudgeRepository(session)
        with pytest.raises(LookupError):
            await repository.mark_transcript_processing(
                session_id="session-1",
                org_id="org-2",
                user_id="user-2",
            )
        await repository.mark_transcript_processing(
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )
        with pytest.raises(ValueError, match="announced verdict outcome"):
            await repository.save_canonical_transcript(
                session_id="session-1",
                org_id="org-1",
                user_id="user-1",
                transcript={
                    "schema_version": "canonical_transcript.v1",
                    "session_id": "session-1",
                    "engine": {
                        "model": "gemini-3.6-flash",
                        "operation": "interactions.create",
                    },
                    "turns": [{"role": "officer", "transcript": "Closing."}],
                    "announced_verdict": {"outcome": "unknown"},
                },
            )
        await repository.mark_transcript_failed(
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    async with repository_sessions() as session:
        persisted = await session.scalar(
            select(InterviewSession).where(InterviewSession.id == "session-1")
        )
        assert persisted is not None
        assert persisted.transcript_status == "failed"
        assert persisted.transcript_model == "gemini-3.6-flash"
        assert persisted.canonical_transcript is None
        assert persisted.announced_verdict is None
