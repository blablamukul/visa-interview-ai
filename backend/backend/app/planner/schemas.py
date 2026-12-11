from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TrapClaimValue(_StrictModel):
    claim_id: str | None = Field(default=None, min_length=1, max_length=64)
    field_key: str | None = Field(default=None, min_length=1, max_length=160)
    entity_key: str | None = Field(default=None, min_length=1, max_length=160)
    provenance: str = Field(min_length=1, max_length=128)
    source_kind: str | None = Field(default=None, min_length=1, max_length=64)
    source_context: str | None = Field(default=None, min_length=1, max_length=128)
    receipt_label: str | None = Field(default=None, min_length=1, max_length=512)
    display_value: str = Field(min_length=1, max_length=500)
    normalized_value: str | None = Field(default=None, min_length=1, max_length=1_000)
    normalized_amount: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    confidence: float | None = Field(default=None, ge=0, le=1)
    document_id: str | None = Field(default=None, min_length=1, max_length=64)
    page: int | None = Field(default=None, ge=1)
    verbatim: str | None = Field(default=None, min_length=1, max_length=2_000)


class TrapArmingEvidence(_StrictModel):
    conflict_status: Literal["unresolved"]
    user_seen: Literal[True]
    semantic_values_differ: Literal[True]
    conflict_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    minimum_claim_confidence: float = Field(ge=0, le=1)
    confidence_threshold: float = Field(default=0.9, ge=0, le=1)
    claim_ids: tuple[str, ...] = Field(min_length=2, max_length=32)

    @model_validator(mode="after")
    def require_confident_claims(self) -> TrapArmingEvidence:
        if self.minimum_claim_confidence < self.confidence_threshold:
            raise ValueError("trap evidence does not meet the confidence threshold")
        if len(self.claim_ids) != len(set(self.claim_ids)):
            raise ValueError("trap evidence claim IDs must be unique")
        return self


class ConsistencyTrap(_StrictModel):
    id: str = Field(min_length=1, max_length=64)
    setup: str = Field(min_length=8, max_length=1_500)
    probe: str = Field(min_length=8, max_length=1_500)
    ground_truth: str = Field(min_length=8, max_length=3_000)
    checks: str = Field(min_length=8, max_length=1_000)
    claim_values: tuple[TrapClaimValue, ...] = Field(default=(), max_length=32)
    armed: bool = False
    arming_evidence: TrapArmingEvidence | None = None

    @field_validator("setup", "probe", "ground_truth", "checks")
    @classmethod
    def reject_unresolved_trap_placeholders(cls, value: str) -> str:
        if "{{" in value or "}}" in value:
            raise ValueError("trap text contains an unresolved case placeholder")
        return value

    @model_validator(mode="after")
    def validate_arming_contract(self) -> ConsistencyTrap:
        if self.armed != (self.arming_evidence is not None):
            raise ValueError("armed traps require arming evidence and inert traps must omit it")
        return self


