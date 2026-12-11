"""Canonical browser WebSocket messages for realtime interview sessions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

BROWSER_COMMANDS = frozenset(
    {
        "client_ready",
        "end_interview",
        "set_muted",
        "playback_state",
        "assistant_audio_drained",
        "captions_state",
        "ping",
    }
)

SERVER_EVENTS = frozenset(
    {
        "session_ready",
        "pre_roll_start",
        "pre_roll_end",
        "microphone_accepted",
        "vad_state",
        "turn_committed",
        "assistant_audio_start",
        "assistant_audio_end",
        "assistant_audio_clear",
        "assistant_transcript_delta",
        "assistant_transcript_done",
        "user_transcript",
        "officer_interruption",
        "barge_in",
        "connection_quality",
        "session_ended",
        "error",
        "pong",
    }
)


class ProtocolError(ValueError):
    """Raised for browser messages that do not match the public protocol."""


@dataclass(frozen=True, slots=True)
class BrowserCommand:
    type: str
    payload: dict[str, Any]


def parse_browser_command(message: str | bytes) -> BrowserCommand:
    if isinstance(message, bytes):
        try:
            message = message.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("Browser control message must be UTF-8 JSON") from exc
    try:
        payload = json.loads(message)
    except json.JSONDecodeError as exc:
        raise ProtocolError("Browser control message must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("Browser control message must be a JSON object")
    message_type = payload.get("type")
    if not isinstance(message_type, str) or message_type not in BROWSER_COMMANDS:
        raise ProtocolError(f"Unsupported browser command: {message_type!r}")
    return BrowserCommand(type=message_type, payload=payload)


def encode_server_event(event_type: str, **payload: Any) -> str:
    if event_type not in SERVER_EVENTS:
        raise ProtocolError(f"Unsupported server event: {event_type!r}")
    return json.dumps({"type": event_type, **payload}, separators=(",", ":"))
