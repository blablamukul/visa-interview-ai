from __future__ import annotations

import asyncio
import io
import json
import logging
import wave
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_judge_schemas import _assessment_payload

from backend.app.judge import service as judge_service_module
from backend.app.judge.audio import ReportAudioService
from backend.app.judge.evaluator import (
    JudgeAttempt,
    JudgeEvaluator,
    JudgeModelSelection,
    JudgeProviderResult,
)
from backend.app.judge.repository import JudgeRunInProgressError
from backend.app.judge.schemas import JudgeAssessment
from backend.app.judge.service import (
    JudgeProcessingDelayed,
    JudgeProcessor,
    _bind_announced_verdict,
    _judge_input,
    _log_judge_attempts,
    build_reference_targets,
    compact_judge_events,
)
from backend.app.models.base import utcnow


def test_judge_attempt_logs_include_only_sanitized_operational_fields(caplog) -> None:
    secret = "must-not-appear-in-logs"
    selection = JudgeModelSelection(
        provider="gemini",
        model_id="gemini-3.1-pro-preview",
        params={"api_key": secret},
        pricing={"secret": secret},
    )
    attempts = (
        JudgeAttempt(
            selection=selection,
            attempt_number=1,
            status="validation_failed",
            input_sha256="a" * 64,
            latency_ms=18_042,
            output_sha256=secret,
            error_code="ValidationError",
            error_detail=(
                "ValidationError: judge output failed strict validation "
                "[dimensions.0.findings.0.<unknown-field>:extra_forbidden]"
            ),
        ),
        JudgeAttempt(
            selection=selection,
            attempt_number=2,
            status="succeeded",
            input_sha256="b" * 64,
            latency_ms=17_901,
            output_sha256=secret,
        ),
    )

    with caplog.at_level(logging.INFO, logger="backend.app.judge.service"):
        _log_judge_attempts(
            report_id="report-1",
            session_id="session-1",
            attempts=attempts,
        )

    assert [record.getMessage() for record in caplog.records] == [
        (
            "Judge attempt report_id=report-1 session_id=session-1 provider=gemini "
            "model=gemini-3.1-pro-preview attempt_number=1 status=validation_failed "
            "error_code=ValidationError error_detail=ValidationError: judge output failed "
            "strict validation [dimensions.0.findings.0.<unknown-field>:extra_forbidden] "
            "latency_ms=18042"
        ),
        (
            "Judge attempt report_id=report-1 session_id=session-1 provider=gemini "
            "model=gemini-3.1-pro-preview attempt_number=2 status=succeeded "
            "error_code=None error_detail=None latency_ms=17901"
        ),
    ]
    assert secret not in caplog.text


class _SequencedProviderClient:
    def __init__(self, outputs: list[object]) -> None:
        self.outputs = list(outputs)

    async def generate(self, **_: object) -> JudgeProviderResult:
        output = self.outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        return JudgeProviderResult(output=output)


class _MemoryRecordingReader:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes:
        assert uri == "memory://caller.wav"
        return self.data[start:end]


def _source_wav() -> bytes:
    pcm = b"\x00\x20" * (16_000 * 3)
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(pcm)
    return output.getvalue()


