from __future__ import annotations

from backend.app.judge.api import _canonical_audio_turn


def test_canonical_report_turn_resolves_to_playable_audio() -> None:
    turn = _canonical_audio_turn(
        {
            "turns": [
                {
                    "id": "tx_canonical_turn",
                    "start_ms": 1_000,
                    "end_ms": 2_000,
                    "audio_track": "caller",
                    "audio_byte_start": 32_044,
                    "audio_byte_end": 64_044,
                }
            ]
        },
        "tx_canonical_turn",
    )

    assert turn is not None
    assert turn.turn_id == "tx_canonical_turn"
    assert turn.track == "caller"
    assert turn.start_ms == 1_000
    assert turn.end_ms == 2_000
    assert turn.byte_start == 32_044
    assert turn.byte_end == 64_044


def test_unknown_or_malformed_canonical_turn_does_not_resolve() -> None:
    assert _canonical_audio_turn({"turns": []}, "missing") is None
    assert (
        _canonical_audio_turn(
            {
                "turns": [
                    {
                        "id": "tx_bad",
                        "start_ms": 1_000,
                        "end_ms": 2_000,
                        "audio_track": "caller",
                    }
                ]
            },
            "tx_bad",
        )
        is None
    )
