from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.app.app_factory import create_api_app, create_realtime_app
from backend.app.config import Settings
from backend.app.resources import DependencyCheck


@dataclass
class StubResources:
    postgres: DependencyCheck = field(default_factory=lambda: DependencyCheck(ok=True))
    redis: DependencyCheck = field(default_factory=lambda: DependencyCheck(ok=True))
    closed: bool = False

    async def check_postgres(self) -> DependencyCheck:
        return self.postgres

    async def check_redis(self) -> DependencyCheck:
        return self.redis

    async def close(self) -> None:
        self.closed = True


class SlowRedisResources(StubResources):
    async def check_redis(self) -> DependencyCheck:
        await asyncio.sleep(1)
        return DependencyCheck(ok=True)


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with LifespanManager(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            yield client


def _settings(*, app_env: str = "test", redis_url: str = "redis://localhost:6379/0") -> Settings:
    return Settings(
        app_env=app_env,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
        redis_url=redis_url,
        dependency_timeout_seconds=0.1,
        google_api_key="test-google-api-key",
        cloud_tasks_service_account_email=(
            "visavoice-tasks@visavoice-gcp-project.iam.gserviceaccount.com"
        ),
        worker_base_url="https://worker.example.test",
        worker_oidc_audience="https://worker.example.test",
    )


async def test_readiness_reports_each_dependency_when_healthy() -> None:
    resources = StubResources()
    app = create_api_app(settings=_settings(), resource_factory=lambda _: resources)

    async with _client(app) as client:
        response = await client.get("/readyz")
        lb_response = await client.get("/api/healthz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "service": "api",
        "checks": {
            "postgres": {"status": "ok"},
            "redis": {"status": "ok"},
        },
    }
    assert lb_response.json() == response.json()
    assert resources.closed is True


async def test_liveness_stays_up_while_readiness_reports_dependency_failure() -> None:
    resources = StubResources(redis=DependencyCheck(ok=False, detail="unavailable"))
    app = create_realtime_app(settings=_settings(), resource_factory=lambda _: resources)

    async with _client(app) as client:
        live = await client.get("/healthz")
        ready = await client.get("/readyz")
        lb_ready = await client.get("/ws/healthz")

    assert live.status_code == 200
    assert live.json() == {"status": "ok", "service": "realtime"}
    assert ready.status_code == 503
    assert ready.json() == {
        "status": "not_ready",
        "service": "realtime",
        "checks": {
            "postgres": {"status": "ok"},
            "redis": {"status": "unavailable"},
        },
    }
    assert lb_ready.json() == ready.json()


@pytest.mark.parametrize(
    ("redis_url", "redis_check", "message"),
    [
        ("", DependencyCheck(ok=True), "REDIS_URL is required"),
        (
            "redis://localhost:6379/0",
            DependencyCheck(ok=False, detail="unavailable"),
            "Redis is unavailable",
        ),
    ],
)
async def test_production_startup_requires_configured_reachable_redis(
    redis_url: str,
    redis_check: DependencyCheck,
    message: str,
) -> None:
    async def no_op_realtime_preloader() -> None:
        return None

    resources = StubResources(redis=redis_check)
    app = create_realtime_app(
        settings=_settings(app_env="production", redis_url=redis_url),
        resource_factory=lambda _: resources,
        realtime_preloader=no_op_realtime_preloader,
    )

    with pytest.raises(RuntimeError, match=message):
        async with LifespanManager(app):
            pass


async def test_nonproduction_startup_defers_dependency_failures_to_readiness() -> None:
    resources = StubResources(
        postgres=DependencyCheck(ok=False, detail="unavailable"),
        redis=DependencyCheck(ok=False, detail="unavailable"),
    )
    app = create_api_app(settings=_settings(), resource_factory=lambda _: resources)

    async with _client(app) as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 503


async def test_readiness_bounds_slow_dependency_checks() -> None:
    resources = SlowRedisResources()
    app = create_api_app(
        settings=Settings(
            app_env="test",
            database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
            redis_url="redis://localhost:6379/0",
            dependency_timeout_seconds=0.01,
            google_api_key="test-google-api-key",
        ),
        resource_factory=lambda _: resources,
    )

    async with _client(app) as client:
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == {"status": "timeout"}
