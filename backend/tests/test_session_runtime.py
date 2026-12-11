from __future__ import annotations

import asyncio
import gc
import hashlib
import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

import backend.app.realtime.session_runtime as session_runtime_module
from backend.app.planner import ConsistencyTrap, InterviewPlan, TrapClaimValue
from backend.app.realtime.bridges import BridgeStateError
from backend.app.realtime.persistence import SessionStart
from backend.app.realtime.recording import FilesystemRecordingStorage, SessionRecorder
from backend.app.realtime.session_runtime import (
    BrowserMessage,
    RealtimeSessionRuntime,
    SessionRuntimeConfig,
)
from backend.app.realtime.turn_taking import (
    FRAME_BYTES,
    BargeInConfig,
    EndpointConfig,
    LocalTurnEngine,
    ProcessResult,
    SmartTurnConfig,
    TurnTakingConfig,
)


@dataclass(frozen=True)
class FakeBridgeEvent:
    type: str
    payload: dict[str, Any]


class FakeBridge:
    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace
        self.incoming: asyncio.Queue[FakeBridgeEvent | None] = asyncio.Queue()
        self.commits: list[str | None] = []
        self.commit_event = asyncio.Event()
        self.appended_audio: list[bytes] = []
        self.cancel_count = 0
        self.replacements: list[str] = []
        self.replacement_event = asyncio.Event()
        self.begin_count = 0
        self.begin_changed = asyncio.Event()

    async def connect(self, config: object) -> None:
        self.trace.append(("bridge_connect", config))

    async def begin(self, text: str) -> None:
        self.begin_count += 1
        self.begin_changed.set()
        self.trace.append(("bridge_begin", text))

    async def wait_for_begin_count(self, count: int) -> None:
        async with asyncio.timeout(2):
            while self.begin_count < count:
                self.begin_changed.clear()
                if self.begin_count < count:
                    await self.begin_changed.wait()

    async def append_audio(self, pcm16: bytes) -> None:
        self.appended_audio.append(pcm16)
        self.trace.append(("bridge_audio", pcm16))

    async def commit_turn(self, *, instruction: str | None = None) -> None:
        self.commits.append(instruction)
        self.commit_event.set()
        self.trace.append(("bridge_commit", instruction))
        await self.incoming.put(
            FakeBridgeEvent(
                "input_turn_committed",
                {"turn_id": f"fake-turn-{len(self.commits)}"},
            )
        )

    async def cancel_response(self) -> None:
        self.cancel_count += 1
        self.trace.append(("bridge_cancel", None))

    async def replace_response(self, instruction: str) -> None:
        self.replacements.append(instruction)
        self.replacement_event.set()
        self.trace.append(("bridge_replace", instruction))

    async def wait_for_replacement(self) -> str:
        async with asyncio.timeout(2):
            while not self.replacements:
                self.replacement_event.clear()
                if not self.replacements:
                    await self.replacement_event.wait()
        return self.replacements[-1]

    async def events(self):
        while (event := await self.incoming.get()) is not None:
            yield event

    async def close(self) -> None:
        self.trace.append(("bridge_close", None))
        await self.incoming.put(None)

    async def push(self, event_type: str, **payload: Any) -> None:
        await self.incoming.put(FakeBridgeEvent(event_type, payload))


class FakeTransport:
    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace
        self.incoming: asyncio.Queue[BrowserMessage] = asyncio.Queue()
        self.events: list[dict[str, Any]] = []
        self.audio: list[bytes] = []
        self.audio_changed = asyncio.Event()
        self.closed = False

    async def receive(self) -> BrowserMessage:
        return await self.incoming.get()

    async def send_text(self, message: str) -> None:
        event = json.loads(message)
        self.events.append(event)
        self.trace.append(("browser_event", event))

    async def send_bytes(self, audio: bytes) -> None:
        self.audio.append(audio)
        self.audio_changed.set()
        self.trace.append(("browser_audio", audio))

    async def close(self, *, code: int = 1000, reason: str = "") -> None:
        self.closed = True
        self.trace.append(("browser_close", (code, reason)))

    async def push_json(self, payload: dict[str, Any]) -> None:
        await self.incoming.put(BrowserMessage.text(json.dumps(payload)))

    async def push_audio(self, audio: bytes) -> None:
        await self.incoming.put(BrowserMessage.audio(audio))

    async def wait_for_event(self, event_type: str) -> dict[str, Any]:
        async with asyncio.timeout(2):
            while True:
                for event in self.events:
                    if event["type"] == event_type:
                        return event
                await asyncio.sleep(0)

    async def wait_for_event_count(self, event_type: str, count: int) -> list[dict[str, Any]]:
        async with asyncio.timeout(2):
            while True:
                matches = [event for event in self.events if event["type"] == event_type]
                if len(matches) >= count:
                    return matches
                await asyncio.sleep(0)

    async def wait_for_audio(self, audio: bytes, *, timeout_seconds: float = 2) -> None:
        async with asyncio.timeout(timeout_seconds):
            while audio not in self.audio:
                self.audio_changed.clear()
                if audio not in self.audio:
                    await self.audio_changed.wait()


class FakeTurnEngine:
    state = "idle"
    active_speech_ms = 0

    async def process(self, pcm16: bytes) -> ProcessResult:
        result = ProcessResult()
        result.add_event(
            "speech_start",
            {"while_assistant_speaking": False, "prefix_ms": 0, "onset_ms": 96},
        )
        result.add_audio(pcm16)
        result.add_event(
            "speech_end",
            {"reason": "silence_timeout", "utterance_ms": 320, "silence_ms": 550},
        )
        return result


class FakeAudioPipeline:
    continuous_ambience = False

    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace

    def render_pre_roll(self) -> bytes:
        return b"pre-roll"

    def process_speech(self, pcm16: bytes) -> bytes:
        self.trace.append(("pipeline", pcm16))
        return b"processed:" + pcm16

    def silence_frame(self, sample_count: int) -> None:
        del sample_count
        return None