class _ReadyPipelineRepository:
    def __init__(self, bundle: object) -> None:
        self.bundle = bundle
        self.report = SimpleNamespace(
            id="report-1",
            org_id="org-1",
            user_id="user-1",
            session_id="session-1",
            status="queued",
        )
        self.attempts: list[JudgeAttempt] = []
        self.report_json: dict[str, object] | None = None
        self.transcript_states: list[str] = []
        self.saved_transcript: dict[str, object] | None = None
        self.delays: list[dict[str, object]] = []

    async def claim(self, **_: str) -> object:
        self.report.status = "deriving"
        return self.report

    async def load_work_bundle(self, **_: str) -> object:
        return self.bundle

    async def save_metrics(self, *_: object, **__: object) -> None:
        self.report.status = "judging"

    async def mark_transcript_processing(self, **_: str) -> None:
        self.transcript_states.append("processing")

    async def save_canonical_transcript(
        self,
        *,
        transcript: dict[str, object],
        **_: str,
    ) -> None:
        if self.bundle.session.status == "completed" and not transcript.get("announced_verdict"):
            raise ValueError("completed interview canonical transcript has no spoken verdict")
        self.saved_transcript = transcript
        self.transcript_states.append("ready")

    async def mark_transcript_failed(self, **_: str) -> None:
        self.transcript_states.append("failed")

    async def record_attempt(self, *, attempt: JudgeAttempt, **_: object) -> None:
        self.attempts.append(attempt)

    async def mark_validating(self, *_: object, **__: object) -> None:
        self.report.status = "validating"

    async def complete(
        self,
        _: str,
        *,
        report_json: dict[str, object],
        **__: object,
    ) -> object:
        self.report.status = "ready"
        self.report_json = report_json
        return self.report

    async def delay(self, *_: object, **values: object) -> None:
        self.delays.append(values)


def _canonical_document(*, announced_verdict: bool = True) -> dict[str, object]:
    document: dict[str, object] = {
        "schema_version": "canonical_transcript.v1",
        "session_id": "session-1",
        "engine": {
            "provider": "gemini",
            "model": "gemini-3.6-flash",
            "operation": "interactions.create",
        },
        "overlap_segments": [],
        "turns": [
            {
                "id": f"user-{index}",
                "sequence": index,
                "role": "user",
                "transcript": f"Canonical applicant answer {index}.",
                "start_ms": 500,
                "end_ms": 2_500,
                "interrupted": False,
                "audio_track": "caller",
                "audio_byte_start": 44 + 16_000,
                "audio_byte_end": 44 + 80_000,
                "metadata": {"transcript_source": "gemini-3.6-flash", "quality": "clear"},
            }
            for index in range(1, 6)
        ],
    }
    if announced_verdict:
        document["announced_verdict"] = {
            "outcome": "approved",
            "turn_id": "officer-verdict",
        }
    return document


class _TranscriptService:
    def __init__(self, document: dict[str, object]) -> None:
        self.document = document
        self.calls: list[dict[str, object]] = []

    async def create(self, **values: object) -> dict[str, object]:
        self.calls.append(values)
        return self.document


def _ready_pipeline_bundle() -> object:
    turns = tuple(
        SimpleNamespace(
            id=f"user-{index}",
            sequence=index,
            role="user",
            transcript=f"Applicant answer {index}.",
            start_ms=500,
            end_ms=2_500,
            interrupted=False,
            audio_track="caller",
            audio_byte_start=44 + 16_000,
            audio_byte_end=44 + 80_000,
            metadata_json={},
        )
        for index in range(1, 6)
    )
    return SimpleNamespace(
        turns=turns,
        events=(),
        session=SimpleNamespace(
            id="session-1",
            visa_type="f1",
            status="completed",
            end_reason="completed",
            ended_at=utcnow(),
            case_file_id="case-1",
            case_file_version=1,
            persona_id="strict",
            persona_version=1,
            plan_id="plan-1",
            case_snapshot={
                "finances": {
                    "education_loan": "INR 38 lakh",
                    "co_signer": "father",
                }
            },
            plan_snapshot={"traps": [{"id": "loan-conflict"}]},
            recording_manifest={
                "tracks": {
                    "caller": {
                        "uri": "memory://caller.wav",
                        "sample_rate_hz": 16_000,
                        "sample_width_bytes": 2,
                    }
                }
            },
            canonical_transcript=_canonical_document(),
        ),
        model=SimpleNamespace(
            role="judge",
            provider="azure",
            model_id="gpt-5.6-sol",
            params={"reasoning_effort": "xhigh"},
            pricing={},
            version=5,
            fallback_chain=[
                {
                    "provider": "gemini",
                    "model_id": "gemini-3.1-pro-preview",
                    "params": {"thinking_level": "LOW"},
                    "pricing": {},
                }
            ],
        ),
        prompt=SimpleNamespace(
            template="Judge the interview against the strict schema.",
            prompt_key="judge.f1",
            version=5,
            content_sha256="c" * 64,
        ),
        rubric=SimpleNamespace(
            rubric_key="f1",
            version=1,
            definition_json={
                "dimensions": [
                    {"key": "intent_to_return", "weight": 0.30},
                    {"key": "financial_credibility", "weight": 0.20},
                    {"key": "academic_purpose_credibility", "weight": 0.20},
                    {"key": "consistency", "weight": 0.15},
                    {"key": "delivery", "weight": 0.15},
                ]
            },
            content_sha256="d" * 64,
        ),
    )


