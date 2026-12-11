from __future__ import annotations

import time
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

from backend.app.realtime.bridges.base import (
    BridgeDependencyError,
    BridgeEventType,
    BridgeProvider,
    BridgeStateError,
    ProviderSessionConfig,
    QueuedRealtimeBridge,
    field_value,
    plain_mapping,
)
from backend.app.realtime.gemini_live_config import (
    GEMINI_INPUT_MIME_TYPE,
    build_gemini_live_config,
)


class GeminiLiveSession(Protocol):
    async def send_activity_start(self) -> None: ...

    async def send_audio(self, pcm16: bytes, *, mime_type: str) -> None: ...

    async def send_activity_end(self) -> None: ...

    async def send_content(self, text: str, *, turn_complete: bool) -> None: ...

    def messages(self) -> AsyncIterator[Any]: ...

    async def close(self) -> None: ...


class GeminiLiveSessionFactory(Protocol):
    async def connect(
        self,
        *,
        model: str,
        config: Mapping[str, Any],
    ) -> GeminiLiveSession: ...


class GeminiLiveBridge(QueuedRealtimeBridge):
    provider = BridgeProvider.GEMINI

    def __init__(self, session_factory: GeminiLiveSessionFactory) -> None:
        super().__init__()
        self._session_factory = session_factory
        self._session: GeminiLiveSession | None = None
        self._input_turn_active = False
        self._response_active = False
        self._response_index = 0
        self._last_commit_at: float | None = None
        self._first_audio_seen = False
        self._input_transcript_parts: list[str] = []
        self._output_transcript_open = False

    async def connect(self, config: ProviderSessionConfig) -> None:
        if self._session is not None:
            raise BridgeStateError("Gemini bridge is already connected")
        started_at = time.monotonic()
        live_config = build_gemini_live_config(
            system_instruction=config.system_instruction,
            voice=config.voice,
            max_output_tokens=config.max_output_tokens,
        )
        self._session = await self._session_factory.connect(
            model=config.model,
            config=live_config,
        )
        self.model = config.model
        await self._emit(
            BridgeEventType.CONNECTED,
            metadata={
                "input_sample_rate_hz": 16_000,
                "output_sample_rate_hz": 24_000,
                "automatic_activity_detection": False,
            },
        )
        await self._emit(
            BridgeEventType.LATENCY,
            latency_ms=max(0, round((time.monotonic() - started_at) * 1_000)),
            metadata={"metric": "provider_connect_ms"},
        )
        self._start_reader(self._read_messages(), name="gemini-live-events")

    async def begin(self, text: str) -> None:
        self._require_connected()
        if not text.strip():
            raise ValueError("begin text must not be empty")
        await self._session_required().send_content(text, turn_complete=True)
        self._last_commit_at = time.monotonic()
        self._first_audio_seen = False

    async def append_audio(self, pcm16: bytes) -> None:
        self._require_connected()
        if len(pcm16) % 2:
            raise ValueError("Gemini input must contain complete PCM16 samples")
        session = self._session_required()
        if not self._input_turn_active:
            await session.send_activity_start()
            self._input_turn_active = True
        if pcm16:
            await session.send_audio(pcm16, mime_type=GEMINI_INPUT_MIME_TYPE)

    async def commit_turn(self, instruction: str | None = None) -> None:
        self._require_connected()
        if not self._input_turn_active:
            raise BridgeStateError("cannot commit an empty Gemini input turn")
        await self._session_required().send_activity_end()
        self._input_turn_active = False
        if instruction:
            await self.inject_instruction(instruction)
        self._last_commit_at = time.monotonic()
        self._first_audio_seen = False
        await self._emit(
            BridgeEventType.INPUT_TURN_COMMITTED,
            metadata={"provider_acknowledged": False},
        )

    async def cancel_response(self) -> None:
        self._require_connected()
        if not self._input_turn_active:
            await self._session_required().send_activity_start()
            self._input_turn_active = True

    async def replace_response(self, instruction: str) -> None:
        self._require_connected()
        if not instruction.strip():
            raise ValueError("replacement instruction must not be empty")
        if self._input_turn_active:
            raise BridgeStateError("cannot replace a response during an active Gemini input turn")
        # Gemini rejects client_content mixed into an open realtime activity.
        # A complete client turn is accepted while a response is active and is
        # delivered next; the runtime suppresses any already-started generic
        # response while this sharp replacement is queued.
        await self._session_required().send_content(instruction, turn_complete=True)
        self._last_commit_at = time.monotonic()
        if not self._response_active:
            self._first_audio_seen = False

    @property
    def response_replacement_ready(self) -> bool:
        return not self._input_turn_active

    async def inject_instruction(self, text: str) -> None:
        self._require_connected()
        if not text.strip():
            raise ValueError("instruction must not be empty")
        await self._session_required().send_content(text, turn_complete=False)

    async def close(self) -> None:
        if self._closed:
            return
        self._closing = True
        session = self._session
        self._session = None
        if session is not None:
            await session.close()
        await self._stop_reader()

    def _session_required(self) -> GeminiLiveSession:
        if self._session is None:
            raise BridgeStateError("Gemini bridge is not connected")
        return self._session

    async def _read_messages(self) -> None:
        try:
            async for message in self._session_required().messages():
                await self._normalize_message(message)
            if not self._closing:
                await self._emit(
                    BridgeEventType.ERROR,
                    error_code="gemini_stream_closed",
                    message="Gemini Live event stream closed unexpectedly",
                    fatal=True,
                )
        except Exception as exc:
            if not self._closing:
                await self._emit(
                    BridgeEventType.ERROR,
                    error_code="gemini_stream_error",
                    message=str(exc),
                    fatal=True,
                )

    async def _normalize_message(self, message: Any) -> None:
        server_content = field_value(message, "server_content")
        if server_content is not None:
            model_turn = field_value(server_content, "model_turn")
            if model_turn is not None:
                for part in field_value(model_turn, "parts", []) or []:
                    inline_data = field_value(part, "inline_data")
                    audio = field_value(inline_data, "data") if inline_data is not None else None
                    if isinstance(audio, bytes) and audio:
                        await self._ensure_response_started()
                        await self._emit_first_audio_latency()
                        await self._emit(
                            BridgeEventType.AUDIO_DELTA,
                            audio=audio,
                            response_id=self._current_response_id,
                        )

            await self._normalize_transcription(
                field_value(server_content, "input_transcription"),
                delta_type=BridgeEventType.INPUT_TRANSCRIPT_DELTA,
                done_type=BridgeEventType.INPUT_TRANSCRIPT_DONE,
            )
            output_transcription = field_value(server_content, "output_transcription")
            if output_transcription is not None:
                await self._ensure_response_started()
                text = field_value(output_transcription, "text")
                if isinstance(text, str) and text:
                    self._output_transcript_open = True
                    await self._emit(
                        BridgeEventType.OUTPUT_TRANSCRIPT_DELTA,
                        text=text,
                        response_id=self._current_response_id,
                    )
                if bool(field_value(output_transcription, "finished", False)):
                    await self._emit(
                        BridgeEventType.OUTPUT_TRANSCRIPT_DONE,
                        response_id=self._current_response_id,
                    )
                    self._output_transcript_open = False

            interrupted = bool(field_value(server_content, "interrupted", False))
            if interrupted:
                await self._emit(
                    BridgeEventType.INTERRUPTED,
                    response_id=self._current_response_id,
                )
            usage = field_value(message, "usage_metadata")
            if usage is not None:
                await self._emit(BridgeEventType.USAGE, usage=plain_mapping(usage))
            if bool(field_value(server_content, "turn_complete", False)):
                if self._input_transcript_parts:
                    await self._emit(
                        BridgeEventType.INPUT_TRANSCRIPT_DONE,
                        text="".join(self._input_transcript_parts).strip(),
                    )
                    self._input_transcript_parts = []
                if self._output_transcript_open:
                    await self._emit(
                        BridgeEventType.OUTPUT_TRANSCRIPT_DONE,
                        response_id=self._current_response_id,
                    )
                    self._output_transcript_open = False
                await self._emit(
                    BridgeEventType.RESPONSE_DONE,
                    response_id=self._current_response_id,
                    status="cancelled" if interrupted else "completed",
                )
                self._response_active = False
        else:
            usage = field_value(message, "usage_metadata")
            if usage is not None:
                await self._emit(BridgeEventType.USAGE, usage=plain_mapping(usage))

        go_away = field_value(message, "go_away")
        if go_away is not None:
            await self._emit(
                BridgeEventType.ERROR,
                error_code="gemini_go_away",
                message="Gemini Live requested session migration",
                fatal=False,
                metadata=plain_mapping(go_away),
            )

    async def _normalize_transcription(
        self,
        transcription: Any,
        *,
        delta_type: BridgeEventType,
        done_type: BridgeEventType,
    ) -> None:
        if transcription is None:
            return
        text = field_value(transcription, "text")
        if isinstance(text, str) and text:
            await self._emit(delta_type, text=text)
            if delta_type is BridgeEventType.INPUT_TRANSCRIPT_DELTA:
                self._input_transcript_parts.append(text)
        if bool(field_value(transcription, "finished", False)):
            final_text = text if isinstance(text, str) else None
            if done_type is BridgeEventType.INPUT_TRANSCRIPT_DONE:
                final_text = "".join(self._input_transcript_parts).strip() or final_text
                self._input_transcript_parts = []
            await self._emit(done_type, text=final_text)

    @property
    def _current_response_id(self) -> str | None:
        return f"gemini-{self._response_index}" if self._response_active else None

    async def _ensure_response_started(self) -> None:
        if self._response_active:
            return
        self._response_index += 1
        self._response_active = True
        await self._emit(
            BridgeEventType.RESPONSE_STARTED,
            response_id=self._current_response_id,
        )

    async def _emit_first_audio_latency(self) -> None:
        if self._first_audio_seen:
            return
        self._first_audio_seen = True
        if self._last_commit_at is not None:
            await self._emit(
                BridgeEventType.LATENCY,
                response_id=self._current_response_id,
                latency_ms=max(0, round((time.monotonic() - self._last_commit_at) * 1_000)),
                metadata={"metric": "commit_to_first_audio_ms"},
            )


