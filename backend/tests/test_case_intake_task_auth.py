from __future__ import annotations

import base64
import json
import time
from collections.abc import Mapping
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient

from backend.app.case_intake.service import CaseIntakeService
from backend.app.case_intake.task_auth import CloudTasksOidcVerifier
from backend.app.case_intake.worker import create_case_intake_worker_router

AUDIENCE = "https://worker.example.run.app"
TASK_EMAIL = "tasks@visa-project.iam.gserviceaccount.com"
QUEUE = "visavoice-worker"


def _claims(**updates: Any) -> dict[str, Any]:
    claims = {
        "iss": "https://accounts.google.com",
        "sub": "service-account-subject",
        "aud": AUDIENCE,
        "email": TASK_EMAIL,
        "email_verified": True,
        "iat": int(time.time()) - 5,
        "exp": int(time.time()) + 300,
    }
    claims.update(updates)
    return claims


def _request(token: str, *, queue: str = QUEUE, task_name: str = "task-1") -> Request:
    headers = {
        "authorization": f"Bearer {token}",
        "x-cloudtasks-queuename": queue,
        "x-cloudtasks-taskname": task_name,
    }
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/internal/tasks/case-document-extraction",
            "headers": [
                (name.encode("latin-1"), value.encode("latin-1")) for name, value in headers.items()
            ],
        }
    )


async def test_task_verifier_accepts_expected_google_service_account_identity() -> None:
    calls: list[tuple[str, str]] = []

    def verify(token: str, audience: str) -> Mapping[str, Any]:
        calls.append((token, audience))
        return _claims()

    identity = await CloudTasksOidcVerifier(
        audience=AUDIENCE,
        service_account_email=TASK_EMAIL,
        queue_name=QUEUE,
        token_verifier=verify,
    )(_request("header.payload.signature"))

    assert calls == [("header.payload.signature", AUDIENCE)]
    assert identity.email == TASK_EMAIL
    assert identity.queue_name == QUEUE
    assert identity.task_name == "task-1"


async def test_task_verifier_rejects_wrong_service_account_and_queue() -> None:
    wrong_identity = CloudTasksOidcVerifier(
        audience=AUDIENCE,
        service_account_email=TASK_EMAIL,
        queue_name=QUEUE,
        token_verifier=lambda token, audience: _claims(email="attacker@example.com"),
    )
    with pytest.raises(HTTPException) as identity_error:
        await wrong_identity(_request("header.payload.signature"))
    assert identity_error.value.status_code == 403

    with pytest.raises(HTTPException) as queue_error:
        await wrong_identity(_request("header.payload.signature", queue="other-queue"))
    assert queue_error.value.status_code == 403


async def test_task_verifier_accepts_redacted_token_only_with_cloud_run_iam_trust() -> None:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(_claims()).encode()).rstrip(b"=").decode()
    token = f"{header}.{payload}.SIGNATURE_REMOVED_BY_GOOGLE"

    trusted = CloudTasksOidcVerifier(
        audience=AUDIENCE,
        service_account_email=TASK_EMAIL,
        queue_name=QUEUE,
        trust_cloud_run_iam=True,
        token_verifier=lambda token, audience: pytest.fail("redacted token was reverified"),
    )
    identity = await trusted(_request(token))
    assert identity.subject == "service-account-subject"

    untrusted = CloudTasksOidcVerifier(
        audience=AUDIENCE,
        service_account_email=TASK_EMAIL,
        queue_name=QUEUE,
        trust_cloud_run_iam=False,
    )
    with pytest.raises(HTTPException) as error:
        await untrusted(_request(token))
    assert error.value.status_code == 401


async def test_worker_router_is_fail_closed_without_task_auth_configuration() -> None:
    async def unexpected_service(request: Request) -> CaseIntakeService:
        del request
        raise AssertionError("service dependency ran before task authentication")

    app = FastAPI()
    app.include_router(create_case_intake_worker_router(service_dependency=unexpected_service))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/internal/tasks/case-document-extraction",
            json={"extraction_run_id": "run-1"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "Cloud Tasks authentication is not configured"
