from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from typing import Any

from backend.app.judge.audio import ReportAudioService
from backend.app.judge.corpus_matching import matching_answer_signal_turns
from backend.app.judge.evaluator import (
    JudgeAttempt,
    JudgeEvaluator,
    JudgeModelSelection,
    JudgmentDelayed,
)
from backend.app.judge.metrics import MetricEvent, MetricTurn, compute_derived_metrics
from backend.app.judge.report_builder import (
    ReportBuilder,
    ReportRegistryMeta,
    ReportTurn,
)
from backend.app.judge.repository import (
    JUDGE_CLAIM_LEASE_SECONDS,
    JudgeRunInProgressError,
    JudgeWorkBundle,
    SqlAlchemyJudgeRepository,
)
from backend.app.judge.schemas import (
    ReferenceTarget,
    TranscriptReference,
    planned_trap_ids,
)
from backend.app.models import Report
from backend.app.models.base import utcnow
from backend.app.transcript import CanonicalTranscriptService

logger = logging.getLogger(__name__)

REPORT_READY_DEADLINE_SECONDS = 60.0
REPORT_PERSISTENCE_RESERVE_SECONDS = 2.0


@dataclass(slots=True)
class JudgeProcessingDelayed(RuntimeError):
    report_id: str
    code: str

    def __post_init__(self) -> None:
        RuntimeError.__init__(self, "interview report remains delayed")