async def test_timeout_then_corrected_fallback_persists_ready_report(caplog) -> None:
    secret = "secret-extra-key-must-not-reach-logs"
    invalid = _assessment_payload()
    invalid["dimensions"][0]["findings"][0][secret] = "must be corrected"
    repository = _ReadyPipelineRepository(_ready_pipeline_bundle())
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=JudgeEvaluator(
            _SequencedProviderClient(
                [TimeoutError("azure timeout"), invalid, _assessment_payload()]
            )
        ),
        audio_service=ReportAudioService(_MemoryRecordingReader(_source_wav())),
    )

    with caplog.at_level(logging.INFO, logger="backend.app.judge.service"):
        report = await processor.process(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    assert report.status == "ready"
    assert [attempt.status for attempt in repository.attempts] == [
        "failed",
        "validation_failed",
        "succeeded",
    ]
    assert len({attempt.input_sha256 for attempt in repository.attempts}) == 2
    assert repository.report_json is not None
    assert repository.report_json["session_id"] == "session-1"
    assert len(repository.report_json["audio_refs"]) == 5
    assert "attempt_number=2" in caplog.text
    assert "<unknown-field>:extra_forbidden" in caplog.text
    assert secret not in caplog.text


async def test_processor_creates_and_persists_transcript_when_absent() -> None:
    bundle = _ready_pipeline_bundle()
    bundle.session.canonical_transcript = None
    transcript = _canonical_document()
    transcript_service = _TranscriptService(transcript)
    repository = _ReadyPipelineRepository(bundle)
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=JudgeEvaluator(_SequencedProviderClient([_assessment_payload()])),
        audio_service=ReportAudioService(_MemoryRecordingReader(_source_wav())),
        transcript_service=transcript_service,  # type: ignore[arg-type]
    )

    report = await processor.process(
        report_id="report-1",
        session_id="session-1",
        org_id="org-1",
        user_id="user-1",
    )

    assert report.status == "ready"
    assert repository.transcript_states == ["processing", "ready"]
    assert repository.saved_transcript == transcript
    assert transcript_service.calls[0]["session_id"] == "session-1"
    assert repository.report_json is not None
    assert repository.report_json["verdict"]["outcome"] == "approved"


