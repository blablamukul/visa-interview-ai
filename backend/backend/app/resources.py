from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from redis.asyncio import Redis

from backend.app.config import Settings
from backend.app.database import Database

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DependencyCheck:
    ok: bool
    detail: str = "ok"

    def as_payload(self) -> dict[str, str]:
        return {"status": "ok" if self.ok else self.detail}


class Resources(Protocol):
    async def check_postgres(self) -> DependencyCheck: ...

    async def check_redis(self) -> DependencyCheck: ...

    async def close(self) -> None: ...


ResourceFactory = Callable[[Settings], Resources]


class RuntimeResources:
    """Owns process-local clients and closes them during application shutdown."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._database: Database | None = None
        self._redis: Redis | None = None
        self._recording_storage = None
        self._gcs_client = None

        if settings.database_url.strip():
            self._database = Database(settings.database_url)
        if settings.redis_url.strip():
            self._redis = Redis.from_url(
                settings.redis_url,
                decode_responses=True,
                health_check_interval=30,
            )

    @property
    def database(self) -> Database:
        if self._database is None:
            raise RuntimeError("DATABASE_URL is not configured")
        return self._database

    @property
    def recording_storage(self):
        if self._recording_storage is not None:
            return self._recording_storage

        from backend.app.realtime.recording import (
            FilesystemRecordingStorage,
            GCSRecordingStorage,
        )

        if not self._settings.is_production:
            self._recording_storage = FilesystemRecordingStorage(
                Path(self._settings.local_recording_dir)
            )
            return self._recording_storage

        if not self._settings.session_audio_bucket.strip():
            raise RuntimeError("SESSION_AUDIO_BUCKET is required for realtime recording")
        try:
            from google.cloud import storage
        except ModuleNotFoundError as exc:
            raise RuntimeError("google-cloud-storage is required for production recording") from exc
        self._gcs_client = storage.Client(project=self._settings.gcp_project_id or None)
        bucket = self._gcs_client.bucket(self._settings.session_audio_bucket)
        self._recording_storage = GCSRecordingStorage(
            bucket,
            bucket_name=self._settings.session_audio_bucket,
        )
        return self._recording_storage

    async def check_postgres(self) -> DependencyCheck:
        if self._database is None:
            return DependencyCheck(ok=False, detail="not_configured")
        await self._database.check()
        return DependencyCheck(ok=True)

    async def check_redis(self) -> DependencyCheck:
        if self._redis is None:
            return DependencyCheck(ok=False, detail="not_configured")
        await self._redis.ping()
        return DependencyCheck(ok=True)

    async def close(self) -> None:
        if self._gcs_client is not None:
            close = getattr(self._gcs_client, "close", None)
            if callable(close):
                await asyncio.to_thread(close)
        if self._redis is not None:
            await self._redis.aclose()
        if self._database is not None:
            await self._database.close()


def create_resources(settings: Settings) -> RuntimeResources:
    return RuntimeResources(settings)


async def bounded_check(
    name: str,
    operation: Callable[[], Awaitable[DependencyCheck]],
    *,
    timeout_seconds: float,
) -> DependencyCheck:
    try:
        async with asyncio.timeout(timeout_seconds):
            return await operation()
    except TimeoutError:
        logger.warning("Dependency check timed out dependency=%s", name)
        return DependencyCheck(ok=False, detail="timeout")
    except Exception:
        logger.warning("Dependency check failed dependency=%s", name, exc_info=True)
        return DependencyCheck(ok=False, detail="unavailable")


async def check_readiness(
    resources: Resources,
    *,
    timeout_seconds: float,
) -> dict[str, DependencyCheck]:
    postgres, redis = await asyncio.gather(
        bounded_check(
            "postgres",
            resources.check_postgres,
            timeout_seconds=timeout_seconds,
        ),
        bounded_check(
            "redis",
            resources.check_redis,
            timeout_seconds=timeout_seconds,
        ),
    )
    return {"postgres": postgres, "redis": redis}
