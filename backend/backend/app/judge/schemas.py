from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import isclose
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.judge.corpus_matching import matching_answer_signal_turns

DimensionKey = Literal[
    "intent_to_return",
    "financial_credibility",
    "academic_purpose_credibility",
    "consistency",
    "delivery",
]
ReadinessBand = Literal["not_ready", "borderline", "nearly_ready", "interview_ready"]
Severity = Literal["critical", "warning", "good", "audio_issue"]
VerdictOutcome = Literal["approved", "refused_214b"]
TrapOutcome = Literal["passed", "contradicted", "unclear", "not_observed"]
CorpusCorroborationTier = Literal["high", "medium"]
CorpusHeuristicDirection = Literal["raises", "lowers"]
MomentType = Literal[
    "officer_interruption",
    "strong_answer",
    "contradiction",
    "long_hesitation",
]

DIMENSION_WEIGHTS: dict[DimensionKey, float] = {
    "intent_to_return": 0.30,
    "financial_credibility": 0.20,
    "academic_purpose_credibility": 0.20,
    "consistency": 0.15,
    "delivery": 0.15,
}
_DIMENSION_KEYS = frozenset(DIMENSION_WEIGHTS)
_FORBIDDEN_OUTCOME_PATTERNS = (
    re.compile(r"\b(?:chance|probability)\s+of\s+(?:approval|a\s+visa)", re.IGNORECASE),
    re.compile(r"\b(?:will|would)\s+(?:definitely\s+)?be\s+approved\b", re.IGNORECASE),
    re.compile(r"\bguaranteed\s+(?:approval|visa)\b", re.IGNORECASE),
    re.compile(r"\blegal\s+advice\b", re.IGNORECASE),
)
_SENTENCE_END_RE = re.compile(r"[.!?]+(?:[\"\u201d\u2019')\]]*)?(?=\s+(?:[A-Z0-9₹(]|$)|$)")
_GROUNDING_TOKEN_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*|\d+(?:\.\d+)?", re.UNICODE)
_GENERIC_GROUNDING_WORDS = frozenset(
    {
        "actual",
        "answer",
        "applicant",
        "application",
        "background",
        "because",
        "case",
        "degree",
        "details",
        "education",
        "fact",
        "family",
        "funding",
        "government",
        "india",
        "interview",
        "officer",
        "program",
        "question",
        "reason",
        "return",
        "specific",
        "statement",
        "study",
        "university",
        "visa",
    }
)


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TranscriptReference(StrictSchema):
    turn_id: Annotated[str, Field(min_length=1, max_length=64)]
    start_ms: Annotated[int, Field(ge=0)]
    end_ms: Annotated[int, Field(gt=0)]

    @model_validator(mode="after")
    def validate_range(self) -> TranscriptReference:
        if self.end_ms <= self.start_ms:
            raise ValueError("transcript reference end_ms must be greater than start_ms")
        return self


class CorpusGroundingAssessment(StrictSchema):
    heuristic_id: Annotated[str, Field(min_length=1, max_length=64)]
    corroboration_tier: CorpusCorroborationTier
    direction: CorpusHeuristicDirection


class FindingAssessment(StrictSchema):
    severity: Severity
    text: Annotated[str, Field(min_length=1, max_length=1_500)]
    refs: Annotated[list[TranscriptReference], Field(min_length=1, max_length=6)]
    model_answer: Annotated[
        str,
        Field(
            min_length=1,
            max_length=1_000,
            description=(
                "Two or three spoken-style sentences grounded in the supplied applicant case file."
            ),
        ),
    ]
    drill_category: Annotated[str, Field(min_length=1, max_length=96)]
    corpus_grounding: Annotated[
        list[CorpusGroundingAssessment],
        Field(
            max_length=3,
            description=(
                "Matched active corpus heuristics from the judge input. Copy the heuristic ID, "
                "corroboration tier, and direction exactly; do not include source quotes or tips."
            ),
        ),
    ]

    @field_validator("model_answer")
    @classmethod
    def require_spoken_sentence_count(cls, value: str) -> str:
        normalized = " ".join(value.split())
        sentence_count = spoken_sentence_count(normalized)
        if sentence_count not in {2, 3}:
            raise ValueError("model answer must contain two or three spoken-style sentences")
        return normalized

    @model_validator(mode="after")
    def require_unique_corpus_heuristics(self) -> FindingAssessment:
        heuristic_ids = [item.heuristic_id for item in self.corpus_grounding]
        if len(heuristic_ids) != len(set(heuristic_ids)):
            raise ValueError("finding corpus heuristic IDs must be unique")
        return self


