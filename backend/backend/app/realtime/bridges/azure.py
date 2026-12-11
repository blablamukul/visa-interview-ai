from __future__ import annotations

import json
import time
from base64 import b64decode, b64encode
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlsplit, urlunsplit

import numpy as np

from backend.app.realtime.bridges.base import (
    BridgeDependencyError,
    BridgeEventType,
    BridgeProtocolError,
    BridgeProvider,
    BridgeStateError,
    ProviderSessionConfig,
    QueuedRealtimeBridge,
)

AZURE_REALTIME_DEFAULT_DEPLOYMENT = "gpt-realtime-2.1"
AZURE_REALTIME_MINI_DEPLOYMENT = "gpt-realtime-2.1-mini"
AZURE_REALTIME_ALTERNATE_DEPLOYMENT = "gpt-realtime-2"
AZURE_JUDGE_DEFAULT_DEPLOYMENT = "gpt-5.6-sol"
AZURE_INPUT_TRANSCRIPTION_DEPLOYMENT = "gpt-realtime-whisper"


@dataclass(frozen=True, slots=True)
class AzureDeploymentMapping:
    realtime_default: str
    realtime_mini: str
    realtime_alternate: str
    judge_default: str

    @classmethod
    def parse(cls, value: str | Mapping[str, Any]) -> AzureDeploymentMapping:
        payload = _mapping_payload(value)
        roles = payload.get("roles")
        if not isinstance(roles, Mapping):
            roles = payload
        mapping = cls(
            realtime_default=_required_text(roles, "realtime_default"),
            realtime_mini=_required_text(roles, "realtime_mini"),
            realtime_alternate=_required_text(roles, "realtime_alternate"),
            judge_default=_required_text(roles, "judge_default"),
        )
        expected = {
            "realtime_default": AZURE_REALTIME_DEFAULT_DEPLOYMENT,
            "realtime_mini": AZURE_REALTIME_MINI_DEPLOYMENT,
            "realtime_alternate": AZURE_REALTIME_ALTERNATE_DEPLOYMENT,
            "judge_default": AZURE_JUDGE_DEFAULT_DEPLOYMENT,
        }
        if any(getattr(mapping, role) != deployment for role, deployment in expected.items()):
            raise ValueError("Azure roles must use the exact deployment names")
        deployments = payload.get("deployments")
        if isinstance(deployments, Mapping):
            available = {str(item) for item in deployments.values()}
            missing = {
                deployment
                for deployment in (
                    mapping.realtime_default,
                    mapping.realtime_mini,
                    mapping.realtime_alternate,
                    mapping.judge_default,
                )
                if deployment not in available
            }
            if missing:
                raise ValueError("Azure role mapping references an undeclared deployment")
        return mapping


@dataclass(frozen=True, slots=True)
class AzureRealtimeCredentials:
    endpoint: str
    api_key: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.endpoint.strip():
            raise ValueError("Azure endpoint must not be empty")
        if not self.api_key:
            raise ValueError("Azure API key must not be empty")


class AzureRealtimeSocket(Protocol):
    async def send_event(self, event: Mapping[str, Any]) -> None: ...

    async def receive_event(self) -> Mapping[str, Any] | None: ...

    async def close(self) -> None: ...


class AzureRealtimeConnector(Protocol):
    async def connect(
        self,
        *,
        url: str,
        headers: Mapping[str, str],
    ) -> AzureRealtimeSocket: ...


def build_azure_realtime_url(endpoint: str, deployment: str) -> str:
    parsed = urlsplit(endpoint.strip())
    if parsed.scheme not in {"https", "wss"} or not parsed.netloc:
        raise ValueError("Azure endpoint must be an https or wss URL")
    if not deployment.strip():
        raise ValueError("Azure realtime deployment must not be empty")
    return urlunsplit(
        (
            "wss",
            parsed.netloc,
            "/openai/v1/realtime",
            f"model={quote(deployment.strip(), safe='')}",
            "",
        )
    )


