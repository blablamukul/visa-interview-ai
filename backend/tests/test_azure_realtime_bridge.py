from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from typing import Any

import pytest

from backend.app.realtime.bridges import BridgeEventType, ProviderSessionConfig
from backend.app.realtime.bridges.azure import (
    AzureDeploymentMapping,
    AzureRealtimeBridge,
    AzureRealtimeCredentials,
)


def test_azure_deployment_mapping_reads_nested_secret_schema() -> None:
    mapping = AzureDeploymentMapping.parse(
        {
            "provider": "azure_ai_foundry",
            "resource": "mukul-mkqjyus2-swedencentral",
            "region": "swedencentral",
            "deployments": {
                "gpt-realtime-2.1": "gpt-realtime-2.1",
                "gpt-realtime-2.1-mini": "gpt-realtime-2.1-mini",
                "gpt-realtime-2": "gpt-realtime-2",
                "gpt-5.6-sol": "gpt-5.6-sol",
            },
            "roles": {
                "realtime_default": "gpt-realtime-2.1",
                "realtime_mini": "gpt-realtime-2.1-mini",
                "realtime_alternate": "gpt-realtime-2",
                "judge_default": "gpt-5.6-sol",
            },
        }
    )

    assert mapping.realtime_default == "gpt-realtime-2.1"
    assert mapping.realtime_mini == "gpt-realtime-2.1-mini"
    assert mapping.realtime_alternate == "gpt-realtime-2"
    assert mapping.judge_default == "gpt-5.6-sol"


def test_azure_deployment_mapping_accepts_direct_role_map_json() -> None:
    mapping = AzureDeploymentMapping.parse(
        """{
          "realtime_default": "gpt-realtime-2.1",
          "realtime_mini": "gpt-realtime-2.1-mini",
          "realtime_alternate": "gpt-realtime-2",
          "judge_default": "gpt-5.6-sol"
        }"""
    )

    assert mapping.realtime_default == "gpt-realtime-2.1"
    assert mapping.realtime_mini == "gpt-realtime-2.1-mini"
    assert mapping.realtime_alternate == "gpt-realtime-2"
    assert mapping.judge_default == "gpt-5.6-sol"


def test_azure_deployment_mapping_rejects_invented_aliases() -> None:
    with pytest.raises(ValueError, match="exact deployment"):
        AzureDeploymentMapping.parse(
            {
                "realtime_default": "gpt-realtime-latest",
                "realtime_mini": "gpt-realtime-2.1-mini",
                "realtime_alternate": "gpt-realtime-2",
                "judge_default": "gpt-5.6-sol",
            }
        )


class _AzureSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.incoming: asyncio.Queue[Mapping[str, Any] | None] = asyncio.Queue()
        self.incoming.put_nowait({"type": "session.created", "session": {"id": "s1"}})

    async def send_event(self, event: Mapping[str, Any]) -> None:
        self.sent.append(dict(event))
        if event["type"] == "session.update":
            await self.incoming.put(
                {
                    "type": "session.updated",
                    "session": {
                        "audio": {"input": {"turn_detection": None}},
                    },
                }
            )

    async def receive_event(self) -> Mapping[str, Any] | None:
        return await self.incoming.get()

    async def close(self) -> None:
        await self.incoming.put(None)


class _AzureConnector:
    def __init__(self, socket: _AzureSocket) -> None:
        self.socket = socket
        self.url: str | None = None
        self.headers: Mapping[str, str] | None = None

    async def connect(
        self,
        *,
        url: str,
        headers: Mapping[str, str],
    ) -> _AzureSocket:
        self.url = url
        self.headers = headers
        return self.socket


