from __future__ import annotations

from dataclasses import dataclass

import pytest
from asgi_lifespan import LifespanManager

from backend.app.app_factory import create_realtime_app
from backend.app.config import Settings
from backend.app.resources import DependencyCheck


@dataclass
class StubResources:
    closed: bool = False

    async def check_postgres(self) -> DependencyCheck:
        return DependencyCheck(ok=True)

    async def check_redis(self) -> DependencyCheck:
        return DependencyCheck(ok=True)

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_realtime_startup_fails_closed_when_model_or_ambience_preload_fails() -> None:
    resources = StubResources()

    async def failing_preload() -> None:
        raise RuntimeError("required realtime asset missing")

    app = create_realtime_app(
        settings=Settings(
            app_env="test",
            database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
            redis_url="redis://localhost:6379/0",
        ),
        resource_factory=lambda _: resources,
        realtime_preloader=failing_preload,
    )

    with pytest.raises(RuntimeError, match="required realtime asset missing"):
        async with LifespanManager(app):
            pass

    assert resources.closed is True
