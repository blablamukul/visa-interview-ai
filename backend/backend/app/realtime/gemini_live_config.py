from __future__ import annotations

from typing import Any

GEMINI_LIVE_MODEL = "gemini-3.1-flash-live-preview"
GEMINI_INPUT_SAMPLE_RATE_HZ = 16_000
GEMINI_OUTPUT_SAMPLE_RATE_HZ = 24_000
GEMINI_INPUT_MIME_TYPE = f"audio/pcm;rate={GEMINI_INPUT_SAMPLE_RATE_HZ}"


def build_gemini_live_config(
    *,
    system_instruction: str,
    voice: str,
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    """Build the SDK-compatible Live config with provider VAD disabled."""
    if not system_instruction.strip():
        raise ValueError("Gemini Live requires a system instruction")
    if not voice.strip():
        raise ValueError("Gemini Live requires a voice")

    config: dict[str, Any] = {
        "response_modalities": ["AUDIO"],
        "system_instruction": {
            "parts": [{"text": system_instruction}],
        },
        "speech_config": {
            "voice_config": {
                "prebuilt_voice_config": {"voice_name": voice},
            }
        },
        "input_audio_transcription": {},
        "output_audio_transcription": {},
        "realtime_input_config": {
            "automatic_activity_detection": {"disabled": True},
            "turn_coverage": "TURN_INCLUDES_ONLY_ACTIVITY",
        },
    }
    if max_output_tokens is not None:
        if max_output_tokens < 1:
            raise ValueError("max_output_tokens must be positive")
        config["max_output_tokens"] = max_output_tokens
    return config