async def test_processor_does_not_start_judge_after_session_deadline() -> None:
    bundle = _ready_pipeline_bundle()
    bundle.session.ended_at = utcnow() - timedelta(seconds=60)
    repository = _ReadyPipelineRepository(bundle)
    client = _SequencedProviderClient([_assessment_payload()])
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=JudgeEvaluator(client),
        audio_service=ReportAudioService(_MemoryRecordingReader(_source_wav())),
    )

    with pytest.raises(JudgeProcessingDelayed) as raised:
        await processor.process(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    assert raised.value.code == "judge_attempts_exhausted"
    assert client.outputs == [_assessment_payload()]
    assert repository.attempts
    assert all(attempt.error_code == "JudgmentBudgetExceeded" for attempt in repository.attempts)


async def test_processor_cannot_complete_report_after_absolute_deadline(monkeypatch) -> None:
    class SlowCompleteRepository(_ReadyPipelineRepository):
        async def complete(self, *args: object, **values: object) -> object:
            await asyncio.sleep(0.10)
            return await super().complete(*args, **values)

    monkeypatch.setattr(judge_service_module, "REPORT_READY_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(judge_service_module, "REPORT_PERSISTENCE_RESERVE_SECONDS", 0.0)
    repository = SlowCompleteRepository(_ready_pipeline_bundle())
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=JudgeEvaluator(_SequencedProviderClient([_assessment_payload()])),
        audio_service=ReportAudioService(_MemoryRecordingReader(_source_wav())),
    )

    with pytest.raises(JudgeProcessingDelayed) as raised:
        await processor.process(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    assert raised.value.code == "judge_processing_failed"
    assert repository.report_json is None
    assert repository.delays[-1]["code"] == "judge_processing_failed"


async def test_completed_session_without_spoken_verdict_fails_transcript_before_judge() -> None:
    bundle = _ready_pipeline_bundle()
    bundle.session.canonical_transcript = None
    repository = _ReadyPipelineRepository(bundle)
    provider = _SequencedProviderClient([_assessment_payload()])
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=JudgeEvaluator(provider),
        audio_service=ReportAudioService(_MemoryRecordingReader(_source_wav())),
        transcript_service=_TranscriptService(  # type: ignore[arg-type]
            _canonical_document(announced_verdict=False)
        ),
    )

    with pytest.raises(JudgeProcessingDelayed) as raised:
        await processor.process(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    assert raised.value.code == "judge_processing_failed"
    assert repository.transcript_states == ["processing", "failed"]
    assert repository.saved_transcript is None
    assert provider.outputs == [_assessment_payload()]
    assert repository.delays[0]["code"] == "judge_processing_failed"


async def test_canonical_transcript_replaces_live_turns_and_binds_spoken_verdict() -> None:
    bundle = _ready_pipeline_bundle()
    bundle.turns = tuple(
        SimpleNamespace(
            id=f"live-{index}",
            sequence=index,
            role="user",
            transcript="Fabricated live caption.",
            start_ms=500,
            end_ms=2_500,
            interrupted=False,
            audio_track="caller",
            audio_byte_start=44 + 16_000,
            audio_byte_end=44 + 80_000,
            metadata_json={"canonical_transcript": False},
        )
        for index in range(1, 6)
    )
    bundle.session.canonical_transcript = _canonical_document()
    repository = _ReadyPipelineRepository(bundle)
    client = _SequencedProviderClient([_assessment_payload()])
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=JudgeEvaluator(client),
        audio_service=ReportAudioService(_MemoryRecordingReader(_source_wav())),
    )

    report = await processor.process(
        report_id="report-1",
        session_id="session-1",
        org_id="org-1",
        user_id="user-1",
    )

    assert report.status == "ready"
    assert client.outputs == []
    assert repository.report_json is not None
    assert repository.report_json["verdict"]["outcome"] == "approved"
    transcript = repository.report_json["transcript"]
    assert transcript[0]["transcript"] == "Canonical applicant answer 1."
    assert all("Fabricated live caption" not in turn["transcript"] for turn in transcript)


def test_announced_verdict_binding_replaces_conflicting_note_and_turning_point() -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    transcript = {
        "announced_verdict": {
            "outcome": "approved",
            "turn_id": "officer-verdict",
            "transcript": "Your visa is approved.",
        },
        "turns": [
            {
                "id": "officer-verdict",
                "role": "officer",
                "start_ms": 12_000,
                "end_ms": 13_500,
                "transcript": "Your visa is approved.",
            }
        ],
    }

    bound = _bind_announced_verdict(assessment, transcript)

    assert bound.verdict.outcome == "approved"
    assert bound.verdict.officer_note == (
        "The simulated officer announced approval at the end of the interview. "
        "The readiness score and coaching findings remain independent of that practice outcome."
    )
    assert bound.verdict.turning_point_ref.model_dump() == {
        "turn_id": "officer-verdict",
        "start_ms": 12_000,
        "end_ms": 13_500,
    }
    assert "refus" not in bound.verdict.officer_note.casefold()


def test_partial_session_can_ground_early_end_findings_in_playable_officer_audio() -> None:
    officer = SimpleNamespace(
        id="officer-opener",
        role="officer",
        start_ms=0,
        end_ms=2_000,
        audio_track="officer",
        audio_byte_start=44,
        audio_byte_end=96_044,
    )
    silent_user = SimpleNamespace(
        id="user-silence",
        role="user",
        start_ms=2_000,
        end_ms=2_200,
        audio_track=None,
        audio_byte_start=None,
        audio_byte_end=None,
    )

    targets = build_reference_targets((officer, silent_user))

    assert targets["officer-opener"].playable is True
    assert targets["user-silence"].playable is False


def test_judge_event_compaction_preserves_decisions_and_accounts_for_raw_deltas() -> None:
    events = (
        SimpleNamespace(
            event_type="audio_delta",
            occurred_ms=100,
            source="bridge",
            payload_json={"direction": "officer", "byte_count": 960},
        ),
        SimpleNamespace(
            event_type="audio_delta",
            occurred_ms=120,
            source="bridge",
            payload_json={"direction": "officer", "byte_count": 960},
        ),
        SimpleNamespace(
            event_type="vad_speech_start",
            occurred_ms=200,
            source="turn_engine",
            payload_json={"probability": 0.91},
        ),
        SimpleNamespace(
            event_type="output_transcript_delta",
            occurred_ms=220,
            source="provider",
            payload_json={"text": "Why"},
        ),
    )

    timeline, compaction = compact_judge_events(events)

    assert timeline == [
        {
            "type": "vad_speech_start",
            "occurred_ms": 200,
            "source": "turn_engine",
            "payload": {"probability": 0.91},
        }
    ]
    assert {(item["type"], item["count"]) for item in compaction} == {
        ("audio_delta", 2),
        ("output_transcript_delta", 1),
    }
    assert all(len(item["payload_sha256"]) == 64 for item in compaction)


def test_judge_input_preserves_only_active_corpus_grounding_without_tips() -> None:
    secret_tip = "verbatim-reddit-tip-must-not-leak"
    plan_snapshot = {
        "traps": [],
        "matched_corpus_heuristics": [
            {
                "id": "heuristic-intent-1",
                "confidence_tier": "high",
                "claim": "Entrepreneurship language can weaken return-intent credibility.",
                "direction": "lowers",
                "topic": "intent_to_return",
                "profile_conditions": {
                    "work_experience_band": "high",
                    "source_url": "https://reddit.example/internal-only",
                },
                "trigger_summary": "Applicant says they plan to start a business after study.",
                "answer_signals": ["start a business", "launch my company"],
                "exclusions": ["existing operating business with documented role"],
                "corroboration_count": 12,
                "evidence_quotes": ["internal source quote"],
            },
            {
                "id": "heuristic-finance-unmatched",
                "confidence_tier": "medium",
                "claim": "Unclear sponsorship can weaken financial credibility.",
                "direction": "lowers",
                "topic": "financial_credibility",
                "profile_conditions": {"funding_type": "family"},
                "trigger_summary": "Applicant cannot identify the sponsor.",
                "answer_signals": ["not sure who will pay"],
                "exclusions": [],
                "corroboration_count": 8,
            },
            {"id": "heuristic-low", "confidence_tier": "low"},
            {"id": "heuristic-killed", "confidence_tier": "high", "killed": True},
        ],
        "corpus_tips": [{"advice": secret_tip}],
        "nested": {"tips": [secret_tip]},
    }
    bundle = SimpleNamespace(
        turns=(
            SimpleNamespace(
                id="tx-user-1",
                sequence=0,
                role="user",
                transcript="After graduation I plan to launch my own company in India.",
                start_ms=1_000,
                end_ms=3_000,
                interrupted=False,
                audio_track="caller",
                audio_byte_start=44,
                audio_byte_end=64_044,
                metadata_json={},
            ),
        ),
        events=(),
        session=SimpleNamespace(
            id="session-1",
            visa_type="f1",
            status="completed",
            end_reason="completed",
            case_file_id="case-1",
            case_file_version=1,
            persona_id="strict",
            persona_version=1,
            case_snapshot={"history": {"work_experience": "9 years"}},
            plan_snapshot=plan_snapshot,
        ),
        rubric=SimpleNamespace(definition_json={"dimensions": []}),
    )

    payload = _judge_input(bundle, {})  # type: ignore[arg-type]

    assert payload["corpus_heuristics"] == [
        {
            "heuristic_id": "heuristic-intent-1",
            "corroboration_tier": "high",
            "claim": "Entrepreneurship language can weaken return-intent credibility.",
            "direction": "lowers",
            "topic": "intent_to_return",
            "profile_conditions": {"work_experience_band": "high"},
            "trigger_summary": "Applicant says they plan to start a business after study.",
            "answer_signals": ["start a business", "launch my company"],
            "exclusions": ["existing operating business with documented role"],
            "corroboration_count": 12,
            "matched_answer_turn_ids": ["tx-user-1"],
        }
    ]
    assert "matched_corpus_heuristics" not in payload["interview_plan"]
    rendered = json.dumps(payload, sort_keys=True)
    assert secret_tip not in rendered
    assert "internal source quote" not in rendered
    assert "reddit.example" not in rendered


class FailingPostClaimRepository:
    def __init__(self, *, delay_fails: bool = False) -> None:
        self.claimed = SimpleNamespace(id="report-1")
        self.delay_fails = delay_fails
        self.delays: list[dict[str, str]] = []

    async def claim(self, **scope: str) -> object:
        assert scope == {
            "report_id": "report-1",
            "session_id": "session-1",
            "org_id": "org-1",
            "user_id": "user-1",
        }
        return self.claimed

    async def load_work_bundle(self, **scope: str) -> object:
        assert scope == {
            "report_id": "report-1",
            "session_id": "session-1",
            "org_id": "org-1",
            "user_id": "user-1",
        }
        raise RuntimeError("secret-token=must-not-be-persisted")

    async def delay(self, report_id: str, **values: str) -> None:
        if self.delay_fails:
            raise ConnectionError("database unavailable")
        self.delays.append({"report_id": report_id, **values})


async def test_unexpected_post_claim_error_is_safely_delayed() -> None:
    repository = FailingPostClaimRepository()
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=object(),  # type: ignore[arg-type]
        audio_service=object(),  # type: ignore[arg-type]
    )

    with pytest.raises(JudgeProcessingDelayed) as raised:
        await processor.process(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    assert raised.value.code == "judge_processing_failed"
    assert repository.delays == [
        {
            "report_id": "report-1",
            "org_id": "org-1",
            "user_id": "user-1",
            "code": "judge_processing_failed",
            "detail": "Unexpected judge processing failure; manual retry is available.",
        }
    ]
    assert "secret-token" not in repository.delays[0]["detail"]


async def test_post_claim_error_stays_retryable_when_delay_cannot_be_persisted() -> None:
    repository = FailingPostClaimRepository(delay_fails=True)
    processor = JudgeProcessor(
        repository=repository,  # type: ignore[arg-type]
        evaluator=object(),  # type: ignore[arg-type]
        audio_service=object(),  # type: ignore[arg-type]
    )

    with pytest.raises(JudgeRunInProgressError) as raised:
        await processor.process(
            report_id="report-1",
            session_id="session-1",
            org_id="org-1",
            user_id="user-1",
        )

    assert raised.value.retry_after_seconds == 600


async def test_terminal_redelivery_returns_report_without_loading_paid_work() -> None:
    terminal = SimpleNamespace(id="report-1", session_id="session-1", status="delayed")

    class TerminalRepository:
        async def claim(self, **scope: str) -> None:
            assert scope["report_id"] == "report-1"
            return None

        async def get_report(self, **scope: str) -> object:
            assert scope == {
                "report_id": "report-1",
                "session_id": "session-1",
                "org_id": "org-1",
                "user_id": "user-1",
            }
            return terminal

        async def load_work_bundle(self, **scope: str) -> object:
            raise AssertionError(f"terminal delivery loaded judge inputs: {scope}")

    processor = JudgeProcessor(
        repository=TerminalRepository(),  # type: ignore[arg-type]
        evaluator=object(),  # type: ignore[arg-type]
        audio_service=object(),  # type: ignore[arg-type]
    )

    result = await processor.process(
        report_id="report-1",
        session_id="session-1",
        org_id="org-1",
        user_id="user-1",
    )

    assert result is terminal
