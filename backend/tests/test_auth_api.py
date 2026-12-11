from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend.app.api.auth import router
from backend.app.auth import AuthPrincipal
from backend.app.auth.admin import AdminAccessPolicy
from backend.app.auth.dependencies import (
    get_admin_access_policy,
    get_authenticated_identity,
    require_superadmin,
)
from backend.app.auth.identity import AuthenticatedIdentity, IdentityRecord


def _authenticated_identity() -> AuthenticatedIdentity:
    return AuthenticatedIdentity(
        principal=AuthPrincipal(
            uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        ),
        user=IdentityRecord(
            user_id="user-1",
            org_id="org-1",
            firebase_uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            display_name="Arjun Mehta",
            role="member",
        ),
    )


def test_auth_me_returns_server_owned_user_and_tenant_identity() -> None:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_authenticated_identity] = _authenticated_identity

    with TestClient(app) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json() == {
        "firebase_uid": "firebase-user-1",
        "user_id": "user-1",
        "org_id": "org-1",
        "email": "arjun.test@visavoice.invalid",
        "email_verified": True,
        "display_name": "Arjun Mehta",
        "role": "member",
    }


def test_admin_dependency_denies_allowlisted_non_superadmin() -> None:
    app = FastAPI()
    app.dependency_overrides[get_authenticated_identity] = _authenticated_identity
    app.dependency_overrides[get_admin_access_policy] = lambda: AdminAccessPolicy.from_csv(
        "arjun.test@visavoice.invalid"
    )

    @app.get("/admin-only")
    async def admin_only(
        authenticated: Annotated[AuthenticatedIdentity, Depends(require_superadmin)],
    ) -> dict[str, str]:
        return {"user_id": authenticated.user.user_id}

    with TestClient(app) as client:
        response = client.get("/admin-only")

    assert response.status_code == 403
    assert response.json() == {"detail": "Superadmin access is required."}
