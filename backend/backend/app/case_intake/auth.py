from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from backend.app.auth.dependencies import get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity
from backend.app.case_intake.service import CaseActor


async def get_authenticated_case_actor(
    authenticated: Annotated[
        AuthenticatedIdentity,
        Depends(get_authenticated_identity),
    ],
) -> CaseActor:
    """Derive case ownership only from the verified Firebase-linked identity."""

    return CaseActor(
        org_id=authenticated.user.org_id,
        user_id=authenticated.user.user_id,
    )


__all__ = ["get_authenticated_case_actor"]