class FollowUpBranch(_StrictModel):
    condition_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    question: str = Field(min_length=8, max_length=500)
    answer_signals: tuple[str, ...] = Field(default=(), max_length=12)
    exclude_signals: tuple[str, ...] = Field(default=(), max_length=12)
    source: Literal["question_bank", "corpus_observed", "planner"] = "question_bank"

    @field_validator("question")
    @classmethod
    def reject_unresolved_question_placeholders(cls, value: str) -> str:
        if "{{" in value or "}}" in value:
            raise ValueError("follow-up contains an unresolved case placeholder")
        return value

    @field_validator("answer_signals", "exclude_signals")
    @classmethod
    def require_unique_signals(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(
            dict.fromkeys(value.strip().casefold() for value in values if value.strip())
        )
        if len(normalized) != len(values):
            raise ValueError("follow-up signals must be non-empty and unique")
        return normalized

    @model_validator(mode="after")
    def require_answer_condition(self) -> FollowUpBranch:
        if not self.answer_signals:
            raise ValueError("answer-conditioned follow-ups require answer signals")
        return self


class ProbeArea(_StrictModel):
    area: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    risk_rationale: str = Field(min_length=8, max_length=500)
    questions: tuple[str, ...] = Field(min_length=1, max_length=4)
    follow_up_branches: tuple[FollowUpBranch, ...] = Field(min_length=1, max_length=2)
    wants: tuple[str, ...] = Field(min_length=1, max_length=6)
    bank_entry_ids: tuple[str, ...] = Field(min_length=1, max_length=4)

    @field_validator("questions", "wants", "bank_entry_ids")
    @classmethod
    def require_unique_values(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("planner lists must not contain duplicates")
        if any("{{" in value or "}}" in value for value in values):
            raise ValueError("probe area contains an unresolved case placeholder")
        return values

    @field_validator("follow_up_branches", mode="before")
    @classmethod
    def accept_legacy_follow_up_mapping(cls, values: Any) -> Any:
        if isinstance(values, Mapping):
            return tuple(
                {
                    "condition_id": str(condition),
                    "question": str(question),
                    "answer_signals": (str(condition).replace("_", " "),),
                    "exclude_signals": (),
                    "source": "question_bank",
                }
                for condition, question in values.items()
            )
        return values


class InterruptionPolicy(_StrictModel):
    patience_sec: int = Field(ge=5, le=30)
    style: str = Field(min_length=3, max_length=120)


class PersonaStrategy(_StrictModel):
    probe_weights: dict[str, float] = Field(min_length=4, max_length=24)
    follow_up_target: int = Field(ge=1, le=2)
    pacing: Literal["fast", "medium", "measured"]

    @field_validator("probe_weights")
    @classmethod
    def validate_probe_weights(cls, values: dict[str, float]) -> dict[str, float]:
        if any(not key or value <= 0 or value > 3 for key, value in values.items()):
            raise ValueError("persona probe weights must be positive and no greater than three")
        return values


def _default_persona_strategy() -> PersonaStrategy:
    return PersonaStrategy(
        probe_weights={
            "finances": 1.0,
            "sponsor": 1.0,
            "university_choice": 1.0,
            "academics": 1.0,
            "study_plans": 1.0,
            "post_study_intent": 1.0,
            "ties": 1.0,
            "prior_refusal": 1.0,
            "work": 1.0,
            "security_harm": 1.0,
        },
        follow_up_target=1,
        pacing="medium",
    )


class MatchedCorpusHeuristic(_StrictModel):
    id: str = Field(min_length=1, max_length=64)
    confidence_tier: Literal["high", "medium"]
    claim: str = Field(min_length=3, max_length=1000)
    direction: Literal["raises", "lowers"]
    topic: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    profile_conditions: dict[str, Any] = Field(default_factory=dict)
    trigger_summary: str = Field(min_length=1, max_length=500)
    answer_signals: tuple[str, ...] = Field(min_length=1, max_length=12)
    exclusions: tuple[str, ...] = Field(default=(), max_length=12)
    corroboration_count: int = Field(ge=0)


class InterviewPlan(_StrictModel):
    schema_version: Literal[1] = 1
    plan_id: str = Field(pattern=r"^plan_[a-f0-9]{24}$")
    case_file_id: str = Field(min_length=1, max_length=64)
    case_file_version: int = Field(ge=1)
    visa_type: str = Field(min_length=1, max_length=32)
    persona_id: str = Field(min_length=1, max_length=64)
    persona_strategy: PersonaStrategy = Field(default_factory=_default_persona_strategy)
    time_budget_sec: int = Field(default=240, ge=120, le=480)
    opening: str = Field(min_length=12, max_length=500)
    probe_areas: tuple[ProbeArea, ...] = Field(min_length=4, max_length=6)
    traps: tuple[ConsistencyTrap, ...] = Field(default=(), max_length=2)
    interruption_policy: InterruptionPolicy
    closing_behavior: str = Field(min_length=12, max_length=500)
    history_notes: str = Field(min_length=3, max_length=1000)
    exclusions: tuple[str, ...] = Field(default=(), max_length=1000)
    matched_corpus_heuristics: tuple[MatchedCorpusHeuristic, ...] = Field(
        default=(),
        max_length=24,
    )
    archetypes: tuple[str, ...] = Field(min_length=1, max_length=32)
    selected_bank_entry_ids: tuple[str, ...] = Field(min_length=4, max_length=24)

    @model_validator(mode="after")
    def validate_plan_identity_sets(self) -> InterviewPlan:
        areas = tuple(area.area for area in self.probe_areas)
        trap_ids = tuple(trap.id for trap in self.traps)
        if len(areas) != len(set(areas)):
            raise ValueError("probe areas must be unique")
        if len(trap_ids) != len(set(trap_ids)):
            raise ValueError("trap IDs must be unique")
        if len(self.selected_bank_entry_ids) != len(set(self.selected_bank_entry_ids)):
            raise ValueError("selected question-bank IDs must be unique")
        area_entry_ids = {entry_id for area in self.probe_areas for entry_id in area.bank_entry_ids}
        if area_entry_ids != set(self.selected_bank_entry_ids):
            raise ValueError("selected question-bank IDs must exactly match probe-area entries")
        if len(self.exclusions) != len({value.casefold() for value in self.exclusions}):
            raise ValueError("plan exclusions must be unique")
        return self


@dataclass(frozen=True, slots=True)
class SessionHistorySummary:
    weak_dimensions: tuple[str, ...] = ()
    questions_asked: tuple[str, ...] = ()
    surviving_traps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlannerRequest:
    case_file_id: str
    case_file_version: int
    visa_type: str
    persona_id: str
    persona_prompt_fragment: str
    patience_sec: int
    interruption_style: str
    case_data: Mapping[str, Any]
    question_bank: Sequence[Mapping[str, Any]]
    corpus_heuristics: Sequence[MatchedCorpusHeuristic] = ()
    org_id: str = ""
    user_id: str = ""
    reserved_session_id: str | None = None
    persona_version: int = 1
    conflicts: Sequence[Any] = ()
    exposed_conflict_fingerprints: Sequence[str] = ()
    session_history: Sequence[SessionHistorySummary] = ()
    time_budget_sec: int = 240
    session_kind: str = "interview"
    claim_ids: Sequence[str] = ()
    planner_model_role: str | None = None
    planner_model_version: int | None = None
    planner_model_snapshot: Mapping[str, Any] = field(default_factory=dict)
    planner_prompt_key: str | None = None
    planner_prompt_version: int | None = None
    planner_prompt_snapshot: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PlannerProviderRequest:
    schema: Mapping[str, Any]
    plan_id: str
    case_file_id: str
    case_file_version: int
    visa_type: str
    time_budget_sec: int
    case_context: Mapping[str, Any]
    archetypes: tuple[str, ...]
    matched_questions: tuple[Mapping[str, Any], ...]
    matched_corpus_heuristics: tuple[MatchedCorpusHeuristic, ...]
    persona_id: str
    persona_prompt_fragment: str
    persona_strategy: PersonaStrategy
    patience_sec: int
    interruption_style: str
    session_history: tuple[SessionHistorySummary, ...]


@dataclass(frozen=True, slots=True)
class PlannerProviderResult:
    """Structured planner response plus provider-reported token accounting."""

    output: Mapping[str, Any] | str
    input_tokens: int = 0
    output_tokens: int = 0

    def __post_init__(self) -> None:
        if self.input_tokens < 0 or self.output_tokens < 0:
            raise ValueError("planner token counts must be nonnegative")


class PlannerProviderInvocationError(RuntimeError):
    """Preserve usage metadata when a received provider response cannot be decoded."""

    def __init__(
        self,
        cause: Exception,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        output_sha256: str | None = None,
    ) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.input_tokens = max(0, input_tokens)
        self.output_tokens = max(0, output_tokens)
        self.output_sha256 = output_sha256


class PlannerProvider(Protocol):
    async def generate_plan(
        self,
        request: PlannerProviderRequest,
    ) -> Mapping[str, Any] | PlannerProviderResult: ...


@dataclass(frozen=True, slots=True)
class PlannerResult:
    plan: InterviewPlan
    source: Literal["provider", "rule_fallback"]
    provider_failure: str | None = None
