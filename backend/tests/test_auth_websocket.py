from __future__ import annotations

import asyncio
import json

import pytest

from backend.app.auth import AuthPrincipal
from backend.app.auth.verifier import (
    IdTokenVerificationError,
    IdTokenVerifierUnavailableError,
)
from backend.app.auth.websocket import (
    WebSocketAuthenticationError,
    authenticate_websocket_first_frame,
)


class StaticWebSocket:
    def __init__(self, message: dict[str, object]) -> None:
        self.message = message
        self.receives = 0

    async def receive(self) -> dict[str, object]:
        self.receives += 1
        return self.message


class RecordingVerifier:
    def __init__(self) -> None:
        self.tokens: list[str] = []

    async def verify(self, id_token: str) -> AuthPrincipal:
        self.tokens.append(id_token)
        return AuthPrincipal(
            uid="firebase-user-1",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        )


async def test_first_websocket_frame_authenticates_before_protocol_processing() -> None:
    websocket = StaticWebSocket(
        {
            "type": "websocket.receive",
            "text": json.dumps(
                {
                    "type": "authenticate",
                    "id_token": "fresh-firebase-id-token",
                }
            ),
        }
    )
    verifier = RecordingVerifier()

    principal = await authenticate_websocket_first_frame(  # type: ignore[arg-type]
        websocket,
        verifier,
    )

    assert principal.uid == "firebase-user-1"
    assert verifier.tokens == ["fresh-firebase-id-token"]
    assert websocket.receives == 1


@pytest.mark.parametrize(
    ("message", "expected_code"),
    [
        ({"type": "websocket.receive", "bytes": b"audio"}, "authentication_required"),
        (
            {"type": "websocket.receive", "text": json.dumps({"type": "client_ready"})},
            "authentication_required",
        ),
        ({"type": "websocket.receive", "text": "not-json"}, "invalid_authentication_frame"),
        (
            {
                "type": "websocket.receive",
                "text": json.dumps({"type": "authenticate", "id_token": ""}),
            },
            "authentication_required",
        ),
    ],
)
async def test_non_authentication_first_frame_is_rejected_before_token_verification(
    message: dict[str, object],
    expected_code: str,
) -> None:
    verifier = RecordingVerifier()

    with pytest.raises(WebSocketAuthenticationError) as rejected:
        await authenticate_websocket_first_frame(  # type: ignore[arg-type]
            StaticWebSocket(message),
            verifier,
        )

    assert rejected.value.code == expected_code
    assert rejected.value.close_code == 1008
    assert verifier.tokens == []


async def test_oversized_websocket_authentication_frame_is_rejected() -> None:
    verifier = RecordingVerifier()
    websocket = StaticWebSocket(
        {
            "type": "websocket.receive",
            "text": json.dumps({"type": "authenticate", "id_token": "x" * 200}),
        }
    )

    with pytest.raises(WebSocketAuthenticationError) as rejected:
        await authenticate_websocket_first_frame(  # type: ignore[arg-type]
            websocket,
            verifier,
            max_frame_bytes=64,
        )

    assert rejected.value.code == "invalid_authentication_frame"
    assert verifier.tokens == []


class SlowWebSocket:
    async def receive(self) -> dict[str, object]:
        await asyncio.sleep(1)
        return {"type": "websocket.receive", "text": "{}"}


async def test_websocket_authentication_frame_must_arrive_before_deadline() -> None:
    with pytest.raises(WebSocketAuthenticationError) as rejected:
        await authenticate_websocket_first_frame(
            SlowWebSocket(),
            RecordingVerifier(),
            timeout_seconds=0.001,
        )

    assert rejected.value.code == "authentication_timeout"


class RevokedVerifier:
    async def verify(self, id_token: str) -> AuthPrincipal:
        raise IdTokenVerificationError("revoked_token")


async def test_websocket_token_failure_does_not_echo_bearer_secret() -> None:
    websocket = StaticWebSocket(
        {
            "type": "websocket.receive",
            "text": json.dumps({"type": "authenticate", "id_token": "revoked-secret-token"}),
        }
    )

    with pytest.raises(WebSocketAuthenticationError) as rejected:
        await authenticate_websocket_first_frame(  # type: ignore[arg-type]
            websocket,
            RevokedVerifier(),
        )

    assert rejected.value.code == "invalid_id_token"
    assert "revoked-secret-token" not in str(rejected.value)


class UnavailableVerifier:
    async def verify(self, id_token: str) -> AuthPrincipal:
        del id_token
        raise IdTokenVerifierUnavailableError()


async def test_websocket_authentication_dependency_outage_uses_server_error_close() -> None:
    websocket = StaticWebSocket(
        {
            "type": "websocket.receive",
            "text": json.dumps({"type": "authenticate", "id_token": "valid-shape"}),
        }
    )

    with pytest.raises(WebSocketAuthenticationError) as rejected:
        await authenticate_websocket_first_frame(  # type: ignore[arg-type]
            websocket,
            UnavailableVerifier(),
        )

    assert rejected.value.code == "authentication_unavailable"
    assert rejected.value.close_code == 1011
