"""Provider-neutral lifecycle for one browser interview session."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from backend.app.planner import InterviewPlan, RuntimePlanTracker
from backend.app.realtime.bridges.base import BridgeStateError
from backend.app.realtime.interruption import (
    CaseClaim,
    CaseContradictionDecision,
    CaseContradictionEngine,
    InterruptionDecision,
    InterruptionPolicy,
    OfficerInterruptionEngine,
)
from backend.app.realtime.persistence import (
    EventWrite,
    PersistenceWrite,
    RealtimePersistenceQueue,
    SessionStart,
    TurnWrite,
)
from backend.app.realtime.protocol import (
    BrowserCommand,
    ProtocolError,
    encode_server_event,
    parse_browser_command,
)
from backend.app.realtime.turn_taking import FRAME_BYTES, ForcedInterruption, ProcessResult

logger = logging.getLogger(__name__)

_OPEN_QUESTION_PREFIXES = (
    "why ",
    "how will ",
    "how would ",
    "how do ",
    "tell me ",
    "describe ",
    "explain ",
    "what made ",
    "what will ",
    "what does ",
    "what are your plans",
)
_CLOSED_QUESTION_PREFIXES = (
    "who ",
    "when ",
    "where ",
    "which ",
    "is ",
    "are ",
    "do ",
    "does ",
    "did ",
    "can ",
    "have ",
    "has ",
    "what is ",
    "what was ",
    "how much ",
    "how many ",
)
_SPOKEN_VERDICT_RE = re.compile(
    r"\b(?:"
    r"(?:your\s+)?visa\s+(?:is\s+)?approved|"
    r"approv(?:e|ed|ing)\s+your\s+visa|"
    r"cannot\s+approve|can't\s+approve|"
    r"refus(?:e|ed|al)|"
    r"214\s*\(?b\)?"
    r")\b",
    re.IGNORECASE,
)
_TIME_BUDGET_CLOSING_GRACE_SECONDS = 30.0


def _contains_spoken_verdict(text: str) -> bool:
    return bool(_SPOKEN_VERDICT_RE.search(text))


def _reply_class_for_question(value: str) -> Literal["open", "closed"] | None:
    normalized = " ".join(value.casefold().split())
    if not normalized:
        return None
    if normalized.startswith(_OPEN_QUESTION_PREFIXES):
        return "open"
    if normalized.startswith(_CLOSED_QUESTION_PREFIXES):
        return "closed"
    return "open" if "?" in normalized else None


def _normalized_match_text(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _follow_up_branch_payload(branch: object) -> dict[str, Any]:
    return {
        "condition_id": str(getattr(branch, "condition_id", "contextual_follow_up")),
        "question": str(getattr(branch, "question", "")).strip(),
        "answer_signals": [str(value) for value in getattr(branch, "answer_signals", ())],
        "exclude_signals": [str(value) for value in getattr(branch, "exclude_signals", ())],
        "source": str(getattr(branch, "source", "planner")),
    }


def _select_follow_up_branch(
    branches: Sequence[object],
    *,
    answer: str,
    used_condition_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    """Choose a branch only when transcript signals make the condition deterministic."""

    normalized_answer = _normalized_match_text(answer)
    if not normalized_answer:
        return None
    used = used_condition_ids or set()
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for index, branch in enumerate(branches):
        payload = _follow_up_branch_payload(branch)
        if not payload["question"] or payload["condition_id"] in used:
            continue
        answer_signals = [
            _normalized_match_text(str(value)) for value in payload["answer_signals"] if str(value)
        ]
        exclude_signals = [
            _normalized_match_text(str(value)) for value in payload["exclude_signals"] if str(value)
        ]
        if any(signal and signal in normalized_answer for signal in exclude_signals):
            continue
        matches = sum(bool(signal and signal in normalized_answer) for signal in answer_signals)
        if matches:
            ranked.append((matches, -index, payload))
    if not ranked:
        return None
    return max(ranked, key=lambda item: (item[0], item[1]))[2]


def _mapping_or_attributes(value: object, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _trap_arming_failure_reasons(trap: object) -> tuple[str, ...]:
    """Defensively enforce every silent-by-default trap arming invariant at runtime."""

    reasons: list[str] = []
    if _mapping_or_attributes(trap, "armed", False) is not True:
        reasons.append("not_armed")
    evidence = _mapping_or_attributes(trap, "arming_evidence", {})
    if _mapping_or_attributes(evidence, "conflict_status") != "unresolved":
        reasons.append("conflict_not_unresolved")
    if _mapping_or_attributes(evidence, "user_seen") is not True:
        reasons.append("conflict_not_user_seen")
    if _mapping_or_attributes(evidence, "semantic_values_differ") is not True:
        reasons.append("semantic_difference_unverified")
    conflict_fingerprint = str(_mapping_or_attributes(evidence, "conflict_fingerprint", "") or "")
    if re.fullmatch(r"[0-9a-f]{64}", conflict_fingerprint) is None:
        reasons.append("conflict_fingerprint_missing")
    try:
        minimum_confidence = float(
            _mapping_or_attributes(evidence, "minimum_claim_confidence", 0.0)
        )
        configured_threshold = float(_mapping_or_attributes(evidence, "confidence_threshold", 1.0))
    except (TypeError, ValueError):
        minimum_confidence = 0.0
        configured_threshold = 1.0
    confidence_threshold = max(0.8, configured_threshold)
    if minimum_confidence < confidence_threshold:
        reasons.append("claim_confidence_below_threshold")

    claim_values = tuple(getattr(trap, "claim_values", ()))
    evidence_claim_ids = {
        str(value) for value in _mapping_or_attributes(evidence, "claim_ids", ()) if str(value)
    }
    plan_claim_ids = {
        str(getattr(claim, "claim_id", ""))
        for claim in claim_values
        if getattr(claim, "claim_id", None)
    }
    if len(evidence_claim_ids) < 2 or evidence_claim_ids != plan_claim_ids:
        reasons.append("claim_identity_evidence_mismatch")
    claim_confidences = [
        float(confidence)
        for claim in claim_values
        if (confidence := getattr(claim, "confidence", None)) is not None
    ]
    if len(claim_confidences) != len(claim_values) or any(
        confidence < confidence_threshold for confidence in claim_confidences
    ):
        reasons.append("claim_confidence_evidence_mismatch")

    semantic_values = set()
    for claim in claim_values:
        normalized_amount = getattr(claim, "normalized_amount", None)
        if normalized_amount is not None:
            semantic_values.add(("money", normalized_amount, getattr(claim, "currency", None)))
            continue
        normalized_value = getattr(claim, "normalized_value", None)
        if isinstance(normalized_value, str) and normalized_value.strip():
            semantic_values.add(
                ("text", normalized_value.strip(), getattr(claim, "currency", None))
            )
    if len(semantic_values) < 2:
        reasons.append("claim_values_not_semantically_distinct")
    return tuple(dict.fromkeys(reasons))


def _runtime_interruption_policy(config: SessionRuntimeConfig) -> InterruptionPolicy:
    plan_policy = config.plan.interruption_policy if config.plan is not None else None
    patience_ms = (
        plan_policy.patience_sec * 1_000
        if plan_policy is not None
        else int(config.persona_snapshot.get("patience_ms", 18_000))
    )
    configured_grace = int(config.persona_snapshot.get("want_grace_ms", 9_000))
    want_grace_ms = max(1_000, min(configured_grace, patience_ms))
    style = (
        plan_policy.style
        if plan_policy is not None
        else str(config.persona_snapshot.get("interruption_style", "curt re-ask"))
    )
    return InterruptionPolicy(
        patience_ms=patience_ms,
        want_grace_ms=want_grace_ms,
        style=style,
    )


@dataclass(frozen=True, slots=True)
class BrowserMessage:
    kind: Literal["text", "audio", "disconnect"]
    payload: str | bytes | None = None

    @classmethod
    def text(cls, message: str) -> BrowserMessage:
        return cls("text", message)

    @classmethod
    def audio(cls, pcm16: bytes) -> BrowserMessage:
        return cls("audio", pcm16)

    @classmethod
    def disconnect(cls) -> BrowserMessage:
        return cls("disconnect")


class BrowserTransport(Protocol):
    async def receive(self) -> BrowserMessage: ...

    async def send_text(self, message: str) -> None: ...

    async def send_bytes(self, audio: bytes) -> None: ...

    async def close(self, *, code: int = 1000, reason: str = "") -> None: ...


class ProviderBridge(Protocol):
    async def connect(self, config: object) -> None: ...

    async def begin(self, text: str) -> None: ...

    async def append_audio(self, pcm16: bytes) -> None: ...

    async def commit_turn(self, *, instruction: str | None = None) -> None: ...

    async def cancel_response(self) -> None: ...

    async def replace_response(self, instruction: str) -> None: ...

    def events(self) -> AsyncIterator[object]: ...

    async def close(self) -> None: ...


class TurnEngine(Protocol):
    state: str

    @property
    def active_speech_ms(self) -> int: ...

    async def process(self, pcm16_16k: bytes) -> ProcessResult: ...

    def force_interruption(self, request: ForcedInterruption) -> ProcessResult: ...


class AudioPipeline(Protocol):
    continuous_ambience: bool

    def process_speech(self, pcm16_mono: bytes) -> bytes: ...

    def silence_frame(self, sample_count: int) -> bytes | None: ...

    def render_pre_roll(self) -> bytes | None: ...

    def trigger_probe_transition_typing(self) -> bool: ...


class Recorder(Protocol):
    def append(
        self,
        track: str,
        pcm16: bytes,
        *,
        start_ms: int | None = None,
    ) -> object: ...

    def reference(self, track: str, *, start_ms: int, end_ms: int) -> object: ...

    async def finalize(self) -> object: ...


class SessionRepository(Protocol):
    async def create_session(self, start: SessionStart) -> object: ...

    async def mark_connected(self, session_id: str) -> object: ...

    async def append_many(self, writes: Sequence[PersistenceWrite]) -> tuple[str, ...]: ...

    async def finalize_session(
        self,
        session_id: str,
        *,
        status: str,
        end_reason: str | None = None,
        recording: object | None = None,
    ) -> object: ...


class SessionJudgmentFinalizer(Protocol):
    async def finalize(self, *, session_id: str, org_id: str, user_id: str) -> str: ...


@dataclass(frozen=True, slots=True)
class SessionRuntimeConfig:
    session_id: str
    user_id: str
    org_id: str
    provider: str
    model_snapshot: Mapping[str, Any]
    bridge_config: object
    session_kind: str = "interview"
    case_file_id: str | None = None
    case_file_version: int | None = None
    case_snapshot: Mapping[str, Any] = field(default_factory=dict)
    persona_id: str = "neutral"
    persona_version: int = 1
    persona_snapshot: Mapping[str, Any] = field(default_factory=dict)
    plan: InterviewPlan | None = None
    prompt_snapshot: Mapping[str, Any] = field(default_factory=dict)
    prompt_snapshot_sha256: str | None = None
    realism_level: str = "standard"
    hard_limit_seconds: float = 480.0
    response_start_timeout_seconds: float = 15.0
    initial_instruction: str = "BEGIN_CALL"

    def __post_init__(self) -> None:
        if not all((self.session_id, self.user_id, self.org_id, self.provider)):
            raise ValueError("session runtime identity fields must not be empty")
        if self.hard_limit_seconds <= 0 or self.hard_limit_seconds > 480:
            raise ValueError("interview hard limit must be between zero and 480 seconds")
        if self.response_start_timeout_seconds <= 0:
            raise ValueError("response start timeout must be greater than zero seconds")
        if (self.case_file_id is None) != (self.case_file_version is None):
            raise ValueError("session case-file ID and version must be supplied together")
        if not self.persona_id or self.persona_version <= 0:
            raise ValueError("session persona ID and version are required")
        if self.prompt_snapshot_sha256 is not None and len(self.prompt_snapshot_sha256) != 64:
            raise ValueError("session prompt snapshot hash must contain 64 characters")
        if self.plan is not None:
            if self.case_file_id != self.plan.case_file_id:
                raise ValueError("runtime case file does not match the interview plan")
            if self.case_file_version != self.plan.case_file_version:
                raise ValueError("runtime case version does not match the interview plan")
            if self.persona_id != self.plan.persona_id:
                raise ValueError("runtime persona does not match the interview plan")


@dataclass(slots=True)
class AssistantPlaybackState:
    """Shared state used by the runtime and local barge-in detector."""

    speaking: bool = False


@dataclass(slots=True)
class _PendingUserTurn:
    commit_sequence: int
    turn_sequence: int
    start_ms: int
    end_ms: int
    interrupted: bool
    transcript: str = ""
    audio_byte_start: int | None = None
    audio_byte_end: int | None = None
    plan_probe_area: str | None = None
    planned_question: str | None = None
    actual_officer_question: str | None = None
    officer_turn_sequence: int | None = None
    trap_phases: tuple[tuple[str, Literal["setup", "probe"]], ...] = ()
    provider_turn_id: str | None = None
    provider_committed: bool = False
    transcript_final: bool = False
    contradiction_challenge: dict[str, Any] | None = None
    contradiction_challenge_reply_to: str | None = None
    officer_interruption: dict[str, Any] | None = None
    follow_up_trigger: _ContextualFollowUp | None = None
    follow_up_answer: _ContextualFollowUp | None = None


@dataclass(slots=True)
class _OfficerResponseState:
    key: str
    response_id: str | None
    start_ms: int
    turn_sequence: int
    transcript: str = ""
    audio_announced: bool = False
    cancelled: bool = False
    cancelled_by_barge_in: bool = False
    cancelled_by_runtime_override: bool = False
    commit_sequence: int | None = None
    instruction: str | None = None
    closing: bool = False
    opener: bool = False
    provisional: bool = False
    deferred_done_payload: dict[str, Any] | None = None
    audio_start_ms: int | None = None
    audio_end_ms: int | None = None
    audio_byte_start: int | None = None
    audio_byte_end: int | None = None


@dataclass(slots=True)
class _ResponseExpectation:
    commit_sequence: int
    instruction: str | None
    closing: bool
    provider_turn_committed: bool = False
    provider_turn_id: str | None = None
    created_at_monotonic: float = field(default_factory=time.monotonic)


@dataclass(frozen=True, slots=True)
class _InterruptionReaskContext:
    plan_probe_area: str
    planned_question: str
    required_want: str | None
    trap_phases: tuple[tuple[str, Literal["setup", "probe"]], ...]
    contradiction_challenge_id: str | None
    follow_up: _ContextualFollowUp | None


@dataclass(slots=True)
class _ContextualFollowUp:
    probe_area: str
    original_planned_question: str
    original_officer_question: str
    answer_excerpt: str
    candidate_branches: tuple[dict[str, Any], ...]
    selection_mode: Literal["runtime_signal_match", "officer_model"]
    selected_condition_id: str | None = None
    selected_question: str | None = None
    selected_source: str | None = None
    trigger_answer_turn_sequence: int | None = None
    trigger_question_turn_sequence: int | None = None
    follow_up_officer_turn_sequence: int | None = None
    actual_follow_up_question: str | None = None
    delivered_event_recorded: bool = False


@dataclass(frozen=True, slots=True)
class _AudioSpanView:
    start_ms: int
    end_ms: int
    wav_byte_start: int
    wav_byte_end: int


@dataclass(frozen=True, slots=True)
class _EndState:
    reason: str
    status: Literal["completed", "partial", "failed"]

    @property
    def partial(self) -> bool:
        return self.status != "completed"


class _TransportDisconnected(ConnectionError):
    """A browser transport send failed because the peer is no longer available."""


class RealtimeSessionRuntime:
    """Coordinate browser, local turns, provider events, effects, and storage."""

    def __init__(
        self,
        *,
        config: SessionRuntimeConfig,
        transport: BrowserTransport,
        bridge: ProviderBridge,
        turn_engine: TurnEngine,
        audio_pipeline: AudioPipeline,
        repository: SessionRepository,
        recorder: Recorder,
        interruption_engine: OfficerInterruptionEngine | None = None,
        playback_state: AssistantPlaybackState | None = None,
        judgment_finalizer: SessionJudgmentFinalizer | None = None,
    ) -> None:
        self.config = config
        self.transport = transport
        self.bridge = bridge
        self.turn_engine = turn_engine
        self.audio_pipeline = audio_pipeline
        self.repository = repository
        self.recorder = recorder
        self.judgment_finalizer = judgment_finalizer
        self.interruption_engine = interruption_engine or OfficerInterruptionEngine(
            _runtime_interruption_policy(config)
        )
        self.case_contradiction_engine = CaseContradictionEngine()
        self._plan_tracker = RuntimePlanTracker(config.plan) if config.plan is not None else None
        self._opening_answer_pending = self._plan_tracker is not None
        self._current_answer_is_opening = False
        self._active_plan_area: str | None = None
        self._active_plan_question: str | None = None
        self._active_officer_question: str | None = None
        self._current_required_want: str | None = None
        self._current_trap_phases: tuple[tuple[str, Literal["setup", "probe"]], ...] = ()
        self._current_follow_up: _ContextualFollowUp | None = None
        self._expected_follow_up_answer: _ContextualFollowUp | None = None
        self._pending_follow_up_request: _ContextualFollowUp | None = None
        self._follow_up_counts: dict[str, int] = {}
        self._used_follow_up_condition_ids: dict[str, set[str]] = {}
        self._trap_setup_assigned: set[str] = set()
        self._trap_probe_assigned: set[str] = set()
        self._suppressed_trap_ids: set[str] = set()
        self._challenged_trap_ids: set[str] = set()
        self._queued_trap_questions: deque[tuple[str, Literal["setup", "probe"]]] = deque()
        self._expected_trap_answer: tuple[str, Literal["setup", "probe"]] | None = None
        self._expected_contradiction_answer: str | None = None
        self._current_contradiction_challenge_id: str | None = None
        self._expected_interruption_reask: _InterruptionReaskContext | None = None
        self.playback_state = playback_state or AssistantPlaybackState()

        self._started_at = 0.0
        self._persistence: RealtimePersistenceQueue | None = None
        self._event_sequence = 0
        self._turn_sequence = 0
        self._mic_accepted = False
        self._muted = False
        self._greeting_complete = False
        self._opener_response_key: str | None = None
        self._opener_retry_count = 0
        self._awaiting_officer_response = False
        self._awaiting_response: _ResponseExpectation | None = None
        self._response_retry_counts: dict[int, int] = {}
        self._commit_sequence = 0
        self._closing_response_expected = False
        self._closing_response_key: str | None = None
        self._closing_response_completed = False
        self._time_budget_exhausted = False
        self._time_budget_closing_requested = False
        self._current_user_transcript = ""
        self._current_user_start_ms: int | None = None
        self._current_user_end_ms: int | None = None
        self._current_user_interrupted = False
        self._current_user_audio_start_ms: int | None = None
        self._current_user_audio_end_ms: int | None = None
        self._current_user_audio_byte_start: int | None = None
        self._current_user_audio_byte_end: int | None = None
        self._pending_user_turns: deque[_PendingUserTurn] = deque()
        self._last_sealed_user_turn: _PendingUserTurn | None = None
        self._last_officer_text = ""
        self._response_sequence = 0
        self._active_response_key: str | None = None
        self._responses: dict[str, _OfficerResponseState] = {}
        self._pending_response_starts: deque[str] = deque()
        self._cancelled_response_keys: set[str] = set()
        self._finished_response_keys: set[str] = set()
        self._recording_next_ms = {"caller": 0, "officer": 0}
        self._recent_processed_caller_spans: deque[object] = deque()
        self._browser_playback_until = 0.0
        self._playback_state_changed = asyncio.Event()
        self._connection_quality: str | None = None
        self._send_lock = asyncio.Lock()
        self._transport_disconnected = False

    @property
    def assistant_speaking(self) -> bool:
        return self.playback_state.speaking

    async def run(self) -> None:
        ready = await self._wait_for_client_ready()
        self._muted = bool(ready.payload.get("muted", False))
        self._started_at = time.monotonic()

        await self.repository.create_session(
            SessionStart(
                id=self.config.session_id,
                user_id=self.config.user_id,
                provider=self.config.provider,
                session_kind=self.config.session_kind,
                model_snapshot=self.config.model_snapshot,
                case_file_id=self.config.case_file_id,
                case_file_version=self.config.case_file_version,
                case_snapshot=self.config.case_snapshot,
                persona_id=self.config.persona_id,
                persona_version=self.config.persona_version,
                persona_snapshot=self.config.persona_snapshot,
                plan_id=self.config.plan.plan_id if self.config.plan is not None else None,
                plan_schema_version=(
                    self.config.plan.schema_version if self.config.plan is not None else None
                ),
                plan_snapshot=(
                    self.config.plan.model_dump(mode="json") if self.config.plan is not None else {}
                ),
                prompt_snapshot=self.config.prompt_snapshot,
                prompt_snapshot_sha256=self.config.prompt_snapshot_sha256,
                realism_level=self.config.realism_level,
                metadata={"org_id": self.config.org_id},
            )
        )

        end_state = _EndState("runtime_failed", "failed")
        manifest: object | None = None
        try:
            await self.bridge.connect(self.config.bridge_config)
            await self.repository.mark_connected(self.config.session_id)
            async with RealtimePersistenceQueue(self.repository) as persistence:
                self._persistence = persistence
                self._record_event("bridge_connected", source=self.config.provider)
                self._record_event(
                    "config_snapshot",
                    source="runtime",
                    payload={
                        "provider": self.config.provider,
                        "model_snapshot": self.config.model_snapshot,
                        "case_file_id": self.config.case_file_id,
                        "case_file_version": self.config.case_file_version,
                        "persona_id": self.config.persona_id,
                        "persona_version": self.config.persona_version,
                        "plan_id": (
                            self.config.plan.plan_id if self.config.plan is not None else None
                        ),
                        "plan_schema_version": (
                            self.config.plan.schema_version
                            if self.config.plan is not None
                            else None
                        ),
                        "realism_level": self.config.realism_level,
                        "hard_limit_seconds": self.config.hard_limit_seconds,
                        "response_start_timeout_seconds": (
                            self.config.response_start_timeout_seconds
                        ),
                    },
                )
                if self.config.plan is not None:
                    self._record_event(
                        "plan_loaded",
                        source="plan",
                        payload={
                            "plan_id": self.config.plan.plan_id,
                            "case_file_id": self.config.plan.case_file_id,
                            "case_file_version": self.config.plan.case_file_version,
                            "persona_id": self.config.persona_id,
                            "persona_version": self.config.persona_version,
                            "probe_areas": [area.area for area in self.config.plan.probe_areas],
                            "trap_ids": [trap.id for trap in self.config.plan.traps],
                        },
                    )
                await self._send_event("session_ready", session_id=self.config.session_id)
                await self._send_pre_roll()
                await self.bridge.begin(self.config.initial_instruction)
                end_state = await self._run_live_loops()
        except Exception as exc:
            self._record_event_if_available(
                "runtime_failure",
                source="runtime",
                payload={"error": type(exc).__name__, "detail": str(exc)},
            )
            end_state = _EndState("runtime_failure", "failed")
            if not self._transport_disconnected:
                with contextlib.suppress(Exception):
                    await self._send_event(
                        "error",
                        code="runtime_failure",
                        message="The interview session could not continue.",
                        fatal=True,
                    )
        finally:
            with contextlib.suppress(Exception):
                await self.bridge.close()
            manifest = None
            try:
                manifest = await self.recorder.finalize()
            except Exception:
                end_state = _EndState("recording_finalize_failed", "failed")
            await self.repository.finalize_session(
                self.config.session_id,
                status=end_state.status,
                end_reason=end_state.reason,
                recording=manifest,
            )
            report_path: str | None = None
            if self.judgment_finalizer is not None and end_state.status in {
                "completed",
                "partial",
            }:
                try:
                    report_path = await self.judgment_finalizer.finalize(
                        session_id=self.config.session_id,
                        org_id=self.config.org_id,
                        user_id=self.config.user_id,
                    )
                except Exception:
                    logger.exception(
                        "Judgment finalization failed session_id=%s",
                        self.config.session_id,
                    )
            if not self._transport_disconnected:
                with contextlib.suppress(Exception):
                    payload: dict[str, Any] = {
                        "session_id": self.config.session_id,
                        "partial": end_state.partial,
                        "reason": end_state.reason,
                    }
                    if report_path is not None:
                        payload["report_path"] = report_path
                    await self._send_event("session_ended", **payload)
                with contextlib.suppress(Exception):
                    await self.transport.close(code=1000, reason="session ended")

    async def _wait_for_client_ready(self) -> BrowserCommand:
        async with asyncio.timeout(15):
            while True:
                message = await self.transport.receive()
                if message.kind == "disconnect":
                    self._transport_disconnected = True
                    raise ConnectionError("browser disconnected before client_ready")
                if message.kind != "text" or not isinstance(message.payload, str):
                    continue
                command = parse_browser_command(message.payload)
                if command.type != "client_ready":
                    continue
                self._validate_client_ready(command)
                return command

    def _validate_client_ready(self, command: BrowserCommand) -> None:
        payload = command.payload
        if payload.get("session_id") != self.config.session_id:
            raise ProtocolError("client_ready session_id does not match the URL")
        audio = payload.get("input_audio")
        expected = {
            "encoding": "pcm_s16le",
            "sample_rate_hz": 16_000,
            "channels": 1,
        }
        if audio != expected:
            raise ProtocolError("client_ready must declare mono PCM16 audio at 16 kHz")

    async def _send_pre_roll(self) -> None:
        pre_roll = self.audio_pipeline.render_pre_roll()
        if not pre_roll:
            return
        await self._send_event("pre_roll_start")
        await self._send_audience_audio(pre_roll)
        await self._send_event("pre_roll_end")

    async def _run_live_loops(self) -> _EndState:
        tasks = {
            asyncio.create_task(self._browser_loop(), name="browser-input"),
            asyncio.create_task(self._bridge_loop(), name="provider-output"),
            asyncio.create_task(self._hard_limit(), name="session-hard-limit"),
            asyncio.create_task(self._response_watchdog(), name="response-watchdog"),
        }
        if self.audio_pipeline.continuous_ambience:
            tasks.add(asyncio.create_task(self._ambience_loop(), name="ambience-output"))

        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        done_tasks = tuple(done)
        outcomes = await asyncio.gather(*done_tasks, return_exceptions=True)
        await asyncio.gather(*pending, return_exceptions=True)

        terminal: list[tuple[asyncio.Task[object], _EndState]] = []
        transport_disconnected = False
        failures: list[tuple[asyncio.Task[object], BaseException]] = []
        for task, outcome in zip(done_tasks, outcomes, strict=True):
            if isinstance(outcome, _EndState):
                terminal.append((task, outcome))
            elif isinstance(outcome, _TransportDisconnected):
                transport_disconnected = True
            elif isinstance(outcome, asyncio.CancelledError):
                continue
            elif isinstance(outcome, BaseException):
                failures.append((task, outcome))

        if terminal:
            priority = {
                "browser-input": 0,
                "session-hard-limit": 1,
                "provider-output": 2,
                "response-watchdog": 3,
                "ambience-output": 4,
            }
            terminal.sort(key=lambda item: priority.get(item[0].get_name(), 99))
            result = terminal[0][1]
        elif transport_disconnected:
            result = _EndState("connection_lost", "partial")
        elif failures:
            result = _EndState("runtime_loop_error", "failed")
        else:
            result = _EndState("runtime_stopped", "partial")

        for task, exc in failures:
            logger.error(
                "Realtime session loop failed session_id=%s task=%s",
                self.config.session_id,
                task.get_name(),
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            self._record_event(
                "runtime_loop_failure",
                source="runtime",
                payload={
                    "task": task.get_name(),
                    "error": type(exc).__name__,
                    "detail": str(exc)[:500],
                },
            )
        if self._pending_user_turns:
            self._finalize_pending_user_turns()
        return result

    async def _browser_loop(self) -> _EndState:
        while True:
            message = await self.transport.receive()
            if message.kind == "disconnect":
                self._transport_disconnected = True
                return _EndState("connection_lost", "partial")
            if message.kind == "audio" and isinstance(message.payload, bytes):
                await self._handle_browser_audio(message.payload)
                continue
            if message.kind != "text" or not isinstance(message.payload, str):
                continue
            command = parse_browser_command(message.payload)
            if command.type == "set_muted":
                self._muted = bool(command.payload.get("muted", False))
            elif command.type == "ping":
                await self._handle_ping(command)
            elif command.type == "end_interview":
                reason = str(command.payload.get("reason") or "user_requested")
                status: Literal["completed", "partial"] = (
                    "completed" if reason == "officer_completed" else "partial"
                )
                return _EndState(reason, status)

    async def _handle_ping(self, command: BrowserCommand) -> None:
        round_trip_ms = self._round_trip_ms(command.payload)
        await self._send_event("pong", nonce=command.payload.get("nonce"))

        quality = self._quality_for_round_trip(round_trip_ms)
        if quality == self._connection_quality:
            return
        self._connection_quality = quality
        payload: dict[str, Any] = {"quality": quality}
        if round_trip_ms is not None:
            payload["round_trip_ms"] = round_trip_ms
        self._record_event("connection_quality", source="browser", payload=payload)
        await self._send_event("connection_quality", **payload)

    async def _bridge_loop(self) -> _EndState:
        async for event in self.bridge.events():
            await self._handle_bridge_event(event)
            if self._closing_response_completed and not self._pending_user_turns:
                reason = (
                    "time_budget_completed" if self._time_budget_exhausted else "officer_completed"
                )
                return _EndState(reason, "completed")
        if self._pending_user_turns:
            self._finalize_pending_user_turns()
        return _EndState("provider_closed", "partial")

    async def _hard_limit(self) -> _EndState:
        await asyncio.sleep(self.config.hard_limit_seconds)
        if self._plan_tracker is None:
            return _EndState("wall_clock_cap", "completed")

        self._time_budget_exhausted = True
        self._record_event(
            "time_budget_exhausted",
            source="runtime",
            payload={"time_budget_seconds": self.config.hard_limit_seconds},
        )
        await self._request_time_budget_closing()
        await asyncio.sleep(_TIME_BUDGET_CLOSING_GRACE_SECONDS)
        if self._closing_response_completed:
            if self._pending_user_turns:
                self._record_event(
                    "time_budget_live_transcript_drain_timeout",
                    source="runtime",
                    payload={"pending_turn_count": len(self._pending_user_turns)},
                )
                self._finalize_pending_user_turns()
            return _EndState("time_budget_completed", "completed")
        return _EndState("wall_clock_cap_closing_timeout", "failed")

    async def _request_time_budget_closing(self) -> bool:
        if (
            not self._time_budget_exhausted
            or self._plan_tracker is None
            or self._closing_response_expected
            or self._closing_response_completed
            or self._current_user_start_ms is not None
        ):
            return False

        response = self._active_response()
        if response is not None:
            replacement_ready = getattr(self.bridge, "response_replacement_ready", True)
            if response.opener or replacement_ready is not True:
                return False
            instruction = self._closing_instruction()
            response.cancelled = True
            response.cancelled_by_runtime_override = True
            self._cancelled_response_keys.add(response.key)
            with contextlib.suppress(ValueError):
                self._pending_response_starts.remove(response.key)
            if response.audio_announced:
                await self._send_event(
                    "assistant_audio_clear",
                    reason="time_budget_closing",
                    fade_ms=35,
                )
            response.audio_announced = False
            self._active_response_key = None
            self.playback_state.speaking = False
            self._browser_playback_until = time.monotonic()
            self._playback_state_changed.set()
            self._commit_sequence += 1
            expectation = _ResponseExpectation(
                commit_sequence=self._commit_sequence,
                instruction=instruction,
                closing=True,
                provider_turn_committed=True,
            )
            self._awaiting_response = expectation
            self._awaiting_officer_response = True
            try:
                await self.bridge.replace_response(instruction)
            except BaseException:
                if self._awaiting_response is expectation:
                    self._awaiting_response = None
                    self._awaiting_officer_response = False
                raise
            return True

        if self._awaiting_response is not None or self.playback_state.speaking:
            return False

        self._commit_sequence += 1
        instruction = self._closing_instruction()
        expectation = _ResponseExpectation(
            commit_sequence=self._commit_sequence,
            instruction=instruction,
            closing=True,
            provider_turn_committed=True,
        )
        self._awaiting_response = expectation
        self._awaiting_officer_response = True
        try:
            await self.bridge.begin(instruction)
        except BaseException:
            if self._awaiting_response is expectation:
                self._awaiting_response = None
                self._awaiting_officer_response = False
            raise
        return True

    async def _response_watchdog(self) -> None:
        poll_interval_seconds = min(0.25, self.config.response_start_timeout_seconds)
        while True:
            await asyncio.sleep(poll_interval_seconds)
            expectation = self._awaiting_response
            if expectation is None:
                continue
            if (
                time.monotonic() - expectation.created_at_monotonic
                < self.config.response_start_timeout_seconds
            ):
                continue
            if self._response_start_is_active_or_provisional():
                continue

            retry_count = self._response_retry_counts.get(expectation.commit_sequence, 0)
            self._record_event(
                "response_start_timeout",
                source="runtime",
                payload={
                    "commit_sequence": expectation.commit_sequence,
                    "retry_count": retry_count,
                    "timeout_seconds": self.config.response_start_timeout_seconds,
                    "provider_turn_committed": expectation.provider_turn_committed,
                    "closing": expectation.closing,
                },
            )
            await self._retry_response(
                commit_sequence=expectation.commit_sequence,
                instruction=expectation.instruction,
                closing=expectation.closing,
            )

    def _response_start_is_active_or_provisional(self) -> bool:
        active = self._active_response()
        if active is not None and not active.cancelled:
            return True
        return any(
            response is not None and response.provisional and not response.cancelled
            for response_key in self._pending_response_starts
            if (response := self._responses.get(response_key)) is not None
        )

    async def _ambience_loop(self) -> None:
        frame_samples = 480
        while True:
            if not self.playback_state.speaking:
                ambience = self.audio_pipeline.silence_frame(frame_samples)
                if ambience:
                    await self._send_audience_audio(ambience)
            await asyncio.sleep(frame_samples / 24_000)

    async def _handle_browser_audio(self, pcm16: bytes) -> None:
        if not self._mic_accepted or self._muted or self._closing_response_completed:
            return
        if (
            self._awaiting_officer_response
            and getattr(self.turn_engine, "state", None) != "draining"
            and not self.playback_state.speaking
        ):
            self._append_recording("caller", pcm16)
            return
        audio_chunks = (
            (pcm16,)
            if not pcm16
            else tuple(
                pcm16[offset : offset + FRAME_BYTES] for offset in range(0, len(pcm16), FRAME_BYTES)
            )
        )
        processed_bytes = 0
        for audio_chunk in audio_chunks:
            caller_span = self._append_recording("caller", audio_chunk)
            self._recent_processed_caller_spans.append(caller_span)
            processed_bytes += len(audio_chunk)
            result = await self.turn_engine.process(audio_chunk)
            committed = await self._consume_turn_result(result, caller_span=caller_span)
            response_gate_closed = (
                self._awaiting_officer_response
                and getattr(self.turn_engine, "state", None) != "draining"
            )
            if committed or response_gate_closed:
                remaining_audio = pcm16[processed_bytes:]
                if remaining_audio:
                    self._append_recording("caller", remaining_audio)
                return

        decision = self.interruption_engine.evaluate(
            active_speech_ms=self.turn_engine.active_speech_ms,
            transcript=self._current_user_transcript,
        )
        if decision is None:
            return
        self._current_user_interrupted = True
        transcript_available_at_trigger = bool(self._current_user_transcript.strip())
        live_payload = {
            **decision.event_payload(),
            "transcript_available_at_trigger": transcript_available_at_trigger,
        }
        await self._send_event("officer_interruption", **live_payload)
        forced = self.turn_engine.force_interruption(
            ForcedInterruption(
                reason=decision.reason,
                context=decision.event_payload(),
            )
        )
        await self._consume_turn_result(
            forced,
            forced_instruction=decision.instruction,
            forced_decision=decision,
        )
        payload = {
            **decision.event_payload(),
            "transcript_available_at_trigger": transcript_available_at_trigger,
        }
        pending = self._last_sealed_user_turn
        if pending is not None and pending.interrupted:
            payload.update(
                {
                    "plan_id": (
                        self._plan_tracker.plan.plan_id if self._plan_tracker is not None else None
                    ),
                    "case_file_id": self.config.case_file_id,
                    "case_file_version": self.config.case_file_version,
                    "probe_area": pending.plan_probe_area,
                    "planned_question": pending.planned_question,
                    "officer_turn_sequence": pending.officer_turn_sequence,
                    "user_turn_sequence": pending.turn_sequence,
                }
            )
        self._record_event("officer_interruption", source="runtime", payload=payload)
        assert self._persistence is not None
        await self._persistence.flush()

    async def _consume_turn_result(
        self,
        result: ProcessResult,
        *,
        forced_instruction: str | None = None,
        forced_decision: InterruptionDecision | None = None,
        caller_span: object | None = None,
    ) -> bool:
        committed = False
        if caller_span is not None and self._current_user_start_ms is not None:
            self._capture_user_audio_span(caller_span)
        for kind, item in result.items:
            if kind == "audio":
                await self.bridge.append_audio(item)
                continue
            if item.kind == "speech_start":
                self._current_user_start_ms = max(
                    0,
                    self._elapsed_ms()
                    - int(item.payload.get("onset_ms", 0))
                    - int(item.payload.get("prefix_ms", 0)),
                )
                self._current_user_transcript = ""
                self._current_user_interrupted = False
                self._current_user_audio_start_ms = None
                self._current_user_audio_end_ms = None
                self._current_user_audio_byte_start = None
                self._current_user_audio_byte_end = None
                self._current_answer_is_opening = self._opening_answer_pending
                self._active_plan_area = None
                self._active_plan_question = None
                self._active_officer_question = self._officer_question_context() or None
                self._current_required_want = None
                self._current_trap_phases = ()
                self._current_contradiction_challenge_id = None
                self._current_follow_up = None
                if (
                    self._plan_tracker is not None
                    and not self._current_answer_is_opening
                    and not self._plan_tracker.is_complete
                ):
                    self._active_plan_area = self._plan_tracker.current_probe.area
                    if self._expected_interruption_reask is not None:
                        reask = self._expected_interruption_reask
                        self._expected_interruption_reask = None
                        self._active_plan_area = reask.plan_probe_area
                        self._active_plan_question = reask.planned_question
                        self._current_required_want = reask.required_want
                        self._current_trap_phases = reask.trap_phases
                        self._current_contradiction_challenge_id = reask.contradiction_challenge_id
                        self._current_follow_up = reask.follow_up
                    elif self._expected_follow_up_answer is not None:
                        follow_up = self._expected_follow_up_answer
                        self._expected_follow_up_answer = None
                        self._current_follow_up = follow_up
                        self._active_plan_area = follow_up.probe_area
                        self._active_plan_question = (
                            follow_up.selected_question or "contextual follow-up"
                        )
                        self._current_required_want = (
                            self._plan_tracker.current_wants[0]
                            if self._plan_tracker.current_wants
                            else None
                        )
                        follow_up.follow_up_officer_turn_sequence = self._turn_sequence
                        follow_up.actual_follow_up_question = self._active_officer_question
                        self._record_contextual_follow_up_delivered_if_ready(follow_up)
                    elif self._expected_contradiction_answer is not None:
                        self._current_contradiction_challenge_id = (
                            self._expected_contradiction_answer
                        )
                        self._expected_contradiction_answer = None
                        self._active_plan_question = (
                            self._officer_question_context() or "case-file contradiction challenge"
                        )
                    elif self._expected_trap_answer is None:
                        self._active_plan_question = self._plan_tracker.mark_question_asked()
                        if self._plan_tracker.current_wants:
                            self._current_required_want = self._plan_tracker.current_wants[0]
                    else:
                        trap_id, phase = self._expected_trap_answer
                        self._expected_trap_answer = None
                        self._current_trap_phases = ((trap_id, phase),)
                        trap_directive = self._trap_directive(trap_id, phase=phase)
                        next_question = self._plan_tracker.next_planned_question
                        if (
                            phase == "setup"
                            and next_question is not None
                            and self._trap_setup_replaces_question(
                                trap_directive,
                                next_question,
                            )
                        ):
                            self._plan_tracker.mark_question_asked()
                            if self._plan_tracker.current_wants:
                                self._current_required_want = self._plan_tracker.current_wants[0]
                        else:
                            self._plan_tracker.mark_question_asked(trap_directive)
                        self._active_plan_question = trap_directive
                    self._record_event(
                        "plan_question_context",
                        source="plan",
                        payload={
                            "plan_id": self._plan_tracker.plan.plan_id,
                            "probe_area": self._active_plan_area,
                            "planned_question": self._active_plan_question,
                            "officer_question": self._active_officer_question,
                            "wants": list(self._plan_tracker.current_wants),
                            "trap_phases": [
                                {"trap_id": trap_id, "phase": phase}
                                for trap_id, phase in self._current_trap_phases
                            ],
                            "contradiction_challenge_reply_to": (
                                self._current_contradiction_challenge_id
                            ),
                        },
                    )
                if self._active_officer_question:
                    self._record_event(
                        "officer_question_observed",
                        source="runtime",
                        payload={
                            "plan_id": (
                                self._plan_tracker.plan.plan_id
                                if self._plan_tracker is not None
                                else None
                            ),
                            "probe_area": self._active_plan_area,
                            "question_turn_sequence": self._turn_sequence,
                            "planned_question": self._active_plan_question,
                            "actual_officer_question": self._active_officer_question,
                            "question_kind": (
                                "opening"
                                if self._current_answer_is_opening
                                else (
                                    "contextual_follow_up"
                                    if self._current_follow_up is not None
                                    else ("trap" if self._current_trap_phases else "planned_probe")
                                )
                            ),
                        },
                    )
                if caller_span is not None:
                    self._capture_user_prefix_spans(
                        int(item.payload.get("prefix_ms", 0)) + int(item.payload.get("onset_ms", 0))
                    )
                    self._capture_user_audio_span(caller_span)
                self.interruption_engine.begin_turn(
                    question_context=self._officer_question_context() or "current question",
                    required_want=self._current_required_want,
                    allow_transcriptless_want=not bool(self._current_trap_phases),
                )
                self._record_event("vad_speech_start", source="turn_engine", payload=item.payload)
                await self._send_event("vad_state", active=True)
                if item.payload.get("while_assistant_speaking"):
                    deferred_done_payload: dict[str, Any] | None = None
                    response = self._active_response()
                    if response is not None:
                        expectation = self._awaiting_response
                        if response.provisional and expectation is not None:
                            self._bind_response_to_expectation(response, expectation)
                        response.cancelled = True
                        response.cancelled_by_barge_in = True
                        response.audio_announced = False
                        self._cancelled_response_keys.add(response.key)
                        if self._closing_response_key == response.key:
                            self._closing_response_key = None
                        deferred_done_payload = response.deferred_done_payload
                        response.deferred_done_payload = None
                    self.playback_state.speaking = False
                    self._browser_playback_until = time.monotonic()
                    self._playback_state_changed.set()
                    if deferred_done_payload is not None:
                        await self._handle_response_done(deferred_done_payload)
                    self._record_event("barge_in", source="turn_engine", payload=item.payload)
                    await self._send_event("assistant_audio_clear", reason="barge_in", fade_ms=35)
                    await self._send_event("barge_in", reason="user_speech")
                    await self.bridge.cancel_response()
            elif item.kind == "speech_end":
                self._current_user_end_ms = self._elapsed_ms()
                self._record_event("vad_speech_end", source="turn_engine", payload=item.payload)
                if (
                    forced_instruction is not None
                    and not self._current_answer_is_opening
                    and self._active_plan_area is not None
                    and self._active_plan_question is not None
                ):
                    self._expected_interruption_reask = _InterruptionReaskContext(
                        plan_probe_area=self._active_plan_area,
                        planned_question=self._active_plan_question,
                        required_want=self._current_required_want,
                        trap_phases=self._current_trap_phases,
                        contradiction_challenge_id=(self._current_contradiction_challenge_id),
                        follow_up=self._current_follow_up,
                    )
                plan_instruction = (
                    None if forced_instruction is not None else self._plan_instruction_after_turn()
                )
                contradiction_instruction = self._conditional_case_contradiction_instruction(
                    fallback_instruction=plan_instruction,
                )
                response_instruction = (
                    forced_instruction or contradiction_instruction or plan_instruction
                )
                if self._current_answer_is_opening and forced_instruction is None:
                    self._opening_answer_pending = False
                self._commit_sequence += 1
                commit_sequence = self._commit_sequence
                officer_turn_sequence = (
                    self._turn_sequence if self._active_officer_question is not None else None
                )
                self._seal_user_turn(
                    commit_sequence=commit_sequence,
                    turn_sequence=self._reserve_turn_sequence(),
                    officer_turn_sequence=officer_turn_sequence,
                )
                pending = self._last_sealed_user_turn
                if (
                    self._pending_follow_up_request is not None
                    and pending is not None
                    and pending.commit_sequence == commit_sequence
                ):
                    follow_up = self._pending_follow_up_request
                    self._pending_follow_up_request = None
                    follow_up.trigger_answer_turn_sequence = pending.turn_sequence
                    follow_up.trigger_question_turn_sequence = pending.officer_turn_sequence
                    pending.follow_up_trigger = follow_up
                    self._record_event(
                        "contextual_follow_up_requested",
                        source="runtime",
                        payload=self._contextual_follow_up_payload(follow_up),
                    )
                if (
                    forced_decision is not None
                    and pending is not None
                    and pending.commit_sequence == commit_sequence
                ):
                    pending.officer_interruption = forced_decision.event_payload()
                self._awaiting_officer_response = True
                expectation = _ResponseExpectation(
                    commit_sequence=commit_sequence,
                    instruction=response_instruction,
                    closing=self._closing_response_expected,
                )
                self._awaiting_response = expectation
                try:
                    await self.bridge.commit_turn(instruction=response_instruction)
                except BaseException:
                    if self._awaiting_response is expectation:
                        self._awaiting_response = None
                        self._awaiting_officer_response = False
                    raise
                await self._send_event("vad_state", active=False)
                await self._send_event("turn_committed", reason=item.payload.get("reason"))
                committed = True
                return True
            else:
                self._record_event(item.kind, source="turn_engine", payload=item.payload)
        return committed

    def _plan_instruction_after_turn(self) -> str | None:
        tracker = self._plan_tracker
        if tracker is None:
            return None
        if self._time_budget_exhausted:
            return self._closing_instruction()
        if self._current_answer_is_opening:
            if tracker.is_complete:
                return None
            self._record_probe_transition("opening", tracker.current_probe.area)
            return self._instruction_for_current_probe(include_trap_setup=True)
        if self._current_contradiction_challenge_id is not None:
            return self._instruction_for_current_probe()
        if self._current_trap_phases:
            if self._queued_trap_questions:
                return self._instruction_for_next_trap_question()
            if tracker.next_planned_question is not None:
                return self._instruction_for_current_probe()
        if tracker.is_complete:
            return self._closing_instruction()
        if self._active_plan_question is None:
            return None
        area = tracker.current_probe.area
        if self._current_follow_up is not None:
            self._follow_up_counts[area] = self._follow_up_counts.get(area, 0) + 1
            condition_id = self._current_follow_up.selected_condition_id
            if condition_id:
                self._used_follow_up_condition_ids.setdefault(area, set()).add(condition_id)
            if self._follow_up_counts[area] < self._follow_up_target():
                return self._instruction_for_contextual_follow_up()
        elif (
            not self._current_trap_phases
            and self._follow_up_counts.get(area, 0) < self._follow_up_target()
        ):
            return self._instruction_for_contextual_follow_up()
        if tracker.next_planned_question is not None:
            return self._instruction_for_current_probe()
        if tracker.current_probe == tracker.plan.probe_areas[-1]:
            self._queue_trap_questions("probe")
            if self._queued_trap_questions:
                return self._instruction_for_next_trap_question()
        transition = tracker.advance_probe()
        if transition.current_area is None:
            self._record_event(
                "plan_completed",
                source="plan",
                payload={
                    "plan_id": tracker.plan.plan_id,
                    "previous_area": transition.previous_area,
                },
            )
            return self._closing_instruction()
        self._record_probe_transition(transition.previous_area, transition.current_area)
        return self._instruction_for_current_probe()

    def _closing_instruction(self) -> str:
        assert self._plan_tracker is not None
        self._closing_response_expected = True
        self._closing_response_completed = False
        self._mic_accepted = False
        if self._time_budget_exhausted and not self._time_budget_closing_requested:
            self._time_budget_closing_requested = True
            self._record_event(
                "time_budget_closing_requested",
                source="runtime",
                payload={"plan_id": self._plan_tracker.plan.plan_id},
            )
        completion_reason = (
            "The interview time budget is complete."
            if self._time_budget_exhausted
            else "The persisted interview plan is complete."
        )
        return (
            f"{completion_reason} Choose and announce exactly one "
            "simulated verdict in character: either 'Your visa is approved.' or "
            "'I cannot approve your visa under section 214(b).' Never announce both. "
            "Do not merely thank the applicant or say the interview is complete. Ignore any "
            "conflicting plan text that omits or prohibits the verdict. After the verdict, "
            "you may follow this compatible closing behavior: "
            f"{self._plan_tracker.plan.closing_behavior}"
        )

    def _conditional_case_contradiction_instruction(
        self,
        *,
        fallback_instruction: str | None,
    ) -> str | None:
        if self._plan_tracker is None or len(self._current_trap_phases) != 1:
            return None
        trap_id, phase = self._current_trap_phases[0]
        if phase != "setup":
            return None
        trap = next(
            (candidate for candidate in self._plan_tracker.plan.traps if candidate.id == trap_id),
            None,
        )
        if trap is None:
            return None
        if _trap_arming_failure_reasons(trap):
            return None
        claims = [
            claim
            for claim in trap.claim_values
            if claim.normalized_amount is not None and claim.display_value.strip()
        ]
        if len({claim.normalized_amount for claim in claims}) < 2:
            return None
        claim_summary = " and ".join(claim.display_value for claim in claims)
        fallback = fallback_instruction or "Continue with the persisted interview plan."
        return (
            "Before doing anything else, compare the applicant's just-completed answer only "
            f"against these persisted case-file amounts: {claim_summary}. If the answer clearly "
            "states exactly one amount without reconciling the other, immediately state both "
            "amounts and ask which is correct and why they differ. Be sharp and professional; "
            "use one short question. Do not score any other answer as wrong. If there is no exact "
            f"numeric contradiction, follow this instruction instead: {fallback}"
        )

    def _record_probe_transition(self, previous_area: str, current_area: str) -> None:
        trigger = getattr(self.audio_pipeline, "trigger_probe_transition_typing", None)
        typing_triggered = bool(trigger()) if callable(trigger) else False
        assert self._plan_tracker is not None
        self._record_event(
            "probe_area_transition",
            source="plan",
            payload={
                "plan_id": self._plan_tracker.plan.plan_id,
                "previous_area": previous_area,
                "current_area": current_area,
                "typing_triggered": typing_triggered,
            },
        )

    def _instruction_for_current_probe(
        self,
        *,
        include_trap_setup: bool = False,
    ) -> str:
        assert self._plan_tracker is not None
        if include_trap_setup:
            self._queue_trap_questions("setup")
        if self._queued_trap_questions:
            return self._instruction_for_next_trap_question()

        probe = self._plan_tracker.current_probe
        question = self._plan_tracker.next_planned_question or probe.questions[-1]
        return " ".join(
            [
                "Follow the persisted interview plan.",
                f"Move to probe area: {probe.area}.",
                f"Ask exactly: {question}",
                f"Required facts: {', '.join(probe.wants)}.",
            ]
        )

    def _follow_up_target(self) -> int:
        assert self._plan_tracker is not None
        strategy = getattr(self._plan_tracker.plan, "persona_strategy", None)
        value = getattr(strategy, "follow_up_target", 1)
        try:
            return min(2, max(1, int(value)))
        except (TypeError, ValueError):
            return 1

    def _instruction_for_contextual_follow_up(self) -> str:
        assert self._plan_tracker is not None
        probe = self._plan_tracker.current_probe
        answer_excerpt = " ".join(self._current_user_transcript.split())[-600:]
        branches = tuple(probe.follow_up_branches)
        candidate_payloads = tuple(_follow_up_branch_payload(branch) for branch in branches)
        selected = _select_follow_up_branch(
            branches,
            answer=answer_excerpt,
            used_condition_ids=self._used_follow_up_condition_ids.get(probe.area, set()),
        )
        selection_mode: Literal["runtime_signal_match", "officer_model"] = (
            "runtime_signal_match" if selected is not None else "officer_model"
        )
        request = _ContextualFollowUp(
            probe_area=probe.area,
            original_planned_question=(self._active_plan_question or probe.questions[0]),
            original_officer_question=(
                self._active_officer_question or self._active_plan_question or probe.questions[0]
            ),
            answer_excerpt=answer_excerpt,
            candidate_branches=candidate_payloads,
            selection_mode=selection_mode,
            selected_condition_id=(str(selected["condition_id"]) if selected is not None else None),
            selected_question=(str(selected["question"]) if selected is not None else None),
            selected_source=(str(selected["source"]) if selected is not None else None),
        )
        self._pending_follow_up_request = request
        self._expected_follow_up_answer = request

        common = (
            "Ask exactly one contextual follow-up before moving to another topic. React to the "
            "applicant's just-completed answer, not merely the case file. Do not repeat or restart "
            f"the prior question verbatim: {request.original_officer_question}. "
        )
        answer_context = (
            f"Live answer excerpt: {answer_excerpt}. "
            if answer_excerpt
            else "Use the applicant's just-completed live input turn as the answer context. "
        )
        if selected is not None:
            return (
                common
                + answer_context
                + "The runtime matched this answer-conditioned branch: "
                + f"{selected['condition_id']} ({selected['source']}). Ask this follow-up, with "
                + "natural in-character wording while preserving its exact intent: "
                + f"{selected['question']} Do not ask any planned next-topic question yet."
            )

        rendered_branches = "; ".join(
            f"{branch['condition_id']} => {branch['question']} [source={branch['source']}]"
            for branch in candidate_payloads
            if branch["question"]
        )
        branch_context = (
            "Choose the one branch whose condition best matches the actual answer: "
            f"{rendered_branches}. "
            if rendered_branches
            else "Compose one concise follow-up that presses for the missing required fact. "
        )
        return (
            common
            + answer_context
            + branch_context
            + f"Required facts for this topic: {', '.join(probe.wants)}. "
            + "Do not ask any planned next-topic question yet."
        )

    def _contextual_follow_up_payload(self, follow_up: _ContextualFollowUp) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "plan_id": (
                self._plan_tracker.plan.plan_id if self._plan_tracker is not None else None
            ),
            "probe_area": follow_up.probe_area,
            "answer_turn_sequence": follow_up.trigger_answer_turn_sequence,
            "question_turn_sequence": follow_up.trigger_question_turn_sequence,
            "follow_up_officer_turn_sequence": follow_up.follow_up_officer_turn_sequence,
            "planned_question": follow_up.original_planned_question,
            "actual_question": follow_up.original_officer_question,
            "actual_follow_up_question": follow_up.actual_follow_up_question,
            "answer_excerpt": follow_up.answer_excerpt,
            "candidate_branches": [dict(branch) for branch in follow_up.candidate_branches],
            "selection_mode": follow_up.selection_mode,
            "selected_condition_id": follow_up.selected_condition_id,
            "selected_question": follow_up.selected_question,
            "selected_source": follow_up.selected_source,
            "verbatim_reask_forbidden": True,
        }
        if follow_up.answer_excerpt:
            payload["answer_excerpt_sha256"] = hashlib.sha256(
                follow_up.answer_excerpt.encode("utf-8")
            ).hexdigest()
        return payload

    def _record_contextual_follow_up_delivered_if_ready(
        self,
        follow_up: _ContextualFollowUp,
    ) -> None:
        if (
            follow_up.delivered_event_recorded
            or not follow_up.answer_excerpt
            or follow_up.follow_up_officer_turn_sequence is None
            or not follow_up.actual_follow_up_question
        ):
            return
        follow_up.delivered_event_recorded = True
        self._record_event(
            "contextual_follow_up_delivered",
            source="runtime",
            payload=self._contextual_follow_up_payload(follow_up),
        )

    def _hydrate_follow_up_trigger_from_final_transcript(
        self,
        pending: _PendingUserTurn,
    ) -> None:
        follow_up = pending.follow_up_trigger
        if follow_up is None:
            return
        follow_up.answer_excerpt = " ".join(pending.transcript.split())[-600:]
        self._record_contextual_follow_up_delivered_if_ready(follow_up)

    def _queue_trap_questions(self, phase: Literal["setup", "probe"]) -> None:
        assert self._plan_tracker is not None
        assigned = self._trap_setup_assigned if phase == "setup" else self._trap_probe_assigned
        for trap in self._plan_tracker.plan.traps:
            if trap.id in assigned:
                continue
            failure_reasons = _trap_arming_failure_reasons(trap)
            if failure_reasons:
                if trap.id not in self._suppressed_trap_ids:
                    self._suppressed_trap_ids.add(trap.id)
                    self._record_event(
                        "consistency_trap_suppressed",
                        source="runtime",
                        payload={
                            "plan_id": self._plan_tracker.plan.plan_id,
                            "trap_id": trap.id,
                            "failure_reasons": list(failure_reasons),
                        },
                    )
                continue
            if phase == "probe" and trap.id not in self._trap_setup_assigned:
                continue
            self._queued_trap_questions.append((trap.id, phase))
            assigned.add(trap.id)

    def _instruction_for_next_trap_question(self) -> str:
        trap_id, phase = self._queued_trap_questions.popleft()
        self._expected_trap_answer = (trap_id, phase)
        directive = self._trap_directive(trap_id, phase=phase)
        return (
            "Follow the persisted interview plan. "
            f"Ask exactly one consistency-trap {phase} question now for {trap_id}. "
            "Do not ask a planned probe question in the same utterance. "
            "If the directive is already a question, repeat it verbatim; otherwise turn it "
            f"into one concise direct question. Directive: {directive}"
        )

    def _trap_directive(
        self,
        trap_id: str,
        *,
        phase: Literal["setup", "probe"],
    ) -> str:
        assert self._plan_tracker is not None
        trap = next(trap for trap in self._plan_tracker.plan.traps if trap.id == trap_id)
        return trap.setup if phase == "setup" else trap.probe

    @staticmethod
    def _trap_setup_replaces_question(directive: str, question: str) -> bool:
        ignored = {
            "a",
            "again",
            "an",
            "and",
            "ask",
            "early",
            "for",
            "in",
            "is",
            "near",
            "of",
            "or",
            "state",
            "the",
            "to",
            "what",
            "which",
            "you",
            "your",
        }

        def tokens(value: str) -> set[str]:
            return {
                token
                for token in re.findall(r"[a-z0-9]+", value.casefold())
                if token not in ignored
            }

        directive_tokens = tokens(directive)
        question_tokens = tokens(question)
        if not directive_tokens or not question_tokens:
            return False
        overlap = len(directive_tokens & question_tokens)
        return overlap / min(len(directive_tokens), len(question_tokens)) >= 0.6

    def _start_officer_response(
        self,
        payload: Mapping[str, Any],
    ) -> _OfficerResponseState:
        response_id_value = payload.get("response_id")
        response_id = str(response_id_value) if response_id_value else None
        if response_id is None:
            self._response_sequence += 1
            response_key = f"anonymous-response-{self._response_sequence}"
        else:
            response_key = response_id
        response = _OfficerResponseState(
            key=response_key,
            response_id=response_id,
            start_ms=self._elapsed_ms(),
            turn_sequence=self._reserve_turn_sequence(),
            cancelled=(
                response_key in self._cancelled_response_keys
                or response_key in self._finished_response_keys
            ),
        )
        if not response.cancelled:
            self._responses[response_key] = response
        return response

    def _response_key_for_payload(self, payload: Mapping[str, Any]) -> str | None:
        response_id = payload.get("response_id")
        if response_id:
            return str(response_id)
        return self._active_response_key

    def _response_for_payload(
        self,
        payload: Mapping[str, Any],
    ) -> _OfficerResponseState | None:
        response_key = self._response_key_for_payload(payload)
        if response_key is None:
            return None
        return self._responses.get(response_key)

    def _active_response(self) -> _OfficerResponseState | None:
        if self._active_response_key is None:
            return None
        return self._responses.get(self._active_response_key)

    def _officer_question_context(self) -> str:
        response = self._active_response()
        if response is not None and response.transcript:
            return response.transcript
        return self._last_officer_text

    def _reserve_turn_sequence(self) -> int:
        self._turn_sequence += 1
        return self._turn_sequence

    async def _retry_response(
        self,
        *,
        commit_sequence: int,
        instruction: str | None,
        closing: bool,
    ) -> None:
        retry_count = self._response_retry_counts.get(commit_sequence, 0)
        if retry_count >= 1:
            raise RuntimeError("provider did not complete the retried response")
        self._response_retry_counts[commit_sequence] = retry_count + 1
        retry_instruction = instruction or "Continue the interview response."
        expectation = _ResponseExpectation(
            commit_sequence=commit_sequence,
            instruction=instruction,
            closing=closing,
            provider_turn_committed=True,
        )
        self._awaiting_response = expectation
        self._awaiting_officer_response = True
        try:
            await self.bridge.begin(retry_instruction)
        except BaseException:
            if self._awaiting_response is expectation:
                self._awaiting_response = None
                self._awaiting_officer_response = False
            raise

    async def _retry_opener(self) -> None:
        if self._opener_retry_count >= 1:
            raise RuntimeError("provider did not complete the opening response")
        self._opener_retry_count += 1
        self._opener_response_key = None
        await self.bridge.begin(self.config.initial_instruction)

    def _bind_response_to_expectation(
        self,
        response: _OfficerResponseState,
        expectation: _ResponseExpectation,
    ) -> None:
        with contextlib.suppress(ValueError):
            self._pending_response_starts.remove(response.key)
        response.provisional = False
        response.commit_sequence = expectation.commit_sequence
        response.instruction = expectation.instruction
        response.closing = expectation.closing
        self._awaiting_response = None
        self._awaiting_officer_response = False
        if response.closing:
            self._closing_response_key = response.key

    async def _bind_pending_response_start(self, expectation: _ResponseExpectation) -> None:
        while self._pending_response_starts:
            response_key = self._pending_response_starts.popleft()
            response = self._responses.get(response_key)
            if response is None or not response.provisional or response.commit_sequence is not None:
                continue
            self._bind_response_to_expectation(response, expectation)
            deferred_done_payload = response.deferred_done_payload
            response.deferred_done_payload = None
            if deferred_done_payload is not None:
                await self._handle_response_done(deferred_done_payload)
            return

    async def _handle_bridge_event(self, event: object) -> None:
        event_type = self._bridge_event_type(event)
        payload = self._bridge_event_payload(event)
        self._record_event(event_type, source=self.config.provider, payload=payload)

        if event_type == "response_started":
            response = self._start_officer_response(payload)
            if response.cancelled:
                return
            if not self._greeting_complete and self._commit_sequence == 0:
                response.opener = True
                self._opener_response_key = response.key
            else:
                expectation = self._awaiting_response
                if expectation is not None and expectation.provider_turn_committed:
                    self._bind_response_to_expectation(response, expectation)
                elif self._plan_tracker is not None:
                    response.provisional = True
                    self._pending_response_starts.append(response.key)
                elif expectation is not None:
                    response.commit_sequence = expectation.commit_sequence
                    response.instruction = expectation.instruction
                    self._awaiting_response = None
                    self._awaiting_officer_response = False
            self._active_response_key = response.key
            self._recent_processed_caller_spans.clear()
            self.playback_state.speaking = True
            if self._time_budget_exhausted and not response.closing:
                await self._request_time_budget_closing()
        elif event_type == "audio_delta":
            response = self._response_for_payload(payload)
            if response is None or response.cancelled:
                return
            if response.key != self._active_response_key:
                return
            audio = payload.get("audio") or payload.get("pcm16") or payload.get("data")
            if isinstance(audio, bytes):
                if not response.audio_announced:
                    response.audio_announced = True
                    await self._send_event("assistant_audio_start")
                await self._handle_officer_audio(audio, response=response)
        elif event_type == "output_transcript_delta":
            response = self._response_for_payload(payload)
            delta = str(payload.get("delta") or payload.get("text") or "")
            if response is None:
                if self._active_response_key is None and not payload.get("response_id") and delta:
                    await self._send_event("assistant_transcript_delta", delta=delta)
                return
            if response.cancelled:
                return
            if response.key != self._active_response_key:
                return
            response.transcript += delta
            if delta:
                await self._send_event("assistant_transcript_delta", delta=delta)
        elif event_type == "output_transcript_done":
            response = self._response_for_payload(payload)
            if response is None or response.cancelled:
                return
            if response.key != self._active_response_key:
                return
            text = str(payload.get("text") or response.transcript)
            response.transcript = text
            set_reply_class = getattr(self.turn_engine, "set_reply_class", None)
            if callable(set_reply_class):
                set_reply_class(_reply_class_for_question(text))
            await self._send_event(
                "assistant_transcript_done",
                text=text,
                interrupted=bool(payload.get("interrupted", False)),
            )
        elif event_type == "input_turn_committed":
            turn_id_value = payload.get("turn_id")
            pending = self._assign_provider_turn_id(str(turn_id_value) if turn_id_value else None)
            expectation = self._awaiting_response
            if pending is not None and expectation is not None:
                if pending.commit_sequence == expectation.commit_sequence:
                    expectation.provider_turn_committed = True
                    expectation.provider_turn_id = pending.provider_turn_id
                    await self._bind_pending_response_start(expectation)
            self._persist_ready_user_turns()
        elif event_type in {"input_transcript_delta", "input_transcript_done"}:
            text = str(payload.get("text") or payload.get("delta") or "")
            pending = self._pending_user_turn_for_payload(payload)
            if event_type.endswith("delta"):
                if pending is not None:
                    pending.transcript += text
                else:
                    self._current_user_transcript += text
            else:
                if pending is not None:
                    pending.transcript = text or pending.transcript
                    pending.transcript_final = True
                    transcript = pending.transcript
                    self._hydrate_follow_up_trigger_from_final_transcript(pending)
                    await self._maybe_challenge_case_contradiction(pending)
                else:
                    self._current_user_transcript = text or self._current_user_transcript
                    transcript = self._current_user_transcript
                await self._send_event(
                    "user_transcript",
                    text=transcript,
                    final=True,
                )
                self._persist_ready_user_turns()
        elif event_type == "interrupted":
            response = self._response_for_payload(payload)
            if response is not None:
                response.cancelled = True
                self._cancelled_response_keys.add(response.key)
                if self._closing_response_key == response.key:
                    self._closing_response_key = None
        elif event_type == "response_done":
            await self._handle_response_done(payload)
        elif event_type in {"error", "bridge_error"}:
            if bool(payload.get("fatal", True)):
                raise RuntimeError(str(payload.get("message") or "provider bridge error"))

    async def _handle_response_done(self, payload: Mapping[str, Any]) -> None:
        response_key = self._response_key_for_payload(payload)
        response = self._responses.get(response_key) if response_key is not None else None
        response_status = str(payload.get("status") or "").lower()
        response_succeeded = response_status in {"", "completed"}

        if response is not None and response.provisional:
            response.deferred_done_payload = dict(payload)
            return

        if response is None:
            expectation = self._awaiting_response
            can_recover_expected = (
                expectation is not None
                and expectation.provider_turn_committed
                and (
                    response_key is None
                    or (
                        response_status
                        in {
                            "",
                            "completed",
                            "cancelled",
                            "failed",
                            "incomplete",
                        }
                        and response_key not in self._finished_response_keys
                    )
                )
            )
            if can_recover_expected:
                assert expectation is not None
                await self._retry_response(
                    commit_sequence=expectation.commit_sequence,
                    instruction=expectation.instruction,
                    closing=expectation.closing,
                )
                if response_key is not None:
                    self._finished_response_keys.add(response_key)
                return
            if not self._greeting_complete and self._commit_sequence == 0:
                await self._retry_opener()
                if response_key is not None:
                    self._finished_response_keys.add(response_key)
            elif response_key is not None:
                self._finished_response_keys.add(response_key)
            return

        cancelled = (
            response.cancelled
            or response_status == "cancelled"
            or response.key in self._cancelled_response_keys
        )
        response.cancelled = cancelled
        response_end_ms = self._elapsed_ms()

        is_active_response = response.key == self._active_response_key
        if is_active_response:
            await self._wait_for_browser_playback()
            cancelled = (
                response.cancelled
                or response.key in self._cancelled_response_keys
                or response_status == "cancelled"
            )
            response.cancelled = cancelled
            if response.audio_announced:
                await self._send_event("assistant_audio_end")
            self.playback_state.speaking = False
            if not response.cancelled and response.transcript:
                self._last_officer_text = response.transcript
            self._active_response_key = None
            self._record_event(
                "officer_playback_end",
                source="runtime",
                payload={
                    "turn_sequence": response.turn_sequence,
                    "response_id": response.response_id,
                    "cancelled": response.cancelled,
                },
            )

        self._persist_officer_turn(response, end_ms=response_end_ms)
        delivered_output = bool(
            response.transcript or response.audio_start_ms is not None or response.audio_announced
        )

        if response.opener:
            if not cancelled and response_succeeded and (delivered_output or response_status == ""):
                self._greeting_complete = True
                self._mic_accepted = True
                await self._send_event("microphone_accepted")
            else:
                await self._retry_opener()
        elif response.closing:
            if (
                not cancelled
                and response_succeeded
                and delivered_output
                and _contains_spoken_verdict(response.transcript)
            ):
                self._closing_response_completed = True
            elif not response.cancelled_by_barge_in:
                await self._retry_response(
                    commit_sequence=response.commit_sequence or self._commit_sequence,
                    instruction=(
                        "Your previous closing omitted the mandatory simulated verdict. "
                        "Announce exactly one now: either 'Your visa is approved.' or "
                        "'I cannot approve your visa under section 214(b).' Return only the "
                        "brief in-character closing and do not omit the verdict."
                    ),
                    closing=True,
                )
        elif (cancelled or not response_succeeded or not delivered_output) and not (
            response.cancelled_by_barge_in or response.cancelled_by_runtime_override
        ):
            await self._retry_response(
                commit_sequence=response.commit_sequence or self._commit_sequence,
                instruction=response.instruction,
                closing=False,
            )

        if not response.closing:
            await self._request_time_budget_closing()

        if response.key == self._closing_response_key and not self._closing_response_completed:
            self._closing_response_key = None
        if response.key == self._opener_response_key and not self._greeting_complete:
            self._opener_response_key = None
        self._responses.pop(response.key, None)
        self._finished_response_keys.add(response.key)

    async def _handle_officer_audio(
        self,
        pcm16: bytes,
        *,
        response: _OfficerResponseState,
    ) -> None:
        processed = self.audio_pipeline.process_speech(pcm16)
        await self._send_audience_audio(
            processed,
            officer_response=response,
        )

    async def _send_audience_audio(
        self,
        pcm16: bytes,
        *,
        officer_response: _OfficerResponseState | None = None,
    ) -> None:
        span = self._append_recording("officer", pcm16)
        if officer_response is not None:
            self._capture_officer_audio_span(officer_response, span)
        duration_seconds = len(pcm16) / (24_000 * 2)
        now = time.monotonic()
        self._browser_playback_until = max(now, self._browser_playback_until) + duration_seconds
        try:
            async with self._send_lock:
                await self.transport.send_bytes(pcm16)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._transport_disconnected = True
            raise _TransportDisconnected("browser disconnected during audio send") from exc

    async def _wait_for_browser_playback(self) -> None:
        while True:
            self._playback_state_changed.clear()
            remaining = self._browser_playback_until - time.monotonic()
            if remaining <= 0:
                return
            try:
                async with asyncio.timeout(remaining):
                    await self._playback_state_changed.wait()
            except TimeoutError:
                return

    async def _send_event(self, event_type: str, **payload: Any) -> None:
        encoded = encode_server_event(event_type, **payload)
        try:
            async with self._send_lock:
                await self.transport.send_text(encoded)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._transport_disconnected = True
            raise _TransportDisconnected("browser disconnected during event send") from exc

    def _append_recording(self, track: Literal["caller", "officer"], pcm16: bytes) -> object:
        elapsed_ms = self._elapsed_ms()
        next_ms = self._recording_next_ms[track]
        start_ms = max(elapsed_ms, next_ms) if elapsed_ms > next_ms + 1 else None
        span = self.recorder.append(track, pcm16, start_ms=start_ms)
        end_ms = int(getattr(span, "end_ms", next_ms))
        self._recording_next_ms[track] = end_ms
        return span

    def _capture_officer_audio_span(
        self,
        response: _OfficerResponseState,
        span: object,
    ) -> None:
        start_ms = getattr(span, "start_ms", None)
        end_ms = getattr(span, "end_ms", None)
        byte_start = getattr(span, "wav_byte_start", None)
        byte_end = getattr(span, "wav_byte_end", None)
        if (
            not isinstance(start_ms, int)
            or not isinstance(end_ms, int)
            or not isinstance(byte_start, int)
            or not isinstance(byte_end, int)
        ):
            return
        if end_ms <= start_ms or byte_end <= byte_start:
            return
        if response.audio_start_ms is None:
            response.audio_start_ms = start_ms
        else:
            response.audio_start_ms = min(
                response.audio_start_ms,
                start_ms,
            )
        if response.audio_end_ms is None:
            response.audio_end_ms = end_ms
        else:
            response.audio_end_ms = max(
                response.audio_end_ms,
                end_ms,
            )
        if response.audio_byte_start is None:
            response.audio_byte_start = byte_start
        else:
            response.audio_byte_start = min(
                response.audio_byte_start,
                byte_start,
            )
        if response.audio_byte_end is None:
            response.audio_byte_end = byte_end
        else:
            response.audio_byte_end = max(
                response.audio_byte_end,
                byte_end,
            )

    def _capture_user_prefix_spans(self, prefix_and_onset_ms: int) -> None:
        remaining_bytes = max(0, round(prefix_and_onset_ms * 16_000 * 2 / 1_000))
        for span in reversed(self._recent_processed_caller_spans):
            if remaining_bytes <= 0:
                return
            byte_start = getattr(span, "wav_byte_start", None)
            byte_end = getattr(span, "wav_byte_end", None)
            start_ms = getattr(span, "start_ms", None)
            end_ms = getattr(span, "end_ms", None)
            if not all(
                isinstance(value, int) for value in (byte_start, byte_end, start_ms, end_ms)
            ):
                continue
            assert isinstance(byte_start, int)
            assert isinstance(byte_end, int)
            assert isinstance(start_ms, int)
            assert isinstance(end_ms, int)
            span_bytes = max(0, byte_end - byte_start)
            if span_bytes == 0:
                continue
            captured_bytes = min(span_bytes, remaining_bytes)
            captured_ms = round(captured_bytes * 1_000 / (16_000 * 2))
            self._capture_user_audio_span(
                _AudioSpanView(
                    start_ms=max(start_ms, end_ms - captured_ms),
                    end_ms=end_ms,
                    wav_byte_start=byte_end - captured_bytes,
                    wav_byte_end=byte_end,
                )
            )
            remaining_bytes -= captured_bytes

    def _capture_user_audio_span(self, span: object) -> None:
        if self._current_user_start_ms is None:
            return
        start_ms = getattr(span, "start_ms", None)
        end_ms = getattr(span, "end_ms", None)
        byte_start = getattr(span, "wav_byte_start", None)
        byte_end = getattr(span, "wav_byte_end", None)
        if (
            not isinstance(start_ms, int)
            or not isinstance(end_ms, int)
            or not isinstance(byte_start, int)
            or not isinstance(byte_end, int)
        ):
            return
        if end_ms <= start_ms or byte_end <= byte_start:
            return
        if self._current_user_audio_start_ms is None:
            self._current_user_audio_start_ms = start_ms
        else:
            self._current_user_audio_start_ms = min(
                self._current_user_audio_start_ms,
                start_ms,
            )
        if self._current_user_audio_end_ms is None:
            self._current_user_audio_end_ms = end_ms
        else:
            self._current_user_audio_end_ms = max(
                self._current_user_audio_end_ms,
                end_ms,
            )
        if self._current_user_audio_byte_start is None:
            self._current_user_audio_byte_start = byte_start
        else:
            self._current_user_audio_byte_start = min(
                self._current_user_audio_byte_start,
                byte_start,
            )
        if self._current_user_audio_byte_end is None:
            self._current_user_audio_byte_end = byte_end
        else:
            self._current_user_audio_byte_end = max(
                self._current_user_audio_byte_end,
                byte_end,
            )

    def _assign_provider_turn_id(self, turn_id: str | None) -> _PendingUserTurn | None:
        if turn_id is not None:
            for pending in self._pending_user_turns:
                if pending.provider_turn_id == turn_id:
                    pending.provider_committed = True
                    return pending
        for pending in self._pending_user_turns:
            if not pending.provider_committed:
                if turn_id is not None:
                    pending.provider_turn_id = turn_id
                pending.provider_committed = True
                return pending
        return None

    def _pending_user_turn_for_payload(
        self,
        payload: Mapping[str, Any],
    ) -> _PendingUserTurn | None:
        turn_id_value = payload.get("turn_id")
        if turn_id_value:
            turn_id = str(turn_id_value)
            for pending in self._pending_user_turns:
                if pending.provider_turn_id == turn_id:
                    return pending
            for pending in self._pending_user_turns:
                if pending.provider_turn_id is None:
                    pending.provider_turn_id = turn_id
                    return pending
            return None
        return self._pending_user_turns[0] if self._pending_user_turns else None

    def _seal_user_turn(
        self,
        *,
        commit_sequence: int,
        turn_sequence: int,
        officer_turn_sequence: int | None,
    ) -> None:
        if self._current_user_start_ms is None or self._current_user_end_ms is None:
            return
        has_audio_timeline = (
            self._current_user_audio_start_ms is not None
            and self._current_user_audio_end_ms is not None
            and self._current_user_audio_byte_start is not None
            and self._current_user_audio_byte_end is not None
        )
        start_ms = (
            self._current_user_audio_start_ms if has_audio_timeline else self._current_user_start_ms
        )
        end_ms = (
            self._current_user_audio_end_ms
            if has_audio_timeline
            else max(self._current_user_start_ms, self._current_user_end_ms)
        )
        pending = _PendingUserTurn(
            commit_sequence=commit_sequence,
            turn_sequence=turn_sequence,
            start_ms=start_ms,
            end_ms=end_ms,
            interrupted=self._current_user_interrupted,
            transcript=self._current_user_transcript,
            audio_byte_start=(self._current_user_audio_byte_start if has_audio_timeline else None),
            audio_byte_end=(self._current_user_audio_byte_end if has_audio_timeline else None),
            plan_probe_area=self._active_plan_area,
            planned_question=self._active_plan_question,
            actual_officer_question=self._active_officer_question,
            officer_turn_sequence=officer_turn_sequence,
            trap_phases=self._current_trap_phases,
            contradiction_challenge_reply_to=self._current_contradiction_challenge_id,
            follow_up_answer=self._current_follow_up,
        )
        self._pending_user_turns.append(pending)
        self._last_sealed_user_turn = pending
        self._current_user_transcript = ""
        self._current_user_start_ms = None
        self._current_user_end_ms = None
        self._current_user_interrupted = False
        self._current_user_audio_start_ms = None
        self._current_user_audio_end_ms = None
        self._current_user_audio_byte_start = None
        self._current_user_audio_byte_end = None

    def _persist_ready_user_turns(self) -> None:
        while (
            self._pending_user_turns
            and self._pending_user_turns[0].transcript_final
            and self._pending_user_turns[0].provider_committed
        ):
            self._persist_user_turn(self._pending_user_turns.popleft())

    def _finalize_pending_user_turns(self) -> None:
        for pending in self._pending_user_turns:
            pending.transcript_final = True
            pending.provider_committed = True
        self._persist_ready_user_turns()

    def _persist_user_turn(self, pending: _PendingUserTurn) -> None:
        metadata: dict[str, Any] = {}
        if pending.actual_officer_question:
            metadata["actual_officer_question"] = pending.actual_officer_question
            metadata["question_turn_sequence"] = pending.officer_turn_sequence
        if self._plan_tracker is not None and pending.plan_probe_area is not None:
            trap_links = [
                self._trap_evidence_link(trap_id, phase=phase)
                for trap_id, phase in pending.trap_phases
            ]
            metadata.update(
                {
                    "plan_id": self._plan_tracker.plan.plan_id,
                    "probe_area": pending.plan_probe_area,
                    "planned_question": pending.planned_question,
                    "officer_turn_sequence": pending.officer_turn_sequence,
                    "trap_phases": [
                        {"trap_id": trap_id, "phase": phase}
                        for trap_id, phase in pending.trap_phases
                    ],
                    "trap_links": trap_links,
                }
            )
        if pending.provider_turn_id is not None:
            metadata["provider_turn_id"] = pending.provider_turn_id
        if pending.contradiction_challenge is not None:
            metadata["contradiction_challenge"] = pending.contradiction_challenge
        if pending.contradiction_challenge_reply_to is not None:
            metadata["contradiction_challenge_reply_to"] = pending.contradiction_challenge_reply_to
        if pending.officer_interruption is not None:
            metadata["officer_interruption"] = pending.officer_interruption
        if pending.follow_up_trigger is not None:
            metadata["follow_up_requested"] = self._contextual_follow_up_payload(
                pending.follow_up_trigger
            )
        if pending.follow_up_answer is not None:
            metadata["follow_up"] = self._contextual_follow_up_payload(pending.follow_up_answer)
        self._enqueue_turn(
            sequence=pending.turn_sequence,
            role="user",
            transcript=pending.transcript,
            start_ms=pending.start_ms,
            end_ms=pending.end_ms,
            track="caller",
            interrupted=pending.interrupted,
            audio_byte_start=pending.audio_byte_start,
            audio_byte_end=pending.audio_byte_end,
            metadata=metadata,
            resolve_timeline_reference=False,
        )
        if pending.follow_up_answer is not None and pending.follow_up_answer.answer_excerpt:
            self._record_event(
                "contextual_follow_up_completed",
                source="runtime",
                payload={
                    **self._contextual_follow_up_payload(pending.follow_up_answer),
                    "follow_up_answer_turn_sequence": pending.turn_sequence,
                    "follow_up_answer_excerpt": " ".join(pending.transcript.split())[-600:],
                },
            )
        if self._plan_tracker is not None and not pending.interrupted:
            for trap_id, phase in pending.trap_phases:
                trap_link = self._trap_evidence_link(trap_id, phase=phase)
                self._plan_tracker.record_trap_answer(
                    trap_id,
                    phase=phase,
                    answer=pending.transcript,
                )
                self._record_event(
                    "trap_answer_observed",
                    source="plan",
                    payload={
                        "plan_id": self._plan_tracker.plan.plan_id,
                        "trap_id": trap_id,
                        "phase": phase,
                        "answer": pending.transcript,
                        "probe_area": pending.plan_probe_area,
                        "planned_question": pending.planned_question,
                        "officer_turn_sequence": pending.officer_turn_sequence,
                        **trap_link,
                    },
                )

    async def _maybe_challenge_case_contradiction(
        self,
        pending: _PendingUserTurn,
    ) -> None:
        if pending.contradiction_challenge is not None or self._plan_tracker is None:
            return
        if not pending.trap_phases:
            return
        trap_id, phase = pending.trap_phases[0]
        if trap_id in self._challenged_trap_ids:
            return
        trap = next(
            (candidate for candidate in self._plan_tracker.plan.traps if candidate.id == trap_id),
            None,
        )
        if trap is None:
            return
        if _trap_arming_failure_reasons(trap):
            return
        claims = tuple(
            CaseClaim(
                provenance=claim.provenance,
                display_value=claim.display_value,
                normalized_amount=claim.normalized_amount,
                currency=claim.currency,
            )
            for claim in trap.claim_values
            if claim.normalized_amount is not None
        )
        decision = self.case_contradiction_engine.evaluate_completed_answer(
            transcript=pending.transcript,
            trap_id=trap_id,
            phase=phase,
            claim_values=claims,
        )
        if decision is None:
            return
        await self._force_case_contradiction_challenge(pending, decision)

    async def _force_case_contradiction_challenge(
        self,
        pending: _PendingUserTurn,
        decision: CaseContradictionDecision,
    ) -> None:
        payload = {
            **decision.event_payload(),
            "plan_id": self._plan_tracker.plan.plan_id if self._plan_tracker is not None else None,
            "case_file_id": self.config.case_file_id,
            "case_file_version": self.config.case_file_version,
            "probe_area": pending.plan_probe_area,
            "planned_question": pending.planned_question,
            "officer_turn_sequence": pending.officer_turn_sequence,
            "user_turn_sequence": pending.turn_sequence,
        }
        if getattr(self.bridge, "response_replacement_ready", True) is not True:
            await self._skip_case_contradiction_challenge(payload)
            return
        assert self._persistence is not None
        response = self._active_response()
        delivered_text = response.transcript if response is not None else self._last_officer_text
        if self.case_contradiction_engine.looks_like_delivered_challenge(
            delivered_text,
            decision,
        ):
            self._record_case_contradiction_challenge(pending, decision, payload)
            if response is not None:
                response.instruction = decision.instruction
            await self._persistence.flush()
            return
        if response is not None:
            response.cancelled = True
            response.cancelled_by_runtime_override = True
            self._cancelled_response_keys.add(response.key)
            with contextlib.suppress(ValueError):
                self._pending_response_starts.remove(response.key)
            if response.audio_announced:
                await self._send_event(
                    "assistant_audio_clear",
                    reason="case_contradiction_challenge",
                    fade_ms=35,
                )
            response.audio_announced = False
            self._active_response_key = None
            self.playback_state.speaking = False
            self._browser_playback_until = time.monotonic()
            self._playback_state_changed.set()

        expectation = _ResponseExpectation(
            commit_sequence=pending.commit_sequence,
            instruction=decision.instruction,
            closing=False,
            provider_turn_committed=True,
            provider_turn_id=pending.provider_turn_id,
        )
        self._awaiting_response = expectation
        self._awaiting_officer_response = True
        try:
            await self.bridge.replace_response(decision.instruction)
        except BridgeStateError as exc:
            if self._awaiting_response is expectation:
                self._awaiting_response = None
                self._awaiting_officer_response = False
            if getattr(
                self.bridge, "response_replacement_ready", True
            ) is True or "active Gemini input turn" not in str(exc):
                raise
            await self._skip_case_contradiction_challenge(payload)
            return
        except BaseException:
            if self._awaiting_response is expectation:
                self._awaiting_response = None
                self._awaiting_officer_response = False
            raise
        self._record_case_contradiction_challenge(pending, decision, payload)
        await self._persistence.flush()

    def _record_case_contradiction_challenge(
        self,
        pending: _PendingUserTurn,
        decision: CaseContradictionDecision,
        payload: Mapping[str, Any],
    ) -> None:
        self._challenged_trap_ids.add(decision.trap_id)
        pending.contradiction_challenge = {
            "reason": payload["reason"],
            "trap_id": decision.trap_id,
            "phase": decision.phase,
            "answered_amount": decision.answered_claim.normalized_amount,
            "conflicting_amounts": sorted(
                claim.normalized_amount for claim in decision.conflicting_claims
            ),
        }
        self._record_event(
            "case_contradiction_challenge",
            source="runtime",
            payload=payload,
        )
        if self._expected_trap_answer is not None:
            self._queued_trap_questions.appendleft(self._expected_trap_answer)
            self._expected_trap_answer = None
        self._expected_contradiction_answer = decision.trap_id

    async def _skip_case_contradiction_challenge(
        self,
        payload: Mapping[str, Any],
    ) -> None:
        self._record_event(
            "case_contradiction_challenge_skipped",
            source="runtime",
            payload={**payload, "skip_reason": "provider_input_active"},
        )
        assert self._persistence is not None
        await self._persistence.flush()

    def _trap_evidence_link(
        self,
        trap_id: str,
        *,
        phase: Literal["setup", "probe"],
    ) -> dict[str, str]:
        assert self._plan_tracker is not None
        trap = next(trap for trap in self._plan_tracker.plan.traps if trap.id == trap_id)
        directive = trap.setup if phase == "setup" else trap.probe
        evidence = getattr(trap, "arming_evidence", None)
        evidence_payload = (
            evidence.model_dump(mode="json")
            if hasattr(evidence, "model_dump")
            else dict(evidence)
            if isinstance(evidence, Mapping)
            else {}
        )
        return {
            "trap_id": trap.id,
            "phase": phase,
            "ground_truth_sha256": hashlib.sha256(
                trap.ground_truth.strip().encode("utf-8")
            ).hexdigest(),
            "trap_directive_sha256": hashlib.sha256(directive.strip().encode("utf-8")).hexdigest(),
            "arming_evidence_sha256": hashlib.sha256(
                repr(sorted(evidence_payload.items())).encode("utf-8")
            ).hexdigest(),
        }

    def _persist_officer_turn(
        self,
        response: _OfficerResponseState,
        *,
        end_ms: int,
    ) -> None:
        has_audio_timeline = (
            response.audio_start_ms is not None
            and response.audio_end_ms is not None
            and response.audio_byte_start is not None
            and response.audio_byte_end is not None
        )
        self._enqueue_turn(
            sequence=response.turn_sequence,
            role="officer",
            transcript=response.transcript,
            start_ms=(response.audio_start_ms if has_audio_timeline else response.start_ms),
            end_ms=(
                response.audio_end_ms if has_audio_timeline else max(response.start_ms, end_ms)
            ),
            track="officer",
            interrupted=response.cancelled,
            audio_byte_start=(response.audio_byte_start if has_audio_timeline else None),
            audio_byte_end=(response.audio_byte_end if has_audio_timeline else None),
            metadata={
                "playback_status": "cancelled" if response.cancelled else "played",
                "cancelled": response.cancelled,
                "cancelled_by_barge_in": response.cancelled_by_barge_in,
                "cancelled_by_runtime_override": response.cancelled_by_runtime_override,
                "unplayed_text": bool(response.transcript) and not has_audio_timeline,
                "live_transcript_source": "provider_side_channel",
                "canonical_transcript": False,
            },
            resolve_timeline_reference=False,
        )

    def _enqueue_turn(
        self,
        *,
        sequence: int,
        role: str,
        transcript: str,
        start_ms: int,
        end_ms: int,
        track: Literal["caller", "officer"],
        interrupted: bool,
        audio_byte_start: int | None = None,
        audio_byte_end: int | None = None,
        metadata: Mapping[str, Any] | None = None,
        resolve_timeline_reference: bool = True,
    ) -> None:
        offsets: dict[str, Any] = {}
        if audio_byte_start is not None and audio_byte_end is not None:
            offsets = {
                "audio_track": track,
                "audio_byte_start": audio_byte_start,
                "audio_byte_end": audio_byte_end,
            }
        elif resolve_timeline_reference and end_ms > start_ms:
            with contextlib.suppress(ValueError):
                span = self.recorder.reference(track, start_ms=start_ms, end_ms=end_ms)
                offsets = {
                    "audio_track": track,
                    "audio_byte_start": span.wav_byte_start,
                    "audio_byte_end": span.wav_byte_end,
                }
        self._enqueue(
            TurnWrite(
                session_id=self.config.session_id,
                sequence=sequence,
                role=role,
                transcript=transcript,
                start_ms=start_ms,
                end_ms=end_ms,
                interrupted=interrupted,
                metadata=metadata or {},
                **offsets,
            )
        )

    def _record_event(
        self,
        event_type: str,
        *,
        source: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        self._event_sequence += 1
        self._enqueue(
            EventWrite(
                session_id=self.config.session_id,
                sequence=self._event_sequence,
                event_type=event_type,
                source=source,
                occurred_ms=self._elapsed_ms(),
                payload=self._persistence_payload(payload or {}),
            )
        )

    def _record_event_if_available(
        self,
        event_type: str,
        *,
        source: str,
        payload: Mapping[str, Any],
    ) -> None:
        if self._persistence is not None:
            with contextlib.suppress(RuntimeError):
                self._record_event(event_type, source=source, payload=payload)

    def _enqueue(self, write: PersistenceWrite) -> None:
        if self._persistence is None:
            raise RuntimeError("session persistence queue is not active")
        self._persistence.enqueue(write)

    def _elapsed_ms(self) -> int:
        if not self._started_at:
            return 0
        return max(0, int((time.monotonic() - self._started_at) * 1000))

    @staticmethod
    def _round_trip_ms(payload: Mapping[str, Any]) -> int | None:
        value = payload.get("rtt_ms", payload.get("round_trip_ms"))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not 0 <= value <= 60_000:
            return None
        return round(value)

    @staticmethod
    def _quality_for_round_trip(round_trip_ms: int | None) -> str:
        if round_trip_ms is None or round_trip_ms <= 250:
            return "good"
        if round_trip_ms <= 750:
            return "degraded"
        return "poor"

    @staticmethod
    def _bridge_event_type(event: object) -> str:
        value = getattr(event, "type", "")
        if hasattr(value, "value"):
            value = value.value
        return str(value).strip().lower()

    @staticmethod
    def _bridge_event_payload(event: object) -> dict[str, Any]:
        payload = getattr(event, "payload", {})
        return dict(payload) if isinstance(payload, Mapping) else {}

    @classmethod
    def _persistence_payload(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Convert provider payloads to JSON-safe event metadata.

        Audio itself is already recorded on the audience track. Persist only
        its byte count in JSONB so an audio delta cannot poison the write queue.
        """

        result: dict[str, Any] = {}
        for key, value in payload.items():
            name = str(key)
            if isinstance(value, bytes):
                result[f"{name}_bytes"] = len(value)
            else:
                result[name] = cls._json_safe(value)
        return result

    @classmethod
    def _json_safe(cls, value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, bytes):
            return {"bytes": len(value)}
        if isinstance(value, Mapping):
            return cls._persistence_payload(value)
        if isinstance(value, (list, tuple, set, frozenset)):
            return [cls._json_safe(item) for item in value]
        enum_value = getattr(value, "value", None)
        if isinstance(enum_value, (str, int, float, bool)):
            return enum_value
        return str(value)
