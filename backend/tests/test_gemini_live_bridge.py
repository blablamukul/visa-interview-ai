from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest

from backend.app.realtime.bridges import (
    BridgeEventType,
    BridgeStateError,
    GeminiLiveBridge,
    ProviderSessionConfig,
)
from backend.app.realtime.gemini_live_config import build_gemini_live_config


def test_gemini_live_config_requires_explicit_local_turns() -> None:
    config = build_gemini_live_config(
        system_instruction="Stay in character.",
        voice="Aoede",
    )

    assert config["response_modalities"] == ["AUDIO"]
    assert config["input_audio_transcription"] == {}
    assert config["output_audio_transcription"] == {}
    assert config["realtime_input_config"] == {
        "automatic_activity_detection": {"disabled": True},
        "turn_coverage": "TURN_INCLUDES_ONLY_ACTIVITY",
    }


class _GeminiSession:
    def __init__(self) -> None:
        self.commands: list[tuple[str, Any]] = []
        self.incoming: asyncio.Queue[Mapping[str, Any] | None] = asyncio.Queue()

    async def send_activity_start(self) -> None:
        self.commands.append(("activity_start", None))

    async def send_audio(self, pcm16: bytes, *, mime_type: str) -> None:
        self.commands.append(("audio", (pcm16, mime_type)))

    async def send_activity_end(self) -> None:
        self.commands.append(("activity_end", None))

    async def send_content(self, text: str, *, turn_complete: bool) -> None:
        self.commands.append(("content", (text, turn_complete)))

    async def messages(self) -> AsyncIterator[Mapping[str, Any]]:
        while (message := await self.incoming.get()) is not None:
            yield message

    async def close(self) -> None:
        await self.incoming.put(None)


class _GeminiFactory:
    def __init__(self, session: _GeminiSession) -> None:
        self.session = session
        self.model: str | None = None
        self.config: Mapping[str, Any] | None = None

    async def connect(
        self,
        *,
        model: str,
        config: Mapping[str, Any],
    ) -> _GeminiSession:
        self.model = model
        self.config = config
        return self.session


