from __future__ import annotations

import pytest

from backend.app.models import InterviewSession, SessionEvent, SessionTurn
from backend.app.realtime.persistence import (
    EventWrite,
    RealtimePersistenceQueue,
    RealtimeRepository,
    SessionStart,
    TurnWrite,
)


class _CapturingSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.commit_count = 0
        self.rollback_count = 0

    def add(self, row: object) -> None:
        self.added.append(row)

    def add_all(self, rows: list[object]) -> None:
        self.added.extend(rows)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commit_count += 1

    async def rollback(self) -> None:
        self.rollback_count += 1


@pytest.mark.asyncio
async def test_session_start_persists_exact_case_persona_plan_and_prompt_snapshots() -> None:
    db = _CapturingSession()
    repository = RealtimeRepository(db, org_id="org-arjun")  # type: ignore[arg-type]

    session = await repository.create_session(
        SessionStart(
            id="session-arjun",
            user_id="user-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            case_file_id="case-arjun",
            case_file_version=2,
            case_snapshot={"resolved_data": {"identity": {"full_name": "Arjun Mehta"}}},
            persona_id="strict",
            persona_version=1,
            persona_snapshot={"patience_ms": 11_000},
            plan_id="plan_0123456789abcdef01234567",
            plan_schema_version=1,
            plan_snapshot={"plan_id": "plan_0123456789abcdef01234567"},
            prompt_snapshot={"sha256": "a" * 64},
            prompt_snapshot_sha256="a" * 64,
        )
    )

    assert isinstance(session, InterviewSession)
    assert session.case_file_id == "case-arjun"
    assert session.case_file_version == 2
    assert session.case_snapshot["resolved_data"]["identity"]["full_name"] == "Arjun Mehta"
    assert session.persona_id == "strict"
    assert session.persona_version == 1
    assert session.persona_snapshot == {"patience_ms": 11_000}
    assert session.plan_id == "plan_0123456789abcdef01234567"
    assert session.plan_schema_version == 1
    assert session.plan_snapshot == {"plan_id": "plan_0123456789abcdef01234567"}
    assert session.prompt_snapshot_sha256 == "a" * 64


@pytest.mark.asyncio
async def test_persistence_queue_drains_session_timeline_before_close() -> None:
    db = _CapturingSession()
    repository = RealtimeRepository(db, org_id="org-1")  # type: ignore[arg-type]
    session = await repository.create_session(
        SessionStart(
            user_id="user-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
        )
    )

    async with RealtimePersistenceQueue(repository, batch_size=16) as queue:
        queue.enqueue(
            EventWrite(
                session_id=session.id,
                sequence=1,
                event_type="bridge_connected",
                source="gemini",
                occurred_ms=15,
                payload={"region": "asia-south1"},
            )
        )
        queue.enqueue(
            TurnWrite(
                session_id=session.id,
                sequence=1,
                role="officer",
                transcript="Pass your passport.",
                start_ms=200,
                end_ms=950,
                audio_track="officer",
                audio_byte_start=9_644,
                audio_byte_end=45_644,
            )
        )

    assert isinstance(db.added[0], InterviewSession)
    assert isinstance(db.added[1], SessionEvent)
    assert isinstance(db.added[2], SessionTurn)
    assert [getattr(row, "org_id", None) for row in db.added] == ["org-1"] * 3
    assert db.commit_count == 2
    assert db.rollback_count == 0


class _FailingSink:
    async def append_many(self, writes: object) -> tuple[str, ...]:
        del writes
        raise OSError("database connection dropped")


@pytest.mark.asyncio
async def test_persistence_queue_surfaces_write_failure_on_session_close() -> None:
    queue = RealtimePersistenceQueue(_FailingSink(), batch_size=1)
    queue.start()
    queue.enqueue(
        EventWrite(
            session_id="session-1",
            sequence=1,
            event_type="turn_commit",
            source="turn_engine",
            occurred_ms=400,
        )
    )

    with pytest.raises(RuntimeError, match="realtime persistence failed") as failure:
        await queue.close()

    assert isinstance(failure.value.__cause__, OSError)
