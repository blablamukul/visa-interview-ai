"""Headless client that speaks the VisaVoice browser WebSocket protocol."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from websockets.asyncio.client import ClientConnection, connect

from .audio import PcmFixture, load_pcm16_wav
from .protocol import EventRecord, parse_event

EventPredicate = Callable[[EventRecord], bool]
Connector = Callable[..., Awaitable[Any]]


class VoiceHarnessClient:
    """Asynchronous browser-protocol client with a queryable event journal."""

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        session_id: str | None = None,
        plan_id: str | None = None,
        realism: str = "standard",
        provider: str | None = None,
        azure_role: str | None = None,
        open_timeout_seconds: float = 20.0,
        connector: Connector | None = None,
    ) -> None:
        self.session_id = session_id or f"harness-{uuid.uuid4().hex[:24]}"
        self._token = token.strip() if token and token.strip() else None
        self.url = self._with_query(
            url,
            session_id=self.session_id,
            plan_id=plan_id,
            realism=realism,
            provider=provider,
            azure_role=azure_role,
        )
        self.open_timeout_seconds = open_timeout_seconds
        self._connector = connector or connect
        self.events: list[EventRecord] = []
        self.officer_audio = bytearray()
        self.audio_chunks: list[tuple[float, int, int]] = []
        self.sent_audio_bytes = 0
        self._connection: ClientConnection | None = None
        self._receiver_task: asyncio.Task[None] | None = None
        self._condition = asyncio.Condition()
        self._receiver_error: BaseException | None = None

    @staticmethod
    def _with_query(
        url: str,
        *,
        session_id: str | None,
        plan_id: str | None = None,
        realism: str,
        provider: str | None = None,
        azure_role: str | None = None,
    ) -> str:
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        for key in ("token", "id_token", "user_id", "org_id", "plan"):
            query.pop(key, None)
        query["realism"] = realism
        if plan_id and plan_id.strip():
            query["plan"] = plan_id.strip()
        for key, value in (
            ("provider", provider),
            ("azure_role", azure_role),
        ):
            if value:
                query[key] = value
        path = parts.path
        if session_id:
            encoded_session_id = quote(session_id, safe="")
            if "{session_id}" in path:
                path = path.replace("{session_id}", encoded_session_id)
            elif path.rstrip("/").endswith("/ws/browser"):
                path = f"{path.rstrip('/')}/{encoded_session_id}"
        return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), parts.fragment))

    async def __aenter__(self) -> VoiceHarnessClient:
        await self.open()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.close()

    async def open(self) -> None:
        if self._connection is not None:
            raise RuntimeError("Voice harness client is already open")
        if self._token is None:
            raise RuntimeError("Voice harness authentication is required")
        self._connection = await self._connector(
            self.url,
            open_timeout=self.open_timeout_seconds,
            max_size=None,
            ping_interval=15,
            ping_timeout=15,
        )
        self._receiver_task = asyncio.create_task(self._receiver(), name="voice-harness-receiver")
        await self.send_json({"type": "authenticate", "id_token": self._token})
        ready: dict[str, Any] = {
            "type": "client_ready",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
        ready["session_id"] = self.session_id
        await self.send_json(ready)

    async def close(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            await connection.close()
        task = self._receiver_task
        self._receiver_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _receiver(self) -> None:
        assert self._connection is not None
        try:
            async for message in self._connection:
                async with self._condition:
                    if isinstance(message, bytes):
                        start = len(self.officer_audio)
                        self.officer_audio.extend(message)
                        self.audio_chunks.append((time.monotonic(), start, len(self.officer_audio)))
                    else:
                        event = parse_event(message, sequence=len(self.events))
                        self.events.append(event)
                    self._condition.notify_all()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            async with self._condition:
                self._receiver_error = exc
                self._condition.notify_all()

    def event_cursor(self) -> int:
        return len(self.events)

    async def send_json(self, payload: dict[str, Any]) -> None:
        connection = self._require_connection()
        await connection.send(json.dumps(payload, separators=(",", ":")))

    async def end_interview(self, *, reason: str = "harness_scenario_finished") -> None:
        await self.send_json({"type": "end_interview", "reason": reason})

    async def stream_wav(
        self,
        path: str | Path,
        *,
        frame_ms: int = 20,
        pace_realtime: bool = True,
    ) -> PcmFixture:
        fixture = load_pcm16_wav(path)
        connection = self._require_connection()
        next_deadline = time.monotonic()
        for frame in fixture.frames(frame_ms):
            await connection.send(frame)
            self.sent_audio_bytes += len(frame)
            if pace_realtime:
                next_deadline += len(frame) / (
                    fixture.sample_rate_hz * fixture.channels * fixture.sample_width_bytes
                )
                delay = next_deadline - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
        return fixture

    async def stream_silence(
        self,
        duration_ms: int,
        *,
        frame_ms: int = 20,
        pace_realtime: bool = True,
    ) -> None:
        if duration_ms <= 0:
            raise ValueError("duration_ms must be positive")
        if frame_ms <= 0:
            raise ValueError("frame_ms must be positive")
        frame_bytes = round(16_000 * 2 * frame_ms / 1000)
        frame_bytes -= frame_bytes % 2
        if frame_bytes <= 0:
            raise ValueError("frame_ms is too small for 16 kHz PCM16 audio")
        frame_count = (duration_ms + frame_ms - 1) // frame_ms
        silence_frame = bytes(frame_bytes)
        connection = self._require_connection()
        next_deadline = time.monotonic()
        for _ in range(frame_count):
            await connection.send(silence_frame)
            self.sent_audio_bytes += frame_bytes
            if pace_realtime:
                next_deadline += frame_ms / 1000
                delay = next_deadline - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)

    async def wait_for_event(
        self,
        event_types: str | set[str] | tuple[str, ...],
        *,
        after: int = 0,
        predicate: EventPredicate | None = None,
        timeout_seconds: float = 15.0,
    ) -> EventRecord:
        accepted = {event_types} if isinstance(event_types, str) else set(event_types)

        def match() -> EventRecord | None:
            for event in self.events[after:]:
                if event.type in accepted and (predicate is None or predicate(event)):
                    return event
            return None

        async def wait() -> EventRecord:
            while True:
                result = match()
                if result is not None:
                    return result
                if self._receiver_error is not None:
                    raise RuntimeError("Realtime receiver failed") from self._receiver_error
                async with self._condition:
                    result = match()
                    if result is not None:
                        return result
                    await self._condition.wait()

        try:
            return await asyncio.wait_for(wait(), timeout=timeout_seconds)
        except TimeoutError as exc:
            observed = [event.type for event in self.events[after:]]
            raise TimeoutError(
                f"Timed out waiting for {sorted(accepted)} after event {after}; observed {observed}"
            ) from exc

    async def wait_for_officer_turn_end(
        self,
        *,
        after: int = 0,
        timeout_seconds: float = 30.0,
    ) -> EventRecord:
        return await self.wait_for_event(
            {"assistant_audio_end", "assistant_transcript_done"},
            after=after,
            timeout_seconds=timeout_seconds,
        )

    async def wait_for_audio_bytes(
        self,
        minimum_bytes: int,
        *,
        after_offset: int = 0,
        timeout_seconds: float = 15.0,
    ) -> bytes:
        if minimum_bytes <= 0:
            raise ValueError("minimum_bytes must be positive")

        async def wait() -> bytes:
            while len(self.officer_audio) - after_offset < minimum_bytes:
                if self._receiver_error is not None:
                    raise RuntimeError("Realtime receiver failed") from self._receiver_error
                async with self._condition:
                    if len(self.officer_audio) - after_offset >= minimum_bytes:
                        break
                    await self._condition.wait()
            return bytes(self.officer_audio[after_offset:])

        return await asyncio.wait_for(wait(), timeout=timeout_seconds)

    def _require_connection(self) -> ClientConnection:
        if self._connection is None:
            raise RuntimeError("Voice harness client is not open")
        return self._connection
