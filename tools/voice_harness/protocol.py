"""Typed normalization for the browser realtime WebSocket protocol."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

EVENT_ALIASES = {
    "call_started": "session_ready",
    "call_ended": "session_ended",
    "end_call": "session_ended",
    "assistant_transcript": "assistant_transcript_done",
    "bot_transcript": "assistant_transcript_done",
    "caller_transcript": "user_transcript",
    "user_speech_started": "vad_state",
    "user_speech_ended": "vad_state",
}


@dataclass(frozen=True)
class EventRecord:
    sequence: int
    received_monotonic: float
    type: str
    payload: dict[str, Any]


def normalize_event_type(payload: dict[str, Any]) -> str:
    raw = payload.get("type") or payload.get("event") or payload.get("kind")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Realtime JSON message is missing a string event type")
    normalized = raw.strip().lower().replace("-", "_")
    return EVENT_ALIASES.get(normalized, normalized)


def parse_event(message: str | bytes, *, sequence: int) -> EventRecord:
    if isinstance(message, bytes):
        message = message.decode("utf-8")
    payload = json.loads(message)
    if not isinstance(payload, dict):
        raise ValueError("Realtime JSON message must be an object")
    event_type = normalize_event_type(payload)
    if event_type == "vad_state" and "active" not in payload:
        raw_type = str(payload.get("type") or payload.get("event") or "")
        payload = dict(payload)
        payload["active"] = raw_type.endswith("started")
    return EventRecord(
        sequence=sequence,
        received_monotonic=time.monotonic(),
        type=event_type,
        payload=payload,
    )
