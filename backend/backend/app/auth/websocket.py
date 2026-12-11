from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any, Protocol

from backend.app.auth.types import AuthPrincipal
from backend.app.auth.verifier import (
    IdTokenVerificationError,
    IdTokenVerifier,
    IdTokenVerifierUnavailableError,
)

WEBSOCKET_AUTH_TIMEOUT_SECONDS = 5.0
MAX_WEBSOCKET_AUTH_FRAME_BYTES = 8_192


class WebSocketReceiver(Protocol):
    async def receive(self) -> Mapping[str, Any]: ...


class WebSocketAuthenticationError(PermissionError):
    def __init__(self, code: str, message: str, *, close_code: int = 1008) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.close_code = close_code


async def authenticate_websocket_first_frame(
    websocket: WebSocketReceiver,
    verifier: IdTokenVerifier,
    *,
    timeout_seconds: float = WEBSOCKET_AUTH_TIMEOUT_SECONDS,
    max_frame_bytes: int = MAX_WEBSOCKET_AUTH_FRAME_BYTES,
) -> AuthPrincipal:
    """Verify the bounded first JSON frame before callers create session resources."""

    if timeout_seconds <= 0:
        raise ValueError("WebSocket auth timeout must be positive")
    if max_frame_bytes <= 0:
        raise ValueError("WebSocket auth frame limit must be positive")
    try:
        async with asyncio.timeout(timeout_seconds):
            message = await websocket.receive()
    except TimeoutError as exc:
        raise WebSocketAuthenticationError(
            "authentication_timeout",
            "Authentication was not received in time.",
        ) from exc

    if message.get("type") != "websocket.receive" or message.get("text") is None:
        raise WebSocketAuthenticationError(
            "authentication_required",
            "The first WebSocket frame must authenticate the connection.",
        )
    text = message["text"]
    if not isinstance(text, str) or len(text.encode("utf-8")) > max_frame_bytes:
        raise WebSocketAuthenticationError(
            "invalid_authentication_frame",
            "The WebSocket authentication frame is invalid.",
        )
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise WebSocketAuthenticationError(
            "invalid_authentication_frame",
            "The WebSocket authentication frame is invalid.",
        ) from exc
    if not isinstance(payload, dict) or payload.get("type") != "authenticate":
        raise WebSocketAuthenticationError(
            "authentication_required",
            "The first WebSocket frame must authenticate the connection.",
        )
    id_token = payload.get("id_token")
    if not isinstance(id_token, str) or not id_token.strip():
        raise WebSocketAuthenticationError(
            "authentication_required",
            "A Firebase ID token is required.",
        )
    try:
        return await verifier.verify(id_token.strip())
    except IdTokenVerifierUnavailableError as exc:
        raise WebSocketAuthenticationError(
            "authentication_unavailable",
            "Authentication is temporarily unavailable.",
            close_code=1011,
        ) from exc
    except IdTokenVerificationError as exc:
        raise WebSocketAuthenticationError(
            "invalid_id_token",
            "A valid Firebase ID token is required.",
        ) from exc
