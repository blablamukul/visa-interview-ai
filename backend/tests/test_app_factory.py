from __future__ import annotations

import sys
from collections.abc import Callable

import pytest
from fastapi import FastAPI

from backend.app.app_factory import (
    create_api_app,
    create_combined_app,
    create_realtime_app,
    create_worker_app,
)
from backend.app.auth import setup as auth_setup
from backend.app.config import Settings


def _settings() -> Settings:
    return Settings(
        app_env="test",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
        redis_url="redis://localhost:6379/0",
    )


@pytest.mark.parametrize(
    ("factory", "expected_paths", "excluded_paths"),
    [
        (
            create_api_app,
            {
                "/healthz",
                "/readyz",
                "/api",
                "/api/healthz",
                "/api/auth/me",
                "/api/interview-sessions/{session_id}",
                "/api/reports/{session_id}/retry",
                "/api/personas",
                "/api/users/me/interview-preferences",
                "/api/interview-plans",
            },
            {"/ws", "/ws/healthz", "/internal/tasks"},
        ),
        (
            create_realtime_app,
            {"/healthz", "/readyz", "/ws", "/ws/healthz"},
            {"/api", "/api/healthz", "/internal/tasks"},
        ),
        (
            create_worker_app,
            {"/healthz", "/readyz", "/internal/tasks"},
            {"/api", "/api/healthz", "/ws", "/ws/healthz"},
        ),
    ],
)
def test_service_factories_expose_only_their_router(
    factory: Callable[..., FastAPI],
    expected_paths: set[str],
    excluded_paths: set[str],
) -> None:
    app = factory(settings=_settings())
    paths = set(app.openapi()["paths"])

    assert expected_paths <= paths
    assert paths.isdisjoint(excluded_paths)


def test_combined_local_app_composes_every_service_router() -> None:
    app = create_combined_app(settings=_settings())

    assert {
        "/healthz",
        "/readyz",
        "/api",
        "/api/healthz",
        "/api/auth/me",
        "/api/interview-sessions/{session_id}",
        "/api/reports/{session_id}/retry",
        "/api/personas",
        "/api/users/me/interview-preferences",
        "/api/interview-plans",
        "/ws",
        "/ws/healthz",
        "/internal/tasks",
    } <= set(app.openapi()["paths"])


def test_api_factory_does_not_import_realtime_or_worker_route_graphs() -> None:
    sys.modules.pop("backend.app.realtime.router", None)
    sys.modules.pop("backend.app.worker.router", None)

    create_api_app(settings=_settings())

    assert "backend.app.realtime.router" not in sys.modules
    assert "backend.app.worker.router" not in sys.modules


@pytest.mark.parametrize("factory", [create_api_app, create_realtime_app, create_combined_app])
def test_user_facing_factories_install_firebase_authentication(
    factory: Callable[..., FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, str | None]] = []

    def configure(
        app: FastAPI,
        *,
        project_id: str,
        admin_emails: str,
        credentials_json: str | None = None,
    ) -> None:
        calls.append(
            {
                "project_id": project_id,
                "admin_emails": admin_emails,
                "credentials_json": credentials_json,
            }
        )
        app.state.firebase_id_token_verifier = object()

    monkeypatch.setattr(auth_setup, "configure_firebase_authentication", configure)
    settings = Settings(
        app_env="local",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
        redis_url="redis://localhost:6379/0",
        firebase_project_id="firebase-project",
        firebase_admin_credentials_json="credential-json",
        admin_emails="admin@example.test",
        google_api_key="test-google-key",
    )
    kwargs = {"settings": settings}
    if factory in {create_realtime_app, create_combined_app}:
        kwargs["realtime_preloader"] = lambda: None

    app = factory(**kwargs)

    assert hasattr(app.state, "firebase_id_token_verifier")
    assert calls == [
        {
            "project_id": "firebase-project",
            "admin_emails": "admin@example.test",
            "credentials_json": "credential-json",
        }
    ]


def test_worker_factory_does_not_install_user_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auth_setup,
        "configure_firebase_authentication",
        lambda *args, **kwargs: pytest.fail("worker must not initialize Firebase user auth"),
    )

    create_worker_app(
        settings=Settings(
            app_env="local",
            database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
            redis_url="redis://localhost:6379/0",
            google_api_key="test-google-key",
        )
    )


def test_local_factories_mount_request_scoped_case_intake_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auth_setup,
        "configure_firebase_authentication",
        lambda app, **kwargs: setattr(app.state, "firebase_id_token_verifier", object()),
    )
    settings = Settings(
        app_env="local",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
        redis_url="redis://localhost:6379/0",
        google_api_key="test-google-key",
    )

    api_paths = set(create_api_app(settings=settings).openapi()["paths"])
    worker_paths = set(create_worker_app(settings=settings).openapi()["paths"])
    combined_paths = set(
        create_combined_app(
            settings=settings,
            realtime_preloader=lambda: None,
        ).openapi()["paths"]
    )

    assert "/api/case-documents" in api_paths
    assert "/api/case-files/current/review" in api_paths
    assert "/internal/tasks/case-document-extraction" not in api_paths
    assert "/internal/tasks/case-document-extraction" in worker_paths
    assert "/api/case-documents" not in worker_paths
    assert {
        "/api/case-documents",
        "/api/case-files/current/review",
        "/internal/tasks/case-document-extraction",
    } <= combined_paths