class FakeRecorder:
    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace
        self.offset = 0
        self.finalized = False
        self.start_ms_calls: list[tuple[str, int | None]] = []

    def append(self, track: str, pcm16: bytes, *, start_ms: int | None = None):
        self.start_ms_calls.append((track, start_ms))
        self.trace.append(("record", (track, pcm16)))
        start = self.offset
        self.offset += len(pcm16)
        return SimpleNamespace(
            start_ms=0,
            end_ms=max(1, len(pcm16) // 48),
            wav_byte_start=44 + start,
            wav_byte_end=44 + self.offset,
        )

    def reference(self, track: str, *, start_ms: int, end_ms: int):
        del track
        return SimpleNamespace(
            start_ms=start_ms,
            end_ms=end_ms,
            wav_byte_start=44,
            wav_byte_end=44 + max(2, end_ms - start_ms),
        )

    async def finalize(self):
        self.finalized = True
        return SimpleNamespace(uri="memory://manifest", to_dict=lambda: {})


class FakeRepository:
    def __init__(self) -> None:
        self.created: SessionStart | None = None
        self.connected: list[str] = []
        self.writes: list[object] = []
        self.writes_changed = asyncio.Event()
        self.finalized: list[tuple[str, str, str | None]] = []

    async def create_session(self, start: SessionStart):
        self.created = start
        return SimpleNamespace(id=start.id)

    async def mark_connected(self, session_id: str):
        self.connected.append(session_id)

    async def append_many(self, writes: object) -> tuple[str, ...]:
        batch = list(writes)  # type: ignore[arg-type]
        self.writes.extend(batch)
        self.writes_changed.set()
        return tuple(write.id for write in batch)

    async def finalize_session(
        self,
        session_id: str,
        *,
        status: str,
        end_reason: str | None = None,
        recording: object | None = None,
    ) -> None:
        assert recording is not None
        self.finalized.append((session_id, status, end_reason))


def test_question_shape_selects_the_reply_silence_class() -> None:
    assert (
        session_runtime_module._reply_class_for_question("Why are you going to the United States?")
        == "open"
    )
    assert (
        session_runtime_module._reply_class_for_question(
            "What exactly does your scholarship cover?"
        )
        == "open"
    )
    assert session_runtime_module._reply_class_for_question("Who is your sponsor?") == "closed"


def _runtime_plan() -> InterviewPlan:
    return InterviewPlan.model_validate(
        {
            "schema_version": 1,
            "plan_id": "plan_0123456789abcdef01234567",
            "case_file_id": "case-arjun",
            "case_file_version": 2,
            "visa_type": "F1",
            "persona_id": "strict",
            "persona_strategy": {
                "probe_weights": {
                    "finances": 1.5,
                    "university_choice": 1.0,
                    "academics": 0.9,
                    "post_study_intent": 1.4,
                },
                "follow_up_target": 1,
                "pacing": "fast",
            },
            "time_budget_sec": 240,
            "opening": "Pass your passport. Why are you going to the United States?",
            "probe_areas": [
                {
                    "area": "finances",
                    "risk_rationale": "The education loan amount must stay exact and consistent.",
                    "questions": ["What is the exact sanctioned loan amount?"],
                    "follow_up_branches": [
                        {
                            "condition_id": "family_support_only",
                            "question": "Give me the exact sanctioned amount.",
                            "answer_signals": ["family supports"],
                            "exclude_signals": ["lakh", "crore"],
                            "source": "question_bank",
                        }
                    ],
                    "wants": ["exact loan amount"],
                    "bank_entry_ids": ["F1-FI-006"],
                },
                {
                    "area": "university_choice",
                    "risk_rationale": (
                        "The university choice needs a specific case-grounded reason."
                    ),
                    "questions": ["Why did you choose Middlebrook State University?"],
                    "follow_up_branches": [
                        {
                            "condition_id": "generic_program_fit",
                            "question": "What is specific to this program?",
                            "answer_signals": ["good program"],
                            "exclude_signals": [],
                            "source": "question_bank",
                        }
                    ],
                    "wants": ["university-specific reason"],
                    "bank_entry_ids": ["F1-UC-001"],
                },
                {
                    "area": "academics",
                    "risk_rationale": "The gap year needs a concise and credible explanation.",
                    "questions": ["What did you do during your gap year?"],
                    "follow_up_branches": [
                        {
                            "condition_id": "vague_gap_activity",
                            "question": "Give me the dates and activity.",
                            "answer_signals": ["worked on myself"],
                            "exclude_signals": [],
                            "source": "question_bank",
                        }
                    ],
                    "wants": ["exact gap-year activity"],
                    "bank_entry_ids": ["F1-AC-001"],
                },
                {
                    "area": "post_study_intent",
                    "risk_rationale": "The return plan must identify a concrete India-based role.",
                    "questions": ["What will you do in India after graduation?"],
                    "follow_up_branches": [
                        {
                            "condition_id": "generic_return_plan",
                            "question": "Name the role and location in India.",
                            "answer_signals": ["return to india"],
                            "exclude_signals": ["bengaluru", "hyderabad", "delhi"],
                            "source": "question_bank",
                        }
                    ],
                    "wants": ["specific India return plan"],
                    "bank_entry_ids": ["F1-PS-001"],
                },
            ],
            "traps": [
                {
                    "id": "loan_amount_conflict",
                    "setup": "Ask for the sanctioned loan amount early.",
                    "probe": "Ask for the amount again near the end.",
                    "ground_truth": "The case contains INR 3.8M and INR 4M claims.",
                    "checks": "Both answers must match or explicitly reconcile the claims.",
                    "claim_values": [
                        {
                            "claim_id": "claim-loan-document",
                            "provenance": "extracted:loan-letter",
                            "display_value": "INR 38 lakh",
                            "normalized_amount": 3_800_000,
                            "currency": "INR",
                            "confidence": 0.98,
                        },
                        {
                            "claim_id": "claim-loan-manual",
                            "provenance": "user_entered",
                            "display_value": "INR 40 lakh",
                            "normalized_amount": 4_000_000,
                            "currency": "INR",
                            "confidence": 1.0,
                        },
                    ],
                    "armed": True,
                    "arming_evidence": {
                        "conflict_status": "unresolved",
                        "user_seen": True,
                        "semantic_values_differ": True,
                        "conflict_fingerprint": "a" * 64,
                        "minimum_claim_confidence": 0.98,
                        "confidence_threshold": 0.9,
                        "claim_ids": ["claim-loan-document", "claim-loan-manual"],
                    },
                }
            ],
            "interruption_policy": {"patience_sec": 11, "style": "terse direct re-ask"},
            "closing_behavior": "End abruptly and never speak a verdict aloud.",
            "history_notes": "No prior sessions; establish a baseline.",
            "archetypes": ["loan_funded", "planted_financial_conflict"],
            "selected_bank_entry_ids": [
                "F1-FI-006",
                "F1-UC-001",
                "F1-AC-001",
                "F1-PS-001",
            ],
        }
    )


def test_runtime_selects_follow_up_only_from_matching_answer_signals() -> None:
    branch = _runtime_plan().probe_areas[0].follow_up_branches[0]

    selected = session_runtime_module._select_follow_up_branch(
        (branch,),
        answer="My family supports the plan, but I have not stated the number yet.",
    )

    assert selected is not None
    assert selected["condition_id"] == "family_support_only"
    assert selected["question"] == "Give me the exact sanctioned amount."
    assert (
        session_runtime_module._select_follow_up_branch(
            (branch,),
            answer="My family supports me and the loan is thirty-eight lakh.",
        )
        is None
    )


def test_runtime_rechecks_every_trap_arming_invariant() -> None:
    trap = _runtime_plan().traps[0]

    assert session_runtime_module._trap_arming_failure_reasons(trap) == ()

    inert = trap.model_copy(update={"armed": False, "arming_evidence": None})
    assert "not_armed" in session_runtime_module._trap_arming_failure_reasons(inert)

    duplicate_value = trap.claim_values[1].model_copy(
        update={"normalized_amount": trap.claim_values[0].normalized_amount}
    )
    semantically_equal = trap.model_copy(
        update={"claim_values": (trap.claim_values[0], duplicate_value)}
    )
    assert "claim_values_not_semantically_distinct" in (
        session_runtime_module._trap_arming_failure_reasons(semantically_equal)
    )

    low_confidence_claim = trap.claim_values[0].model_copy(update={"confidence": 0.5})
    low_confidence = trap.model_copy(
        update={"claim_values": (low_confidence_claim, trap.claim_values[1])}
    )
    assert "claim_confidence_evidence_mismatch" in (
        session_runtime_module._trap_arming_failure_reasons(low_confidence)
    )


def _single_probe_plan() -> InterviewPlan:
    plan = _runtime_plan()
    return plan.model_copy(update={"probe_areas": plan.probe_areas[:1], "traps": ()})


async def _start_single_probe_session_at_closing(
    session_id: str,
) -> tuple[
    asyncio.Task[None],
    FakeTransport,
    FakeBridge,
    FakeRepository,
    InterviewPlan,
]:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _single_probe_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id=session_id,
            user_id="user-arjun",
            org_id="org-arjun",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2"},
            bridge_config={"model": "gpt-realtime-2"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": session_id,
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push(
        "input_transcript_done",
        turn_id="fake-turn-1",
        text="I am going to study computer science.",
    )
    await bridge.push("response_started", response_id="finance-question")
    await bridge.push(
        "output_transcript_done",
        response_id="finance-question",
        text=plan.probe_areas[0].questions[0],
    )
    await bridge.push("response_done", response_id="finance-question", status="completed")

    await transport.push_audio(b"final-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    await bridge.push(
        "input_transcript_done",
        turn_id="fake-turn-2",
        text="The sanctioned loan is forty lakh rupees.",
    )
    await transport.wait_for_event_count("user_transcript", 2)
    await bridge.push("response_started", response_id="finance-follow-up")
    await bridge.push(
        "output_transcript_done",
        response_id="finance-follow-up",
        text="Which bank sanctioned that loan, and when?",
    )
    await bridge.push("response_done", response_id="finance-follow-up", status="completed")

    await transport.push_audio(b"follow-up-answer")
    await transport.wait_for_event_count("turn_committed", 3)
    await bridge.push(
        "input_transcript_done",
        turn_id="fake-turn-3",
        text="State Bank sanctioned it in April.",
    )
    await transport.wait_for_event_count("user_transcript", 3)
    return task, transport, bridge, repository, plan


@pytest.mark.asyncio
async def test_session_persists_exact_case_persona_and_plan_context() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _runtime_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="planned-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id="case-arjun",
            case_file_version=2,
            case_snapshot={"identity": {"full_name": "Arjun Mehta"}},
            persona_id="strict",
            persona_version=1,
            persona_snapshot={"patience_ms": 11_000, "want_grace_ms": 7_000},
            plan=plan,
            prompt_snapshot={"rendered": "strict persona plus plan"},
            prompt_snapshot_sha256="a" * 64,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "planned-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert repository.created is not None
    assert repository.created.case_file_id == "case-arjun"
    assert repository.created.case_file_version == 2
    assert repository.created.case_snapshot == {"identity": {"full_name": "Arjun Mehta"}}
    assert repository.created.persona_id == "strict"
    assert repository.created.persona_version == 1
    assert repository.created.persona_snapshot["patience_ms"] == 11_000
    assert repository.created.plan_id == plan.plan_id
    assert repository.created.plan_schema_version == 1
    assert repository.created.plan_snapshot == plan.model_dump(mode="json")
    assert repository.created.prompt_snapshot == {"rendered": "strict persona plus plan"}
    assert repository.created.prompt_snapshot_sha256 == "a" * 64
    plan_loaded = next(
        write for write in repository.writes if getattr(write, "event_type", None) == "plan_loaded"
    )
    assert plan_loaded.payload == {
        "plan_id": plan.plan_id,
        "case_file_id": "case-arjun",
        "case_file_version": 2,
        "persona_id": "strict",
        "persona_version": 1,
        "probe_areas": [area.area for area in plan.probe_areas],
        "trap_ids": ["loan_amount_conflict"],
    }


@pytest.mark.asyncio
async def test_cancelled_empty_opener_retries_before_accepting_microphone() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="opener-retry-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=FakeRepository(),
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "opener-retry-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="cancelled-opener")
    await bridge.push(
        "response_done",
        response_id="cancelled-opener",
        status="cancelled",
    )
    await bridge.wait_for_begin_count(2)

    assert not any(event["type"] == "microphone_accepted" for event in transport.events)

    await bridge.push("response_started", response_id="replacement-opener")
    await bridge.push(
        "output_transcript_done",
        response_id="replacement-opener",
        text="Why are you going to the United States?",
    )
    await bridge.push(
        "response_done",
        response_id="replacement-opener",
        status="completed",
    )
    await transport.wait_for_event("microphone_accepted")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task


@pytest.mark.asyncio
async def test_plan_want_is_applied_to_the_active_user_turn() -> None:
    class CapturingInterruptionEngine:
        def __init__(self) -> None:
            self.turns: list[tuple[str, str | None]] = []

        def begin_turn(
            self,
            *,
            question_context: str,
            required_want: str | None = None,
            allow_transcriptless_want: bool = True,
        ) -> None:
            del allow_transcriptless_want
            self.turns.append((question_context, required_want))

        def evaluate(self, *, active_speech_ms: int, transcript: str) -> None:
            del active_speech_ms, transcript
            return None

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    plan = _runtime_plan()
    interruption_engine = CapturingInterruptionEngine()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="plan-want-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=FakeRepository(),
        recorder=FakeRecorder(trace),
        interruption_engine=interruption_engine,  # type: ignore[arg-type]
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "plan-want-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push(
        "output_transcript_done",
        text="Pass your passport. Why are you going to the United States?",
    )
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="finance-question")
    await bridge.push(
        "output_transcript_done",
        text="What is the exact sanctioned loan amount?",
    )
    await bridge.push("response_done", response_id="finance-question")
    await transport.wait_for_event_count("assistant_transcript_done", 2)
    await transport.push_audio(b"finance-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert interruption_engine.turns == [
        (
            "Pass your passport. Why are you going to the United States?",
            None,
        ),
        (
            "What is the exact sanctioned loan amount?",
            "exact loan amount",
        ),
    ]


@pytest.mark.asyncio
async def test_user_audio_after_commit_waits_for_the_officer_before_another_turn() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    recorder = FakeRecorder(trace)
    plan = _runtime_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="response-gated-turn-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=FakeRepository(),
        recorder=recorder,
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "response-gated-turn-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    try:
        await transport.wait_for_event("session_ready")
        await bridge.push("response_started", response_id="opener")
        await bridge.push("response_done", response_id="opener")
        await transport.wait_for_event("microphone_accepted")

        await transport.push_audio(b"opening-answer")
        await transport.wait_for_event_count("turn_committed", 1)
        await transport.push_audio(b"continued-before-officer-response")
        await asyncio.sleep(0.05)

        assert len(bridge.commits) == 1
        recorded = [payload for operation, payload in trace if operation == "record"]
        assert ("caller", b"continued-before-officer-response") in recorded

        await bridge.push(
            "response_done",
            response_id="empty-cancelled-response",
            status="cancelled",
        )
        await bridge.wait_for_begin_count(2)
        await bridge.push("response_started", response_id="retried-finance-question")
        await bridge.push(
            "output_transcript_done",
            response_id="retried-finance-question",
            text=plan.probe_areas[0].questions[0],
        )
        await bridge.push(
            "response_done",
            response_id="retried-finance-question",
            status="completed",
        )
        await transport.wait_for_event("assistant_transcript_done")
        await transport.push_audio(b"answer-after-empty-response")
        await transport.wait_for_event_count("turn_committed", 2)
        assert len(bridge.commits) == 2
        assert "Why did you choose Middlebrook State University?" in (bridge.commits[1] or "")
    finally:
        await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
        await task


@pytest.mark.asyncio
async def test_missing_response_start_retries_once_then_fails_the_session() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="response-start-timeout-session",
            user_id="user-1",
            org_id="org-1",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2.1"},
            bridge_config={"model": "gpt-realtime-2.1"},
            response_start_timeout_seconds=0.02,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "response-start-timeout-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )

    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_audio(b"answer-with-no-provider-response")
    await transport.wait_for_event_count("turn_committed", 1)

    await bridge.wait_for_begin_count(2)
    await asyncio.wait_for(task, timeout=1)

    assert bridge.begin_count == 2
    assert repository.finalized == [
        ("response-start-timeout-session", "failed", "runtime_loop_error")
    ]
    timeout_events = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "response_start_timeout"
    ]
    assert [event.payload["retry_count"] for event in timeout_events] == [0, 1]


@pytest.mark.asyncio
async def test_one_planned_audio_packet_can_commit_only_one_user_turn() -> None:
    class ObservablePlaybackState:
        def __init__(self) -> None:
            self._speaking = False
            self.started = asyncio.Event()

        @property
        def speaking(self) -> bool:
            return self._speaking

        @speaking.setter
        def speaking(self, value: bool) -> None:
            self._speaking = value
            if value:
                self.started.set()

    playback_state = ObservablePlaybackState()

    class EagerResponseBridge(FakeBridge):
        async def commit_turn(self, *, instruction: str | None = None) -> None:
            self.commits.append(instruction)
            self.commit_event.set()
            self.trace.append(("bridge_commit", instruction))
            await self.push(
                "response_started",
                response_id=f"eager-response-{len(self.commits)}",
            )
            await playback_state.started.wait()
            await self.push(
                "input_turn_committed",
                turn_id=f"fake-turn-{len(self.commits)}",
            )

    class CommitEveryProcessEngine:
        state = "idle"
        active_speech_ms = 0

        def __init__(self) -> None:
            self.process_count = 0

        async def process(self, pcm16: bytes) -> ProcessResult:
            self.process_count += 1
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": False,
                    "prefix_ms": 0,
                    "onset_ms": 0,
                },
            )
            result.add_audio(pcm16)
            result.add_event(
                "speech_end",
                {
                    "reason": "silence_timeout",
                    "utterance_ms": 320,
                    "silence_ms": 550,
                },
            )
            return result

        def force_interruption(self, request: object) -> ProcessResult:
            del request
            return ProcessResult()

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = EagerResponseBridge(trace)
    plan = _runtime_plan()
    turn_engine = CommitEveryProcessEngine()
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="single-packet-plan-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=turn_engine,
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
        playback_state=playback_state,  # type: ignore[arg-type]
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "single-packet-plan-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    try:
        await transport.wait_for_event("session_ready")
        await bridge.push("response_started", response_id="opener")
        await bridge.push("response_done", response_id="opener")
        await transport.wait_for_event("microphone_accepted")
        playback_state.started.clear()

        await transport.push_audio(b"x" * (FRAME_BYTES * 2))
        await transport.wait_for_event_count("turn_committed", 1)
        await asyncio.sleep(0.05)

        assert len(bridge.commits) == 1
        assert turn_engine.process_count == 1
        assert "consistency-trap setup" in (bridge.commits[0] or "").lower()
        assert plan.traps[0].setup in (bridge.commits[0] or "")
        assert "Why did you choose Middlebrook State University?" not in (bridge.commits[0] or "")
        await bridge.push("input_transcript_done", turn_id="fake-turn-1", text="Opening answer.")
        await transport.wait_for_event("user_transcript")
    finally:
        await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
        await task

    user_turn = next(write for write in repository.writes if getattr(write, "role", None) == "user")
    assert user_turn.audio_byte_end - user_turn.audio_byte_start == FRAME_BYTES
    assert sum(len(audio) for audio in bridge.appended_audio) == FRAME_BYTES


