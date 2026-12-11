from __future__ import annotations

from fastapi import FastAPI

from backend.app.auth.admin import AdminAccessPolicy
from backend.app.auth.firebase_admin import create_firebase_admin_verifier
from backend.app.auth.verifier import IdTokenVerifier


def configure_authentication(
    app: FastAPI,
    *,
    verifier: IdTokenVerifier,
    admin_emails: str,
) -> None:
    """Install injectable authentication dependencies on an application instance."""

    app.state.firebase_id_token_verifier = verifier
    app.state.admin_access_policy = AdminAccessPolicy.from_csv(admin_emails)


def configure_firebase_authentication(
    app: FastAPI,
    *,
    project_id: str,
    admin_emails: str,
    credentials_json: str | None = None,
) -> None:
    configure_authentication(
        app,
        verifier=create_firebase_admin_verifier(
            project_id=project_id,
            credentials_json=credentials_json,
        ),
        admin_emails=admin_emails,
    )