class JudgeProcessor:
    def __init__(
        self,
        *,
        repository: SqlAlchemyJudgeRepository,
        evaluator: JudgeEvaluator,
        audio_service: ReportAudioService,
        transcript_service: CanonicalTranscriptService | None = None,
    ) -> None:
        self._repository = repository
        self._evaluator = evaluator
        self._report_builder = ReportBuilder(audio_service)
        self._transcript_service = transcript_service

    async def process(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> Report:
        claimed = await self._repository.claim(
            report_id=report_id,
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        if claimed is None:
            return await self._repository.get_report(
                report_id=report_id,
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            )
        try:
            return await self._process_claimed(
                claimed=claimed,
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            )
        except JudgeProcessingDelayed:
            raise
        except Exception as exc:
            logger.error(
                "Unexpected judge processing failure report_id=%s session_id=%s "
                "error_type=%s error_location=%s",
                claimed.id,
                session_id,
                type(exc).__name__,
                _report_build_failure_location(exc),
            )
            try:
                await self._repository.delay(
                    claimed.id,
                    org_id=org_id,
                    user_id=user_id,
                    code="judge_processing_failed",
                    detail="Unexpected judge processing failure; manual retry is available.",
                )
            except Exception as persistence_exc:
                logger.error(
                    "Judge failure state could not be persisted report_id=%s "
                    "session_id=%s error_type=%s",
                    claimed.id,
                    session_id,
                    type(persistence_exc).__name__,
                )
                raise JudgeRunInProgressError(
                    "report lease must expire before safe recovery",
                    retry_after_seconds=_remaining_claim_lease_seconds(claimed),
                ) from persistence_exc
            raise JudgeProcessingDelayed(
                report_id=claimed.id,
                code="judge_processing_failed",
            ) from exc

    async def _process_claimed(
        self,
        *,
        claimed: Report,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> Report:
        bundle = await self._repository.load_work_bundle(
            report_id=claimed.id,
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        report_deadline_monotonic = _report_deadline_monotonic(bundle.session)
        judge_deadline_monotonic = max(
            time.monotonic(),
            report_deadline_monotonic - REPORT_PERSISTENCE_RESERVE_SECONDS,
        )
        async with asyncio.timeout_at(report_deadline_monotonic):
            transcript_document, transcript_turns = await self._transcript_of_record(
                bundle=bundle,
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            )
            metric_turns = tuple(_metric_turn(turn) for turn in transcript_turns)
            metric_events = tuple(_metric_event(event) for event in bundle.events)
            metrics = compute_derived_metrics(metric_turns, metric_events)
            targets = build_reference_targets(transcript_turns)
            input_payload = _judge_input(
                bundle,
                metrics.to_dict(),
                turns=transcript_turns,
                transcript_document=transcript_document,
            )
            await self._repository.save_metrics(
                claimed.id,
                org_id=org_id,
                user_id=user_id,
                metrics=metrics.to_dict(),
                input_payload=input_payload,
                model=bundle.model,
                prompt=bundle.prompt,
                rubric=bundle.rubric,
            )
        primary = JudgeModelSelection(
            provider=bundle.model.provider,
            model_id=bundle.model.model_id,
            params=dict(bundle.model.params or {}),
            pricing=dict(bundle.model.pricing or {}),
            registry_version=bundle.model.version,
        )
        fallbacks = tuple(
            JudgeModelSelection(
                provider=str(item.get("provider") or ""),
                model_id=str(item.get("model_id") or ""),
                params=dict(item.get("params") or {}),
                pricing=dict(item.get("pricing") or {}),
            )
            for item in (bundle.model.fallback_chain or [])
            if isinstance(item, dict)
            and str(item.get("provider") or "").strip()
            and str(item.get("model_id") or "").strip()
        )
        try:
            assessment, attempts = await self._evaluator.evaluate(
                primary=primary,
                fallbacks=fallbacks,
                prompt=bundle.prompt.template,
                payload=input_payload,
                reference_targets=targets,
                expected_trap_ids=planned_trap_ids(bundle.session.plan_snapshot),
                deadline_monotonic=judge_deadline_monotonic,
            )
        except JudgmentDelayed as exc:
            _log_judge_attempts(
                report_id=claimed.id,
                session_id=session_id,
                attempts=exc.attempts,
            )
            for attempt in exc.attempts:
                await self._repository.record_attempt(
                    report=claimed,
                    bundle=bundle,
                    attempt=attempt,
                )
            await self._repository.delay(
                claimed.id,
                org_id=org_id,
                user_id=user_id,
                code="judge_attempts_exhausted",
                detail="Configured judge attempts were exhausted; manual retry is available.",
            )
            raise JudgeProcessingDelayed(
                report_id=claimed.id,
                code="judge_attempts_exhausted",
            ) from exc

        async with asyncio.timeout_at(report_deadline_monotonic):
            _log_judge_attempts(
                report_id=claimed.id,
                session_id=session_id,
                attempts=attempts,
            )
            for attempt in attempts:
                await self._repository.record_attempt(
                    report=claimed,
                    bundle=bundle,
                    attempt=attempt,
                )
            await self._repository.mark_validating(
                claimed.id,
                org_id=org_id,
                user_id=user_id,
            )
            assessment = _bind_announced_verdict(assessment, transcript_document)
            try:
                report_document = await self._report_builder.build(
                    session_id=session_id,
                    assessment=assessment,
                    metrics=metrics,
                    turns=tuple(_report_turn(turn) for turn in transcript_turns),
                    manifest=dict(bundle.session.recording_manifest or {}),
                    attempts=attempts,
                    registry=ReportRegistryMeta(
                        prompt_key=bundle.prompt.prompt_key,
                        prompt_version=bundle.prompt.version,
                        rubric_key=bundle.rubric.rubric_key,
                        rubric_version=bundle.rubric.version,
                        rubric_definition=dict(bundle.rubric.definition_json or {}),
                    ),
                )
            except Exception as exc:
                logger.error(
                    "Report construction failed report_id=%s session_id=%s error_type=%s "
                    "error_code=%s error_location=%s",
                    claimed.id,
                    session_id,
                    type(exc).__name__,
                    _report_build_failure_code(exc),
                    _report_build_failure_location(exc),
                )
                await self._repository.delay(
                    claimed.id,
                    org_id=org_id,
                    user_id=user_id,
                    code="report_validation_failed",
                    detail=(
                        "The judge output could not produce a valid report; manual retry is "
                        "available."
                    ),
                )
                raise JudgeProcessingDelayed(
                    report_id=claimed.id,
                    code="report_validation_failed",
                ) from exc
            return await self._repository.complete(
                claimed.id,
                org_id=org_id,
                user_id=user_id,
                report_json=report_document.model_dump(mode="json"),
            )

    async def _transcript_of_record(
        self,
        *,
        bundle: JudgeWorkBundle,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> tuple[dict[str, Any] | None, tuple[Any, ...]]:
        existing = getattr(bundle.session, "canonical_transcript", None)
        if isinstance(existing, dict) and existing.get("turns"):
            return existing, _canonical_turns(existing)
        if self._transcript_service is None:
            raise RuntimeError("canonical transcript service is required for judgment")
        await self._repository.mark_transcript_processing(
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        try:
            transcript = await self._transcript_service.create(
                session_id=session_id,
                manifest=dict(bundle.session.recording_manifest or {}),
                case_snapshot=dict(bundle.session.case_snapshot or {}),
                events=bundle.events,
                live_turns=bundle.turns,
            )
            await self._repository.save_canonical_transcript(
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
                transcript=transcript,
            )
        except Exception:
            await self._repository.mark_transcript_failed(
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            )
            raise
        return transcript, _canonical_turns(transcript)


def _log_judge_attempts(
    *,
    report_id: str,
    session_id: str,
    attempts: tuple[JudgeAttempt, ...],
) -> None:
    for attempt in attempts:
        logger.info(
            "Judge attempt report_id=%s session_id=%s provider=%s model=%s "
            "attempt_number=%s status=%s error_code=%s error_detail=%s latency_ms=%s",
            report_id,
            session_id,
            attempt.selection.provider,
            attempt.selection.model_id,
            attempt.attempt_number,
            attempt.status,
            attempt.error_code,
            attempt.error_detail,
            attempt.latency_ms,
        )


def _remaining_claim_lease_seconds(claimed: Report) -> int:
    started_at = getattr(claimed, "started_at", None)
    if not isinstance(started_at, datetime):
        return JUDGE_CLAIM_LEASE_SECONDS
    expires_at = started_at + timedelta(seconds=JUDGE_CLAIM_LEASE_SECONDS)
    return max(1, ceil((expires_at - utcnow()).total_seconds()))


def _report_deadline_monotonic(session: Any) -> float:
    """Return the absolute monotonic deadline for report readiness."""

    ended_at = getattr(session, "ended_at", None)
    if not isinstance(ended_at, datetime):
        raise ValueError("completed session ended_at is required for judge deadline")
    remaining_seconds = (
        ended_at + timedelta(seconds=REPORT_READY_DEADLINE_SECONDS) - utcnow()
    ).total_seconds()
    return time.monotonic() + max(0.0, remaining_seconds)


def _judge_input(
    bundle: JudgeWorkBundle,
    metrics: dict[str, Any],
    *,
    turns: tuple[Any, ...] | None = None,
    transcript_document: dict[str, Any] | None = None,
) -> dict[str, Any]:
    transcript_turns = turns or bundle.turns
    events, event_compaction = compact_judge_events(bundle.events)
    plan_snapshot = bundle.session.plan_snapshot
    transcript = [
        {
            "turn_id": turn.id,
            "sequence": turn.sequence,
            "role": turn.role,
            "transcript": turn.transcript,
            "start_ms": turn.start_ms,
            "end_ms": turn.end_ms,
            "interrupted": turn.interrupted,
            "playable": bool(
                turn.audio_track is not None
                and turn.audio_byte_start is not None
                and turn.audio_byte_end is not None
            ),
            "metadata": turn.metadata_json,
        }
        for turn in transcript_turns
    ]
    corpus_heuristics = _judge_corpus_heuristics(plan_snapshot, transcript=transcript)
    return {
        "schema_version": "judge_input.v1",
        "session": {
            "session_id": bundle.session.id,
            "visa_type": bundle.session.visa_type,
            "status": bundle.session.status,
            "end_reason": bundle.session.end_reason,
            "case_file_id": bundle.session.case_file_id,
            "case_file_version": bundle.session.case_file_version,
            "persona_id": bundle.session.persona_id,
            "persona_version": bundle.session.persona_version,
        },
        "case_file": bundle.session.case_snapshot,
        "interview_plan": _judge_plan_snapshot(plan_snapshot),
        "corpus_heuristics": corpus_heuristics,
        "transcript": transcript,
        "transcript_of_record": {
            "engine": (transcript_document or {}).get("engine"),
            "overlap_segments": (transcript_document or {}).get("overlap_segments", []),
            "announced_verdict": (transcript_document or {}).get("announced_verdict"),
            "model_overlap_annotations": (transcript_document or {}).get(
                "model_overlap_annotations", []
            ),
        },
        "events": events,
        "event_compaction": event_compaction,
        "derived_metrics": metrics,
        "rubric": bundle.rubric.definition_json,
        "constraints": {
            "references_must_use_exact_playable_turn_ranges": True,
            "early_end_findings_may_cite_the_officer_question_left_unanswered": True,
            "trap_assessments_must_cover_plan_trap_ids_exactly": True,
            "unreached_plan_traps_must_use_not_observed": True,
            "ds160_trap_statements_must_quote_exact_values_and_receipts": True,
            "real_world_probability_forbidden": True,
            "legal_advice_forbidden": True,
            "model_answers_must_use_case_file_facts": True,
            "model_answers_must_be_two_or_three_spoken_sentences": True,
            "system_initiated_interruptions_and_overlap_artifacts_must_not_reduce_scores": True,
            "garbled_segments_are_audio_issues_not_applicant_failures": True,
            "contradictions_require_two_quoted_incompatible_claims": True,
            "report_verdict_must_match_announced_verdict": True,
            "corpus_grounding_must_use_supplied_heuristic_ids_and_tiers": True,
            "low_tier_or_killed_corpus_heuristics_are_inert": True,
            "corpus_tips_and_source_quotes_must_not_be_used": True,
        },
    }


_BLOCKED_JUDGE_PLAN_KEYS = frozenset(
    {
        "matched_corpus_heuristics",
        "corpus_tips",
        "tips",
        "tip_artifacts",
        "evidence_quotes",
        "source_url",
        "source_urls",
        "source_post",
        "source_post_id",
    }
)


def _judge_plan_snapshot(plan_snapshot: Any) -> dict[str, Any]:
    if not isinstance(plan_snapshot, Mapping):
        raise ValueError("interview plan snapshot must be an object")
    sanitized = _strip_blocked_corpus_content(plan_snapshot)
    if not isinstance(sanitized, dict):
        raise ValueError("interview plan snapshot must remain an object")
    return sanitized


def _strip_blocked_corpus_content(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _strip_blocked_corpus_content(item)
            for key, item in value.items()
            if str(key).casefold() not in _BLOCKED_JUDGE_PLAN_KEYS
        }
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [_strip_blocked_corpus_content(item) for item in value]
    return value


def _judge_corpus_heuristics(
    plan_snapshot: Any,
    *,
    transcript: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(plan_snapshot, Mapping):
        raise ValueError("interview plan snapshot must be an object")
    raw = plan_snapshot.get("matched_corpus_heuristics", [])
    if not isinstance(raw, Sequence) or isinstance(raw, str | bytes | bytearray):
        raise ValueError("matched corpus heuristics must be a list")

    heuristics: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("matched corpus heuristic entries must be objects")
        tier = item.get("confidence_tier")
        if tier == "low" or item.get("killed") is True:
            continue
        heuristic_id = item.get("id")
        direction = item.get("direction")
        claim = item.get("claim")
        topic = item.get("topic")
        trigger_summary = item.get("trigger_summary")
        corroboration_count = item.get("corroboration_count")
        profile_conditions = item.get("profile_conditions")
        answer_signals = _judge_string_list(item.get("answer_signals"), "answer_signals")
        exclusions = _judge_string_list(item.get("exclusions"), "exclusions")
        if (
            not isinstance(heuristic_id, str)
            or not heuristic_id.strip()
            or len(heuristic_id) > 64
            or tier not in {"high", "medium"}
            or direction not in {"raises", "lowers"}
            or not isinstance(claim, str)
            or not claim.strip()
            or not isinstance(topic, str)
            or not topic.strip()
            or not isinstance(trigger_summary, str)
            or not trigger_summary.strip()
            or isinstance(corroboration_count, bool)
            or not isinstance(corroboration_count, int)
            or corroboration_count < 0
            or not isinstance(profile_conditions, Mapping)
        ):
            raise ValueError("matched corpus heuristic entry is invalid")
        heuristic_id = heuristic_id.strip()
        if heuristic_id in seen_ids:
            raise ValueError("matched corpus heuristic IDs must be unique")
        seen_ids.add(heuristic_id)
        heuristic = {
            "heuristic_id": heuristic_id,
            "corroboration_tier": tier,
            "claim": " ".join(claim.split()),
            "direction": direction,
            "topic": " ".join(topic.split()),
            "profile_conditions": _strip_blocked_corpus_content(profile_conditions),
            "trigger_summary": " ".join(trigger_summary.split()),
            "answer_signals": answer_signals,
            "exclusions": exclusions,
            "corroboration_count": corroboration_count,
        }
        matched_turn_ids = matching_answer_signal_turns(
            heuristic,
            {"transcript": transcript},
        )
        if not matched_turn_ids:
            continue
        heuristic["matched_answer_turn_ids"] = sorted(matched_turn_ids)
        heuristics.append(heuristic)
    return heuristics


def _judge_string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        raise ValueError(f"matched corpus heuristic {field} must be a list")
    normalized = [
        " ".join(item.split()) for item in value if isinstance(item, str) and item.strip()
    ]
    if len(normalized) != len(value):
        raise ValueError(f"matched corpus heuristic {field} must contain non-empty strings")
    return normalized


@dataclass(frozen=True, slots=True)
class _CanonicalTurn:
    id: str
    sequence: int
    role: str
    transcript: str
    start_ms: int
    end_ms: int
    interrupted: bool
    audio_track: str | None
    audio_byte_start: int | None
    audio_byte_end: int | None
    metadata_json: dict[str, Any]


def _canonical_turns(document: Mapping[str, Any]) -> tuple[_CanonicalTurn, ...]:
    raw_turns = document.get("turns")
    if not isinstance(raw_turns, list):
        raise ValueError("canonical transcript turns are missing")
    return tuple(
        _CanonicalTurn(
            id=str(turn["id"]),
            sequence=int(turn["sequence"]),
            role=str(turn["role"]),
            transcript=str(turn["transcript"]),
            start_ms=int(turn["start_ms"]),
            end_ms=int(turn["end_ms"]),
            interrupted=bool(turn.get("interrupted", False)),
            audio_track=(str(turn["audio_track"]) if turn.get("audio_track") else None),
            audio_byte_start=(
                int(turn["audio_byte_start"]) if turn.get("audio_byte_start") is not None else None
            ),
            audio_byte_end=(
                int(turn["audio_byte_end"]) if turn.get("audio_byte_end") is not None else None
            ),
            metadata_json=dict(turn.get("metadata") or {}),
        )
        for turn in raw_turns
        if isinstance(turn, Mapping)
    )


def _bind_announced_verdict(assessment: Any, transcript: Mapping[str, Any] | None) -> Any:
    announced = transcript.get("announced_verdict") if transcript else None
    if not isinstance(announced, Mapping):
        return assessment
    outcome = announced.get("outcome")
    if outcome not in {"approved", "refused_214b"}:
        return assessment
    update: dict[str, Any] = {
        "outcome": outcome,
        "officer_note": _bound_officer_note(outcome),
    }
    turning_point = _announced_verdict_reference(announced, transcript)
    if turning_point is not None:
        update["turning_point_ref"] = turning_point
    verdict = assessment.verdict.model_copy(update=update)
    return assessment.model_copy(update={"verdict": verdict})


def _bound_officer_note(outcome: str) -> str:
    if outcome == "approved":
        return (
            "The simulated officer announced approval at the end of the interview. "
            "The readiness score and coaching findings remain independent of that practice outcome."
        )
    return (
        "The simulated officer announced a refusal under section 214(b) at the end of the "
        "interview. The readiness score and coaching findings remain independent of that "
        "practice outcome."
    )


def _announced_verdict_reference(
    announced: Mapping[str, Any],
    transcript: Mapping[str, Any],
) -> TranscriptReference | None:
    turn_id = announced.get("turn_id")
    if not isinstance(turn_id, str) or not turn_id:
        return None
    start_ms = announced.get("start_ms")
    end_ms = announced.get("end_ms")
    if not _valid_reference_range(start_ms, end_ms):
        raw_turns = transcript.get("turns")
        turns = raw_turns if isinstance(raw_turns, list) else []
        turn = next(
            (item for item in turns if isinstance(item, Mapping) and item.get("id") == turn_id),
            None,
        )
        if turn is None:
            return None
        start_ms = turn.get("start_ms")
        end_ms = turn.get("end_ms")
    if not _valid_reference_range(start_ms, end_ms):
        return None
    return TranscriptReference(
        turn_id=turn_id,
        start_ms=start_ms,
        end_ms=end_ms,
    )


def _valid_reference_range(start_ms: Any, end_ms: Any) -> bool:
    return (
        isinstance(start_ms, int)
        and not isinstance(start_ms, bool)
        and isinstance(end_ms, int)
        and not isinstance(end_ms, bool)
        and start_ms >= 0
        and end_ms > start_ms
    )


def build_reference_targets(turns: tuple[Any, ...]) -> dict[str, ReferenceTarget]:
    return {
        turn.id: ReferenceTarget(
            turn_id=turn.id,
            start_ms=turn.start_ms,
            end_ms=turn.end_ms,
            playable=bool(
                turn.audio_track in {"caller", "officer"}
                and turn.audio_byte_start is not None
                and turn.audio_byte_end is not None
                and turn.audio_byte_end > turn.audio_byte_start
            ),
        )
        for turn in turns
        if turn.role in {"user", "officer"}
    }


def _report_build_failure_code(exc: BaseException) -> str:
    """Classify known builder failures without logging report or provider content."""

    message = str(exc)
    known_failures = {
        "audio_reference_outside_turn": "audio reference is outside the persisted turn",
        "audio_turn_missing_range": "audio reference turn has no persisted byte range",
        "audio_manifest_missing_track": "recording manifest is missing the referenced track",
        "audio_manifest_missing_uri": "recording manifest track URI is missing",
        "audio_range_outside_turn": "derived audio byte range is outside the persisted turn",
        "audio_slice_incomplete": "recording storage returned an incomplete audio slice",
        "audio_track_unsupported": "audio reference turn has no supported track",
        "report_reference_mismatch": "report audio references do not match the cited findings",
    }
    for code, expected in known_failures.items():
        if message == expected or message.startswith(f"{expected}:"):
            return code
    errors = getattr(exc, "errors", None)
    if callable(errors):
        return "report_schema_validation"
    return "report_construction_failed"


def _report_build_failure_location(exc: BaseException) -> str:
    traceback = exc.__traceback__
    if traceback is None:
        return "unknown"
    while traceback.tb_next is not None:
        traceback = traceback.tb_next
    filename = traceback.tb_frame.f_code.co_filename.rsplit("/", 1)[-1]
    return f"{filename}:{traceback.tb_lineno}"


_COMPACT_EVENT_TYPES = frozenset(
    {"audio_delta", "input_transcript_delta", "output_transcript_delta"}
)


def compact_judge_events(
    events: tuple[Any, ...],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    timeline: list[dict[str, Any]] = []
    compacted: dict[str, dict[str, Any]] = {}
    payloads: dict[str, list[Any]] = {}
    for event in events:
        event_type = str(event.event_type)
        payload = event.payload_json or {}
        if event_type not in _COMPACT_EVENT_TYPES:
            timeline.append(
                {
                    "type": event_type,
                    "occurred_ms": event.occurred_ms,
                    "source": event.source,
                    "payload": payload,
                }
            )
            continue
        summary = compacted.setdefault(
            event_type,
            {
                "type": event_type,
                "count": 0,
                "first_occurred_ms": event.occurred_ms,
                "last_occurred_ms": event.occurred_ms,
                "sources": [],
            },
        )
        summary["count"] += 1
        summary["last_occurred_ms"] = event.occurred_ms
        if event.source not in summary["sources"]:
            summary["sources"].append(event.source)
        payloads.setdefault(event_type, []).append(payload)
    for event_type, summary in compacted.items():
        encoded = json.dumps(
            payloads[event_type],
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        summary["payload_bytes"] = len(encoded)
        summary["payload_sha256"] = hashlib.sha256(encoded).hexdigest()
    return timeline, list(compacted.values())


def _metric_turn(turn: Any) -> MetricTurn:
    return MetricTurn(
        turn_id=turn.id,
        sequence=turn.sequence,
        role="user" if turn.role == "user" else "officer",
        transcript=turn.transcript,
        start_ms=turn.start_ms,
        end_ms=turn.end_ms,
        interrupted=turn.interrupted,
        metadata=turn.metadata_json or {},
    )


def _metric_event(event: Any) -> MetricEvent:
    return MetricEvent(
        event_type=event.event_type,
        occurred_ms=event.occurred_ms,
        payload=event.payload_json or {},
    )


def _report_turn(turn: Any) -> ReportTurn:
    return ReportTurn(
        turn_id=turn.id,
        sequence=turn.sequence,
        role=turn.role,
        transcript=turn.transcript,
        start_ms=turn.start_ms,
        end_ms=turn.end_ms,
        interrupted=turn.interrupted,
        audio_track=turn.audio_track,
        audio_byte_start=turn.audio_byte_start,
        audio_byte_end=turn.audio_byte_end,
        metadata=dict(turn.metadata_json or {}),
    )
