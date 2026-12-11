from __future__ import annotations

import gzip
import json
import os
import tempfile
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from tools.corpus.snapshot import export_snapshot

from backend.app.database import Base
from backend.app.models import CorpusPost


class _ScalarRows:
    def all(self) -> list[Any]:
        return []


class _ExportSessionSpy:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    async def execute(self, statement: Any) -> None:
        self.events.append(("execute", str(statement)))

    async def scalars(self, statement: Any) -> _ScalarRows:
        self.events.append(("scalars", str(statement)))
        return _ScalarRows()


@pytest.mark.asyncio
async def test_export_sets_repeatable_read_only_before_first_table_read() -> None:
    session = _ExportSessionSpy()
    with tempfile.TemporaryDirectory() as temporary:
        output_path = Path(temporary) / "snapshot.json.gz"
        await export_snapshot(session, output_path)  # type: ignore[arg-type]

    assert session.events[0] == (
        "execute",
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
    )
    assert session.events[1][0] == "scalars"


_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()


def _concurrent_post() -> CorpusPost:
    now = datetime.now(UTC)
    return CorpusPost(
        id="post-concurrent",
        source_platform="reddit",
        source_id="concurrent",
        source_url="https://www.reddit.com/r/f1visa/comments/concurrent/export_test/",
        subreddit="f1visa",
        title="Concurrent export test",
        sanitized_text="An interview experience inserted during export.",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("1"),
        score=1,
        comment_count=0,
        source_created_at=now,
        harvest_date=date.today(),
        last_harvested_at=now,
        content_sha256="a" * 64,
        pii_scrub_version="v1",
        source_metadata={},
        extraction_status="pending",
        extraction_attempts=0,
    )


class _ConcurrentMutationSession:
    def __init__(
        self,
        reader: AsyncSession,
        writer_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self._reader = reader
        self._writer_factory = writer_factory
        self.mutated = False

    async def execute(self, statement: Any) -> Any:
        return await self._reader.execute(statement)

    async def scalars(self, statement: Any) -> Any:
        result = await self._reader.scalars(statement)
        if not self.mutated:
            self.mutated = True
            async with self._writer_factory() as writer:
                writer.add(_concurrent_post())
                await writer.commit()
        return result


@pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set PLANNER_TEST_DATABASE_URL to run isolated PostgreSQL snapshot tests",
)
@pytest.mark.asyncio
async def test_export_excludes_rows_committed_after_snapshot_begins() -> None:
    schema = f"corpus_snapshot_test_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(_DATABASE_URL)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _DATABASE_URL,
        connect_args={"server_settings": {"search_path": schema}},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        with tempfile.TemporaryDirectory() as temporary:
            output_path = Path(temporary) / "snapshot.json.gz"
            async with sessions() as reader:
                session = _ConcurrentMutationSession(reader, sessions)
                counts = await export_snapshot(session, output_path)  # type: ignore[arg-type]
                isolation = await reader.scalar(text("SHOW transaction_isolation"))
                read_only = await reader.scalar(text("SHOW transaction_read_only"))

            with gzip.open(output_path, "rt", encoding="utf-8") as source:
                document = json.load(source)

        async with sessions() as observer:
            persisted_posts = await observer.scalar(text("SELECT count(*) FROM corpus_posts"))

        assert session.mutated is True
        assert isolation == "repeatable read"
        assert read_only == "on"
        assert counts[CorpusPost.__tablename__] == 0
        assert document["counts"][CorpusPost.__tablename__] == 0
        assert persisted_posts == 1
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()
