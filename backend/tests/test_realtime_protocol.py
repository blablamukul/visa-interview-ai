from __future__ import annotations

import json

import pytest

from backend.app.realtime.protocol import (
    BrowserCommand,
    ProtocolError,
    encode_server_event,
    parse_browser_command,
)


def test_browser_protocol_accepts_canonical_control_messages() -> None:
    command = parse_browser_command(
        json.dumps({"type": "playback_state", "is_playing": True, "queued_ms": 840})
    )

    assert command == BrowserCommand(
        type="playback_state",
        payload={"type": "playback_state", "is_playing": True, "queued_ms": 840},
    )


def test_browser_protocol_rejects_unknown_or_malformed_messages() -> None:
    with pytest.raises(ProtocolError, match="JSON object"):
        parse_browser_command("[]")
    with pytest.raises(ProtocolError, match="Unsupported browser command"):
        parse_browser_command('{"type":"change_provider"}')


def test_server_event_encoding_preserves_canonical_type() -> None:
    encoded = encode_server_event("officer_interruption", reason="patience_budget")
    assert json.loads(encoded) == {
        "type": "officer_interruption",
        "reason": "patience_budget",
    }