def build_azure_session_update(config: ProviderSessionConfig) -> dict[str, Any]:
    transcription_model = config.input_transcription_model or AZURE_INPUT_TRANSCRIPTION_DEPLOYMENT
    session: dict[str, Any] = {
        "type": "realtime",
        "instructions": config.system_instruction,
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": 24_000},
                "turn_detection": None,
                "transcription": {"model": transcription_model},
            },
            "output": {
                "format": {"type": "audio/pcm", "rate": 24_000},
                "voice": config.voice,
            },
        },
    }
    if config.max_output_tokens is not None:
        session["max_output_tokens"] = config.max_output_tokens
    return {"type": "session.update", "session": session}


class AzureRealtimeBridge(QueuedRealtimeBridge):
    provider = BridgeProvider.AZURE

    def __init__(
        self,
        credentials: AzureRealtimeCredentials,
        *,
        connector: AzureRealtimeConnector | None = None,
    ) -> None:
        super().__init__()
        self._credentials = credentials
        self._connector = connector or WebsocketsAzureRealtimeConnector()
        self._socket: AzureRealtimeSocket | None = None
        self._input_turn_active = False
        self._last_commit_at: float | None = None
        self._first_audio_seen = False
        self._current_response_id: str | None = None
        self._response_create_pending = False
        self._superseded_response_ids: set[str] = set()
        self._event_sequence = 0

    async def connect(self, config: ProviderSessionConfig) -> None:
        if self._socket is not None:
            raise BridgeStateError("Azure bridge is already connected")
        started_at = time.monotonic()
        socket = await self._connector.connect(
            url=build_azure_realtime_url(self._credentials.endpoint, config.model),
            headers={"api-key": self._credentials.api_key},
        )
        self._socket = socket
        created = await socket.receive_event()
        if created is None or created.get("type") != "session.created":
            await socket.close()
            self._socket = None
            raise BridgeProtocolError("Azure realtime did not create a session")
        update = build_azure_session_update(config)
        update["event_id"] = self._next_event_id("session")
        await socket.send_event(update)
        while True:
            response = await socket.receive_event()
            if response is None:
                raise BridgeProtocolError("Azure realtime closed during session configuration")
            response_type = response.get("type")
            if response_type == "session.updated":
                break
            if response_type == "error":
                error = response.get("error")
                message = error.get("message") if isinstance(error, Mapping) else None
                raise BridgeProtocolError(str(message or "Azure session configuration failed"))

        self.model = config.model
        await self._emit(
            BridgeEventType.CONNECTED,
            metadata={
                "input_sample_rate_hz": 16_000,
                "provider_input_sample_rate_hz": 24_000,
                "output_sample_rate_hz": 24_000,
                "server_turn_detection": False,
            },
        )
        await self._emit(
            BridgeEventType.LATENCY,
            latency_ms=max(0, round((time.monotonic() - started_at) * 1_000)),
            metadata={"metric": "provider_connect_ms"},
        )
        self._start_reader(self._read_events(), name="azure-realtime-events")

    async def begin(self, text: str) -> None:
        self._require_connected()
        if not text.strip():
            raise ValueError("begin text must not be empty")
        await self._send(
            {
                "type": "conversation.item.create",
                "event_id": self._next_event_id("begin"),
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )
        await self._send_response_create()
        self._last_commit_at = time.monotonic()
        self._first_audio_seen = False

    async def append_audio(self, pcm16: bytes) -> None:
        self._require_connected()
        if len(pcm16) % 2:
            raise ValueError("Azure input must contain complete PCM16 samples")
        if not pcm16:
            return
        provider_pcm = _resample_pcm16_16k_to_24k(pcm16)
        await self._send(
            {
                "type": "input_audio_buffer.append",
                "event_id": self._next_event_id("audio"),
                "audio": b64encode(provider_pcm).decode("ascii"),
            }
        )
        self._input_turn_active = True

    async def commit_turn(self, instruction: str | None = None) -> None:
        self._require_connected()
        if not self._input_turn_active:
            raise BridgeStateError("cannot commit an empty Azure input turn")
        if instruction:
            await self.inject_instruction(instruction)
        await self._send(
            {
                "type": "input_audio_buffer.commit",
                "event_id": self._next_event_id("commit"),
            }
        )
        await self._send_response_create()
        self._input_turn_active = False
        self._last_commit_at = time.monotonic()
        self._first_audio_seen = False

    async def cancel_response(self) -> None:
        self._require_connected()
        await self._send(
            {
                "type": "response.cancel",
                "event_id": self._next_event_id("cancel"),
            }
        )

    async def replace_response(self, instruction: str) -> None:
        self._require_connected()
        if not instruction.strip():
            raise ValueError("replacement instruction must not be empty")
        response_started = self._current_response_id is not None
        if response_started:
            await self.cancel_response()
        await self.inject_instruction(instruction)
        if response_started or not self._response_create_pending:
            await self._send_response_create()
        self._last_commit_at = time.monotonic()
        self._first_audio_seen = False

    async def inject_instruction(self, text: str) -> None:
        self._require_connected()
        if not text.strip():
            raise ValueError("instruction must not be empty")
        await self._send(
            {
                "type": "conversation.item.create",
                "event_id": self._next_event_id("instruction"),
                "item": {
                    "type": "message",
                    "role": "system",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closing = True
        socket = self._socket
        self._socket = None
        if socket is not None:
            await socket.close()
        await self._stop_reader()

    async def _send_response_create(self) -> None:
        await self._send(
            {
                "type": "response.create",
                "event_id": self._next_event_id("response"),
            }
        )
        self._response_create_pending = True

    async def _send(self, event: Mapping[str, Any]) -> None:
        socket = self._socket
        if socket is None:
            raise BridgeStateError("Azure bridge is not connected")
        await socket.send_event(event)

    def _next_event_id(self, prefix: str) -> str:
        self._event_sequence += 1
        return f"visavoice-{prefix}-{self._event_sequence}"

    async def _read_events(self) -> None:
        try:
            while True:
                socket = self._socket
                if socket is None:
                    return
                event = await socket.receive_event()
                if event is None:
                    if not self._closing:
                        await self._emit(
                            BridgeEventType.ERROR,
                            error_code="azure_stream_closed",
                            message="Azure realtime event stream closed unexpectedly",
                            fatal=True,
                        )
                    return
                await self._normalize_event(event)
        except Exception as exc:
            if not self._closing:
                await self._emit(
                    BridgeEventType.ERROR,
                    error_code="azure_stream_error",
                    message=str(exc),
                    fatal=True,
                )

    async def _normalize_event(self, event: Mapping[str, Any]) -> None:
        event_type = str(event.get("type") or "")
        if event_type == "input_audio_buffer.committed":
            await self._emit(
                BridgeEventType.INPUT_TURN_COMMITTED,
                turn_id=_optional_text(event.get("item_id")),
            )
            return
        if event_type == "conversation.item.input_audio_transcription.delta":
            await self._emit(
                BridgeEventType.INPUT_TRANSCRIPT_DELTA,
                turn_id=_optional_text(event.get("item_id")),
                text=_optional_text(event.get("delta")),
            )
            return
        if event_type == "conversation.item.input_audio_transcription.completed":
            await self._emit(
                BridgeEventType.INPUT_TRANSCRIPT_DONE,
                turn_id=_optional_text(event.get("item_id")),
                text=_optional_text(event.get("transcript")),
            )
            return
        if event_type == "response.created":
            response = event.get("response")
            response_id = (
                _optional_text(response.get("id")) if isinstance(response, Mapping) else None
            )
            if (
                self._current_response_id is not None
                and response_id is not None
                and self._current_response_id != response_id
            ):
                self._superseded_response_ids.add(self._current_response_id)
            self._current_response_id = response_id
            self._response_create_pending = False
            await self._emit(
                BridgeEventType.RESPONSE_STARTED,
                response_id=self._current_response_id,
            )
            return
        if event_type == "response.output_audio.delta":
            response_id = _optional_text(event.get("response_id")) or self._current_response_id
            await self._emit_first_audio_latency(response_id)
            try:
                audio = b64decode(str(event.get("delta") or ""), validate=True)
            except ValueError as exc:
                raise BridgeProtocolError("Azure returned invalid base64 audio") from exc
            await self._emit(
                BridgeEventType.AUDIO_DELTA,
                response_id=response_id,
                turn_id=_optional_text(event.get("item_id")),
                audio=audio,
            )
            return
        if event_type == "response.output_audio_transcript.delta":
            await self._emit(
                BridgeEventType.OUTPUT_TRANSCRIPT_DELTA,
                response_id=_optional_text(event.get("response_id")) or self._current_response_id,
                turn_id=_optional_text(event.get("item_id")),
                text=_optional_text(event.get("delta")),
            )
            return
        if event_type == "response.output_audio_transcript.done":
            await self._emit(
                BridgeEventType.OUTPUT_TRANSCRIPT_DONE,
                response_id=_optional_text(event.get("response_id")) or self._current_response_id,
                turn_id=_optional_text(event.get("item_id")),
                text=_optional_text(event.get("transcript")),
            )
            return
        if event_type == "response.done":
            response = event.get("response")
            response_payload = response if isinstance(response, Mapping) else {}
            response_id = _optional_text(response_payload.get("id")) or self._current_response_id
            status = _optional_text(response_payload.get("status"))
            if status == "cancelled":
                await self._emit(
                    BridgeEventType.INTERRUPTED,
                    response_id=response_id,
                    status=status,
                )
            usage = response_payload.get("usage")
            if isinstance(usage, Mapping):
                await self._emit(
                    BridgeEventType.USAGE,
                    response_id=response_id,
                    usage=dict(usage),
                )
            await self._emit(
                BridgeEventType.RESPONSE_DONE,
                response_id=response_id,
                status=status,
            )
            if response_id == self._current_response_id:
                self._current_response_id = None
            elif response_id is not None:
                self._superseded_response_ids.discard(response_id)
            return
        if event_type == "error":
            error = event.get("error")
            error_payload = error if isinstance(error, Mapping) else {}
            error_code = _optional_text(error_payload.get("code"))
            await self._emit(
                BridgeEventType.ERROR,
                error_code=error_code,
                message=_optional_text(error_payload.get("message")) or "Azure realtime error",
                fatal=error_code != "response_cancel_not_active",
                metadata={"event_id": event.get("event_id")},
            )

    async def _emit_first_audio_latency(self, response_id: str | None) -> None:
        if self._first_audio_seen:
            return
        self._first_audio_seen = True
        if self._last_commit_at is not None:
            await self._emit(
                BridgeEventType.LATENCY,
                response_id=response_id,
                latency_ms=max(0, round((time.monotonic() - self._last_commit_at) * 1_000)),
                metadata={"metric": "commit_to_first_audio_ms"},
            )


class WebsocketsAzureRealtimeConnector:
    async def connect(
        self,
        *,
        url: str,
        headers: Mapping[str, str],
    ) -> AzureRealtimeSocket:
        try:
            import websockets
        except ModuleNotFoundError as exc:  # pragma: no cover - deployment dependency gate
            raise BridgeDependencyError("websockets is required for Azure realtime") from exc
        connection = await websockets.connect(
            url,
            additional_headers=dict(headers),
            max_size=None,
            open_timeout=15,
            close_timeout=5,
            ping_interval=20,
            ping_timeout=20,
        )
        return _WebsocketsAzureRealtimeSocket(connection)


class _WebsocketsAzureRealtimeSocket:
    def __init__(self, connection: Any) -> None:
        self._connection = connection

    async def send_event(self, event: Mapping[str, Any]) -> None:
        await self._connection.send(json.dumps(dict(event), separators=(",", ":")))

    async def receive_event(self) -> Mapping[str, Any] | None:
        raw = await self._connection.recv()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        payload = json.loads(raw)
        if not isinstance(payload, Mapping):
            raise BridgeProtocolError("Azure realtime returned a non-object event")
        return payload

    async def close(self) -> None:
        await self._connection.close()


def _resample_pcm16_16k_to_24k(pcm16: bytes) -> bytes:
    samples = np.frombuffer(pcm16, dtype="<i2")
    if samples.size == 0:
        return b""
    output_size = round(samples.size * 24_000 / 16_000)
    source_positions = np.arange(samples.size, dtype=np.float64)
    output_positions = np.arange(output_size, dtype=np.float64) * (16_000 / 24_000)
    output = np.interp(
        output_positions,
        source_positions,
        samples.astype(np.float64),
        right=float(samples[-1]),
    )
    return np.clip(np.rint(output), -32_768, 32_767).astype("<i2").tobytes()


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _mapping_payload(value: str | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(value, str):
        parsed = json.loads(value)
        if not isinstance(parsed, Mapping):
            raise ValueError("Azure deployment secret must decode to an object")
        return parsed
    return value


def _required_text(mapping: Mapping[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Azure deployment role is missing: {key}")
    return value.strip()