class DimensionAssessment(StrictSchema):
    key: DimensionKey
    score: Annotated[int, Field(ge=0, le=100)]
    summary: Annotated[str, Field(min_length=1, max_length=1_000)]
    findings: Annotated[list[FindingAssessment], Field(min_length=1, max_length=8)]


class VerdictAssessment(StrictSchema):
    outcome: VerdictOutcome
    officer_note: Annotated[
        str,
        Field(
            min_length=1,
            max_length=1_000,
            description="Two or three sentences explaining the simulated decision.",
        ),
    ]
    turning_point_ref: TranscriptReference

    @field_validator("officer_note")
    @classmethod
    def require_decision_sentence_count(cls, value: str) -> str:
        normalized = " ".join(value.split())
        sentence_count = len(_SENTENCE_END_RE.findall(normalized))
        if sentence_count not in {2, 3}:
            raise ValueError("officer note must contain two or three sentences")
        return normalized


class TrapAssessment(StrictSchema):
    id: Annotated[str, Field(min_length=1, max_length=128)]
    outcome: TrapOutcome
    detail: Annotated[str, Field(min_length=1, max_length=1_500)]
    applicant_statement: Annotated[str, Field(min_length=1, max_length=1_000)]
    case_file_statement: Annotated[str, Field(min_length=1, max_length=1_000)]
    refs: Annotated[list[TranscriptReference], Field(max_length=6)]

    @model_validator(mode="after")
    def require_evidence_for_observed_outcomes(self) -> TrapAssessment:
        if self.outcome != "not_observed" and not self.refs:
            raise ValueError("observed trap outcomes require at least one transcript reference")
        return self


class KeyMomentAssessment(StrictSchema):
    type: MomentType
    ref: TranscriptReference
    text: Annotated[str, Field(min_length=1, max_length=1_000)]


class DrillRecommendation(StrictSchema):
    category: Annotated[str, Field(min_length=1, max_length=96)]
    reason: Annotated[str, Field(min_length=1, max_length=1_000)]
    priority: Annotated[int, Field(ge=1, le=10)]


class JudgeAssessment(StrictSchema):
    verdict: VerdictAssessment
    dimensions: Annotated[list[DimensionAssessment], Field(min_length=5, max_length=5)]
    traps: Annotated[list[TrapAssessment], Field(max_length=12)]
    key_moments: Annotated[list[KeyMomentAssessment], Field(min_length=1, max_length=20)]
    drill_recommendations: Annotated[
        list[DrillRecommendation],
        Field(min_length=1, max_length=8),
    ]

    @model_validator(mode="after")
    def validate_rubric_dimensions(self) -> JudgeAssessment:
        keys = [dimension.key for dimension in self.dimensions]
        if len(set(keys)) != len(keys) or set(keys) != _DIMENSION_KEYS:
            raise ValueError("assessment must contain the five rubric dimensions exactly once")
        trap_ids = [trap.id for trap in self.traps]
        if len(trap_ids) != len(set(trap_ids)):
            raise ValueError("assessment trap IDs must be unique")
        for text in _assessment_text(self):
            if any(pattern.search(text) for pattern in _FORBIDDEN_OUTCOME_PATTERNS):
                raise ValueError("assessment contains forbidden probability or legal-advice claims")
        return self


