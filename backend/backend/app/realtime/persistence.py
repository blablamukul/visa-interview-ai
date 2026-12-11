from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import InterviewSession, SessionEvent, SessionTurn
from backend.app.models.base import new_id, utcnow
from backend.app.realtime.recording import AudioTrackName, RecordingManifest

SessionStatus = Literal["connecting", "active", "completed", "partial", "failed"]
TerminalSessionStatus = Literal["completed", "partial", "failed"]


@dataclass(frozen=True, slots=True)
class SessionStart:
    user_id: str
    provider: str
    model_snapshot: Mapping[str, Any]
    id: str = field(default_factory=new_id)
    channel: str = "browser"
    visa_type: str = "F1"
    session_kind: str = "interview"
    persona_id: str | None = "neutral"
    persona_version: int | None = 1
    persona_snapshot: Mapping[str, Any] = field(default_factory=dict)
    case_file_id: str | None = None
    case_file_version: int | None = None
    case_snapshot: Mapping[str, Any] = field(default_factory=dict)
    plan_id: str | None = None
    plan_schema_version: int | None = None
    plan_snapshot: Mapping[str, Any] = field(default_factory=dict)
    prompt_snapshot: Mapping[str, Any] = field(default_factory=dict)
    prompt_snapshot_sha256: str | None = None
    realism_level: str = "standard"
    started_at: datetime = field(default_factory=utcnow)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.user_id or not self.provider:
            raise ValueError("session start requires user_id and provider")
        if (self.persona_id is None) != (self.persona_version is None):
            raise ValueError("session persona ID and version must be supplied together")
        if (self.case_file_id is None) != (self.case_file_version is None):
            raise ValueError("session case-file ID and version must be supplied together")
        if (self.plan_id is None) != (self.plan_schema_version is None):
            raise ValueError("session plan ID and schema version must be supplied together")
        if self.prompt_snapshot_sha256 is not None and len(self.prompt_snapshot_sha256) != 64:
            raise ValueError("session prompt snapshot hash must contain 64 characters")


@dataclass(frozen=True, slots=True)
class TurnWrite:
    session_id: str
    sequence: int
    role: str
    transcript: str
    start_ms: int
    end_ms: int
    id: str = field(default_factory=new_id)
    interrupted: bool = False
    audio_track: AudioTrackName | None = None
    audio_uri: str | None = None
    audio_byte_start: int | None = None
    audio_byte_end: int | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.session_id or not self.role:
            raise ValueError("turn write requires session_id and role")
        if self.sequence < 0:
            raise ValueError("turn sequence must be non-negative")
        if self.start_ms < 0 or self.end_ms < self.start_ms:
            raise ValueError("turn timeline requires 0 <= start_ms <= end_ms")
        has_start = self.audio_byte_start is not None
        has_end = self.audio_byte_end is not None
        if has_start != has_end:
            raise ValueError("turn audio offsets must be supplied together")
        if has_start and (
            self.audio_byte_start is None
            or self.audio_byte_end is None
            or self.audio_byte_start < 0
            or self.audio_byte_end < self.audio_byte_start
        ):
            raise ValueError("turn audio byte range is invalid")
        if has_start and self.audio_track is None:
            raise ValueError("turn audio offsets require an audio_track")


@dataclass(frozen=True, slots=True)
class EventWrite:
    session_id: str
    sequence: int
    event_type: str
    source: str
    occurred_ms: int
    id: str = field(default_factory=new_id)
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.session_id or not self.event_type or not self.source:
            raise ValueError("event write requires session_id, event_type, and source")
        if self.sequence < 0 or self.occurred_ms < 0:
            raise ValueError("event sequence and timeline offset must be non-negative")


type PersistenceWrite = TurnWrite | EventWrite


@dataclass(frozen=True, slots=True)
class SessionTimeline:
    session: InterviewSession
    turns: tuple[SessionTurn, ...]
    events: tuple[SessionEvent, ...]


class PersistenceSink(Protocol):
    async def append_many(self, writes: Sequence[PersistenceWrite]) -> tuple[str, ...]: ...


