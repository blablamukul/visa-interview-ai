from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.admin import AdminAccessPolicy, AdminAuthorizationError
from backend.app.auth.http import require_firebase_principal
from backend.app.auth.identity import AuthenticatedIdentity, provision_firebase_identity
from backend.app.auth.types import AuthPrincipal
from backend.app.database import get_db


async def get_authenticated_identity(
    principal: Annotated[AuthPrincipal, Depends(require_firebase_principal)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> AuthenticatedIdentity:
    user = await provision_firebase_identity(session, principal)
    return AuthenticatedIdentity(principal=principal, user=user)


def get_admin_access_policy(request: Request) -> AdminAccessPolicy:
    injected: AdminAccessPolicy | None = getattr(
        request.app.state,
        "admin_access_policy",
        None,
    )
    return injected or AdminAccessPolicy.from_environment()


async def require_superadmin(
    authenticated: Annotated[AuthenticatedIdentity, Depends(get_authenticated_identity)],
    policy: Annotated[AdminAccessPolicy, Depends(get_admin_access_policy)],
) -> AuthenticatedIdentity:
    try:
        policy.authorize(authenticated.principal, authenticated.user)
    except AdminAuthorizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin access is required.",
        ) from exc
    return authenticated
