from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

BRIDGE_INPUT_SAMPLE_RATE_HZ = 16_000
BRIDGE_OUTPUT_SAMPLE_RATE_HZ = 24_000


class BridgeProvider(StrEnum):
    GEMINI = "gemini"
    AZURE = "azure"


class BridgeEventType(StrEnum):
    CONNECTED = "connected"
    INPUT_TURN_COMMITTED = "input_turn_committed"
    RESPONSE_STARTED = "response_started"
    AUDIO_DELTA = "audio_delta"
    RESPONSE_DONE = "response_done"
    INPUT_TRANSCRIPT_DELTA = "input_transcript_delta"
    INPUT_TRANSCRIPT_DONE = "input_transcript_done"
    OUTPUT_TRANSCRIPT_DELTA = "output_transcript_delta"
    OUTPUT_TRANSCRIPT_DONE = "output_transcript_done"
    INTERRUPTED = "interrupted"
    LATENCY = "latency"
    USAGE = "usage"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ProviderSessionConfig:
    model: str
    system_instruction: str
    voice: str
    input_transcription_model: str | None = None
    max_output_tokens: int | None = None

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("provider session model must not be empty")
        if not self.system_instruction.strip():
            raise ValueError("provider system instruction must not be empty")
        if not self.voice.strip():
            raise ValueError("provider voice must not be empty")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("max_output_tokens must be positive")


@dataclass(frozen=True, slots=True)
class BridgeEvent:
    type: BridgeEventType
    provider: BridgeProvider
    model: str
    audio: bytes | None = None
    text: str | None = None
    turn_id: str | None = None
    response_id: str | None = None
    status: str | None = None
    latency_ms: int | None = None
    usage: Mapping[str, Any] | None = None
    error_code: str | None = None
    message: str | None = None
    fatal: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def payload(self) -> Mapping[str, Any]:
        """Runtime-compatible mapping while retaining typed event attributes."""
        payload: dict[str, Any] = {
            "provider": self.provider.value,
            "model": self.model,
        }
        for key, value in (
            ("audio", self.audio),
            ("text", self.text),
            ("turn_id", self.turn_id),
            ("response_id", self.response_id),
            ("status", self.status),
            ("latency_ms", self.latency_ms),
            ("usage", self.usage),
            ("error_code", self.error_code),
            ("message", self.message),
        ):
            if value is not None:
                payload[key] = value
        if self.fatal:
            payload["fatal"] = True
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        return payload


class RealtimeProviderBridge(Protocol):
    provider: BridgeProvider
    model: str | None

    async def connect(self, config: ProviderSessionConfig) -> None: ...

    async def begin(self, text: str) -> None: ...

    async def append_audio(self, pcm16: bytes) -> None: ...

    async def commit_turn(self, instruction: str | None = None) -> None: ...

    async def cancel_response(self) -> None: ...

    async def replace_response(self, instruction: str) -> None: ...

    async def inject_instruction(self, text: str) -> None: ...

    def events(self) -> AsyncIterator[BridgeEvent]: ...

    async def close(self) -> None: ...


class BridgeStateError(RuntimeError):
    pass


class BridgeDependencyError(RuntimeError):
    pass


class BridgeProtocolError(RuntimeError):
    pass


class QueuedRealtimeBridge:
    """Shared event queue and lifecycle mechanics for provider adapters."""

    provider: BridgeProvider

    def __init__(self) -> None:
        self.model: str | None = None
        self._event_queue: asyncio.Queue[BridgeEvent | None] = asyncio.Queue()
        self._reader_task: asyncio.Task[None] | None = None
        self._closing = False
        self._closed = False

    async def events(self) -> AsyncIterator[BridgeEvent]:
        while True:
            event = await self._event_queue.get()
            if event is None:
                return
            yield event

    def _start_reader(self, reader: Any, *, name: str) -> None:
        self._reader_task = asyncio.create_task(reader, name=name)

    async def _emit(self, event_type: BridgeEventType, **kwargs: Any) -> None:
        if self.model is None:
            raise BridgeStateError("provider bridge is not connected")
        await self._event_queue.put(
            BridgeEvent(
                type=event_type,
                provider=self.provider,
                model=self.model,
                **kwargs,
            )
        )

    async def _stop_reader(self) -> None:
        task = self._reader_task
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._reader_task = None
        if not self._closed:
            self._closed = True
            await self._event_queue.put(None)

    def _require_connected(self) -> None:
        if self.model is None or self._closed:
            raise BridgeStateError("provider bridge is not connected")


def field_value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def plain_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(exclude_none=True)
        return dict(dumped) if isinstance(dumped, Mapping) else {}
    return {}
