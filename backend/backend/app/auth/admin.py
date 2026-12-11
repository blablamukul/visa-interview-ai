from __future__ import annotations

import os
from dataclasses import dataclass

from backend.app.auth.identity import IdentityRecord
from backend.app.auth.types import AuthPrincipal


class AdminAuthorizationError(PermissionError):
    """The authenticated identity does not satisfy every admin gate."""


@dataclass(frozen=True, slots=True)
class AdminAccessPolicy:
    allowed_emails: frozenset[str]

    @classmethod
    def from_csv(cls, value: str) -> AdminAccessPolicy:
        return cls(
            frozenset(email.strip().casefold() for email in value.split(",") if email.strip())
        )

    @classmethod
    def from_environment(cls) -> AdminAccessPolicy:
        return cls.from_csv(os.environ.get("ADMIN_EMAILS", ""))

    def authorize(
        self,
        principal: AuthPrincipal,
        identity: IdentityRecord,
    ) -> IdentityRecord:
        email = principal.email.strip().casefold() if principal.email else None
        allowed = (
            principal.email_verified
            and email is not None
            and email in self.allowed_emails
            and identity.role == "superadmin"
            and identity.firebase_uid == principal.uid
        )
        if not allowed:
            raise AdminAuthorizationError("Superadmin access denied")
        return identity