class AudioReference(StrictSchema):
    id: Annotated[str, Field(min_length=8, max_length=64)]
    turn_id: Annotated[str, Field(min_length=1, max_length=64)]
    track: Literal["caller", "officer"]
    start_ms: Annotated[int, Field(ge=0)]
    end_ms: Annotated[int, Field(gt=0)]
    peaks: Annotated[list[int], Field(min_length=8, max_length=96)]
    path: Annotated[str, Field(pattern=r"^/api/reports/")]


class ReportReference(TranscriptReference):
    audio_ref_id: Annotated[str, Field(min_length=8, max_length=64)]


class ReportCorpusGrounding(CorpusGroundingAssessment):
    language: Annotated[str, Field(min_length=1, max_length=96)]

    @model_validator(mode="after")
    def validate_aggregate_language(self) -> ReportCorpusGrounding:
        if self.language != corpus_grounding_language(
            self.corroboration_tier,
            self.direction,
        ):
            raise ValueError("report corpus grounding language is not canonical")
        return self


class ReportFinding(StrictSchema):
    id: Annotated[str, Field(min_length=1, max_length=64)]
    severity: Severity
    text: str
    refs: Annotated[list[ReportReference], Field(min_length=1, max_length=6)]
    model_answer: str
    drill_category: str
    corpus_grounding: list[ReportCorpusGrounding] = Field(default_factory=list, max_length=3)


class ReportDimension(StrictSchema):
    key: DimensionKey
    score: Annotated[int, Field(ge=0, le=100)]
    weight: Annotated[float, Field(gt=0, le=1)]
    summary: str
    findings: Annotated[list[ReportFinding], Field(min_length=1, max_length=8)]


class ReportVerdict(StrictSchema):
    outcome: VerdictOutcome
    framing: str
    officer_note: str
    turning_point_ref: ReportReference


class ReportTrap(StrictSchema):
    id: str
    outcome: TrapOutcome
    detail: str
    applicant_statement: str
    case_file_statement: str
    refs: Annotated[list[ReportReference], Field(max_length=6)]


class ReportKeyMoment(StrictSchema):
    type: MomentType
    ref: ReportReference
    text: str


class DeliveryMetricsReport(StrictSchema):
    avg_response_latency_ms: Annotated[int, Field(ge=0)]
    longest_response_latency_ms: Annotated[int, Field(ge=0)]
    avg_answer_duration_ms: Annotated[int, Field(ge=0)]
    filler_count: Annotated[int, Field(ge=0)]
    interruptions_received: Annotated[int, Field(ge=0)]
    barge_ins: Annotated[int, Field(ge=0)]
    longest_monologue_sec: Annotated[float, Field(ge=0)]
    dead_air_count: Annotated[int, Field(ge=0)]
    wpm: Annotated[int, Field(ge=0)]


class TranscriptAnnotation(StrictSchema):
    finding_id: str
    severity: Severity
    label: str


class ReportTranscriptTurn(StrictSchema):
    turn_id: str
    sequence: Annotated[int, Field(ge=0)]
    role: Literal["officer", "user"]
    transcript: str
    start_ms: Annotated[int, Field(ge=0)]
    end_ms: Annotated[int, Field(ge=0)]
    interrupted: bool
    annotations: list[TranscriptAnnotation]


class JudgeMeta(StrictSchema):
    provider: str
    model: str
    model_registry_version: int | None
    prompt_key: str
    prompt_version: int
    rubric_key: str
    rubric_version: int
    attempts: Annotated[int, Field(ge=1)]
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]
    cost_microusd: Annotated[int, Field(ge=0)]
    latency_ms: Annotated[int, Field(ge=0)]