@pytest.mark.asyncio
async def test_azure_bridge_commits_local_turn_and_normalizes_ga_events() -> None:
    socket = _AzureSocket()
    connector = _AzureConnector(socket)
    bridge = AzureRealtimeBridge(
        AzureRealtimeCredentials(
            endpoint="https://mukul-mkqjyus2-swedencentral.cognitiveservices.azure.com/",
            api_key="not-a-real-key",
        ),
        connector=connector,
    )
    await bridge.connect(
        ProviderSessionConfig(
            model="gpt-realtime-2.1-mini",
            system_instruction="Stay in character.",
            voice="cedar",
            input_transcription_model="gpt-realtime-whisper",
        )
    )

    assert connector.url == (
        "wss://mukul-mkqjyus2-swedencentral.cognitiveservices.azure.com/"
        "openai/v1/realtime?model=gpt-realtime-2.1-mini"
    )
    assert connector.headers == {"api-key": "not-a-real-key"}
    session_update = socket.sent[0]
    assert session_update["session"]["audio"]["input"]["turn_detection"] is None
    assert session_update["session"]["audio"]["input"]["format"] == {
        "type": "audio/pcm",
        "rate": 24_000,
    }

    await bridge.append_audio(b"\x01\x00" * 320)
    await bridge.commit_turn(instruction="Interrupt now. Ask for the exact amount.")
    await bridge.cancel_response()

    append_event = next(
        event for event in socket.sent if event["type"] == "input_audio_buffer.append"
    )
    assert len(base64.b64decode(append_event["audio"])) == 960
    assert [event["type"] for event in socket.sent[-4:]] == [
        "conversation.item.create",
        "input_audio_buffer.commit",
        "response.create",
        "response.cancel",
    ]

    for event in (
        {
            "type": "input_audio_buffer.committed",
            "item_id": "user-1",
        },
        {
            "type": "conversation.item.input_audio_transcription.delta",
            "item_id": "user-1",
            "delta": "Thirty-eight ",
        },
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "user-1",
            "transcript": "Thirty-eight lakhs.",
        },
        {"type": "response.created", "response": {"id": "response-1"}},
        {
            "type": "response.output_audio.delta",
            "response_id": "response-1",
            "item_id": "assistant-1",
            "delta": base64.b64encode(b"\x02\x00" * 480).decode("ascii"),
        },
        {
            "type": "response.output_audio_transcript.delta",
            "response_id": "response-1",
            "item_id": "assistant-1",
            "delta": "Why?",
        },
        {
            "type": "response.output_audio_transcript.done",
            "response_id": "response-1",
            "item_id": "assistant-1",
            "transcript": "Why?",
        },
        {
            "type": "response.done",
            "response": {
                "id": "response-1",
                "status": "completed",
                "usage": {"total_tokens": 42},
            },
        },
    ):
        await socket.incoming.put(event)

    events = bridge.events()
    observed = []
    while BridgeEventType.RESPONSE_DONE not in observed:
        observed.append((await anext(events)).type)

    assert BridgeEventType.CONNECTED in observed
    assert BridgeEventType.INPUT_TURN_COMMITTED in observed
    assert BridgeEventType.INPUT_TRANSCRIPT_DELTA in observed
    assert BridgeEventType.INPUT_TRANSCRIPT_DONE in observed
    assert BridgeEventType.RESPONSE_STARTED in observed
    assert BridgeEventType.AUDIO_DELTA in observed
    assert BridgeEventType.OUTPUT_TRANSCRIPT_DELTA in observed
    assert BridgeEventType.OUTPUT_TRANSCRIPT_DONE in observed
    assert BridgeEventType.USAGE in observed
    assert observed[-1] is BridgeEventType.RESPONSE_DONE
    await bridge.close()


@pytest.mark.asyncio
async def test_azure_cancel_race_is_reported_without_killing_session() -> None:
    socket = _AzureSocket()
    bridge = AzureRealtimeBridge(
        AzureRealtimeCredentials(endpoint="https://resource.openai.azure.com", api_key="test"),
        connector=_AzureConnector(socket),
    )
    await bridge.connect(
        ProviderSessionConfig(
            model="gpt-realtime-2",
            system_instruction="Stay in character.",
            voice="cedar",
        )
    )
    await socket.incoming.put(
        {
            "type": "error",
            "event_id": "cancel-1",
            "error": {
                "type": "invalid_request_error",
                "code": "response_cancel_not_active",
                "message": "Cancellation failed: no active response found",
            },
        }
    )

    events = bridge.events()
    error = None
    while error is None:
        event = await anext(events)
        if event.type is BridgeEventType.ERROR:
            error = event

    assert error.error_code == "response_cancel_not_active"
    assert error.fatal is False
    await bridge.close()


