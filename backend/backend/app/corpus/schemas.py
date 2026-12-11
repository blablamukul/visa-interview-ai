from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

ConfidenceTier = Literal["high", "medium", "low"]
HeuristicDirection = Literal["raises", "lowers"]
PostType = Literal[
    "interview_experience",
    "tips",
    "question_compilation",
    "rejection_analysis",
    "officer_ama",
    "discussion",
]
ExtractionStatus = Literal["pending", "running", "succeeded", "failed", "skipped"]
CorpusOutcome = Literal["approved", "refused_214b", "refused_other", "ap"]
PipelineRunStatus = Literal["running", "complete", "failed"]
SourceKind = Literal[
    "officer_stated",
    "ama_expert",
    "commenter_diagnosis",
    "op_self_diagnosis",
]

_IDENTITY_KEYS = {
    "account_name",
    "display_name",
    "profile_img",
    "profile_image",
    "profile_url",
    "user_id",
}


def _contains_identity_key(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if (
                normalized == "author"
                or normalized.startswith("author_")
                or normalized.endswith("_author")
                or "username" in normalized
                or normalized in _IDENTITY_KEYS
            ):
                return True
            if _contains_identity_key(item):
                return True
        return False
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(_contains_identity_key(item) for item in value)
    return False


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class PageResponse(StrictSchema):
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)


class PipelineRunSummary(StrictSchema):
    id: str
    run_kind: str
    status: PipelineRunStatus
    counters: dict[str, Any]
    cost_microusd: int = Field(ge=0)
    started_at: datetime
    completed_at: datetime | None


class CorpusSummaryResponse(StrictSchema):
    post_count: int = Field(ge=0)
    extracted_post_count: int = Field(ge=0)
    raw_question_count: int = Field(ge=0)
    question_count: int = Field(ge=0)
    active_question_count: int = Field(ge=0)
    heuristic_count: int = Field(ge=0)
    active_heuristic_count: int = Field(ge=0)
    medium_high_heuristic_count: int = Field(ge=0)
    killed_heuristic_count: int = Field(ge=0)
    tip_count: int = Field(ge=0)
    outcome_count: int = Field(ge=0)
    latest_pipeline_run: PipelineRunSummary | None


class CorpusPostResponse(StrictSchema):
    id: str
    source_platform: str
    source_id: str
    source_url: HttpUrl
    subreddit: str | None
    title: str
    sanitized_text: str
    top_comments: list[dict[str, Any]]
    post_type: PostType
    relevance_score: float = Field(ge=0, le=1)
    score: int = Field(ge=0)
    comment_count: int = Field(ge=0)
    source_created_at: datetime
    harvest_date: date
    last_harvested_at: datetime
    pii_scrub_version: str
    source_metadata: dict[str, Any]
    extraction_status: ExtractionStatus
    extraction_attempts: int = Field(ge=0)
    extracted_at: datetime | None

    @field_validator("top_comments", "source_metadata")
    @classmethod
    def reject_identity_metadata(cls, value: object) -> object:
        if _contains_identity_key(value):
            raise ValueError("Reddit identity metadata must not enter corpus responses")
        return value


class CorpusPostPage(PageResponse):
    items: list[CorpusPostResponse]


class QuestionEvidenceResponse(StrictSchema):
    id: str
    source_post_id: str
    source_url: HttpUrl
    evidence_quote: str
    post_date: date
    consulate: str | None
    typical_position: Literal["opener", "mid", "closer"]


class CorpusQuestionResponse(StrictSchema):
    id: str
    visa_type: str
    version: int = Field(ge=1)
    canonical_question: str
    topic: str
    phrasing_variants: list[str]
    frequency_count: int = Field(ge=0)
    source_post_count: int = Field(ge=0)
    weighted_frequency: float = Field(ge=0)
    position_distribution: dict[str, Any]
    followup_distribution: dict[str, Any]
    era_distribution: dict[str, Any]
    active: bool
    question_bank_entry_id: str | None
    question_bank_version: int | None
    created_at: datetime
    updated_at: datetime
    evidence_count: int = Field(ge=0)
    evidence: list[QuestionEvidenceResponse]


class CorpusQuestionPage(PageResponse):
    items: list[CorpusQuestionResponse]


class HeuristicEvidenceResponse(StrictSchema):
    id: str
    source_post_id: str
    source_url: HttpUrl
    source_kind: SourceKind
    evidence_quotes: list[str]
    post_outcome: CorpusOutcome | None
    post_date: date
    direction: HeuristicDirection
    topic: str
    profile_conditions: dict[str, Any]
    trigger_pattern: dict[str, Any]


class CorpusHeuristicResponse(StrictSchema):
    id: str
    claim: str
    direction: HeuristicDirection
    topic: str
    profile_conditions: dict[str, Any]
    trigger_pattern: dict[str, Any]
    corroboration_count: int = Field(ge=0)
    source_post_count: int = Field(ge=0)
    direction_consistency: float = Field(ge=0, le=1)
    source_kind_counts: dict[str, Any]
    era_distribution: dict[str, Any]
    automated_confidence_tier: ConfidenceTier
    manual_tier_override: ConfidenceTier | None
    confidence_tier: ConfidenceTier
    killed: bool
    kill_reason: str | None
    curated_by_user_id: str | None
    curated_at: datetime | None
    created_at: datetime
    updated_at: datetime
    evidence_count: int = Field(ge=0)
    evidence: list[HeuristicEvidenceResponse]


class CorpusHeuristicPage(PageResponse):
    items: list[CorpusHeuristicResponse]


class CorpusTipResponse(StrictSchema):
    id: str
    source_post_id: str
    source_url: HttpUrl
    advice: str
    topic: str
    applies_to_profile: dict[str, Any]
    quality_signals: dict[str, Any]
    evidence_quotes: list[str]
    post_date: date
    created_at: datetime


class CorpusTipPage(PageResponse):
    items: list[CorpusTipResponse]


class CorpusOutcomeResponse(StrictSchema):
    id: str
    source_post_id: str
    source_url: HttpUrl
    evidence_quote: str
    profile_sketch: dict[str, Any]
    consulate: str | None
    interview_month: date | None
    outcome: CorpusOutcome
    refusal_reason_stated: str | None
    security_questions_present: bool
    duration_hint: str | None
    post_date: date
    created_at: datetime


class CorpusOutcomePage(PageResponse):
    items: list[CorpusOutcomeResponse]


class HeuristicTierUpdateRequest(StrictSchema):
    confidence_tier: ConfidenceTier


class HeuristicKillRequest(StrictSchema):
    killed: bool
    reason: str = Field(min_length=3, max_length=1000)


class QuestionActivationRequest(StrictSchema):
    active: bool


__all__ = [
    "ConfidenceTier",
    "CorpusHeuristicPage",
    "CorpusHeuristicResponse",
    "CorpusOutcome",
    "CorpusOutcomePage",
    "CorpusOutcomeResponse",
    "CorpusPostPage",
    "CorpusPostResponse",
    "CorpusQuestionPage",
    "CorpusQuestionResponse",
    "CorpusSummaryResponse",
    "CorpusTipPage",
    "CorpusTipResponse",
    "ExtractionStatus",
    "HeuristicDirection",
    "HeuristicEvidenceResponse",
    "HeuristicKillRequest",
    "HeuristicTierUpdateRequest",
    "PipelineRunSummary",
    "PostType",
    "QuestionActivationRequest",
    "QuestionEvidenceResponse",
]
