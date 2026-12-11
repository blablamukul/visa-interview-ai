"""Per-session local turn-taking state machine.

PCM16 audio at 16 kHz is framed into Silero's fixed 512-sample windows. The
engine emits an ordered stream so provider bridges can send explicit activity
boundaries before forwarding gated audio.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 512
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_MS = FRAME_SAMPLES * 1000 / SAMPLE_RATE

_PENDING_ABORT_SILENCE_MS = 192
_UTTERANCE_MAX_FRAMES = int(8000 / FRAME_MS)
_SMART_TURN_MAX_FAILURES = 2
_SMART_TURN_FAILURE_DEFAULT_FLOOR_MS = 672

STATE_IDLE = "idle"
STATE_PENDING = "pending"
STATE_ACTIVE = "active"
STATE_DRAINING = "draining"


@dataclass(frozen=True)
class TurnEvent:
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProcessResult:
    """Ordered engine output: ``event`` items and gated ``audio`` chunks."""

    items: list[tuple[str, Any]] = field(default_factory=list)

    def add_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.items.append(("event", TurnEvent(kind, payload)))

    def add_audio(self, audio: bytes) -> None:
        self.items.append(("audio", audio))

    @property
    def events(self) -> list[TurnEvent]:
        return [item for tag, item in self.items if tag == "event"]

    @property
    def audio_to_send(self) -> list[bytes]:
        return [item for tag, item in self.items if tag == "audio"]


@dataclass(frozen=True)
class ForcedInterruption:
    """Provider-neutral request to commit an active user turn immediately.

    A higher-level policy owns trigger selection and response instructions.
    The turn engine only closes the audio activity window and carries opaque
    context into the event timeline.
    """

    reason: str
    context: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("forced interruption reason must not be empty")


class LocalTurnEngine:
    def __init__(
        self,
        config: Any,
        vad_stream: Any,
        smart_turn_predict: Callable[[bytes], tuple[float, int]] | None = None,
        *,
        is_assistant_speaking: Callable[[], bool],
    ) -> None:
        self._base_config = config
        self._vad = vad_stream
        self._smart_turn_predict = smart_turn_predict
        self._is_assistant_speaking = is_assistant_speaking

        self._phase: str | None = None
        self._reply_class: str | None = None
        self._chunk_remainder = bytearray()
        prefix_frames = max(1, int(config.prefix_ms / FRAME_MS))
        self._prefix: deque[bytes] = deque(maxlen=prefix_frames)

        self._state = STATE_IDLE
        self._pending_frames: list[bytes] = []
        self._pending_voiced = 0
        self._pending_trailing_unvoiced = 0
        self._pending_prefix_snapshot = b""
        self._pending_while_assistant_speaking = False

        self._utterance: deque[bytes] = deque(maxlen=_UTTERANCE_MAX_FRAMES)
        self._utterance_frames = 0
        self._trailing_silence_frames = 0
        self._draining_frames = 0
        self._draining_voiced_frames = 0
        self._draining_trailing_silence_frames = 0

        self._smart_turn_task: asyncio.Task[tuple[int, float, int]] | None = None
        self._smart_turn_epoch = 0
        self._smart_turn_complete = False
        self._smart_turn_last_probability: float | None = None
        self._smart_turn_incomplete_at_silence_ms: int | None = None
        self._smart_turn_failures = 0
        self._smart_turn_disabled_emitted = False

    @property
    def state(self) -> str:
        return self._state

    @property
    def config(self) -> Any:
        return self._base_config.for_phase(self._phase)

    @property
    def active_speech_ms(self) -> int:
        """Audio-time duration of the currently confirmed user turn."""

        if self._state != STATE_ACTIVE:
            return 0
        return int(self._utterance_frames * FRAME_MS)

    def set_phase(self, phase: str | None) -> None:
        self._phase = str(phase) if phase else None

    def set_reply_class(self, reply_class: str | None) -> None:
        self._reply_class = reply_class

    async def process(self, pcm16_16k: bytes) -> ProcessResult:
        result = ProcessResult()
        self._poll_smart_turn(result)

        self._chunk_remainder.extend(pcm16_16k)
        while len(self._chunk_remainder) >= FRAME_BYTES:
            frame = bytes(self._chunk_remainder[:FRAME_BYTES])
            del self._chunk_remainder[:FRAME_BYTES]
            self._process_frame(frame, result)
        return result

    def force_interruption(self, request: ForcedInterruption) -> ProcessResult:
        """Commit the active user turn without embedding response policy.

        Bridges handle the resulting ``speech_end`` exactly like any other
        explicit endpoint, then apply their provider-specific commit/create
        choreography. An inactive engine yields an empty result, making
        duplicate policy ticks idempotent.
        """

        result = ProcessResult()
        if self._state != STATE_ACTIVE:
            return result
        config = self.config
        self._commit_endpoint(
            result,
            reason="forced_interruption",
            silence_ms=int(self._trailing_silence_frames * FRAME_MS),
            target_ms=config.silence_ms_for_reply_class(self._reply_class),
            extra_payload={
                "forced_interruption": {
                    "reason": request.reason,
                    "context": dict(request.context),
                }
            },
        )
        self._state = STATE_DRAINING
        self._draining_frames = 0
        self._draining_voiced_frames = 0
        self._draining_trailing_silence_frames = 0
        return result

    def _process_frame(self, frame: bytes, result: ProcessResult) -> None:
        config = self.config
        voiced = self._vad.probability(frame) >= config.barge_in.vad_threshold

        if self._state == STATE_IDLE:
            if voiced:
                self._enter_pending(frame)
        elif self._state == STATE_PENDING:
            self._pending_frame(frame, voiced, config, result)
        elif self._state == STATE_ACTIVE:
            self._active_frame(frame, voiced, config, result)
        elif self._state == STATE_DRAINING:
            self._draining_frame(voiced, config, result)

        self._prefix.append(frame)

    def _enter_pending(self, frame: bytes) -> None:
        self._state = STATE_PENDING
        self._pending_prefix_snapshot = b"".join(self._prefix)
        self._pending_frames = [frame]
        self._pending_voiced = 1
        self._pending_trailing_unvoiced = 0
        self._pending_while_assistant_speaking = bool(self._is_assistant_speaking())

    def _pending_frame(
        self,
        frame: bytes,
        voiced: bool,
        config: Any,
        result: ProcessResult,
    ) -> None:
        self._pending_frames.append(frame)
        if voiced:
            self._pending_voiced += 1
            self._pending_trailing_unvoiced = 0
        else:
            self._pending_trailing_unvoiced += 1

        pending_ms = len(self._pending_frames) * FRAME_MS
        voiced_ms = self._pending_voiced * FRAME_MS
        confirm_ms = (
            config.barge_in.confirm_ms_while_speaking
            if self._pending_while_assistant_speaking
            else config.barge_in.confirm_ms_while_silent
        )

        if self._pending_trailing_unvoiced * FRAME_MS >= _PENDING_ABORT_SILENCE_MS:
            result.add_event(
                "start_rejected",
                {
                    "while_assistant_speaking": self._pending_while_assistant_speaking,
                    "voiced_ms": int(voiced_ms),
                    "duration_ms": int(pending_ms),
                    "required_confirm_ms": int(confirm_ms),
                },
            )
            self._state = STATE_IDLE
            self._pending_frames = []
            return

        voiced_ratio = self._pending_voiced / len(self._pending_frames)
        if voiced_ms >= confirm_ms and voiced_ratio >= config.barge_in.voiced_ratio:
            self._confirm_start(result, confirm_ms=confirm_ms, pending_ms=pending_ms)

    def _confirm_start(
        self,
        result: ProcessResult,
        *,
        confirm_ms: float,
        pending_ms: float,
    ) -> None:
        self._state = STATE_ACTIVE
        self._utterance.clear()
        self._utterance.extend(self._pending_frames)
        self._utterance_frames = len(self._pending_frames)
        self._trailing_silence_frames = 0
        self._reset_smart_turn_state()

        barge_in = self._pending_while_assistant_speaking
        if barge_in:
            self._reply_class = None

        result.add_event(
            "speech_start",
            {
                "while_assistant_speaking": barge_in,
                "confirm_ms": int(confirm_ms),
                "onset_ms": int(pending_ms),
                "prefix_ms": int(len(self._pending_prefix_snapshot) / FRAME_BYTES * FRAME_MS),
            },
        )
        onset_audio = self._pending_prefix_snapshot + b"".join(self._pending_frames)
        if onset_audio:
            result.add_audio(onset_audio)
        self._pending_frames = []
        self._pending_prefix_snapshot = b""

    def _active_frame(self, frame: bytes, voiced: bool, config: Any, result: ProcessResult) -> None:
        self._utterance.append(frame)
        self._utterance_frames += 1
        result.add_audio(frame)

        if voiced:
            if self._trailing_silence_frames:
                self._smart_turn_epoch += 1
                self._smart_turn_task = None
                self._smart_turn_complete = False
                self._smart_turn_incomplete_at_silence_ms = None
            self._trailing_silence_frames = 0
        else:
            self._trailing_silence_frames += 1

        self._check_endpoint(config, result)

    def _draining_frame(self, voiced: bool, config: Any, result: ProcessResult) -> None:
        """Observe but suppress the ramble tail after a forced interruption."""

        self._draining_frames += 1
        if voiced:
            self._draining_voiced_frames += 1
            self._draining_trailing_silence_frames = 0
            return

        self._draining_trailing_silence_frames += 1
        silence_ms = int(self._draining_trailing_silence_frames * FRAME_MS)
        release_ms = config.endpoint.base_silence_ms
        if silence_ms < release_ms:
            return

        result.add_event(
            "forced_interruption_tail_end",
            {
                "suppressed_tail_ms": int(self._draining_frames * FRAME_MS),
                "voiced_tail_ms": int(self._draining_voiced_frames * FRAME_MS),
                "silence_ms": silence_ms,
                "release_silence_ms": release_ms,
            },
        )
        self._state = STATE_IDLE
        self._draining_frames = 0
        self._draining_voiced_frames = 0
        self._draining_trailing_silence_frames = 0

    def _check_endpoint(self, config: Any, result: ProcessResult) -> None:
        utterance_ms = int(self._utterance_frames * FRAME_MS)
        silence_ms = int(self._trailing_silence_frames * FRAME_MS)
        target_ms = config.silence_ms_for_reply_class(self._reply_class)

        if utterance_ms >= config.endpoint.max_utterance_ms:
            self._commit_endpoint(
                result,
                reason="max_utterance",
                silence_ms=silence_ms,
                target_ms=target_ms,
            )
            return
        if silence_ms == 0:
            return

        smart_turn_active = (
            self._smart_turn_predict is not None
            and config.smart_turn.enabled
            and self._smart_turn_failures < _SMART_TURN_MAX_FAILURES
        )
        if not smart_turn_active:
            fallback_target_ms = target_ms
            if self._smart_turn_failures >= _SMART_TURN_MAX_FAILURES and self._reply_class not in {
                "closed",
                "open",
            }:
                # 672 ms is the first 32 ms frame boundary beyond the observed
                # 640 ms mid-answer pause. Keep explicit closed/open policy intact.
                fallback_target_ms = max(
                    fallback_target_ms,
                    _SMART_TURN_FAILURE_DEFAULT_FLOOR_MS,
                )
            if silence_ms >= fallback_target_ms:
                self._commit_endpoint(
                    result,
                    reason="silence_timeout",
                    silence_ms=silence_ms,
                    target_ms=fallback_target_ms,
                )
            return

        if self._smart_turn_complete and silence_ms >= target_ms:
            self._commit_endpoint(
                result,
                reason="smart_turn_complete",
                silence_ms=silence_ms,
                target_ms=target_ms,
            )
            return
        if silence_ms >= config.endpoint.max_hold_ms:
            self._commit_endpoint(
                result,
                reason="max_hold",
                silence_ms=silence_ms,
                target_ms=target_ms,
            )
            return

        should_launch = self._smart_turn_task is None and (
            (
                self._smart_turn_incomplete_at_silence_ms is None
                and silence_ms >= config.endpoint.min_silence_ms
            )
            or (
                self._smart_turn_incomplete_at_silence_ms is not None
                and silence_ms - self._smart_turn_incomplete_at_silence_ms
                >= config.smart_turn.retry_silence_ms
            )
        )
        if should_launch:
            self._launch_smart_turn()

    def _commit_endpoint(
        self,
        result: ProcessResult,
        *,
        reason: str,
        silence_ms: int,
        target_ms: int,
        extra_payload: Mapping[str, object] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "reason": reason,
            "silence_ms": silence_ms,
            "target_silence_ms": target_ms,
            "utterance_ms": int(self._utterance_frames * FRAME_MS),
            "reply_class": self._reply_class,
            "phase": self._phase,
        }
        if self._smart_turn_last_probability is not None:
            payload["smart_turn_probability"] = round(
                self._smart_turn_last_probability,
                4,
            )
        if extra_payload:
            payload.update(extra_payload)
        result.add_event("speech_end", payload)

        self._state = STATE_IDLE
        self._utterance.clear()
        self._utterance_frames = 0
        self._trailing_silence_frames = 0
        self._reset_smart_turn_state()
        self._reply_class = None

    def _reset_smart_turn_state(self) -> None:
        self._smart_turn_epoch += 1
        self._smart_turn_task = None
        self._smart_turn_complete = False
        self._smart_turn_last_probability = None
        self._smart_turn_incomplete_at_silence_ms = None
        self._smart_turn_failures = 0
        self._smart_turn_disabled_emitted = False

    def _launch_smart_turn(self) -> None:
        audio = b"".join(self._utterance)
        epoch = self._smart_turn_epoch

        async def run_prediction() -> tuple[int, float, int]:
            assert self._smart_turn_predict is not None
            probability, inference_ms = await asyncio.to_thread(
                self._smart_turn_predict,
                audio,
            )
            return epoch, probability, inference_ms

        self._smart_turn_task = asyncio.create_task(
            run_prediction(),
            name="smart-turn-predict",
        )

    def _poll_smart_turn(self, result: ProcessResult) -> None:
        task = self._smart_turn_task
        if task is None or not task.done():
            return
        self._smart_turn_task = None
        try:
            epoch, probability, inference_ms = task.result()
        except Exception as exc:
            self._smart_turn_failures += 1
            logger.warning("turn_taking: smart turn inference failed: %s", exc)
            if (
                self._smart_turn_failures >= _SMART_TURN_MAX_FAILURES
                and not self._smart_turn_disabled_emitted
            ):
                self._smart_turn_disabled_emitted = True
                result.add_event("smart_turn_disabled", {"error": str(exc)})
            return

        if epoch != self._smart_turn_epoch or self._state != STATE_ACTIVE:
            return

        self._smart_turn_failures = 0
        self._smart_turn_disabled_emitted = False
        config = self.config
        complete = probability >= config.smart_turn.complete_threshold
        self._smart_turn_last_probability = probability
        self._smart_turn_complete = complete
        if complete:
            self._smart_turn_incomplete_at_silence_ms = None
        else:
            self._smart_turn_incomplete_at_silence_ms = int(
                self._trailing_silence_frames * FRAME_MS
            )
        result.add_event(
            "smart_turn_decision",
            {
                "probability": round(probability, 4),
                "complete": complete,
                "inference_ms": inference_ms,
                "silence_ms": int(self._trailing_silence_frames * FRAME_MS),
            },
        )