class ReportDocument(StrictSchema):
    schema_version: Literal["report.v1"] = "report.v1"
    session_id: str
    readiness_score: Annotated[int, Field(ge=0, le=100)]
    band: ReadinessBand
    verdict: ReportVerdict
    dimensions: Annotated[list[ReportDimension], Field(min_length=5, max_length=5)]
    traps: list[ReportTrap]
    key_moments: Annotated[list[ReportKeyMoment], Field(min_length=1)]
    delivery_metrics: DeliveryMetricsReport
    drill_recommendations: Annotated[list[DrillRecommendation], Field(min_length=1)]
    transcript: Annotated[list[ReportTranscriptTurn], Field(min_length=1)]
    audio_refs: dict[str, AudioReference]
    disclaimer: str
    judge_meta: JudgeMeta

    @model_validator(mode="after")
    def validate_final_report(self) -> ReportDocument:
        keys = [dimension.key for dimension in self.dimensions]
        if set(keys) != _DIMENSION_KEYS or len(set(keys)) != 5:
            raise ValueError("report must contain the five rubric dimensions exactly once")
        if self.readiness_score != readiness_score(
            [
                DimensionAssessment(
                    key=item.key,
                    score=item.score,
                    summary=item.summary,
                    findings=[
                        FindingAssessment(
                            severity=finding.severity,
                            text=finding.text,
                            refs=[
                                TranscriptReference(
                                    turn_id=ref.turn_id,
                                    start_ms=ref.start_ms,
                                    end_ms=ref.end_ms,
                                )
                                for ref in finding.refs
                            ],
                            model_answer=finding.model_answer,
                            drill_category=finding.drill_category,
                            corpus_grounding=[
                                CorpusGroundingAssessment(
                                    heuristic_id=grounding.heuristic_id,
                                    corroboration_tier=grounding.corroboration_tier,
                                    direction=grounding.direction,
                                )
                                for grounding in finding.corpus_grounding
                            ],
                        )
                        for finding in item.findings
                    ],
                )
                for item in self.dimensions
            ],
            weights={item.key: item.weight for item in self.dimensions},
        ):
            raise ValueError("report readiness score does not match weighted dimensions")
        if self.band != readiness_band(self.readiness_score):
            raise ValueError("report band does not match readiness score")
        for reference in _report_references(self):
            audio = self.audio_refs.get(reference.audio_ref_id)
            if audio is None or audio.turn_id != reference.turn_id:
                raise ValueError("report reference does not resolve to its audio reference")
        return self


@dataclass(frozen=True, slots=True)
class ReferenceTarget:
    turn_id: str
    start_ms: int
    end_ms: int
    playable: bool


def readiness_score(
    dimensions: Sequence[DimensionAssessment],
    *,
    weights: Mapping[DimensionKey, float] = DIMENSION_WEIGHTS,
) -> int:
    keyed = {dimension.key: dimension.score for dimension in dimensions}
    if set(keyed) != _DIMENSION_KEYS:
        raise ValueError("readiness score requires the five rubric dimensions")
    validated_weights = _validate_dimension_weights(weights)
    return max(
        0,
        min(
            100,
            round(sum(keyed[key] * weight for key, weight in validated_weights.items())),
        ),
    )


def rubric_dimension_weights(definition: Mapping[str, Any]) -> dict[DimensionKey, float]:
    raw_dimensions = definition.get("dimensions")
    if not isinstance(raw_dimensions, list):
        raise ValueError("rubric dimensions must be a list")
    weights: dict[DimensionKey, float] = {}
    for item in raw_dimensions:
        if not isinstance(item, Mapping):
            raise ValueError("rubric dimension entries must be objects")
        key = item.get("key")
        weight = item.get("weight")
        if key not in _DIMENSION_KEYS:
            raise ValueError("rubric contains an unknown dimension key")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ValueError("rubric dimension weights must be numeric")
        weights[key] = float(weight)
    return _validate_dimension_weights(weights)


