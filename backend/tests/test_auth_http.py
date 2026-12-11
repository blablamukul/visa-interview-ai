from __future__ import annotations

from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend.app.auth import (
    AuthPrincipal,
    IdTokenVerificationError,
    IdTokenVerifierUnavailableError,
    require_firebase_principal,
)


class AcceptingVerifier:
    async def verify(self, id_token: str) -> AuthPrincipal:
        assert id_token == "valid-id-token"
        return AuthPrincipal(
            uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        )


def test_http_bearer_token_resolves_verified_firebase_principal() -> None:
    app = FastAPI()
    app.state.firebase_id_token_verifier = AcceptingVerifier()

    @app.get("/protected")
    async def protected(
        principal: Annotated[AuthPrincipal, Depends(require_firebase_principal)],
    ) -> dict[str, object]:
        return {
            "uid": principal.uid,
            "email": principal.email,
            "email_verified": principal.email_verified,
        }

    with TestClient(app) as client:
        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer valid-id-token"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "uid": "firebase-user-1",
        "email": "arjun.test@visavoice.invalid",
        "email_verified": True,
    }


class RejectingVerifier:
    async def verify(self, id_token: str) -> AuthPrincipal:
        raise IdTokenVerificationError("revoked_token")


def test_invalid_http_bearer_token_returns_generic_unauthorized_response() -> None:
    app = FastAPI()
    app.state.firebase_id_token_verifier = RejectingVerifier()

    @app.get("/protected")
    async def protected(
        principal: Annotated[AuthPrincipal, Depends(require_firebase_principal)],
    ) -> dict[str, str]:
        return {"uid": principal.uid}

    with TestClient(app) as client:
        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer revoked-secret-token"},
        )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "A valid Firebase ID token is required."}
    assert "revoked-secret-token" not in response.text


@pytest.mark.parametrize(
    "authorization",
    [None, "", "Basic credentials", "Bearer", "Bearer   "],
)
def test_missing_or_malformed_http_authorization_is_rejected(
    authorization: str | None,
) -> None:
    app = FastAPI()
    app.state.firebase_id_token_verifier = AcceptingVerifier()

    @app.get("/protected")
    async def protected(
        principal: Annotated[AuthPrincipal, Depends(require_firebase_principal)],
    ) -> dict[str, str]:
        return {"uid": principal.uid}

    headers = {"Authorization": authorization} if authorization is not None else {}
    with TestClient(app) as client:
        response = client.get("/protected", headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


class UnavailableVerifier:
    async def verify(self, id_token: str) -> AuthPrincipal:
        del id_token
        raise IdTokenVerifierUnavailableError()


def test_http_authentication_dependency_outage_returns_service_unavailable() -> None:
    app = FastAPI()
    app.state.firebase_id_token_verifier = UnavailableVerifier()

    @app.get("/protected")
    async def protected(
        principal: Annotated[AuthPrincipal, Depends(require_firebase_principal)],
    ) -> dict[str, str]:
        return {"uid": principal.uid}

    with TestClient(app) as client:
        response = client.get(
            "/protected",
            headers={"Authorization": "Bearer syntactically-valid-token"},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "Authentication is unavailable."}
