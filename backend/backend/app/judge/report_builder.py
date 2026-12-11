from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from backend.app.judge.audio import AudioTurn, ReportAudioService, audio_reference_id
from backend.app.judge.evaluator import JudgeAttempt
from backend.app.judge.metrics import DerivedMetrics
from backend.app.judge.schemas import (
    DeliveryMetricsReport,
    JudgeAssessment,
    JudgeMeta,
    ReportCorpusGrounding,
    ReportDimension,
    ReportDocument,
    ReportFinding,
    ReportKeyMoment,
    ReportReference,
    ReportTranscriptTurn,
    ReportTrap,
    ReportVerdict,
    TranscriptAnnotation,
    TranscriptReference,
    assessment_references,
    corpus_grounding_language,
    readiness_band,
    readiness_score,
    rubric_dimension_weights,
)

SIMULATION_DISCLAIMER = (
    "This is a practice simulation. VisaVoice is not affiliated with any government, "
    "and simulated outcomes do not predict real outcomes or provide legal advice."
)


@dataclass(frozen=True, slots=True)
class ReportTurn:
    turn_id: str
    sequence: int
    role: str
    transcript: str
    start_ms: int
    end_ms: int
    interrupted: bool
    audio_track: str | None
    audio_byte_start: int | None
    audio_byte_end: int | None
    metadata: dict[str, Any] = field(default_factory=dict)

    def audio_turn(self) -> AudioTurn:
        return AudioTurn(
            turn_id=self.turn_id,
            start_ms=self.start_ms,
            end_ms=self.end_ms,
            track=self.audio_track,
            byte_start=self.audio_byte_start,
            byte_end=self.audio_byte_end,
        )


@dataclass(frozen=True, slots=True)
class ReportRegistryMeta:
    prompt_key: str
    prompt_version: int
    rubric_key: str
    rubric_version: int
    rubric_definition: Mapping[str, Any]