@pytest.mark.asyncio
async def test_deferred_provisional_response_done_is_drained_when_user_barges() -> None:
    class EagerManualAckBridge(FakeBridge):
        async def commit_turn(self, *, instruction: str | None = None) -> None:
            self.commits.append(instruction)
            self.commit_event.set()
            self.trace.append(("bridge_commit", instruction))
            if len(self.commits) == 1:
                await self.push("response_started", response_id="eager-first-response")

    class BargeThenCommitEngine:
        state = "idle"
        active_speech_ms = 0

        def __init__(self) -> None:
            self.process_count = 0

        async def process(self, pcm16: bytes) -> ProcessResult:
            self.process_count += 1
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": self.process_count == 2,
                    "prefix_ms": 0,
                    "onset_ms": 0,
                },
            )
            result.add_audio(pcm16)
            result.add_event(
                "speech_end",
                {
                    "reason": "silence_timeout",
                    "utterance_ms": 320,
                    "silence_ms": 550,
                },
            )
            return result

        def force_interruption(self, request: object) -> ProcessResult:
            del request
            return ProcessResult()

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = EagerManualAckBridge(trace)
    repository = FakeRepository()
    plan = _runtime_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="provisional-barge-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2"},
            bridge_config={"model": "gpt-realtime-2"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=BargeThenCommitEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "provisional-barge-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    try:
        await transport.wait_for_event("session_ready")
        await bridge.push("response_started", response_id="opener")
        await bridge.push(
            "output_transcript_done",
            response_id="opener",
            text=plan.opening,
        )
        await bridge.push("response_done", response_id="opener", status="completed")
        await transport.wait_for_event("microphone_accepted")

        await transport.push_audio(b"opening-answer")
        await transport.wait_for_event_count("turn_committed", 1)
        await bridge.push(
            "audio_delta",
            response_id="eager-first-response",
            audio=b"first-question-audio",
        )
        await transport.wait_for_event("assistant_audio_start")
        await bridge.push(
            "output_transcript_done",
            response_id="eager-first-response",
            text="What is the exact sanctioned loan amount?",
        )
        await bridge.push(
            "response_done",
            response_id="eager-first-response",
            status="completed",
        )
        await asyncio.sleep(0.05)

        await transport.push_audio(b"barge-answer")
        await transport.wait_for_event("barge_in")
        await transport.wait_for_event_count("turn_committed", 2)
        assert bridge.cancel_count == 1
        assert len(bridge.commits) == 2
        assert "Why did you choose Middlebrook State University?" in (bridge.commits[1] or "")

        await bridge.push("input_turn_committed", turn_id="provider-turn-1")
        await bridge.push("input_turn_committed", turn_id="provider-turn-2")
        await bridge.push(
            "input_transcript_done",
            turn_id="provider-turn-1",
            text="Opening answer.",
        )
        await bridge.push(
            "input_transcript_done",
            turn_id="provider-turn-2",
            text="Barged answer.",
        )
        await transport.wait_for_event_count("user_transcript", 2)

        await bridge.push("response_started", response_id="replacement-response")
        await bridge.push(
            "output_transcript_done",
            response_id="replacement-response",
            text="Why did you choose Middlebrook State University?",
        )
        await bridge.push(
            "response_done",
            response_id="replacement-response",
            status="completed",
        )
        await transport.wait_for_event_count("assistant_transcript_done", 3)
        await asyncio.sleep(0.05)

        assert runtime._active_response_key is None
        assert runtime.assistant_speaking is False
    finally:
        await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
        await task

    officer_turns = [
        write for write in repository.writes if getattr(write, "role", None) == "officer"
    ]
    interrupted = next(
        turn
        for turn in officer_turns
        if turn.transcript == "What is the exact sanctioned loan amount?"
    )
    replacement = next(
        turn
        for turn in officer_turns
        if turn.transcript == "Why did you choose Middlebrook State University?"
    )
    assert interrupted.interrupted is True
    assert replacement.interrupted is False
    assert interrupted.sequence < replacement.sequence


@pytest.mark.asyncio
async def test_persona_policy_interrupts_when_a_plan_want_is_missing() -> None:
    class ActiveTurnEngine:
        state = "active"

        def __init__(self) -> None:
            self.process_count = 0

        @property
        def active_speech_ms(self) -> int:
            return 11_000 if self.process_count > 2 else 0

        async def process(self, pcm16: bytes) -> ProcessResult:
            self.process_count += 1
            result = ProcessResult()
            if self.process_count <= 2:
                result.add_event(
                    "speech_start",
                    {
                        "while_assistant_speaking": False,
                        "prefix_ms": 0,
                        "onset_ms": 0,
                    },
                )
            result.add_audio(pcm16)
            if self.process_count == 1:
                result.add_event(
                    "speech_end",
                    {"reason": "silence_timeout", "utterance_ms": 500, "silence_ms": 550},
                )
            return result

        def force_interruption(self, request: object) -> ProcessResult:
            del request
            result = ProcessResult()
            result.add_event(
                "speech_end",
                {
                    "reason": "officer_interruption",
                    "utterance_ms": 11_000,
                    "silence_ms": 0,
                },
            )
            return result

    class EagerPersistenceBridge(FakeBridge):
        async def commit_turn(self, *, instruction: str | None = None) -> None:
            await super().commit_turn(instruction=instruction)
            if len(self.commits) == 2:
                await self.incoming.put(
                    FakeBridgeEvent(
                        "input_transcript_done",
                        {
                            "turn_id": "fake-turn-2",
                            "text": "My family discussed the loan and supports my education.",
                        },
                    )
                )
                await asyncio.sleep(0)

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = EagerPersistenceBridge(trace)
    repository = FakeRepository()
    plan = _runtime_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="persona-policy-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            persona_snapshot={
                "patience_ms": 11_000,
                "want_grace_ms": 7_000,
                "interruption_style": "terse direct re-ask",
            },
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=ActiveTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "persona-policy-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="finance-question")
    await bridge.push(
        "output_transcript_done",
        text="What is the exact sanctioned loan amount?",
    )
    await bridge.push("response_done", response_id="finance-question")
    await transport.wait_for_event_count("assistant_transcript_done", 1)
    await transport.push_audio(b"still-speaking-without-the-number")
    await bridge.push(
        "input_transcript_done",
        text="My family discussed the loan and supports my education.",
    )
    await transport.wait_for_event_count("user_transcript", 2)
    await transport.push_audio(b"continued-speech-without-the-number")
    interruption = await transport.wait_for_event("officer_interruption")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert interruption["reason"] == "missing_plan_want"
    assert interruption["required_want"] == "exact loan amount"
    assert "obtains: exact loan amount" in bridge.commits[-1]
    assert "Do not repeat the previous question verbatim" in bridge.commits[-1]
    browser_interruption_index = next(
        index
        for index, item in enumerate(trace)
        if item[0] == "browser_event" and item[1]["type"] == "officer_interruption"
    )
    forced_commit_index = next(
        index
        for index, item in enumerate(trace)
        if item[0] == "bridge_commit" and "obtains: exact loan amount" in str(item[1])
    )
    assert browser_interruption_index < forced_commit_index
    interruption_event = next(
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "officer_interruption"
    )
    interrupted_turn = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "user" and write.interrupted
    )
    assert interrupted_turn.metadata["officer_interruption"]["reason"] == ("missing_plan_want")
    assert interruption_event.payload["user_turn_sequence"] == interrupted_turn.sequence


@pytest.mark.asyncio
async def test_structured_plan_want_waits_for_patience_before_late_transcription() -> None:
    class ActiveTurnEngine:
        state = "active"

        def __init__(self) -> None:
            self.process_count = 0

        @property
        def active_speech_ms(self) -> int:
            return 11_000 if self.process_count > 1 else 0

        async def process(self, pcm16: bytes) -> ProcessResult:
            self.process_count += 1
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": False,
                    "prefix_ms": 0,
                    "onset_ms": 0,
                },
            )
            result.add_audio(pcm16)
            if self.process_count == 1:
                result.add_event(
                    "speech_end",
                    {"reason": "silence_timeout", "utterance_ms": 500, "silence_ms": 550},
                )
            return result

        def force_interruption(self, request: object) -> ProcessResult:
            del request
            result = ProcessResult()
            result.add_event(
                "speech_end",
                {
                    "reason": "officer_interruption",
                    "utterance_ms": 11_000,
                    "silence_ms": 0,
                },
            )
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _runtime_plan()
    required_want = "Clear, non-memorized explanation of return intent"
    first_probe = plan.probe_areas[0].model_copy(
        update={
            "questions": ("What will you do after graduation?",),
            "wants": (required_want,),
        }
    )
    plan = plan.model_copy(
        update={
            "probe_areas": (first_probe, *plan.probe_areas[1:]),
            "traps": (),
        }
    )
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="plan-want-deadline-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            persona_snapshot={
                "patience_ms": 11_000,
                "want_grace_ms": 7_000,
                "interruption_style": "terse direct re-ask",
            },
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=ActiveTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "plan-want-deadline-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await transport.wait_for_event_count("user_transcript", 1)
    await bridge.push("response_started", response_id="return-intent-question")
    await bridge.push(
        "output_transcript_done",
        text="What will you do after graduation?",
    )
    await bridge.push("response_done", response_id="return-intent-question")
    await transport.wait_for_event_count("assistant_transcript_done", 1)

    await transport.push_audio(b"continuous-answer-without-live-transcription")
    interruption = await transport.wait_for_event("officer_interruption")
    await transport.wait_for_event_count("turn_committed", 2)
    await bridge.push(
        "input_transcript_done",
        text="I intend to return to India and build my career there.",
    )
    await transport.wait_for_event_count("user_transcript", 2)
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert interruption["reason"] == "patience_budget"
    assert interruption["required_want"] == required_want
    assert interruption["user_speech_duration_ms"] == 11_000
    assert "Do not repeat the previous question verbatim" in bridge.commits[-1]
    interruption_event = next(
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "officer_interruption"
    )
    interrupted_turn = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "user" and write.interrupted
    )
    assert interruption_event.payload["reason"] == "patience_budget"
    assert interruption_event.payload["user_turn_sequence"] == interrupted_turn.sequence
    assert interrupted_turn.metadata["officer_interruption"]["reason"] == "patience_budget"


