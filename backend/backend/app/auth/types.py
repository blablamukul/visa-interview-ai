from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    """Verified Firebase identity used by application authorization code."""

    uid: str
    email: str | None
    email_verified: bool
    display_name: str | None
    phone_number: str | None

    def __post_init__(self) -> None:
        if not self.uid.strip():
            raise ValueError("A verified Firebase principal requires a UID")
