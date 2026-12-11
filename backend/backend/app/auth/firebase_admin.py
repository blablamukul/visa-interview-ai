from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from typing import Any

import firebase_admin
from firebase_admin import auth, credentials

from backend.app.auth.types import AuthPrincipal
from backend.app.auth.verifier import (
    IdTokenVerificationError,
    IdTokenVerifierUnavailableError,
)

VerifyFunction = Callable[..., Mapping[str, Any]]


class FirebaseAdminIdTokenVerifier:
    """Async adapter around Firebase Admin's blocking ID-token verifier."""

    def __init__(
        self,
        firebase_app: firebase_admin.App | object,
        *,
        check_revoked: bool = True,
        verify_function: VerifyFunction = auth.verify_id_token,
    ) -> None:
        self._firebase_app = firebase_app
        self._check_revoked = check_revoked
        self._verify_function = verify_function

    async def verify(self, id_token: str) -> AuthPrincipal:
        try:
            claims = await asyncio.to_thread(
                self._verify_function,
                id_token,
                app=self._firebase_app,
                check_revoked=self._check_revoked,
            )
        except auth.ExpiredIdTokenError as exc:
            raise IdTokenVerificationError("expired_token") from exc
        except auth.RevokedIdTokenError as exc:
            raise IdTokenVerificationError("revoked_token") from exc
        except auth.UserDisabledError as exc:
            raise IdTokenVerificationError("disabled_user") from exc
        except auth.UserNotFoundError as exc:
            raise IdTokenVerificationError("user_not_found") from exc
        except (auth.InvalidIdTokenError, ValueError) as exc:
            raise IdTokenVerificationError("invalid_token") from exc
        except auth.CertificateFetchError as exc:
            raise IdTokenVerifierUnavailableError from exc

        uid = _optional_string(claims.get("uid")) or _optional_string(claims.get("sub"))
        if uid is None:
            raise IdTokenVerificationError("invalid_token")
        return AuthPrincipal(
            uid=uid,
            email=_optional_string(claims.get("email")),
            email_verified=claims.get("email_verified") is True,
            display_name=_optional_string(claims.get("name")),
            phone_number=_optional_string(claims.get("phone_number")),
        )


def create_firebase_admin_verifier(
    *,
    project_id: str,
    credentials_json: str | None = None,
    app_name: str = "visavoice-auth",
    check_revoked: bool = True,
) -> FirebaseAdminIdTokenVerifier:
    """Build one named Firebase app using JSON credentials or application defaults."""

    normalized_project = project_id.strip()
    if not normalized_project:
        raise ValueError("Firebase project ID is required")
    try:
        firebase_app = firebase_admin.get_app(app_name)
    except ValueError:
        credential = (
            credentials.Certificate(json.loads(credentials_json))
            if credentials_json and credentials_json.strip()
            else credentials.ApplicationDefault()
        )
        firebase_app = firebase_admin.initialize_app(
            credential,
            options={"projectId": normalized_project},
            name=app_name,
        )
    if firebase_app.project_id != normalized_project:
        raise RuntimeError("The named Firebase app belongs to a different project")
    return FirebaseAdminIdTokenVerifier(firebase_app, check_revoked=check_revoked)


def _optional_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None
