from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import acme
from backend.app.app_factory import create_api_app
from backend.app.config import Settings

TOKEN = "A" * 22
KEY_AUTHORIZATION = f"{TOKEN}.{'B' * 43}"


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(acme.router)
    return TestClient(app)


def _assert_not_found(response) -> None:
    assert response.status_code == 404
    assert response.headers["cache-control"].startswith("no-store")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_serves_exact_valid_key_authorization_without_caching(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(acme, "_download_challenge", lambda token: KEY_AUTHORIZATION.encode())

    response = client.get(f"/.well-known/acme-challenge/{TOKEN}")

    assert response.status_code == 200
    assert response.text == KEY_AUTHORIZATION
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"].startswith("no-store")
    assert response.headers["content-security-policy"] == "default-src 'none'"


@pytest.mark.parametrize(
    "token",
    [
        "short",
        "A" * 21,
        "A" * 129,
        "A" * 21 + ".",
        "A" * 21 + "+",
        "A" * 21 + "=",
        "A" * 21 + "%2Ftail",
    ],
)
def test_rejects_invalid_tokens_before_touching_storage(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    token: str,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(acme, "_download_challenge", calls.append)

    response = client.get(f"/.well-known/acme-challenge/{token}")

    _assert_not_found(response)
    assert calls == []


@pytest.mark.parametrize(
    "payload_factory",
    [
        lambda: None,
        lambda: b"",
        lambda: f"wrong.{'B' * 43}".encode(),
        lambda: f"{TOKEN}.short".encode(),
        lambda: f"{TOKEN}.{'B' * 43}\n".encode(),
        lambda: b"\xff" * 44,
        lambda: b"A" * 257,
    ],
)
def test_missing_or_malformed_objects_are_indistinguishable_404s(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    payload_factory: Callable[[], bytes | None],
) -> None:
    monkeypatch.setattr(acme, "_download_challenge", lambda token: payload_factory())

    response = client.get(f"/.well-known/acme-challenge/{TOKEN}")

    _assert_not_found(response)


@pytest.mark.parametrize("path", ["/.well-known/acme-challenge", "/.well-known/acme-challenge/"])
def test_empty_challenge_path_is_no_store_404(client: TestClient, path: str) -> None:
    _assert_not_found(client.get(path, follow_redirects=False))


def test_api_service_registers_the_root_challenge_route(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_api_app(
        settings=Settings(
            app_env="test",
            database_url="postgresql+asyncpg://user:pass@localhost:5432/visavoice",
            redis_url="redis://localhost:6379/0",
        )
    )
    monkeypatch.setattr(acme, "_download_challenge", lambda token: KEY_AUTHORIZATION.encode())

    response = TestClient(app).get(f"/.well-known/acme-challenge/{TOKEN}")

    assert response.status_code == 200
    assert response.text == KEY_AUTHORIZATION


def test_storage_errors_fail_closed_without_leaking_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingBlob:
        def download_as_bytes(self, *, timeout: int) -> bytes:
            raise RuntimeError("sensitive backend detail")

    class FailingBucket:
        def blob(self, name: str) -> FailingBlob:
            return FailingBlob()

    monkeypatch.setenv("ACME_CHALLENGE_BUCKET", "private-acme-bucket")
    monkeypatch.setenv("ACME_CHALLENGE_PREFIX", "http-01")
    monkeypatch.setattr(acme, "_gcs_bucket", lambda project_id, bucket_name: FailingBucket())

    response = client.get(f"/.well-known/acme-challenge/{TOKEN}")

    _assert_not_found(response)
    assert "sensitive backend detail" not in response.text