class GoogleGenAILiveSessionFactory:
    """Production google-genai adapter; the API key never enters event payloads."""

    def __init__(self, *, api_key: str) -> None:
        if not api_key:
            raise ValueError("Gemini API key must not be empty")
        self._api_key = api_key

    async def connect(
        self,
        *,
        model: str,
        config: Mapping[str, Any],
    ) -> GeminiLiveSession:
        try:
            from google import genai
        except ModuleNotFoundError as exc:  # pragma: no cover - deployment dependency gate
            raise BridgeDependencyError("google-genai is required for Gemini Live") from exc
        client = genai.Client(api_key=self._api_key)
        context_manager = client.aio.live.connect(model=model, config=dict(config))
        session = await context_manager.__aenter__()
        return _GoogleGenAISession(client, context_manager, session)


class _GoogleGenAISession:
    def __init__(
        self,
        client: Any,
        context_manager: AbstractAsyncContextManager[Any],
        session: Any,
    ) -> None:
        self._client = client
        self._context_manager = context_manager
        self._session = session
        self._closed = False

    async def send_activity_start(self) -> None:
        await self._session.send_realtime_input(activity_start={})

    async def send_audio(self, pcm16: bytes, *, mime_type: str) -> None:
        await self._session.send_realtime_input(audio={"data": pcm16, "mime_type": mime_type})

    async def send_activity_end(self) -> None:
        await self._session.send_realtime_input(activity_end={})

    async def send_content(self, text: str, *, turn_complete: bool) -> None:
        await self._session.send_client_content(
            turns={"role": "user", "parts": [{"text": text}]},
            turn_complete=turn_complete,
        )

    async def messages(self) -> AsyncIterator[Any]:
        while not self._closed:
            async for message in self._session.receive():
                yield message

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._context_manager.__aexit__(None, None, None)
        close = getattr(self._client, "close", None)
        if callable(close):
            close()