class RealtimeRepository:
    """Tenant-scoped SQLAlchemy repository for the realtime session lifecycle."""

    def __init__(self, db: AsyncSession, *, org_id: str) -> None:
        if not org_id:
            raise ValueError("realtime repository requires org_id")
        self._db = db
        self.org_id = org_id

    async def create_session(self, start: SessionStart) -> InterviewSession:
        row = InterviewSession(
            id=start.id,
            org_id=self.org_id,
            user_id=start.user_id,
            visa_type=start.visa_type,
            session_kind=start.session_kind,
            channel=start.channel,
            provider=start.provider,
            case_file_id=start.case_file_id,
            case_file_version=start.case_file_version,
            case_snapshot=dict(start.case_snapshot),
            persona_id=start.persona_id,
            persona_version=start.persona_version,
            persona_snapshot=dict(start.persona_snapshot),
            plan_id=start.plan_id,
            plan_schema_version=start.plan_schema_version,
            plan_snapshot=dict(start.plan_snapshot),
            prompt_snapshot=dict(start.prompt_snapshot),
            prompt_snapshot_sha256=start.prompt_snapshot_sha256,
            realism_level=start.realism_level,
            model_snapshot=dict(start.model_snapshot),
            status="connecting",
            started_at=start.started_at,
            metadata_json=dict(start.metadata),
        )
        self._db.add(row)
        await self._commit()
        return row

    async def mark_connected(
        self,
        session_id: str,
        *,
        connected_at: datetime | None = None,
    ) -> InterviewSession:
        row = await self._get_session(session_id)
        row.status = "active"
        row.connected_at = connected_at or utcnow()
        row.updated_at = utcnow()
        await self._commit()
        return row

    async def append_many(self, writes: Sequence[PersistenceWrite]) -> tuple[str, ...]:
        if not writes:
            return ()
        rows: list[SessionTurn | SessionEvent] = []
        for write in writes:
            if isinstance(write, TurnWrite):
                rows.append(
                    SessionTurn(
                        id=write.id,
                        org_id=self.org_id,
                        session_id=write.session_id,
                        sequence=write.sequence,
                        role=write.role,
                        transcript=write.transcript,
                        start_ms=write.start_ms,
                        end_ms=write.end_ms,
                        interrupted=write.interrupted,
                        audio_track=write.audio_track,
                        audio_uri=write.audio_uri,
                        audio_byte_start=write.audio_byte_start,
                        audio_byte_end=write.audio_byte_end,
                        metadata_json=dict(write.metadata),
                    )
                )
            else:
                rows.append(
                    SessionEvent(
                        id=write.id,
                        org_id=self.org_id,
                        session_id=write.session_id,
                        sequence=write.sequence,
                        event_type=write.event_type,
                        source=write.source,
                        occurred_ms=write.occurred_ms,
                        payload_json=dict(write.payload),
                    )
                )
        self._db.add_all(rows)
        await self._commit()
        return tuple(write.id for write in writes)

    async def finalize_session(
        self,
        session_id: str,
        *,
        status: TerminalSessionStatus,
        end_reason: str | None = None,
        ended_at: datetime | None = None,
        recording: RecordingManifest | None = None,
    ) -> InterviewSession:
        row = await self._get_session(session_id)
        terminal_at = ended_at or utcnow()
        row.status = status
        row.end_reason = end_reason
        row.ended_at = terminal_at
        row.duration_ms = max(0, round((terminal_at - row.started_at).total_seconds() * 1_000))
        if recording is not None:
            row.recording_manifest_uri = recording.uri
            row.recording_manifest = cast(dict[str, Any], recording.to_dict())
        row.updated_at = utcnow()
        await self._commit()
        return row

    async def get_timeline(self, session_id: str) -> SessionTimeline:
        session = await self._get_session(session_id)
        turns = (
            await self._db.execute(
                select(SessionTurn)
                .where(
                    SessionTurn.session_id == session_id,
                    SessionTurn.org_id == self.org_id,
                )
                .order_by(SessionTurn.sequence, SessionTurn.start_ms, SessionTurn.id)
            )
        ).scalars()
        events = (
            await self._db.execute(
                select(SessionEvent)
                .where(
                    SessionEvent.session_id == session_id,
                    SessionEvent.org_id == self.org_id,
                )
                .order_by(SessionEvent.occurred_ms, SessionEvent.sequence, SessionEvent.id)
            )
        ).scalars()
        return SessionTimeline(
            session=session,
            turns=tuple(turns.all()),
            events=tuple(events.all()),
        )

    async def _get_session(self, session_id: str) -> InterviewSession:
        row = (
            await self._db.execute(
                select(InterviewSession).where(
                    InterviewSession.id == session_id,
                    InterviewSession.org_id == self.org_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError(f"interview session not found for tenant: {session_id}")
        return row

    async def _commit(self) -> None:
        try:
            await self._db.flush()
            await self._db.commit()
        except BaseException:
            await self._db.rollback()
            raise


@dataclass(slots=True)
class _Flush:
    completed: asyncio.Future[None]


@dataclass(frozen=True, slots=True)
class _Stop:
    pass


type _QueueMessage = PersistenceWrite | _Flush | _Stop


class RealtimePersistenceQueue:
    """Ordered, bounded, batched write-behind queue for a live session."""

    def __init__(
        self,
        sink: PersistenceSink,
        *,
        batch_size: int = 64,
        max_pending: int = 2_048,
    ) -> None:
        if batch_size < 1 or max_pending < batch_size:
            raise ValueError("persistence queue requires 1 <= batch_size <= max_pending")
        self._sink = sink
        self._batch_size = batch_size
        self._queue: asyncio.Queue[_QueueMessage] = asyncio.Queue(maxsize=max_pending)
        self._task: asyncio.Task[None] | None = None
        self._error: BaseException | None = None
        self._closed = False

    async def __aenter__(self) -> RealtimePersistenceQueue:
        self.start()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        del exc_type, exc, traceback
        await self.close()

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("persistence queue is closed")
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="realtime-persistence")

    def enqueue(self, write: PersistenceWrite) -> str:
        self._raise_if_unavailable()
        try:
            self._queue.put_nowait(write)
        except asyncio.QueueFull as exc:
            raise RuntimeError("realtime persistence queue is full") from exc
        return write.id

    async def flush(self) -> None:
        self._raise_if_unavailable()
        loop = asyncio.get_running_loop()
        completed: asyncio.Future[None] = loop.create_future()
        await self._queue.put(_Flush(completed))
        try:
            await completed
        except BaseException:
            if self._error is not None:
                raise RuntimeError("realtime persistence failed") from self._error
            raise
        if self._error is not None:
            raise RuntimeError("realtime persistence failed") from self._error

    async def close(self) -> None:
        if self._closed:
            if self._error is not None:
                raise RuntimeError("realtime persistence failed") from self._error
            return
        if self._task is None:
            self._closed = True
            return
        flush_error: BaseException | None = None
        try:
            await self.flush()
        except BaseException as exc:
            flush_error = exc
        if not self._task.done():
            await self._queue.put(_Stop())
        await self._task
        self._closed = True
        if flush_error is not None:
            raise flush_error
        if self._error is not None:
            raise RuntimeError("realtime persistence failed") from self._error

    def _raise_if_unavailable(self) -> None:
        if self._closed:
            raise RuntimeError("persistence queue is closed")
        if self._error is not None:
            raise RuntimeError("realtime persistence failed") from self._error
        if self._task is None:
            raise RuntimeError("persistence queue has not been started")
        if self._task.done():
            raise RuntimeError("persistence queue worker stopped")

    async def _run(self) -> None:
        pending: _QueueMessage | None = None
        active_batch: list[PersistenceWrite] = []
        try:
            while True:
                message = pending if pending is not None else await self._queue.get()
                pending = None
                if isinstance(message, _Stop):
                    self._queue.task_done()
                    return
                if isinstance(message, _Flush):
                    if not message.completed.done():
                        message.completed.set_result(None)
                    self._queue.task_done()
                    continue

                active_batch = [message]
                while len(active_batch) < self._batch_size:
                    try:
                        candidate = self._queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if isinstance(candidate, (TurnWrite, EventWrite)):
                        active_batch.append(candidate)
                    else:
                        pending = candidate
                        break
                await self._sink.append_many(active_batch)
                for _ in active_batch:
                    self._queue.task_done()
                active_batch = []
        except BaseException as exc:
            for _ in active_batch:
                self._queue.task_done()
            self._error = exc
            self._fail_pending(exc, pending)

    def _fail_pending(self, error: BaseException, pending: _QueueMessage | None) -> None:
        messages: list[_QueueMessage] = []
        if pending is not None:
            messages.append(pending)
        while True:
            try:
                messages.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        for message in messages:
            if isinstance(message, _Flush) and not message.completed.done():
                message.completed.set_exception(error)
            self._queue.task_done()