@pytest.mark.asyncio
async def test_short_case_file_contradiction_forces_the_next_officer_challenge() -> None:
    class BlockingChallengeRepository(FakeRepository):
        def __init__(self) -> None:
            super().__init__()
            self.challenge_write_started = asyncio.Event()
            self.release_challenge_write = asyncio.Event()

        async def append_many(self, writes: object) -> tuple[str, ...]:
            batch = list(writes)  # type: ignore[arg-type]
            if any(
                getattr(write, "event_type", None) == "case_contradiction_challenge"
                for write in batch
            ):
                self.challenge_write_started.set()
                await self.release_challenge_write.wait()
            self.writes.extend(batch)
            return tuple(write.id for write in batch)

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = BlockingChallengeRepository()
    base_plan = _runtime_plan()
    trap = base_plan.traps[0].model_copy(
        update={
            "setup": "What is the exact sanctioned education-loan amount?",
            "probe": (
                "Your sanction letter shows INR 38 lakh, but you previously stated "
                "INR 40 lakh. Which amount is correct, and why did your answer change?"
            ),
            "ground_truth": ("Unresolved case-file conflict between INR 38 lakh and INR 40 lakh."),
            "claim_values": (
                TrapClaimValue(
                    claim_id="claim-loan-document",
                    provenance="extracted:loan-letter",
                    display_value="INR 38 lakh",
                    normalized_amount=3_800_000,
                    currency="INR",
                    confidence=0.98,
                ),
                TrapClaimValue(
                    claim_id="claim-loan-manual",
                    provenance="user_entered",
                    display_value="INR 40 lakh",
                    normalized_amount=4_000_000,
                    currency="INR",
                    confidence=1.0,
                ),
            ),
        }
    )
    second_trap = ConsistencyTrap(
        id="admission_consistency",
        setup="What exact university and program admitted you?",
        probe="Why does that program fit your background?",
        ground_truth="Admitted to MS Computer Science at Middlebrook State University.",
        checks="Both answers must match the versioned admission facts.",
    )
    plan = base_plan.model_copy(update={"traps": (trap, second_trap)})
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="case-contradiction-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "case-contradiction-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="trap-setup")
    await bridge.push(
        "output_transcript_done",
        response_id="trap-setup",
        text="What is the exact sanctioned education-loan amount?",
    )
    await bridge.push("response_done", response_id="trap-setup", status="completed")

    await transport.push_audio(b"short-forty-lakh-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    assert "persisted case-file amounts: INR 38 lakh and INR 40 lakh" in (bridge.commits[-1] or "")
    await bridge.push("response_started", response_id="generic-follow-up")
    await bridge.push(
        "audio_delta",
        response_id="generic-follow-up",
        audio=b"generic-follow-up-audio",
    )
    await transport.wait_for_event("assistant_audio_start")
    await bridge.push(
        "input_transcript_done",
        text="My education loan is forty lakh rupees.",
    )
    await repository.challenge_write_started.wait()
    try:
        replacement = await bridge.wait_for_replacement()
        assert any(
            event["type"] == "assistant_audio_clear"
            and event["reason"] == "case_contradiction_challenge"
            for event in transport.events
        )
    finally:
        repository.release_challenge_write.set()
    await bridge.push("response_done", response_id="generic-follow-up", status="cancelled")
    await bridge.push("response_started", response_id="contradiction-follow-up")
    follow_up = (
        "Your sanction letter shows thirty-eight lakh, but you just said forty lakh. "
        "Which amount is correct, and why are they different?"
    )
    await bridge.push(
        "output_transcript_done",
        response_id="contradiction-follow-up",
        text=follow_up,
    )
    await bridge.push("response_done", response_id="contradiction-follow-up", status="completed")
    await transport.wait_for_event_count("assistant_transcript_done", 3)

    await transport.push_audio(b"contradiction-reply")
    await transport.wait_for_event_count("turn_committed", 3)
    assert "Why did you choose Middlebrook State University?" in (bridge.commits[-1] or "")
    await bridge.push(
        "input_transcript_done",
        text="The sanction letter amount is thirty-eight lakh rupees.",
    )
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert "38 lakh" in replacement
    assert "40 lakh" in replacement
    persisted = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "case_contradiction_challenge"
    ]
    assert len(persisted) == 1
    assert persisted[0].payload["reason"] == "high_confidence_case_contradiction"
    assert persisted[0].payload["trap_id"] == "loan_amount_conflict"
    assert persisted[0].payload["answered_amount"] == 4_000_000
    assert persisted[0].payload["conflicting_amounts"] == [3_800_000]
    assert persisted[0].payload["user_turn_sequence"] == 4
    user_turn = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "user"
        and write.transcript == "My education loan is forty lakh rupees."
    )
    assert user_turn.metadata["contradiction_challenge"]["trap_id"] == "loan_amount_conflict"
    challenge_reply = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "user"
        and write.transcript == "The sanction letter amount is thirty-eight lakh rupees."
    )
    assert challenge_reply.metadata["contradiction_challenge_reply_to"] == ("loan_amount_conflict")
    suppressed = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "consistency_trap_suppressed"
    ]
    assert any(
        event.payload["trap_id"] == "admission_consistency"
        and "not_armed" in event.payload["failure_reasons"]
        for event in suppressed
    )
    officer_turns = [
        write for write in repository.writes if getattr(write, "role", None) == "officer"
    ]
    assert officer_turns[-1].transcript == follow_up


@pytest.mark.asyncio
async def test_case_contradiction_race_skips_challenge_without_failing_session() -> None:
    class BlockingClearTransport(FakeTransport):
        def __init__(self, trace: list[tuple[str, Any]]) -> None:
            super().__init__(trace)
            self.challenge_clear_started = asyncio.Event()
            self.release_challenge_clear = asyncio.Event()

        async def send_text(self, message: str) -> None:
            await super().send_text(message)
            event = json.loads(message)
            if event.get("type") == "assistant_audio_clear" and event.get("reason") == (
                "case_contradiction_challenge"
            ):
                self.challenge_clear_started.set()
                await self.release_challenge_clear.wait()

    class InputTurnRaceBridge(FakeBridge):
        def __init__(self, trace: list[tuple[str, Any]]) -> None:
            super().__init__(trace)
            self.input_turn_active = False
            self.input_turn_started = asyncio.Event()
            self.replacement_attempts = 0

        @property
        def response_replacement_ready(self) -> bool:
            return not self.input_turn_active

        async def append_audio(self, pcm16: bytes) -> None:
            self.input_turn_active = True
            self.input_turn_started.set()
            await super().append_audio(pcm16)

        async def commit_turn(self, *, instruction: str | None = None) -> None:
            await super().commit_turn(instruction=instruction)
            self.input_turn_active = False

        async def replace_response(self, instruction: str) -> None:
            self.replacement_attempts += 1
            if self.input_turn_active:
                raise BridgeStateError(
                    "cannot replace a response during an active Gemini input turn"
                )
            await super().replace_response(instruction)

    class RaceTurnEngine(FakeTurnEngine):
        hold_input_turn_open = False

        async def process(self, pcm16: bytes) -> ProcessResult:
            if not self.hold_input_turn_open:
                return await super().process(pcm16)
            result = ProcessResult()
            result.add_audio(pcm16)
            return result

    trace: list[tuple[str, Any]] = []
    transport = BlockingClearTransport(trace)
    bridge = InputTurnRaceBridge(trace)
    turn_engine = RaceTurnEngine()
    repository = FakeRepository()
    base_plan = _runtime_plan()
    trap = base_plan.traps[0].model_copy(
        update={
            "setup": "What is the exact sanctioned education-loan amount?",
            "probe": (
                "Your sanction letter shows INR 38 lakh, but you previously stated "
                "INR 40 lakh. Which amount is correct, and why did your answer change?"
            ),
            "ground_truth": ("Unresolved case-file conflict between INR 38 lakh and INR 40 lakh."),
            "claim_values": (
                TrapClaimValue(
                    claim_id="claim-loan-document",
                    provenance="extracted:loan-letter",
                    display_value="INR 38 lakh",
                    normalized_amount=3_800_000,
                    currency="INR",
                    confidence=0.98,
                ),
                TrapClaimValue(
                    claim_id="claim-loan-manual",
                    provenance="user_entered",
                    display_value="INR 40 lakh",
                    normalized_amount=4_000_000,
                    currency="INR",
                    confidence=1.0,
                ),
            ),
        }
    )
    plan = base_plan.model_copy(update={"traps": (trap,)})
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="case-contradiction-race-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=turn_engine,
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "case-contradiction-race-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="trap-setup")
    await bridge.push(
        "output_transcript_done",
        response_id="trap-setup",
        text="What is the exact sanctioned education-loan amount?",
    )
    await bridge.push("response_done", response_id="trap-setup", status="completed")

    await transport.push_audio(b"short-forty-lakh-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    await bridge.push("response_started", response_id="generic-follow-up")
    await bridge.push(
        "audio_delta",
        response_id="generic-follow-up",
        audio=b"generic-follow-up-audio",
    )
    await transport.wait_for_event("assistant_audio_start")
    await bridge.push(
        "input_transcript_done",
        text="My education loan is forty lakh rupees.",
    )
    await transport.challenge_clear_started.wait()

    turn_engine.hold_input_turn_open = True
    bridge.input_turn_started.clear()
    await transport.push_audio(b"new-gemini-input-turn")
    await bridge.input_turn_started.wait()
    transport.release_challenge_clear.set()

    await transport.wait_for_event_count("user_transcript", 2)
    turn_engine.hold_input_turn_open = False
    await transport.push_audio(b"finish-raced-input-turn")
    await transport.wait_for_event_count("turn_committed", 3)
    await bridge.push(
        "input_transcript_done",
        text="I was beginning my next answer.",
    )
    await bridge.push("response_started", response_id="post-race-follow-up")
    await bridge.push(
        "output_transcript_done",
        response_id="post-race-follow-up",
        text="Continue with your next answer.",
    )
    await bridge.push("response_done", response_id="post-race-follow-up", status="completed")
    await transport.wait_for_event_count("assistant_transcript_done", 3)
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    persisted_successes = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "case_contradiction_challenge"
    ]
    persisted_skips = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "case_contradiction_challenge_skipped"
    ]
    user_turn = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "user"
        and write.transcript == "My education loan is forty lakh rupees."
    )
    assert bridge.replacement_attempts == 1
    assert bridge.replacements == []
    assert persisted_successes == []
    assert len(persisted_skips) == 1
    assert persisted_skips[0].payload["skip_reason"] == "provider_input_active"
    assert "contradiction_challenge" not in user_turn.metadata
    assert runtime._challenged_trap_ids == set()
    assert runtime._expected_contradiction_answer is None
    assert repository.finalized == [
        ("case-contradiction-race-session", "completed", "officer_completed")
    ]


@pytest.mark.asyncio
async def test_probe_transitions_inject_next_question_and_trigger_typing() -> None:
    class TypingAudioPipeline(FakeAudioPipeline):
        def __init__(self, trace: list[tuple[str, Any]]) -> None:
            super().__init__(trace)
            self.typing_triggers = 0

        def trigger_probe_transition_typing(self) -> bool:
            self.typing_triggers += 1
            return True

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _runtime_plan()
    audio_pipeline = TypingAudioPipeline(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="probe-transition-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=audio_pipeline,
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "probe-transition-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push(
        "output_transcript_done",
        text="Pass your passport. Why are you going to the United States?",
    )
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going for an MS in computer science.")
    await bridge.push("response_started", response_id="finance-question")
    await bridge.push(
        "output_transcript_done",
        text="What is the exact sanctioned loan amount?",
    )
    await bridge.push("response_done", response_id="finance-question")
    await transport.wait_for_event_count("assistant_transcript_done", 2)

    await transport.push_audio(b"finance-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert "consistency-trap setup" in (bridge.commits[0] or "").lower()
    assert "Ask for the sanctioned loan amount early." in (bridge.commits[0] or "")
    assert "Why did you choose Middlebrook State University?" in (bridge.commits[1] or "")
    assert audio_pipeline.typing_triggers == 2
    transitions = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "probe_area_transition"
    ]
    assert [
        (event.payload["previous_area"], event.payload["current_area"]) for event in transitions
    ] == [
        ("opening", "finances"),
        ("finances", "university_choice"),
    ]
    assert all(event.payload["typing_triggered"] is True for event in transitions)


