from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.app.auth.dependencies import get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity

router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthenticatedUserResponse(BaseModel):
    firebase_uid: str
    user_id: str
    org_id: str
    email: str | None
    email_verified: bool
    display_name: str | None
    role: str


@router.get("/me", response_model=AuthenticatedUserResponse)
async def auth_me(
    authenticated: Annotated[AuthenticatedIdentity, Depends(get_authenticated_identity)],
) -> AuthenticatedUserResponse:
    return AuthenticatedUserResponse(
        firebase_uid=authenticated.principal.uid,
        user_id=authenticated.user.user_id,
        org_id=authenticated.user.org_id,
        email=authenticated.principal.email,
        email_verified=authenticated.principal.email_verified,
        display_name=authenticated.principal.display_name,
        role=authenticated.user.role,
    )
