from __future__ import annotations

from fastapi import Header, HTTPException, Request, status

from backend.app.auth.types import AuthPrincipal
from backend.app.auth.verifier import (
    IdTokenVerificationError,
    IdTokenVerifier,
    IdTokenVerifierUnavailableError,
)


async def require_firebase_principal(
    request: Request,
    authorization: str | None = Header(default=None),
) -> AuthPrincipal:
    """Resolve a verified Firebase principal from an HTTP Bearer token."""

    verifier: IdTokenVerifier | None = getattr(
        request.app.state,
        "firebase_id_token_verifier",
        None,
    )
    if verifier is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable.",
        )
    scheme, separator, token = (authorization or "").partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid Firebase ID token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return await verifier.verify(token.strip())
    except IdTokenVerifierUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable.",
        ) from exc
    except IdTokenVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid Firebase ID token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