@pytest.mark.asyncio
async def test_trap_setup_and_probe_answers_are_persisted_against_the_plan() -> None:
    class TypingAudioPipeline(FakeAudioPipeline):
        def trigger_probe_transition_typing(self) -> bool:
            return True

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _runtime_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="trap-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=TypingAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "trap-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", text=plan.opening)
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    async def answer_then_question(
        answer_number: int,
        answer: str,
        question: str | None,
    ) -> None:
        await transport.push_audio(f"answer-{answer_number}".encode())
        await transport.wait_for_event_count("turn_committed", answer_number)
        await bridge.push("input_transcript_done", text=answer)
        if question is None:
            return
        await bridge.push("response_started", response_id=f"question-{answer_number}")
        await bridge.push("output_transcript_done", text=question)
        await bridge.push("response_done", response_id=f"question-{answer_number}")
        await transport.wait_for_event_count("assistant_transcript_done", answer_number + 1)
        async with asyncio.timeout(2):
            while runtime._awaiting_officer_response or runtime.assistant_speaking:
                repository.writes_changed.clear()
                if not runtime._awaiting_officer_response and not runtime.assistant_speaking:
                    break
                await repository.writes_changed.wait()

    trap_setup_question = "What is the exact sanctioned education-loan amount?"
    trap_probe_question = (
        "Your sanction letter shows thirty-eight lakh, but you said forty lakh. "
        "Which amount is correct?"
    )
    await answer_then_question(
        1,
        "I am going for an MS in computer science.",
        trap_setup_question,
    )
    await answer_then_question(
        2,
        "The file shows both thirty-eight lakh and forty lakh entries to reconcile.",
        plan.probe_areas[1].questions[0],
    )
    await answer_then_question(
        3,
        "It is a good program for my goals.",
        "Which curriculum feature is specific to your goals?",
    )
    await answer_then_question(
        4,
        "Its applied systems lab matches my prior projects.",
        plan.probe_areas[2].questions[0],
    )
    await answer_then_question(
        5,
        "I worked on myself during the gap.",
        "Give me the exact dates and activity.",
    )
    await answer_then_question(
        6,
        "From June to December I worked as a junior developer.",
        plan.probe_areas[3].questions[0],
    )
    await answer_then_question(
        7,
        "I will return to India for a software role.",
        "Name the role and location in India.",
    )
    await answer_then_question(
        8,
        "I will join a platform engineering team in Bengaluru.",
        trap_probe_question,
    )
    await answer_then_question(9, "The sanctioned loan is thirty-eight lakh rupees.", None)
    await bridge.push("response_started", response_id="closing")
    await bridge.push(
        "output_transcript_done",
        text="Your visa is approved. The interview is complete.",
    )
    await bridge.push("response_done", response_id="closing")
    await asyncio.wait_for(task, timeout=2)

    trap_events = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "trap_answer_observed"
    ]
    delivered_follow_ups = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "contextual_follow_up_delivered"
    ]
    completed_follow_ups = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "contextual_follow_up_completed"
    ]
    assert len(delivered_follow_ups) == len(completed_follow_ups) == 3
    assert all(event.payload["answer_excerpt"] for event in delivered_follow_ups)
    assert all(
        event.payload["answer_excerpt_sha256"]
        == hashlib.sha256(event.payload["answer_excerpt"].encode()).hexdigest()
        for event in delivered_follow_ups
    )
    assert [
        (event.payload["trap_id"], event.payload["phase"], event.payload["answer"])
        for event in trap_events
    ] == [
        (
            "loan_amount_conflict",
            "setup",
            "The file shows both thirty-eight lakh and forty lakh entries to reconcile.",
        ),
        (
            "loan_amount_conflict",
            "probe",
            "The sanctioned loan is thirty-eight lakh rupees.",
        ),
    ]
    trap = plan.traps[0]
    ground_truth_sha256 = hashlib.sha256(trap.ground_truth.encode("utf-8")).hexdigest()
    assert [event.payload["officer_turn_sequence"] for event in trap_events] == [3, 17]
    assert [event.payload["ground_truth_sha256"] for event in trap_events] == [
        ground_truth_sha256,
        ground_truth_sha256,
    ]
    assert [event.payload["trap_directive_sha256"] for event in trap_events] == [
        hashlib.sha256(trap.setup.encode("utf-8")).hexdigest(),
        hashlib.sha256(trap.probe.encode("utf-8")).hexdigest(),
    ]
    assert "consistency-trap setup" in (bridge.commits[0] or "").lower()
    assert plan.probe_areas[1].questions[0] in (bridge.commits[1] or "")
    assert "Ask exactly one contextual follow-up" in (bridge.commits[2] or "")
    assert plan.probe_areas[2].questions[0] in (bridge.commits[3] or "")
    assert plan.probe_areas[3].questions[0] in (bridge.commits[5] or "")
    assert "consistency-trap probe" in (bridge.commits[7] or "").lower()
    assert repository.finalized == [("trap-session", "completed", "officer_completed")]
    user_turns = [write for write in repository.writes if getattr(write, "role", None) == "user"]
    setup_turn = next(
        turn
        for turn in user_turns
        if turn.metadata.get("trap_phases")
        == [{"trap_id": "loan_amount_conflict", "phase": "setup"}]
    )
    probe_turn = next(
        turn
        for turn in user_turns
        if turn.metadata.get("trap_phases")
        == [{"trap_id": "loan_amount_conflict", "phase": "probe"}]
    )
    university_follow_up_turn = next(
        turn
        for turn in user_turns
        if turn.transcript == "Its applied systems lab matches my prior projects."
    )
    final_area_turn = next(
        turn
        for turn in user_turns
        if turn.transcript == "I will return to India for a software role."
    )
    assert university_follow_up_turn.metadata["trap_phases"] == []
    assert university_follow_up_turn.metadata["officer_turn_sequence"] == 7
    assert university_follow_up_turn.metadata["follow_up"]["probe_area"] == ("university_choice")
    assert final_area_turn.metadata["trap_phases"] == []
    assert final_area_turn.metadata["officer_turn_sequence"] == 13
    assert setup_turn.metadata["trap_phases"] == [
        {"trap_id": "loan_amount_conflict", "phase": "setup"}
    ]
    assert setup_turn.metadata["officer_turn_sequence"] == 3
    setup_link = setup_turn.metadata["trap_links"][0]
    assert setup_link["trap_id"] == "loan_amount_conflict"
    assert setup_link["phase"] == "setup"
    assert setup_link["ground_truth_sha256"] == ground_truth_sha256
    assert (
        setup_link["trap_directive_sha256"]
        == hashlib.sha256(trap.setup.encode("utf-8")).hexdigest()
    )
    assert len(setup_link["arming_evidence_sha256"]) == 64
    assert probe_turn.metadata["trap_phases"] == [
        {"trap_id": "loan_amount_conflict", "phase": "probe"}
    ]
    assert probe_turn.metadata["officer_turn_sequence"] == 17
    probe_link = probe_turn.metadata["trap_links"][0]
    assert probe_link["trap_id"] == "loan_amount_conflict"
    assert probe_link["phase"] == "probe"
    assert probe_link["ground_truth_sha256"] == ground_truth_sha256
    assert (
        probe_link["trap_directive_sha256"]
        == hashlib.sha256(trap.probe.encode("utf-8")).hexdigest()
    )
    assert len(probe_link["arming_evidence_sha256"]) == 64