@pytest.mark.asyncio
async def test_gemini_bridge_uses_explicit_turns_and_normalizes_server_output() -> None:
    session = _GeminiSession()
    factory = _GeminiFactory(session)
    bridge = GeminiLiveBridge(factory)
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )

    await bridge.begin("BEGIN_CALL")
    await bridge.append_audio(b"\x01\x00" * 320)
    await bridge.commit_turn(instruction="Interrupt now. Ask for the exact amount.")

    assert session.commands == [
        ("content", ("BEGIN_CALL", True)),
        ("activity_start", None),
        ("audio", (b"\x01\x00" * 320, "audio/pcm;rate=16000")),
        ("activity_end", None),
        ("content", ("Interrupt now. Ask for the exact amount.", False)),
    ]

    await session.incoming.put(
        {
            "server_content": {
                "model_turn": {"parts": [{"inline_data": {"data": b"\x02\x00" * 480}}]},
                "output_transcription": {"text": "Thirty-eight lakhs.", "finished": True},
                "turn_complete": True,
            },
            "usage_metadata": {"total_token_count": 12},
        }
    )

    events = bridge.events()
    observed_events = []
    observed = []
    while BridgeEventType.RESPONSE_DONE not in observed:
        event = await anext(events)
        observed_events.append(event)
        observed.append(event.type)

    assert BridgeEventType.CONNECTED in observed
    assert BridgeEventType.INPUT_TURN_COMMITTED in observed
    assert BridgeEventType.RESPONSE_STARTED in observed
    assert BridgeEventType.AUDIO_DELTA in observed
    assert BridgeEventType.OUTPUT_TRANSCRIPT_DELTA in observed
    assert BridgeEventType.OUTPUT_TRANSCRIPT_DONE in observed
    assert BridgeEventType.USAGE in observed
    assert observed[-1] is BridgeEventType.RESPONSE_DONE
    audio_event = next(
        event for event in observed_events if event.type is BridgeEventType.AUDIO_DELTA
    )
    assert audio_event.payload["audio"] == b"\x02\x00" * 480
    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_cancel_starts_one_barge_in_activity_window() -> None:
    session = _GeminiSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )

    await bridge.cancel_response()
    await bridge.append_audio(b"\x01\x00" * 320)
    await bridge.commit_turn()

    assert session.commands == [
        ("activity_start", None),
        ("audio", (b"\x01\x00" * 320, "audio/pcm;rate=16000")),
        ("activity_end", None),
    ]
    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_replacement_queues_a_complete_client_turn() -> None:
    session = _GeminiSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )

    await bridge.replace_response("Challenge the 38 lakh and 40 lakh contradiction now.")

    assert session.commands == [
        (
            "content",
            ("Challenge the 38 lakh and 40 lakh contradiction now.", True),
        ),
    ]
    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_replacement_readiness_tracks_the_explicit_input_turn() -> None:
    session = _GeminiSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )

    assert bridge.response_replacement_ready is True
    await bridge.append_audio(b"\x01\x00" * 320)
    assert bridge.response_replacement_ready is False
    await bridge.commit_turn()
    assert bridge.response_replacement_ready is True
    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_replacement_rejects_an_open_realtime_input_turn() -> None:
    session = _GeminiSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )
    await bridge.append_audio(b"\x01\x00" * 320)

    with pytest.raises(BridgeStateError, match="active Gemini input turn"):
        await bridge.replace_response("Challenge the contradiction now.")

    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_replacement_instruction_is_inside_the_turn_that_generates_response() -> None:
    class RespondingReplacementSession(_GeminiSession):
        def __init__(self) -> None:
            super().__init__()
            self.pending_replacement: str | None = None

        async def send_content(self, text: str, *, turn_complete: bool) -> None:
            await super().send_content(text, turn_complete=turn_complete)
            if turn_complete:
                self.pending_replacement = text
                await self.incoming.put(
                    {
                        "server_content": {
                            "output_transcription": {
                                "text": self.pending_replacement,
                                "finished": True,
                            },
                            "turn_complete": True,
                        }
                    }
                )

    session = RespondingReplacementSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )
    challenge = "Challenge the 38 lakh and 40 lakh contradiction now."

    await bridge.replace_response(challenge)

    events = bridge.events()
    observed = []
    while not observed or observed[-1].type is not BridgeEventType.RESPONSE_DONE:
        observed.append(await anext(events))
    assert any(event.type is BridgeEventType.RESPONSE_STARTED for event in observed)
    assert any(
        event.type is BridgeEventType.OUTPUT_TRANSCRIPT_DELTA and event.text == challenge
        for event in observed
    )
    assert observed[-1].status == "completed"
    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_interrupted_turn_finishes_as_cancelled() -> None:
    session = _GeminiSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )
    await session.incoming.put({"server_content": {"interrupted": True, "turn_complete": True}})

    events = bridge.events()
    observed = []
    while not observed or observed[-1].type is not BridgeEventType.RESPONSE_DONE:
        observed.append(await anext(events))

    assert any(event.type is BridgeEventType.INTERRUPTED for event in observed)
    assert observed[-1].status == "cancelled"
    await bridge.close()


@pytest.mark.asyncio
async def test_gemini_turn_completion_seals_unfinished_input_transcript() -> None:
    session = _GeminiSession()
    bridge = GeminiLiveBridge(_GeminiFactory(session))
    await bridge.connect(
        ProviderSessionConfig(
            model="gemini-3.1-flash-live-preview",
            system_instruction="Stay in character.",
            voice="Aoede",
        )
    )
    await session.incoming.put(
        {
            "server_content": {
                "input_transcription": {"text": "My loan is thirty-eight lakhs."},
            }
        }
    )
    await session.incoming.put({"server_content": {"turn_complete": True}})

    events = bridge.events()
    input_done = None
    async with asyncio.timeout(0.2):
        while input_done is None:
            event = await anext(events)
            if event.type is BridgeEventType.INPUT_TRANSCRIPT_DONE:
                input_done = event

    assert input_done.text == "My loan is thirty-eight lakhs."
    await bridge.close()