@pytest.mark.asyncio
async def test_azure_replacement_cancels_active_response_then_injects_and_restarts() -> None:
    socket = _AzureSocket()
    bridge = AzureRealtimeBridge(
        AzureRealtimeCredentials(endpoint="https://resource.openai.azure.com", api_key="test"),
        connector=_AzureConnector(socket),
    )
    await bridge.connect(
        ProviderSessionConfig(
            model="gpt-realtime-2.1",
            system_instruction="Stay in character.",
            voice="cedar",
        )
    )
    await socket.incoming.put({"type": "response.created", "response": {"id": "response-1"}})
    events = bridge.events()
    while (await anext(events)).type is not BridgeEventType.RESPONSE_STARTED:
        pass

    await bridge.replace_response("Challenge the 38 lakh and 40 lakh contradiction now.")

    assert [event["type"] for event in socket.sent[-3:]] == [
        "response.cancel",
        "conversation.item.create",
        "response.create",
    ]
    assert socket.sent[-2]["item"]["role"] == "system"
    await bridge.close()


@pytest.mark.asyncio
async def test_azure_replacement_updates_pending_response_without_double_create() -> None:
    socket = _AzureSocket()
    bridge = AzureRealtimeBridge(
        AzureRealtimeCredentials(endpoint="https://resource.openai.azure.com", api_key="test"),
        connector=_AzureConnector(socket),
    )
    await bridge.connect(
        ProviderSessionConfig(
            model="gpt-realtime-2.1",
            system_instruction="Stay in character.",
            voice="cedar",
        )
    )

    await bridge.append_audio(b"\x01\x00" * 320)
    await bridge.commit_turn()
    await bridge.replace_response("Challenge the exact contradiction now.")

    assert socket.sent[-1]["type"] == "conversation.item.create"
    assert not any(event["type"] == "response.cancel" for event in socket.sent)
    assert sum(event["type"] == "response.create" for event in socket.sent) == 1
    await bridge.close()


@pytest.mark.asyncio
async def test_azure_replacement_restarts_after_the_generic_response_completed() -> None:
    socket = _AzureSocket()
    bridge = AzureRealtimeBridge(
        AzureRealtimeCredentials(endpoint="https://resource.openai.azure.com", api_key="test"),
        connector=_AzureConnector(socket),
    )
    await bridge.connect(
        ProviderSessionConfig(
            model="gpt-realtime-2.1",
            system_instruction="Stay in character.",
            voice="cedar",
        )
    )
    await bridge.append_audio(b"\x01\x00" * 320)
    await bridge.commit_turn()
    await socket.incoming.put({"type": "response.created", "response": {"id": "generic"}})
    await socket.incoming.put(
        {"type": "response.done", "response": {"id": "generic", "status": "completed"}}
    )
    events = bridge.events()
    while (await anext(events)).type is not BridgeEventType.RESPONSE_DONE:
        pass

    await bridge.replace_response("Challenge the exact contradiction now.")

    assert [event["type"] for event in socket.sent[-2:]] == [
        "conversation.item.create",
        "response.create",
    ]
    assert sum(event["type"] == "response.create" for event in socket.sent) == 2
    await bridge.close()


@pytest.mark.asyncio
async def test_azure_old_done_does_not_clear_the_new_replacement_response() -> None:
    socket = _AzureSocket()
    bridge = AzureRealtimeBridge(
        AzureRealtimeCredentials(endpoint="https://resource.openai.azure.com", api_key="test"),
        connector=_AzureConnector(socket),
    )
    await bridge.connect(
        ProviderSessionConfig(
            model="gpt-realtime-2.1",
            system_instruction="Stay in character.",
            voice="cedar",
        )
    )
    await bridge.append_audio(b"\x01\x00" * 320)
    await bridge.commit_turn()
    await socket.incoming.put({"type": "response.created", "response": {"id": "generic"}})
    events = bridge.events()
    while (await anext(events)).type is not BridgeEventType.RESPONSE_STARTED:
        pass

    await bridge.replace_response("Challenge the exact contradiction now.")
    await socket.incoming.put({"type": "response.created", "response": {"id": "challenge"}})
    await socket.incoming.put(
        {"type": "response.done", "response": {"id": "generic", "status": "cancelled"}}
    )
    while (await anext(events)).type is not BridgeEventType.RESPONSE_DONE:
        pass

    await bridge.replace_response("Repeat the contradiction challenge once.")

    assert [event["type"] for event in socket.sent[-3:]] == [
        "response.cancel",
        "conversation.item.create",
        "response.create",
    ]
    await bridge.close()