@pytest.mark.asyncio
async def test_plan_auto_completion_requires_the_non_cancelled_closing_response() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _single_probe_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="closing-response-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2"},
            bridge_config={"model": "gpt-realtime-2"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "closing-response-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="finance-question")
    await bridge.push(
        "output_transcript_done",
        response_id="finance-question",
        text=plan.probe_areas[0].questions[0],
    )
    await bridge.push("response_done", response_id="finance-question", status="completed")

    await transport.push_audio(b"final-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    await bridge.push("input_transcript_done", text="The sanctioned loan is forty lakh rupees.")
    await bridge.push("response_started", response_id="finance-follow-up")
    await bridge.push(
        "output_transcript_done",
        response_id="finance-follow-up",
        text="Which bank sanctioned that loan, and when?",
    )
    await bridge.push("response_done", response_id="finance-follow-up", status="completed")
    await transport.push_audio(b"follow-up-answer")
    await transport.wait_for_event_count("turn_committed", 3)
    await bridge.push("input_transcript_done", text="State Bank sanctioned it in April.")

    # A late duplicate is correlatable only when its response ID was already
    # started and finished. A new unseen ID represents a no-start response and
    # intentionally consumes the bounded retry for the active expectation.
    await bridge.push(
        "response_done",
        response_id="finance-follow-up",
        status="completed",
    )
    await asyncio.sleep(0.05)
    assert not task.done()
    assert bridge.begin_count == 1

    await bridge.push("response_started", response_id="cancelled-closing")
    await bridge.push(
        "response_done",
        response_id="cancelled-closing",
        status="cancelled",
    )
    await asyncio.sleep(0.05)
    assert not task.done()

    await bridge.wait_for_begin_count(2)
    assert len(bridge.commits) == 3

    await bridge.push("response_started", response_id="replacement-closing")
    await bridge.push(
        "output_transcript_done",
        response_id="replacement-closing",
        text="Your visa is approved. The interview is complete.",
    )
    await bridge.push(
        "response_done",
        response_id="replacement-closing",
        status="completed",
    )
    await asyncio.wait_for(task, timeout=2)

    assert repository.finalized == [("closing-response-session", "completed", "officer_completed")]


@pytest.mark.asyncio
async def test_plan_completion_retries_a_closing_turn_without_a_spoken_verdict() -> None:
    task, transport, bridge, repository, _plan = await _start_single_probe_session_at_closing(
        "missing-verdict-closing-session"
    )
    try:
        await bridge.push("response_started", response_id="missing-verdict-closing")
        await bridge.push(
            "output_transcript_done",
            response_id="missing-verdict-closing",
            text="Thank you. The interview is complete.",
        )
        await bridge.push(
            "response_done",
            response_id="missing-verdict-closing",
            status="completed",
        )
        await bridge.wait_for_begin_count(2)

        assert not task.done()
        assert repository.finalized == []

        await bridge.push("response_started", response_id="verdict-closing")
        await bridge.push(
            "output_transcript_done",
            response_id="verdict-closing",
            text="I cannot approve your visa under section 214(b).",
        )
        await bridge.push(
            "response_done",
            response_id="verdict-closing",
            status="completed",
        )
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
            await task

    assert repository.finalized == [
        ("missing-verdict-closing-session", "completed", "officer_completed")
    ]


@pytest.mark.asyncio
async def test_completed_closing_without_a_started_response_retries() -> None:
    task, transport, bridge, repository, _plan = await _start_single_probe_session_at_closing(
        "no-start-closing-session"
    )
    try:
        await bridge.push("response_done", status="completed")
        await bridge.wait_for_begin_count(2)

        assert not task.done()
        assert repository.finalized == []

        await bridge.push("response_started", response_id="replacement-closing")
        await bridge.push(
            "output_transcript_done",
            response_id="replacement-closing",
            text="Your visa is approved. The interview is complete.",
        )
        await bridge.push(
            "response_done",
            response_id="replacement-closing",
            status="completed",
        )
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
            await task

    assert repository.finalized == [("no-start-closing-session", "completed", "officer_completed")]


@pytest.mark.asyncio
async def test_completed_closing_with_an_unstarted_response_id_retries() -> None:
    task, transport, bridge, repository, _plan = await _start_single_probe_session_at_closing(
        "unstarted-id-closing-session"
    )
    try:
        await bridge.push(
            "response_done",
            response_id="unstarted-closing-response",
            status="completed",
        )
        await bridge.wait_for_begin_count(2)

        assert not task.done()
        assert repository.finalized == []

        await bridge.push("response_started", response_id="replacement-closing")
        await bridge.push(
            "output_transcript_done",
            response_id="replacement-closing",
            text="Your visa is approved. The interview is complete.",
        )
        await bridge.push(
            "response_done",
            response_id="replacement-closing",
            status="completed",
        )
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
            await task

    assert repository.finalized == [
        ("unstarted-id-closing-session", "completed", "officer_completed")
    ]


@pytest.mark.asyncio
async def test_completed_started_but_empty_closing_retries() -> None:
    task, transport, bridge, repository, _plan = await _start_single_probe_session_at_closing(
        "empty-started-closing-session"
    )
    try:
        await bridge.push("response_started", response_id="empty-closing")
        await bridge.push(
            "response_done",
            response_id="empty-closing",
            status="completed",
        )
        await bridge.wait_for_begin_count(2)

        assert not task.done()
        assert repository.finalized == []

        await bridge.push("response_started", response_id="replacement-closing")
        await bridge.push(
            "output_transcript_done",
            response_id="replacement-closing",
            text="Your visa is approved. The interview is complete.",
        )
        await bridge.push(
            "response_done",
            response_id="replacement-closing",
            status="completed",
        )
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
            await task

    assert repository.finalized == [
        ("empty-started-closing-session", "completed", "officer_completed")
    ]


@pytest.mark.asyncio
async def test_closing_waits_for_late_azure_final_user_transcript() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _single_probe_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="late-final-transcript-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2"},
            bridge_config={"model": "gpt-realtime-2"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "late-final-transcript-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event_count("turn_committed", 1)
    await bridge.push("input_transcript_done", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="finance-question")
    await bridge.push(
        "output_transcript_done",
        response_id="finance-question",
        text=plan.probe_areas[0].questions[0],
    )
    await bridge.push("response_done", response_id="finance-question", status="completed")

    await transport.push_audio(b"final-answer")
    await transport.wait_for_event_count("turn_committed", 2)
    await bridge.push(
        "input_transcript_done",
        turn_id="fake-turn-2",
        text="The sanctioned loan is forty lakh rupees.",
    )
    await bridge.push("response_started", response_id="finance-follow-up")
    await bridge.push(
        "output_transcript_done",
        response_id="finance-follow-up",
        text="Which bank sanctioned that loan, and when?",
    )
    await bridge.push("response_done", response_id="finance-follow-up", status="completed")

    await transport.push_audio(b"late-follow-up-answer")
    await transport.wait_for_event_count("turn_committed", 3)
    await bridge.push("response_started", response_id="closing")
    await bridge.push(
        "output_transcript_done",
        response_id="closing",
        text="Your visa is approved. The interview is complete.",
    )
    await bridge.push("response_done", response_id="closing", status="completed")
    await asyncio.sleep(0.05)
    assert not task.done()

    await bridge.push(
        "input_transcript_done",
        turn_id="fake-turn-3",
        text="State Bank sanctioned it in April.",
    )
    await asyncio.wait_for(task, timeout=2)

    user_turns = [write for write in repository.writes if getattr(write, "role", None) == "user"]
    assert [turn.transcript for turn in user_turns] == [
        "I am going to study computer science.",
        "The sanctioned loan is forty lakh rupees.",
        "State Bank sanctioned it in April.",
    ]
    ordered_turns = sorted(
        (write for write in repository.writes if getattr(write, "role", None)),
        key=lambda write: write.sequence,
    )
    assert [(turn.role, turn.transcript) for turn in ordered_turns] == [
        ("officer", plan.opening),
        ("user", "I am going to study computer science."),
        ("officer", plan.probe_areas[0].questions[0]),
        ("user", "The sanctioned loan is forty lakh rupees."),
        ("officer", "Which bank sanctioned that loan, and when?"),
        ("user", "State Bank sanctioned it in April."),
        ("officer", "Your visa is approved. The interview is complete."),
    ]
    assert repository.finalized == [
        ("late-final-transcript-session", "completed", "officer_completed")
    ]


@pytest.mark.asyncio
async def test_session_gates_microphone_and_orders_officer_audio_pipeline() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    recorder = FakeRecorder(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="session-1",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=recorder,
    )

    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "session-1",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")

    await transport.push_audio(b"discarded-before-opener")
    await asyncio.sleep(0)
    assert bridge.appended_audio == []

    await bridge.push(
        "error",
        error_code="response_cancel_not_active",
        message="There is no active response to cancel.",
        fatal=False,
    )
    await bridge.push("response_started")
    await bridge.push("audio_delta", audio=b"raw-officer")
    await bridge.push("output_transcript_done", text="Why are you going to the United States?")
    await bridge.push("response_done")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"accepted-user-audio")
    await asyncio.wait_for(bridge.commit_event.wait(), timeout=2)
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert bridge.appended_audio == [b"accepted-user-audio"]
    assert bridge.commits == [None]
    assert b"pre-roll" in transport.audio
    assert b"processed:raw-officer" in transport.audio
    pipeline_index = trace.index(("pipeline", b"raw-officer"))
    record_index = trace.index(("record", ("officer", b"processed:raw-officer")))
    browser_index = trace.index(("browser_audio", b"processed:raw-officer"))
    assert pipeline_index < record_index < browser_index
    assert repository.created is not None
    assert repository.created.persona_id == "neutral"
    audio_event = next(
        write for write in repository.writes if getattr(write, "event_type", None) == "audio_delta"
    )
    assert audio_event.payload["audio_bytes"] == len(b"raw-officer")
    assert "audio" not in audio_event.payload
    config_snapshot = next(
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "config_snapshot"
    )
    assert config_snapshot.payload["persona_id"] == "neutral"
    assert config_snapshot.payload["model_snapshot"] == {"model": "gemini-live"}
    assert repository.finalized == [("session-1", "completed", "officer_completed")]
    assert recorder.finalized is True
    assert transport.events[-1] == {
        "type": "session_ended",
        "session_id": "session-1",
        "partial": False,
        "reason": "officer_completed",
    }


@pytest.mark.asyncio
async def test_tiny_provider_audio_delta_after_preroll_records_contiguously(tmp_path) -> None:
    class PassthroughAudioPipeline:
        continuous_ambience = False

        def render_pre_roll(self) -> bytes:
            return b"\x00\x00" * 240

        def process_speech(self, pcm16: bytes) -> bytes:
            return pcm16

        def silence_frame(self, sample_count: int) -> None:
            del sample_count
            return None

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="tiny-audio-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=PassthroughAudioPipeline(),
        repository=repository,
        recorder=SessionRecorder(
            session_id="tiny-audio-session",
            storage=FilesystemRecordingStorage(tmp_path),
        ),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "tiny-audio-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")

    await bridge.push("response_started", response_id="response-1")
    await bridge.push("audio_delta", response_id="response-1", audio=b"\x00\x00")
    await bridge.push("audio_delta", response_id="response-1", audio=b"\x00\x00" * 2_640)
    await bridge.push("output_transcript_done", text="Pass your passport.")
    await bridge.push("response_done", response_id="response-1")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    assert repository.finalized == [("tiny-audio-session", "completed", "officer_completed")]
    assert b"\x00\x00" in transport.audio


@pytest.mark.asyncio
async def test_officer_turn_uses_captured_audio_span_when_wall_timeline_runs_ahead(
    tmp_path, monkeypatch
) -> None:
    class PrerollAudioPipeline:
        continuous_ambience = False

        def render_pre_roll(self) -> bytes:
            return b"\x00\x00" * 2_400

        def process_speech(self, pcm16: bytes) -> bytes:
            return pcm16

        def silence_frame(self, sample_count: int) -> None:
            del sample_count
            return None

    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(session_runtime_module.time, "monotonic", lambda: clock.now)

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="lagged-officer-recording",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=PrerollAudioPipeline(),
        repository=repository,
        recorder=SessionRecorder(
            session_id="lagged-officer-recording",
            storage=FilesystemRecordingStorage(tmp_path),
        ),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "lagged-officer-recording",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")

    clock.now = 11.1
    await bridge.push("response_started", response_id="final-response")
    await bridge.push(
        "audio_delta",
        response_id="final-response",
        audio=b"\x01\x00" * 480,
    )
    await transport.wait_for_event("assistant_audio_start")
    clock.now = 15.0
    await bridge.push("output_transcript_done", text="Your interview is complete.")
    await transport.wait_for_event("assistant_transcript_done")
    clock.now = 15.1
    await bridge.push("response_done", response_id="final-response")
    await transport.wait_for_event("microphone_accepted")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    officer_turn = next(
        write for write in repository.writes if getattr(write, "role", None) == "officer"
    )
    assert officer_turn.audio_track == "officer"
    assert officer_turn.audio_byte_start is not None
    assert officer_turn.audio_byte_end is not None
    assert officer_turn.audio_byte_end > officer_turn.audio_byte_start
    assert officer_turn.start_ms >= 1_000
    assert officer_turn.end_ms - officer_turn.start_ms == 20
    assert officer_turn.start_ms == round(
        (officer_turn.audio_byte_start - 44) * 1_000 / (24_000 * 2)
    )
    assert officer_turn.end_ms == round((officer_turn.audio_byte_end - 44) * 1_000 / (24_000 * 2))


@pytest.mark.asyncio
async def test_thirty_second_ramble_forces_provider_turn_with_logged_reason() -> None:
    class VoicedVad:
        def probability(self, frame_pcm16: bytes) -> float:
            assert len(frame_pcm16) == FRAME_BYTES
            return 0.99

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    turn_engine = LocalTurnEngine(
        TurnTakingConfig(
            barge_in=BargeInConfig(confirm_ms_while_silent=32),
            endpoint=EndpointConfig(max_utterance_ms=60_000),
            smart_turn=SmartTurnConfig(enabled=False),
        ),
        VoicedVad(),
        is_assistant_speaking=lambda: False,
    )
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="ramble-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=turn_engine,
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "ramble-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started")
    await bridge.push("response_done")
    await transport.wait_for_event("microphone_accepted")

    thirty_seconds = FRAME_BYTES * 938
    await transport.push_audio(b"\x00" * thirty_seconds)
    interruption = await transport.wait_for_event("officer_interruption")

    assert interruption["reason"] == "patience_budget"
    assert interruption["user_speech_duration_ms"] >= 30_000
    assert bridge.commits and bridge.commits[-1] is not None
    assert "Interrupt now" in bridge.commits[-1]
    assert turn_engine.state == "draining"

    await bridge.push("input_transcript_done", text="A thirty second rambling answer.")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    persisted = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "officer_interruption"
    ]
    assert len(persisted) == 1
    assert persisted[0].payload["reason"] == "patience_budget"
    user_turn = next(write for write in repository.writes if getattr(write, "role", None) == "user")
    assert user_turn.interrupted is True


@pytest.mark.asyncio
async def test_barge_in_cancels_provider_and_clears_browser_with_35ms_fade() -> None:
    class BargeInTurnEngine:
        state = "active"
        active_speech_ms = 320

        async def process(self, pcm16: bytes) -> ProcessResult:
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": True,
                    "prefix_ms": 256,
                    "onset_ms": 360,
                },
            )
            result.add_audio(pcm16)
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    playback_state = SimpleNamespace(speaking=False)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="barge-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=BargeInTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=FakeRepository(),
        recorder=FakeRecorder(trace),
        playback_state=playback_state,
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "barge-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started")
    await bridge.push("response_done")
    await transport.wait_for_event("microphone_accepted")

    await bridge.push("response_started")
    await bridge.push("audio_delta", audio=b"officer-is-speaking")
    await transport.wait_for_event("assistant_audio_start")
    await transport.push_audio(b"user-barge-in")
    await transport.wait_for_event("barge_in")

    assert bridge.cancel_count == 1
    assert playback_state.speaking is False
    clear = next(event for event in transport.events if event["type"] == "assistant_audio_clear")
    assert clear == {
        "type": "assistant_audio_clear",
        "reason": "barge_in",
        "fade_ms": 35,
    }
    await bridge.push("audio_delta", audio=b"stale-after-clear")
    await asyncio.sleep(0)
    assert b"processed:stale-after-clear" not in transport.audio

    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task


@pytest.mark.asyncio
async def test_barge_in_discards_cleared_playback_debt_before_next_response() -> None:
    class BargeInTurnEngine:
        state = "active"
        active_speech_ms = 320

        async def process(self, pcm16: bytes) -> ProcessResult:
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": True,
                    "prefix_ms": 256,
                    "onset_ms": 360,
                },
            )
            result.add_audio(pcm16)
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="playback-debt-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=BargeInTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=FakeRepository(),
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "playback-debt-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    await bridge.push("response_started", response_id="cancelled")
    await bridge.push("audio_delta", response_id="cancelled", audio=b"\x00" * 48_000)
    await transport.wait_for_event("assistant_audio_start")
    await transport.push_audio(b"user-barge-in")
    await transport.wait_for_event("barge_in")

    replacement_audio = b"processed:replacement"
    await bridge.push("response_done", response_id="cancelled", status="cancelled")
    await bridge.push("response_started", response_id="replacement")
    await bridge.push("audio_delta", response_id="replacement", audio=b"replacement")
    try:
        await transport.wait_for_audio(replacement_audio, timeout_seconds=0.2)
    finally:
        await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
        await task