def _validate_dimension_weights(
    weights: Mapping[DimensionKey, float],
) -> dict[DimensionKey, float]:
    if set(weights) != _DIMENSION_KEYS:
        raise ValueError("rubric weights require the five dimensions")
    validated: dict[DimensionKey, float] = {}
    for key in DIMENSION_WEIGHTS:
        value = weights[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError("rubric dimension weights must be positive")
        validated[key] = float(value)
    if not isclose(sum(validated.values()), 1.0, abs_tol=1e-9):
        raise ValueError("rubric dimension weights must sum to 1")
    return validated


def readiness_band(score: int) -> ReadinessBand:
    if not 0 <= score <= 100:
        raise ValueError("readiness score must be between 0 and 100")
    if score <= 39:
        return "not_ready"
    if score <= 64:
        return "borderline"
    if score <= 84:
        return "nearly_ready"
    return "interview_ready"


def corpus_grounding_language(
    corroboration_tier: CorpusCorroborationTier,
    direction: CorpusHeuristicDirection,
) -> str:
    frequency = "Widely reported" if corroboration_tier == "high" else "Occasionally reported"
    signal = "positive signal" if direction == "raises" else "refusal trigger"
    return f"{frequency} {signal}."


def spoken_sentence_count(value: str) -> int:
    """Return the exact sentence count enforced by judge/report schemas."""

    return len(_SENTENCE_END_RE.findall(" ".join(value.split())))


def corpus_grounding_match_map(
    payload: Mapping[str, Any],
) -> dict[
    str,
    tuple[
        CorpusCorroborationTier,
        CorpusHeuristicDirection,
        frozenset[str] | None,
    ],
]:
    """Validate supplied heuristic metadata and resolve canonical answer-turn matches."""

    raw_heuristics = payload.get("corpus_heuristics")
    if raw_heuristics is None:
        raw_heuristics = []
    if not isinstance(raw_heuristics, list):
        raise ValueError("judge corpus heuristics must be a list")

    allowed: dict[
        str,
        tuple[
            CorpusCorroborationTier,
            CorpusHeuristicDirection,
            frozenset[str] | None,
        ],
    ] = {}
    for item in raw_heuristics:
        if not isinstance(item, Mapping):
            raise ValueError("judge corpus heuristic entries must be objects")
        heuristic_id = item.get("heuristic_id")
        corroboration_tier = item.get("corroboration_tier")
        direction = item.get("direction")
        if (
            not isinstance(heuristic_id, str)
            or not heuristic_id
            or corroboration_tier not in {"high", "medium"}
            or direction not in {"raises", "lowers"}
        ):
            raise ValueError("judge corpus heuristic entry is invalid")
        if heuristic_id in allowed:
            raise ValueError("judge corpus heuristic IDs must be unique")
        matched_turn_ids = matching_answer_signal_turns(item, payload)
        allowed[heuristic_id] = (
            corroboration_tier,
            direction,
            None if matched_turn_ids is None else frozenset(matched_turn_ids),
        )
    return allowed


def validate_corpus_grounding(
    assessment: JudgeAssessment,
    payload: Mapping[str, Any],
) -> None:
    allowed = corpus_grounding_match_map(payload)

    cited_ids: set[str] = set()
    for dimension in assessment.dimensions:
        for finding in dimension.findings:
            if finding.severity == "audio_issue" and finding.corpus_grounding:
                raise ValueError("audio issue findings cannot cite corpus heuristics")
            for grounding in finding.corpus_grounding:
                if grounding.heuristic_id in cited_ids:
                    raise ValueError("corpus heuristic may be cited only once")
                expected = allowed.get(grounding.heuristic_id)
                if expected is None:
                    raise ValueError("finding cites an unavailable corpus heuristic")
                tier, direction, matched_turn_ids = expected
                if (tier, direction) != (
                    grounding.corroboration_tier,
                    grounding.direction,
                ):
                    raise ValueError("finding corpus grounding does not match the judge input")
                if matched_turn_ids is not None:
                    if not matched_turn_ids:
                        raise ValueError(
                            "finding cites a corpus heuristic without a matched answer signal"
                        )
                    finding_turn_ids = {reference.turn_id for reference in finding.refs}
                    if finding_turn_ids.isdisjoint(matched_turn_ids):
                        raise ValueError(
                            "finding corpus grounding is not attached to its matched answer signal"
                        )
                cited_ids.add(grounding.heuristic_id)

    required_ids = {
        heuristic_id
        for heuristic_id, (_, _, matched_turn_ids) in allowed.items()
        if matched_turn_ids
    }
    if not required_ids <= cited_ids:
        raise ValueError("matched answer signals require corpus grounding")


def assessment_references(assessment: JudgeAssessment) -> Iterable[TranscriptReference]:
    yield assessment.verdict.turning_point_ref
    for dimension in assessment.dimensions:
        for finding in dimension.findings:
            yield from finding.refs
    for trap in assessment.traps:
        yield from trap.refs
    for moment in assessment.key_moments:
        yield moment.ref


def _assessment_text(assessment: JudgeAssessment) -> Iterable[str]:
    yield assessment.verdict.officer_note
    for dimension in assessment.dimensions:
        yield dimension.summary
        for finding in dimension.findings:
            yield finding.text
            yield finding.model_answer
    for trap in assessment.traps:
        yield trap.detail
        yield trap.applicant_statement
        yield trap.case_file_statement
    for moment in assessment.key_moments:
        yield moment.text
    for recommendation in assessment.drill_recommendations:
        yield recommendation.reason


def _report_references(report: ReportDocument) -> Iterable[ReportReference]:
    yield report.verdict.turning_point_ref
    for dimension in report.dimensions:
        for finding in dimension.findings:
            yield from finding.refs
    for trap in report.traps:
        yield from trap.refs
    for moment in report.key_moments:
        yield moment.ref


def validate_playable_references(
    assessment: JudgeAssessment,
    targets: Mapping[str, ReferenceTarget],
) -> None:
    for reference in assessment_references(assessment):
        target = targets.get(reference.turn_id)
        if target is None:
            raise ValueError(f"report reference names an unknown turn: {reference.turn_id}")
        if reference.start_ms < target.start_ms or reference.end_ms > target.end_ms:
            raise ValueError(
                f"report reference for {reference.turn_id} is outside its persisted turn"
            )
        if not target.playable:
            raise ValueError(f"report reference is not playable: {reference.turn_id}")


def validate_model_answer_grounding(
    assessment: JudgeAssessment,
    case_file: object,
) -> None:
    if not _grounding_tokens(case_file):
        raise ValueError("case file has no usable grounding facts")
    for dimension in assessment.dimensions:
        for finding in dimension.findings:
            if finding.severity == "audio_issue":
                continue
            if not model_answer_is_grounded(finding.model_answer, case_file):
                raise ValueError(
                    f"model answer is not grounded in the supplied case file: {dimension.key}"
                )


def model_answer_is_grounded(model_answer: str, case_file: object) -> bool:
    return bool(_grounding_tokens(model_answer) & _grounding_tokens(case_file))


def _grounding_tokens(value: object) -> set[str]:
    tokens: set[str] = set()
    if isinstance(value, Mapping):
        for item in value.values():
            tokens.update(_grounding_tokens(item))
        return tokens
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        for item in value:
            tokens.update(_grounding_tokens(item))
        return tokens
    if isinstance(value, bool) or value is None:
        return tokens
    if not isinstance(value, str | int | float):
        return tokens
    for raw in _GROUNDING_TOKEN_RE.findall(str(value).casefold()):
        token = raw.strip("-'")
        if not token or token in _GENERIC_GROUNDING_WORDS:
            continue
        if token.isdigit() or len(token) >= 4:
            tokens.add(token)
    return tokens


def planned_trap_ids(plan: Mapping[str, Any]) -> tuple[str, ...]:
    traps = plan.get("traps")
    if not isinstance(traps, list | tuple):
        raise ValueError("interview plan traps are missing")
    trap_ids: list[str] = []
    for trap in traps:
        if not isinstance(trap, Mapping):
            raise ValueError("interview plan trap entries must be objects")
        trap_id = trap.get("id")
        if not isinstance(trap_id, str) or not trap_id.strip():
            raise ValueError("interview plan trap ID is missing")
        trap_ids.append(trap_id)
    if len(trap_ids) != len(set(trap_ids)):
        raise ValueError("interview plan trap IDs must be unique")
    return tuple(trap_ids)


def validate_trap_coverage(
    assessment: JudgeAssessment,
    expected_trap_ids: Sequence[str],
) -> None:
    expected = tuple(expected_trap_ids)
    if len(expected) != len(set(expected)) or any(not trap_id for trap_id in expected):
        raise ValueError("expected trap IDs must be unique and non-empty")
    observed = tuple(trap.id for trap in assessment.traps)
    if len(observed) != len(expected) or set(observed) != set(expected):
        raise ValueError("assessment must cover the interview plan trap IDs exactly")


def validate_ds160_trap_grounding(
    assessment: JudgeAssessment,
    interview_plan: object,
) -> None:
    """Require judge trap statements to preserve exact DS-160 values and receipts."""

    if interview_plan is None:
        return
    if not isinstance(interview_plan, Mapping):
        raise ValueError("interview plan must be an object")
    raw_traps = interview_plan.get("traps", [])
    if not isinstance(raw_traps, list | tuple):
        raise ValueError("interview plan traps are missing")
    assessments = {trap.id: trap for trap in assessment.traps}
    for raw_trap in raw_traps:
        if not isinstance(raw_trap, Mapping):
            raise ValueError("interview plan trap entries must be objects")
        raw_claims = raw_trap.get("claim_values", [])
        if not isinstance(raw_claims, list | tuple):
            raise ValueError("interview plan trap claim values are malformed")
        claims = [claim for claim in raw_claims if isinstance(claim, Mapping)]
        if not any(_is_ds160_trap_claim(claim) for claim in claims):
            continue
        trap_id = raw_trap.get("id")
        if not isinstance(trap_id, str) or trap_id not in assessments:
            raise ValueError("DS-160 trap assessment is missing")
        statement = assessments[trap_id].case_file_statement.casefold()
        distinct_receipts: dict[tuple[object, object, object], tuple[str, str]] = {}
        for claim in claims:
            display_value = claim.get("display_value")
            receipt_label = claim.get("receipt_label")
            if (
                not isinstance(display_value, str)
                or not display_value.strip()
                or not isinstance(receipt_label, str)
                or not receipt_label.strip()
            ):
                raise ValueError("DS-160 trap plan lacks exact value receipt grounding")
            semantic_key = (
                claim.get("normalized_amount"),
                claim.get("currency"),
                claim.get("normalized_value") or display_value.casefold(),
            )
            distinct_receipts.setdefault(
                semantic_key,
                (display_value.strip(), receipt_label.strip()),
            )
        if len(distinct_receipts) < 2:
            raise ValueError("DS-160 trap plan lacks distinct receipt values")
        for display_value, receipt_label in distinct_receipts.values():
            if (
                display_value.casefold() not in statement
                or receipt_label.casefold() not in statement
            ):
                raise ValueError(
                    "DS-160 trap assessment is not grounded in exact values and receipts"
                )


def _is_ds160_trap_claim(claim: Mapping[str, Any]) -> bool:
    source_kind = str(claim.get("source_kind") or "").casefold()
    source_context = str(claim.get("source_context") or "").casefold()
    field_key = str(claim.get("field_key") or "").casefold()
    provenance = str(claim.get("provenance") or "").casefold()
    return (
        source_kind.startswith("ds160_")
        or source_context.startswith("ds160:")
        or field_key.startswith("ds160.")
        or provenance.startswith("ds160_")
    )
