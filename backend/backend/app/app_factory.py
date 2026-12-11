from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.config import Settings, get_settings
from backend.app.health import install_health_routes
from backend.app.resources import (
    ResourceFactory,
    bounded_check,
    create_resources,
)

logger = logging.getLogger(__name__)

RealtimePreloader = Callable[[], Awaitable[None]]


def _preload_required_ambience() -> None:
    from backend.app.realtime import ambience_assets

    ambience_assets.preload((24_000,))
    bed = ambience_assets.load_bed("consulate_hall", 24_000)
    if not bed.pcm:
        raise RuntimeError("consulate ambience bed is empty")
    required_events = (
        "keyboard",
        "paper_shuffle",
        "passport_counter",
        "stamp_thunk",
        "window_call",
    )
    missing = [
        name for name in required_events if not ambience_assets.load_event_variants(name, 24_000)
    ]
    if missing:
        raise RuntimeError(f"required ambience assets are missing: {', '.join(missing)}")


async def preload_realtime_dependencies() -> None:
    """Fail service startup before accepting sessions with a partial audio stack."""

    from backend.app.realtime.turn_taking import preload_turn_taking_models

    await preload_turn_taking_models(include_smart_turn=True, allow_download=False)
    await asyncio.to_thread(_preload_required_ambience)


def _install_case_intake(app: FastAPI, settings: Settings, *, service_role: str) -> None:
    if settings.app_env.strip().lower() == "test":
        return

    from backend.app.case_intake.auth import get_authenticated_case_actor
    from backend.app.case_intake.runtime import (
        CaseIntakeRuntimeConfig,
        install_case_intake_runtime,
    )

    install_case_intake_runtime(
        app,
        config=CaseIntakeRuntimeConfig.from_settings(settings),
        service_role=service_role,
        actor_dependency=(
            get_authenticated_case_actor if service_role in {"api", "combined"} else None
        ),
    )


def _install_judge(app: FastAPI, settings: Settings, *, service_role: str) -> None:
    if settings.app_env.strip().lower() == "test":
        return
    from backend.app.judge.runtime import install_judge_runtime

    install_judge_runtime(app, settings=settings, service_role=service_role)


def _lifespan(
    *,
    service_name: str,
    settings: Settings,
    resource_factory: ResourceFactory,
    realtime_preloader: RealtimePreloader | None = None,
):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.is_production and not settings.redis_url.strip():
            raise RuntimeError(f"REDIS_URL is required for production {service_name} startup")

        resources = resource_factory(settings)
        app.state.resources = resources
        try:
            if realtime_preloader is not None:
                await realtime_preloader()
            if settings.is_production:
                redis_check = await bounded_check(
                    "redis",
                    resources.check_redis,
                    timeout_seconds=settings.dependency_timeout_seconds,
                )
                if not redis_check.ok:
                    raise RuntimeError(
                        f"Redis is unavailable during production {service_name} startup"
                    )
            logger.info(
                "Service startup complete service=%s env=%s",
                service_name,
                settings.app_env,
            )
            yield
        finally:
            await resources.close()

    return lifespan


def _create_app(
    *,
    service_name: str,
    routers: Iterable[APIRouter],
    load_balancer_paths: Iterable[str] = (),
    settings: Settings | None = None,
    resource_factory: ResourceFactory = create_resources,
    enable_cors: bool = False,
    enable_authentication: bool = False,
    realtime_preloader: RealtimePreloader | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    logging.basicConfig(level=resolved_settings.log_level)

    app = FastAPI(
        title=f"{resolved_settings.app_name} {service_name.title()}",
        lifespan=_lifespan(
            service_name=service_name,
            settings=resolved_settings,
            resource_factory=resource_factory,
            realtime_preloader=realtime_preloader,
        ),
    )
    app.state.settings = resolved_settings

    if enable_authentication and resolved_settings.app_env.strip().lower() != "test":
        from backend.app.auth.setup import configure_firebase_authentication

        configure_firebase_authentication(
            app,
            project_id=resolved_settings.firebase_project_id,
            admin_emails=resolved_settings.admin_emails,
            credentials_json=resolved_settings.firebase_admin_credentials_json or None,
        )

    if enable_cors and (origins := resolved_settings.cors_origin_list):
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    install_health_routes(
        app,
        service_name=service_name,
        load_balancer_paths=load_balancer_paths,
    )
    for router in routers:
        app.include_router(router)
    return app


def create_api_app(
    *,
    settings: Settings | None = None,
    resource_factory: ResourceFactory = create_resources,
) -> FastAPI:
    from backend.app.api.router import router

    resolved_settings = settings or get_settings()
    app = _create_app(
        service_name="api",
        routers=(router,),
        load_balancer_paths=("/api/healthz",),
        settings=resolved_settings,
        resource_factory=resource_factory,
        enable_cors=True,
        enable_authentication=True,
    )
    _install_case_intake(app, resolved_settings, service_role="api")
    _install_judge(app, resolved_settings, service_role="api")
    return app


def create_realtime_app(
    *,
    settings: Settings | None = None,
    resource_factory: ResourceFactory = create_resources,
    realtime_preloader: RealtimePreloader | None = None,
) -> FastAPI:
    from backend.app.realtime.router import router

    resolved_settings = settings or get_settings()
    resolved_preloader = realtime_preloader
    if resolved_preloader is None and resolved_settings.app_env.strip().lower() != "test":
        resolved_preloader = preload_realtime_dependencies
    app = _create_app(
        service_name="realtime",
        routers=(router,),
        load_balancer_paths=("/ws/healthz",),
        settings=resolved_settings,
        resource_factory=resource_factory,
        enable_cors=True,
        enable_authentication=True,
        realtime_preloader=resolved_preloader,
    )
    _install_judge(app, resolved_settings, service_role="realtime")
    return app


def create_worker_app(
    *,
    settings: Settings | None = None,
    resource_factory: ResourceFactory = create_resources,
) -> FastAPI:
    from backend.app.worker.router import router

    resolved_settings = settings or get_settings()
    app = _create_app(
        service_name="worker",
        routers=(router,),
        settings=resolved_settings,
        resource_factory=resource_factory,
    )
    _install_case_intake(app, resolved_settings, service_role="worker")
    _install_judge(app, resolved_settings, service_role="worker")
    return app


def create_combined_app(
    *,
    settings: Settings | None = None,
    resource_factory: ResourceFactory = create_resources,
    realtime_preloader: RealtimePreloader | None = None,
) -> FastAPI:
    from backend.app.api.router import router as api_router
    from backend.app.realtime.router import router as realtime_router
    from backend.app.worker.router import router as worker_router

    resolved_settings = settings or get_settings()
    resolved_preloader = realtime_preloader
    if resolved_preloader is None and resolved_settings.app_env.strip().lower() != "test":
        resolved_preloader = preload_realtime_dependencies
    app = _create_app(
        service_name="combined",
        routers=(api_router, realtime_router, worker_router),
        load_balancer_paths=("/api/healthz", "/ws/healthz"),
        settings=resolved_settings,
        resource_factory=resource_factory,
        enable_cors=True,
        enable_authentication=True,
        realtime_preloader=resolved_preloader,
    )
    _install_case_intake(app, resolved_settings, service_role="combined")
    _install_judge(app, resolved_settings, service_role="combined")
    return app
