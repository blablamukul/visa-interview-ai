from __future__ import annotations

import asyncio
import base64
import binascii
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token

_GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
_REDACTED_SIGNATURE = "SIGNATURE_REMOVED_BY_GOOGLE"

TokenVerifier = Callable[[str, str], Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class TaskIdentity:
    email: str
    subject: str
    audience: str
    queue_name: str
    task_name: str


class CloudTasksOidcVerifier:
    """Verify Cloud Tasks OIDC identity and task-origin headers.

    Cloud Run can redact the JWT signature after authenticating a request. Redacted tokens are
    accepted only when ``trust_cloud_run_iam`` is explicit; in that mode Cloud Run IAM remains the
    cryptographic enforcement boundary and this verifier validates the trusted claims and task
    headers delivered to the container.
    """

    def __init__(
        self,
        *,
        audience: str,
        service_account_email: str,
        queue_name: str,
        trust_cloud_run_iam: bool = False,
        token_verifier: TokenVerifier | None = None,
    ) -> None:
        if not audience.strip() or not service_account_email.strip() or not queue_name.strip():
            raise ValueError("task audience, service account, and queue name are required")
        self._audience = audience.rstrip("/")
        self._service_account_email = service_account_email.strip().casefold()
        self._queue_name = queue_name.strip()
        self._trust_cloud_run_iam = trust_cloud_run_iam
        self._token_verifier = token_verifier or _verify_google_token

    async def __call__(self, request: Request) -> TaskIdentity:
        token = _bearer_token(request)
        queue_name = request.headers.get("x-cloudtasks-queuename", "").strip()
        task_name = request.headers.get("x-cloudtasks-taskname", "").strip()
        if queue_name != self._queue_name or not task_name:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cloud Tasks identity is required",
            )

        if _has_redacted_signature(token):
            if not self._trust_cloud_run_iam:
                raise _unauthorized_task()
            claims = _decode_unverified_claims(token)
        else:
            try:
                claims = await asyncio.to_thread(
                    self._token_verifier,
                    token,
                    self._audience,
                )
            except Exception as exc:
                raise _unauthorized_task() from exc

        if not isinstance(claims, Mapping):
            raise _unauthorized_task()
        _validate_claims(
            claims,
            audience=self._audience,
            service_account_email=self._service_account_email,
        )
        return TaskIdentity(
            email=str(claims["email"]),
            subject=str(claims["sub"]),
            audience=self._audience,
            queue_name=queue_name,
            task_name=task_name,
        )


def _verify_google_token(token: str, audience: str) -> Mapping[str, Any]:
    return id_token.verify_oauth2_token(
        token,
        GoogleAuthRequest(),
        audience=audience,
    )


def _bearer_token(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not token.strip():
        raise _unauthorized_task()
    return token.strip()


def _has_redacted_signature(token: str) -> bool:
    parts = token.split(".")
    return len(parts) == 3 and parts[2] == _REDACTED_SIGNATURE


def _decode_unverified_claims(token: str) -> Mapping[str, Any]:
    try:
        payload = token.split(".")[1]
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(decoded)
    except (
        IndexError,
        ValueError,
        TypeError,
        UnicodeDecodeError,
        binascii.Error,
        json.JSONDecodeError,
    ) as exc:
        raise _unauthorized_task() from exc
    if not isinstance(claims, Mapping):
        raise _unauthorized_task()
    return claims


def _validate_claims(
    claims: Mapping[str, Any],
    *,
    audience: str,
    service_account_email: str,
) -> None:
    issuer = str(claims.get("iss") or "")
    subject = str(claims.get("sub") or "")
    email = str(claims.get("email") or "").casefold()
    verified = claims.get("email_verified")
    expires_at = claims.get("exp")
    issued_at = claims.get("iat")
    if issuer not in _GOOGLE_ISSUERS or not subject:
        raise _unauthorized_task()
    if email != service_account_email or not (verified is True or verified == "true"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cloud Tasks identity is not allowed",
        )
    if not _audience_matches(claims.get("aud"), audience):
        raise _unauthorized_task()
    now = time.time()
    if type(expires_at) not in {int, float} or expires_at < now - 30:
        raise _unauthorized_task()
    if type(issued_at) in {int, float} and issued_at > now + 30:
        raise _unauthorized_task()


def _audience_matches(value: Any, expected: str) -> bool:
    if isinstance(value, str):
        return value.rstrip("/") == expected
    if isinstance(value, list):
        return expected in {str(item).rstrip("/") for item in value}
    return False


def _unauthorized_task() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Cloud Tasks authentication failed",
        headers={"WWW-Authenticate": "Bearer"},
    )
