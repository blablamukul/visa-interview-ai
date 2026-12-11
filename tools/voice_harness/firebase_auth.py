"""Fresh Firebase ID-token acquisition for headless voice-harness clients."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TEST_EMAIL_ENV = "VISAVOICE_TEST_EMAIL"
TEST_PASSWORD_ENV = "VISAVOICE_TEST_PASSWORD"
FIREBASE_WEB_API_KEY_ENV = "FIREBASE_WEB_API_KEY"

_SIGN_IN_ENDPOINT = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
_REQUEST_TIMEOUT_SECONDS = 20.0
_MAX_RESPONSE_BYTES = 64 * 1024

TokenEndpointRequester = Callable[
    [str, bytes, Mapping[str, str], float],
    tuple[int, bytes],
]


@dataclass(frozen=True, slots=True)
class FirebasePasswordCredentials:
    """Credential bundle whose representation never exposes its fields."""

    email: str = field(repr=False)
    password: str = field(repr=False)
    api_key: str = field(repr=False)


def firebase_password_credentials(
    environment: Mapping[str, str],
) -> FirebasePasswordCredentials:
    password = environment.get(TEST_PASSWORD_ENV, "").rstrip("\r\n")
    values = {
        TEST_EMAIL_ENV: environment.get(TEST_EMAIL_ENV, "").strip(),
        TEST_PASSWORD_ENV: password,
        FIREBASE_WEB_API_KEY_ENV: environment.get(FIREBASE_WEB_API_KEY_ENV, "").strip(),
    }
    missing = [name for name, value in values.items() if not value.strip()]
    if missing:
        raise RuntimeError(
            "Firebase harness authentication is not configured; missing " + ", ".join(missing)
        )
    return FirebasePasswordCredentials(
        email=values[TEST_EMAIL_ENV],
        password=values[TEST_PASSWORD_ENV],
        api_key=values[FIREBASE_WEB_API_KEY_ENV],
    )


def require_firebase_password_auth(environment: Mapping[str, str]) -> None:
    """Fail early when the deployed harness lacks its fresh-token inputs."""

    firebase_password_credentials(environment)


def _request_token_endpoint(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    timeout_seconds: float,
) -> tuple[int, bytes]:
    request = Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read(_MAX_RESPONSE_BYTES + 1)
            return response.status, payload
    except HTTPError as error:
        error.close()
        return error.code, b""


def _firebase_password_id_token(
    credentials: FirebasePasswordCredentials,
    *,
    requester: TokenEndpointRequester,
) -> str:
    url = f"{_SIGN_IN_ENDPOINT}?{urlencode({'key': credentials.api_key})}"
    body = json.dumps(
        {
            "email": credentials.email,
            "password": credentials.password,
            "returnSecureToken": True,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json"}

    try:
        status, response_body = requester(
            url,
            body,
            headers,
            _REQUEST_TIMEOUT_SECONDS,
        )
        if not 200 <= status < 300 or len(response_body) > _MAX_RESPONSE_BYTES:
            raise ValueError("Firebase sign-in was rejected")
        payload = json.loads(response_body)
        token = payload.get("idToken") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Firebase sign-in did not return an ID token")
        return token.strip()
    except Exception:
        raise RuntimeError("Firebase test-account authentication failed") from None


async def resolve_harness_id_token(
    environment: Mapping[str, str],
    *,
    token_override: str | None = None,
    requester: TokenEndpointRequester | None = None,
) -> str:
    """Return a fresh token, except for an explicit isolated-test override."""

    if token_override is not None:
        token = token_override.strip()
        if not token:
            raise RuntimeError("Voice harness authentication override is empty")
        return token

    credentials = firebase_password_credentials(environment)
    return await asyncio.to_thread(
        _firebase_password_id_token,
        credentials,
        requester=requester or _request_token_endpoint,
    )
