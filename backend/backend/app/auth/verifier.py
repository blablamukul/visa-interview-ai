from __future__ import annotations

from typing import Protocol

from backend.app.auth.types import AuthPrincipal


class IdTokenVerificationError(ValueError):
    """A Firebase ID token could not establish an authenticated principal."""

    def __init__(self, code: str) -> None:
        super().__init__("Firebase ID token verification failed")
        self.code = code


class IdTokenVerifierUnavailableError(RuntimeError):
    """Firebase verification could not run because its dependency is unavailable."""

    def __init__(self) -> None:
        super().__init__("Firebase ID token verification is unavailable")


class IdTokenVerifier(Protocol):
    async def verify(self, id_token: str) -> AuthPrincipal: ...