@pytest.mark.asyncio
async def test_barge_in_interrupts_response_done_playback_wait() -> None:
    class BlockingCancelBridge(FakeBridge):
        def __init__(self, trace: list[tuple[str, Any]]) -> None:
            super().__init__(trace)
            self.cancel_entered = asyncio.Event()
            self.cancel_release = asyncio.Event()

        async def cancel_response(self) -> None:
            self.cancel_count += 1
            self.trace.append(("bridge_cancel", None))
            self.cancel_entered.set()
            await self.cancel_release.wait()

    class BargeInTurnEngine:
        state = "active"
        active_speech_ms = 320

        async def process(self, pcm16: bytes) -> ProcessResult:
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": True,
                    "prefix_ms": 256,
                    "onset_ms": 360,
                },
            )
            result.add_audio(pcm16)
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = BlockingCancelBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="playback-wait-barge-session",
            user_id="user-1",
            org_id="org-1",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2"},
            bridge_config={"model": "gpt-realtime-2"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=BargeInTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "playback-wait-barge-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    await bridge.push("response_started", response_id="slow-response")
    await bridge.push("audio_delta", response_id="slow-response", audio=b"\x00" * 48_000)
    await transport.wait_for_event("assistant_audio_start")
    await bridge.push("response_done", response_id="slow-response", status="completed")
    await asyncio.sleep(0.02)
    await transport.push_audio(b"barge-during-playback-wait")
    await transport.wait_for_event("barge_in")
    await bridge.cancel_entered.wait()
    await bridge.push("response_started", response_id="replacement-response")
    await bridge.push(
        "audio_delta",
        response_id="replacement-response",
        audio=b"replacement",
    )
    try:
        await transport.wait_for_audio(b"processed:replacement", timeout_seconds=0.2)
    finally:
        bridge.cancel_release.set()
        await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
        await task

    interrupted = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "officer" and write.interrupted
    )
    assert interrupted.transcript == ""


@pytest.mark.asyncio
async def test_late_audio_from_cancelled_response_never_reaches_browser() -> None:
    class BargeInTurnEngine:
        state = "active"
        active_speech_ms = 320

        async def process(self, pcm16: bytes) -> ProcessResult:
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": True,
                    "prefix_ms": 256,
                    "onset_ms": 360,
                },
            )
            result.add_audio(pcm16)
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="cancelled-generation-session",
            user_id="user-1",
            org_id="org-1",
            provider="azure",
            model_snapshot={"model": "gpt-realtime-2"},
            bridge_config={"model": "gpt-realtime-2"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=BargeInTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "cancelled-generation-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    await bridge.push("response_started", response_id="cancelled-response")
    await bridge.push(
        "audio_delta",
        response_id="cancelled-response",
        audio=b"cancelled-before-barge-in",
    )
    await transport.wait_for_event("assistant_audio_start")
    await bridge.push(
        "output_transcript_done",
        response_id="cancelled-response",
        text="Old question.",
    )
    await transport.wait_for_event("assistant_transcript_done")
    await transport.push_audio(b"user-barge-in")
    await transport.wait_for_event("barge_in")

    await bridge.push("response_started", response_id="replacement-response")
    await bridge.push(
        "audio_delta",
        response_id="replacement-response",
        audio=b"replacement-audio-1",
    )
    await transport.wait_for_audio(b"processed:replacement-audio-1")
    await bridge.push(
        "audio_delta",
        response_id="replacement-response",
        audio=b"replacement-audio-2",
    )
    await transport.wait_for_audio(b"processed:replacement-audio-2")
    await bridge.push(
        "audio_delta",
        response_id="cancelled-response",
        audio=b"late-cancelled-audio",
    )
    await bridge.push(
        "output_transcript_delta",
        response_id="replacement-response",
        delta="replacement checkpoint",
    )
    await transport.wait_for_event("assistant_transcript_delta")
    await bridge.push(
        "output_transcript_done",
        response_id="replacement-response",
        text="Replacement question.",
    )
    await bridge.push(
        "response_done",
        response_id="replacement-response",
        status="completed",
    )
    await transport.wait_for_event("assistant_audio_end")
    await bridge.push(
        "response_done",
        response_id="cancelled-response",
        status="cancelled",
    )
    await bridge.push("output_transcript_delta", delta="late-done-checkpoint")
    await transport.wait_for_event_count("assistant_transcript_delta", 2)

    assert b"processed:late-cancelled-audio" not in transport.audio

    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task
    officer_turns = [
        write for write in repository.writes if getattr(write, "role", None) == "officer"
    ]
    old_response = next(turn for turn in officer_turns if turn.transcript == "Old question.")
    replacement = next(turn for turn in officer_turns if turn.transcript == "Replacement question.")
    assert old_response.interrupted is True
    assert old_response.metadata["playback_status"] == "cancelled"
    assert old_response.metadata["cancelled_by_barge_in"] is True
    assert old_response.metadata["canonical_transcript"] is False
    assert old_response.sequence < replacement.sequence


@pytest.mark.asyncio
async def test_interrupted_turn_snapshot_survives_later_user_speech() -> None:
    class TwoTurnEngine:
        state = "active"

        def __init__(self) -> None:
            self.process_count = 0

        @property
        def active_speech_ms(self) -> int:
            return 20_000 if self.process_count == 1 else 0

        async def process(self, pcm16: bytes) -> ProcessResult:
            self.process_count += 1
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": False,
                    "prefix_ms": 0,
                    "onset_ms": 0,
                },
            )
            result.add_audio(pcm16)
            if self.process_count > 1:
                result.add_event(
                    "speech_end",
                    {
                        "reason": "silence_timeout",
                        "utterance_ms": 640,
                        "silence_ms": 550,
                    },
                )
            return result

        def force_interruption(self, request: object) -> ProcessResult:
            del request
            result = ProcessResult()
            result.add_event(
                "speech_end",
                {
                    "reason": "officer_interruption",
                    "utterance_ms": 20_000,
                    "silence_ms": 0,
                },
            )
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="turn-snapshot-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=TwoTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "turn-snapshot-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"interrupted-first-turn")
    await transport.wait_for_event("officer_interruption")
    await bridge.push("response_started", response_id="response-after-interruption")
    await bridge.push(
        "output_transcript_done",
        response_id="response-after-interruption",
        text="Give me the concise answer.",
    )
    await bridge.push("response_done", response_id="response-after-interruption")
    await transport.wait_for_event("assistant_transcript_done")
    await transport.push_audio(b"later-second-turn")

    await bridge.push("input_transcript_done", text="First interrupted answer.")
    await bridge.push("input_transcript_done", text="Second complete answer.")
    await bridge.push("output_transcript_delta", delta="checkpoint")
    await transport.wait_for_event("assistant_transcript_delta")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    user_turns = [write for write in repository.writes if getattr(write, "role", None) == "user"]
    assert [turn.transcript for turn in user_turns] == [
        "First interrupted answer.",
        "Second complete answer.",
    ]
    assert [turn.interrupted for turn in user_turns] == [True, False]


@pytest.mark.asyncio
async def test_delayed_transcripts_keep_exact_audio_span_for_each_committed_user_turn(
    tmp_path, monkeypatch
) -> None:
    class NoPrerollAudioPipeline:
        continuous_ambience = False

        def render_pre_roll(self) -> None:
            return None

        def process_speech(self, pcm16: bytes) -> bytes:
            return pcm16

        def silence_frame(self, sample_count: int) -> None:
            del sample_count
            return None

    class CommitEveryChunkTurnEngine:
        state = "idle"
        active_speech_ms = 0

        async def process(self, pcm16: bytes) -> ProcessResult:
            result = ProcessResult()
            result.add_event(
                "speech_start",
                {
                    "while_assistant_speaking": False,
                    "prefix_ms": 0,
                    "onset_ms": 100,
                },
            )
            result.add_audio(pcm16)
            result.add_event(
                "speech_end",
                {
                    "reason": "silence_timeout",
                    "utterance_ms": 100,
                    "silence_ms": 550,
                },
            )
            return result

        def force_interruption(self, request: object) -> ProcessResult:
            del request
            return ProcessResult()

    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(session_runtime_module.time, "monotonic", lambda: clock.now)

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="delayed-user-transcripts",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=CommitEveryChunkTurnEngine(),
        audio_pipeline=NoPrerollAudioPipeline(),
        repository=repository,
        recorder=SessionRecorder(
            session_id="delayed-user-transcripts",
            storage=FilesystemRecordingStorage(tmp_path),
        ),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "delayed-user-transcripts",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")

    user_audio = [
        b"\x01\x00" * 320,
        b"\x02\x00" * 320,
        b"\x03\x00" * 320,
    ]
    for index, (clock_value, pcm16) in enumerate(
        zip((12.0, 20.0, 30.0), user_audio, strict=True),
        start=1,
    ):
        clock.now = clock_value
        await transport.push_audio(pcm16)
        await transport.wait_for_event_count("turn_committed", index)
        await bridge.push("response_started", response_id=f"response-{index}")
        await bridge.push(
            "output_transcript_done",
            response_id=f"response-{index}",
            text=f"Question {index}.",
        )
        await bridge.push("response_done", response_id=f"response-{index}")
        await transport.wait_for_event_count("assistant_transcript_done", index)

    for turn_id, transcript in (
        ("fake-turn-3", "Third answer."),
        ("fake-turn-1", "First answer."),
        ("fake-turn-2", "Second answer."),
    ):
        await bridge.push("input_transcript_done", turn_id=turn_id, text=transcript)
    await bridge.push("output_transcript_delta", delta="checkpoint")
    await transport.wait_for_event("assistant_transcript_delta")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    user_turns = [write for write in repository.writes if getattr(write, "role", None) == "user"]
    assert [turn.transcript for turn in user_turns] == [
        "First answer.",
        "Second answer.",
        "Third answer.",
    ]
    assert [turn.metadata["provider_turn_id"] for turn in user_turns] == [
        "fake-turn-1",
        "fake-turn-2",
        "fake-turn-3",
    ]
    assert [turn.audio_track for turn in user_turns] == ["caller", "caller", "caller"]
    byte_ranges = [(turn.audio_byte_start, turn.audio_byte_end) for turn in user_turns]
    assert all(start is not None and end is not None for start, end in byte_ranges)
    assert [end - start for start, end in byte_ranges if start is not None and end is not None] == [
        len(pcm16) for pcm16 in user_audio
    ]
    assert byte_ranges[0][1] < byte_ranges[1][0]
    assert byte_ranges[1][1] < byte_ranges[2][0]
    assert [(turn.start_ms, turn.end_ms) for turn in user_turns] == [
        (2_000, 2_020),
        (10_000, 10_020),
        (20_000, 20_020),
    ]
    for turn in user_turns:
        assert turn.audio_byte_start is not None
        assert turn.audio_byte_end is not None
        assert turn.start_ms == round((turn.audio_byte_start - 44) * 1_000 / (16_000 * 2))
        assert turn.end_ms == round((turn.audio_byte_end - 44) * 1_000 / (16_000 * 2))


@pytest.mark.asyncio
async def test_ping_rtt_emits_connection_quality_transitions() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="quality-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "quality-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")

    await transport.push_json({"type": "ping", "nonce": "heartbeat"})
    await transport.wait_for_event_count("connection_quality", 1)
    await transport.push_json({"type": "ping", "nonce": "good", "rtt_ms": 120})
    await transport.wait_for_event_count("pong", 2)
    await transport.push_json({"type": "ping", "nonce": "degraded", "rtt_ms": 500})
    await transport.wait_for_event_count("connection_quality", 2)
    await transport.push_json({"type": "ping", "nonce": "same", "round_trip_ms": 600})
    await transport.wait_for_event_count("pong", 4)
    await transport.push_json({"type": "ping", "nonce": "poor", "rtt_ms": 900})
    quality_events = await transport.wait_for_event_count("connection_quality", 3)

    assert quality_events == [
        {"type": "connection_quality", "quality": "good"},
        {"type": "connection_quality", "quality": "degraded", "round_trip_ms": 500},
        {"type": "connection_quality", "quality": "poor", "round_trip_ms": 900},
    ]
    assert [event["nonce"] for event in transport.events if event["type"] == "pong"] == [
        "heartbeat",
        "good",
        "degraded",
        "same",
        "poor",
    ]

    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task
    persisted = [
        write
        for write in repository.writes
        if getattr(write, "event_type", None) == "connection_quality"
    ]
    assert [write.payload["quality"] for write in persisted] == ["good", "degraded", "poor"]