class ReportBuilder:
    def __init__(self, audio_service: ReportAudioService) -> None:
        self._audio_service = audio_service

    async def build(
        self,
        *,
        session_id: str,
        assessment: JudgeAssessment,
        metrics: DerivedMetrics,
        turns: tuple[ReportTurn, ...],
        manifest: dict[str, Any],
        attempts: tuple[JudgeAttempt, ...],
        registry: ReportRegistryMeta,
    ) -> ReportDocument:
        references = tuple(assessment_references(assessment))
        audio_refs = await self._audio_service.build_references(
            session_id=session_id,
            manifest=manifest,
            turns=tuple(turn.audio_turn() for turn in turns),
            references=references,
        )
        weights = rubric_dimension_weights(registry.rubric_definition)
        findings_by_turn: dict[str, list[TranscriptAnnotation]] = {}
        dimensions: list[ReportDimension] = []
        for dimension in assessment.dimensions:
            findings: list[ReportFinding] = []
            for index, finding in enumerate(dimension.findings, start=1):
                finding_id = f"finding_{dimension.key}_{index}"
                enriched_refs = [
                    _report_reference(session_id, reference) for reference in finding.refs
                ]
                for reference in finding.refs:
                    findings_by_turn.setdefault(reference.turn_id, []).append(
                        TranscriptAnnotation(
                            finding_id=finding_id,
                            severity=finding.severity,
                            label=finding.text,
                        )
                    )
                findings.append(
                    ReportFinding(
                        id=finding_id,
                        severity=finding.severity,
                        text=finding.text,
                        refs=enriched_refs,
                        model_answer=finding.model_answer,
                        drill_category=finding.drill_category,
                        corpus_grounding=[
                            ReportCorpusGrounding(
                                heuristic_id=grounding.heuristic_id,
                                corroboration_tier=grounding.corroboration_tier,
                                direction=grounding.direction,
                                language=corpus_grounding_language(
                                    grounding.corroboration_tier,
                                    grounding.direction,
                                ),
                            )
                            for grounding in finding.corpus_grounding
                        ],
                    )
                )
            dimensions.append(
                ReportDimension(
                    key=dimension.key,
                    score=dimension.score,
                    weight=weights[dimension.key],
                    summary=dimension.summary,
                    findings=findings,
                )
            )

        successful = next(
            (attempt for attempt in reversed(attempts) if attempt.status == "succeeded"),
            None,
        )
        if successful is None:
            raise ValueError("a completed report requires a successful judge attempt")
        score = readiness_score(assessment.dimensions, weights=weights)
        report = ReportDocument(
            session_id=session_id,
            readiness_score=score,
            band=readiness_band(score),
            verdict=ReportVerdict(
                outcome=assessment.verdict.outcome,
                framing=(
                    "In this simulation, this officer would have approved the application."
                    if assessment.verdict.outcome == "approved"
                    else "In this simulation, this officer would have refused under 214(b)."
                ),
                officer_note=assessment.verdict.officer_note,
                turning_point_ref=_report_reference(
                    session_id,
                    assessment.verdict.turning_point_ref,
                ),
            ),
            dimensions=dimensions,
            traps=[
                ReportTrap(
                    id=trap.id,
                    outcome=trap.outcome,
                    detail=trap.detail,
                    applicant_statement=trap.applicant_statement,
                    case_file_statement=trap.case_file_statement,
                    refs=[_report_reference(session_id, reference) for reference in trap.refs],
                )
                for trap in assessment.traps
            ],
            key_moments=[
                ReportKeyMoment(
                    type=moment.type,
                    ref=_report_reference(session_id, moment.ref),
                    text=moment.text,
                )
                for moment in assessment.key_moments
            ],
            delivery_metrics=DeliveryMetricsReport(
                avg_response_latency_ms=metrics.avg_response_latency_ms,
                longest_response_latency_ms=metrics.longest_response_latency_ms,
                avg_answer_duration_ms=metrics.avg_answer_duration_ms,
                filler_count=metrics.filler_count,
                interruptions_received=metrics.interruptions_received,
                barge_ins=metrics.barge_ins,
                longest_monologue_sec=round(metrics.longest_monologue_ms / 1_000, 1),
                dead_air_count=metrics.dead_air_count,
                wpm=metrics.wpm,
            ),
            drill_recommendations=assessment.drill_recommendations,
            transcript=[
                ReportTranscriptTurn(
                    turn_id=turn.turn_id,
                    sequence=turn.sequence,
                    role="user" if turn.role == "user" else "officer",
                    transcript=turn.transcript,
                    start_ms=turn.start_ms,
                    end_ms=turn.end_ms,
                    interrupted=turn.interrupted,
                    annotations=findings_by_turn.get(turn.turn_id, []),
                )
                for turn in turns
                if turn.role in {"user", "officer"} and turn.transcript.strip()
            ],
            audio_refs=audio_refs,
            disclaimer=SIMULATION_DISCLAIMER,
            judge_meta=JudgeMeta(
                provider=successful.selection.provider,
                model=successful.selection.model_id,
                model_registry_version=successful.selection.registry_version,
                prompt_key=registry.prompt_key,
                prompt_version=registry.prompt_version,
                rubric_key=registry.rubric_key,
                rubric_version=registry.rubric_version,
                attempts=len(attempts),
                input_tokens=sum(attempt.input_tokens for attempt in attempts),
                output_tokens=sum(attempt.output_tokens for attempt in attempts),
                cost_microusd=sum(attempt.cost_microusd for attempt in attempts),
                latency_ms=sum(attempt.latency_ms for attempt in attempts),
            ),
        )
        cited_audio_refs = {reference.audio_ref_id for reference in _all_report_refs(report)}
        if set(report.audio_refs) != cited_audio_refs:
            raise ValueError("report audio references do not match the cited findings")
        return report


def _report_reference(session_id: str, reference: TranscriptReference) -> ReportReference:
    return ReportReference(
        turn_id=reference.turn_id,
        start_ms=reference.start_ms,
        end_ms=reference.end_ms,
        audio_ref_id=audio_reference_id(session_id, reference),
    )


def _all_report_refs(report: ReportDocument):
    yield report.verdict.turning_point_ref
    for dimension in report.dimensions:
        for finding in dimension.findings:
            yield from finding.refs
    for trap in report.traps:
        yield from trap.refs
    for moment in report.key_moments:
        yield moment.ref