@pytest.mark.asyncio
async def test_recording_uses_explicit_timeline_starts_after_track_gaps(monkeypatch) -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    recorder = FakeRecorder(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="contiguous-recording-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=FakeRepository(),
        recorder=recorder,
    )
    clock = {"elapsed_ms": 0}
    monkeypatch.setattr(runtime, "_elapsed_ms", lambda: clock["elapsed_ms"])
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "contiguous-recording-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")

    await bridge.push("response_started", response_id="opener")
    await bridge.push("audio_delta", response_id="opener", audio=b"\x01\x00")
    await bridge.push("audio_delta", response_id="opener", audio=b"\x02\x00")
    await bridge.push("response_done", response_id="opener")
    await transport.wait_for_event("microphone_accepted")
    clock["elapsed_ms"] = 500
    await transport.push_audio(b"\x03\x00")
    await transport.push_audio(b"\x04\x00")

    clock["elapsed_ms"] = 1_000
    await bridge.push("response_started", response_id="follow-up")
    await bridge.push("audio_delta", response_id="follow-up", audio=b"\x05\x00")
    await transport.wait_for_audio(b"processed:\x05\x00")
    await transport.push_json({"type": "end_interview", "reason": "officer_completed"})
    await task

    officer_starts = [start for track, start in recorder.start_ms_calls if track == "officer"]
    caller_starts = [start for track, start in recorder.start_ms_calls if track == "caller"]
    assert officer_starts[:3] == [None, None, None]
    assert officer_starts[3] is not None
    assert all(start is not None for start in caller_starts)
    assert caller_starts == sorted(caller_starts)


@pytest.mark.asyncio
async def test_disconnect_finalizes_a_playable_partial_session() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    recorder = FakeRecorder(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="dropped-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=recorder,
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "dropped-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await transport.incoming.put(BrowserMessage.disconnect())
    await task

    assert recorder.finalized is True
    assert repository.finalized == [("dropped-session", "partial", "connection_lost")]
    assert not any(event["type"] == "session_ended" for event in transport.events)


@pytest.mark.asyncio
async def test_recording_finalize_failure_marks_session_failed_without_masking_the_error() -> None:
    class FailingRecorder(FakeRecorder):
        async def finalize(self):
            self.finalized = True
            raise RuntimeError("recording storage unavailable")

    class RecordingFailureRepository(FakeRepository):
        def __init__(self) -> None:
            super().__init__()
            self.recordings: list[object | None] = []

        async def finalize_session(
            self,
            session_id: str,
            *,
            status: str,
            end_reason: str | None = None,
            recording: object | None = None,
        ) -> None:
            self.finalized.append((session_id, status, end_reason))
            self.recordings.append(recording)

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    repository = RecordingFailureRepository()
    recorder = FailingRecorder(trace)
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="recording-failure-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=FakeBridge(trace),
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=recorder,
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "recording-failure-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await transport.incoming.put(BrowserMessage.disconnect())

    await task

    assert recorder.finalized is True
    assert repository.finalized == [
        ("recording-failure-session", "failed", "recording_finalize_failed")
    ]
    assert repository.recordings == [None]


@pytest.mark.asyncio
async def test_ambience_send_disconnect_finishes_as_partial_without_leaked_task_error() -> None:
    class ContinuousAmbiencePipeline:
        continuous_ambience = True

        def render_pre_roll(self) -> None:
            return None

        def process_speech(self, pcm16: bytes) -> bytes:
            return pcm16

        def silence_frame(self, sample_count: int) -> bytes:
            return b"\x00\x00" * sample_count

    class DisconnectingTransport(FakeTransport):
        async def send_bytes(self, audio: bytes) -> None:
            del audio
            raise ConnectionError("ClientDisconnected")

    trace: list[tuple[str, Any]] = []
    transport = DisconnectingTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="ambience-disconnect-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=ContinuousAmbiencePipeline(),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "ambience-disconnect-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )

    loop_errors: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
    try:
        await runtime.run()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous_handler)

    assert repository.finalized == [("ambience-disconnect-session", "partial", "connection_lost")]
    assert loop_errors == []
    assert not any(event["type"] == "session_ended" for event in transport.events)


@pytest.mark.asyncio
async def test_simultaneous_browser_and_ambience_disconnect_retrieves_all_task_errors(
    monkeypatch,
) -> None:
    class ContinuousAmbiencePipeline:
        continuous_ambience = True

        def render_pre_roll(self) -> None:
            return None

        def process_speech(self, pcm16: bytes) -> bytes:
            return pcm16

        def silence_frame(self, sample_count: int) -> bytes:
            return b"\x00\x00" * sample_count

    class RacingDisconnectTransport(FakeTransport):
        def __init__(self, trace: list[tuple[str, Any]]) -> None:
            super().__init__(trace)
            self.send_attempted = asyncio.Event()

        async def receive(self) -> BrowserMessage:
            message = await super().receive()
            if message.kind == "disconnect":
                await self.send_attempted.wait()
            return message

        async def send_bytes(self, audio: bytes) -> None:
            del audio
            self.send_attempted.set()
            raise ConnectionError("WebSocketDisconnect")

    async def wait_until_both_disconnect_paths_finish(tasks, *, return_when):
        assert return_when is asyncio.FIRST_COMPLETED
        by_name = {task.get_name(): task for task in tasks}
        browser = by_name["browser-input"]
        ambience = by_name["ambience-output"]
        both_done = asyncio.Event()

        def mark_when_both_done(_task) -> None:
            if browser.done() and ambience.done():
                both_done.set()

        browser.add_done_callback(mark_when_both_done)
        ambience.add_done_callback(mark_when_both_done)
        mark_when_both_done(browser)
        await both_done.wait()
        done = [browser, ambience]
        return done, set(tasks) - set(done)

    monkeypatch.setattr(
        session_runtime_module.asyncio,
        "wait",
        wait_until_both_disconnect_paths_finish,
    )
    trace: list[tuple[str, Any]] = []
    transport = RacingDisconnectTransport(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="disconnect-race-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
        ),
        transport=transport,
        bridge=FakeBridge(trace),
        turn_engine=FakeTurnEngine(),
        audio_pipeline=ContinuousAmbiencePipeline(),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "disconnect-race-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )
    await transport.incoming.put(BrowserMessage.disconnect())

    loop_errors: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
    try:
        await runtime.run()
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous_handler)

    assert repository.finalized == [("disconnect-race-session", "partial", "connection_lost")]
    assert loop_errors == []


@pytest.mark.asyncio
async def test_eight_minute_cap_is_server_enforced() -> None:
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="capped-session",
            user_id="user-1",
            org_id="org-1",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            hard_limit_seconds=0.01,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "capped-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )

    await runtime.run()

    assert repository.finalized == [("capped-session", "completed", "wall_clock_cap")]
    assert transport.events[-1] == {
        "type": "session_ended",
        "session_id": "capped-session",
        "partial": False,
        "reason": "wall_clock_cap",
    }


@pytest.mark.asyncio
async def test_plan_time_budget_waits_for_active_answer_then_speaks_verdict() -> None:
    class HeldAnswerTurnEngine:
        state = "idle"
        active_speech_ms = 0

        def __init__(self) -> None:
            self.started = False

        async def process(self, pcm16: bytes) -> ProcessResult:
            result = ProcessResult()
            if not self.started:
                self.started = True
                self.state = "active"
                self.active_speech_ms = 320
                result.add_event(
                    "speech_start",
                    {
                        "while_assistant_speaking": False,
                        "prefix_ms": 0,
                        "onset_ms": 96,
                    },
                )
                result.add_audio(pcm16)
                return result
            self.state = "idle"
            self.active_speech_ms = 0
            result.add_audio(pcm16)
            result.add_event(
                "speech_end",
                {
                    "reason": "silence_timeout",
                    "utterance_ms": 640,
                    "silence_ms": 550,
                },
            )
            return result

    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _single_probe_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="time-budget-closing-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
            hard_limit_seconds=0.05,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=HeldAnswerTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "time-budget-closing-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )

    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"answer-start")
    await transport.wait_for_event("vad_state")
    await asyncio.sleep(0.08)

    assert not task.done()
    assert bridge.begin_count == 1
    assert repository.finalized == []

    await transport.push_audio(b"answer-end")
    await transport.wait_for_event("turn_committed")
    assert "Choose and announce exactly one simulated verdict" in (bridge.commits[-1] or "")

    await bridge.push("input_transcript_done", text="State Bank sanctioned the loan in April.")
    await bridge.push("response_started", response_id="budget-closing")
    await bridge.push(
        "output_transcript_done",
        response_id="budget-closing",
        text="Your visa is approved. The interview is complete.",
    )
    await bridge.push("response_done", response_id="budget-closing", status="completed")
    await asyncio.wait_for(task, timeout=2)

    assert repository.finalized == [
        ("time-budget-closing-session", "completed", "time_budget_completed")
    ]


@pytest.mark.asyncio
async def test_plan_time_budget_replaces_inflight_question_with_spoken_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_runtime_module, "_TIME_BUDGET_CLOSING_GRACE_SECONDS", 0.2)
    trace: list[tuple[str, Any]] = []
    transport = FakeTransport(trace)
    bridge = FakeBridge(trace)
    repository = FakeRepository()
    plan = _single_probe_plan()
    runtime = RealtimeSessionRuntime(
        config=SessionRuntimeConfig(
            session_id="time-budget-inflight-session",
            user_id="user-arjun",
            org_id="org-arjun",
            provider="gemini",
            model_snapshot={"model": "gemini-live"},
            bridge_config={"model": "gemini-live"},
            case_file_id=plan.case_file_id,
            case_file_version=plan.case_file_version,
            persona_id=plan.persona_id,
            persona_version=1,
            plan=plan,
            hard_limit_seconds=0.1,
        ),
        transport=transport,
        bridge=bridge,
        turn_engine=FakeTurnEngine(),
        audio_pipeline=FakeAudioPipeline(trace),
        repository=repository,
        recorder=FakeRecorder(trace),
    )
    await transport.push_json(
        {
            "type": "client_ready",
            "session_id": "time-budget-inflight-session",
            "muted": False,
            "input_audio": {
                "encoding": "pcm_s16le",
                "sample_rate_hz": 16_000,
                "channels": 1,
            },
        }
    )

    task = asyncio.create_task(runtime.run())
    await transport.wait_for_event("session_ready")
    await bridge.push("response_started", response_id="opener")
    await bridge.push("output_transcript_done", response_id="opener", text=plan.opening)
    await bridge.push("response_done", response_id="opener", status="completed")
    await transport.wait_for_event("microphone_accepted")

    await transport.push_audio(b"opening-answer")
    await transport.wait_for_event("turn_committed")
    await bridge.push("input_transcript_delta", text="I am going to study computer science.")
    await bridge.push("response_started", response_id="ordinary-question")
    await bridge.push(
        "output_transcript_done",
        response_id="ordinary-question",
        text=plan.probe_areas[0].questions[0],
    )
    await bridge.push("audio_delta", response_id="ordinary-question", audio=b"question-audio")

    replacement = await bridge.wait_for_replacement()

    assert "Choose and announce exactly one simulated verdict" in replacement
    assert repository.finalized == []
    assert any(
        event["type"] == "assistant_audio_clear" and event.get("reason") == "time_budget_closing"
        for event in transport.events
    )

    await bridge.push("response_done", response_id="ordinary-question", status="completed")
    await bridge.push("response_started", response_id="budget-closing")
    await bridge.push(
        "output_transcript_done",
        response_id="budget-closing",
        text="I cannot approve your visa under section 214(b).",
    )
    await bridge.push("response_done", response_id="budget-closing", status="completed")
    await asyncio.wait_for(task, timeout=2)

    assert repository.finalized == [
        ("time-budget-inflight-session", "completed", "time_budget_completed")
    ]
    assert any(
        getattr(write, "event_type", None) == "time_budget_live_transcript_drain_timeout"
        for write in repository.writes
    )
    cancelled_question = next(
        write
        for write in repository.writes
        if getattr(write, "role", None) == "officer"
        and write.transcript == plan.probe_areas[0].questions[0]
    )
    assert cancelled_question.metadata["cancelled"] is True
    assert cancelled_question.metadata["cancelled_by_runtime_override"] is True
