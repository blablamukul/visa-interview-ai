"""Strict structured-output schemas for the M3.5 corpus extraction pass."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

CORPUS_EXTRACTION_SCHEMA_VERSION = "corpus-extraction.v2"

Topic = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")]
ShortText = Annotated[str, Field(min_length=1, max_length=500)]
EvidenceQuote = Annotated[str, Field(min_length=3, max_length=1_200)]

_INVALID_QUOTES = {
    "-",
    "n/a",
    "na",
    "none",
    "not available",
    "not provided",
    "unknown",
}
_SPACE_RE = re.compile(r"\s+")


class StrictCorpusModel(BaseModel):
    """Forbid silent schema drift in model output and pipeline inputs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SourcePlatform(StrEnum):
    REDDIT = "reddit"
    YOUTUBE = "youtube"


class PostType(StrEnum):
    INTERVIEW_EXPERIENCE = "interview_experience"
    TIPS = "tips"
    QUESTION_COMPILATION = "question_compilation"
    REJECTION_ANALYSIS = "rejection_analysis"
    OFFICER_AMA = "officer_ama"
    DISCUSSION = "discussion"


class PrimaryVisaClass(StrEnum):
    """Strict scope classification for the corpus's primary applicant/interview."""

    F1 = "F1"
    OTHER = "other"
    UNCLEAR = "unclear"


class TypicalPosition(StrEnum):
    OPENER = "opener"
    MID = "mid"
    CLOSER = "closer"


class HeuristicDirection(StrEnum):
    RAISES = "raises"
    LOWERS = "lowers"


class HeuristicSourceKind(StrEnum):
    OFFICER_STATED = "officer_stated"
    AMA_EXPERT = "ama_expert"
    COMMENTER_DIAGNOSIS = "commenter_diagnosis"
    OP_SELF_DIAGNOSIS = "op_self_diagnosis"


class InterviewOutcome(StrEnum):
    APPROVED = "approved"
    REFUSED_214B = "refused_214b"
    REFUSED_OTHER = "refused_other"
    ADMINISTRATIVE_PROCESSING = "ap"


class DegreeLevel(StrEnum):
    ASSOCIATE = "associate"
    BACHELORS = "bachelors"
    MASTERS = "masters"
    MBA = "mba"
    DOCTORATE = "doctorate"
    CERTIFICATE = "certificate"
    OTHER = "other"


class WorkExperienceBand(StrEnum):
    NONE = "none"
    UNDER_2_YEARS = "under_2_years"
    YEARS_2_TO_5 = "2_to_5_years"
    YEARS_5_TO_9 = "5_to_9_years"
    YEARS_10_PLUS = "10_plus_years"


class FundingType(StrEnum):
    SELF = "self"
    FAMILY = "family"
    EDUCATION_LOAN = "education_loan"
    SCHOLARSHIP = "scholarship"
    ASSISTANTSHIP = "assistantship"
    EMPLOYER = "employer"
    MIXED = "mixed"
    OTHER = "other"


class SecurityQuestionKind(StrEnum):
    HARM_OR_THREAT = "harm_or_threat"
    WEAPONS_OR_EXPLOSIVES = "weapons_or_explosives"
    TERRORISM_OR_EXTREMISM = "terrorism_or_extremism"
    CRIMINAL_HISTORY = "criminal_history"
    IMMIGRATION_OR_VISA_VIOLATION = "immigration_or_visa_violation"
    OTHER_SECURITY_SCREENING = "other_security_screening"


def _validated_source_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("source_url must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("source_url must not contain credentials")
    return value


def _validated_optional_source_url(value: str | None) -> str | None:
    return _validated_source_url(value) if value is not None else None


def _validated_quote(value: str) -> str:
    quote = _SPACE_RE.sub(" ", value).strip()
    if quote.casefold() in _INVALID_QUOTES:
        raise ValueError("evidence quote must contain source text")
    return quote


def _deduplicated_strings(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw_value in values:
        value = _SPACE_RE.sub(" ", raw_value).strip()
        if not value:
            raise ValueError("list entries must not be empty")
        key = unicodedata.normalize("NFKC", value).casefold()
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


class CorpusSourceComment(StrictCorpusModel):
    source_id: str = Field(min_length=1, max_length=128)
    parent_id: str | None = Field(default=None, max_length=128)
    body: str = Field(min_length=1, max_length=20_000)
    score: int = Field(default=0, ge=0)
    is_submitter: bool = Field(default=False, strict=True)
    source_created_at: datetime | None = None


class CorpusSourcePost(StrictCorpusModel):
    """Author-free record emitted by ``filtering.normalize_post``."""

    id: str = Field(min_length=1, max_length=64)
    source_platform: SourcePlatform
    source_id: str = Field(min_length=1, max_length=128)
    source_url: str = Field(min_length=8, max_length=2_048)
    subreddit: str | None = Field(default=None, max_length=128)
    title: str = Field(min_length=1, max_length=2_000)
    sanitized_text: str = Field(default="", max_length=100_000)
    top_comments: list[CorpusSourceComment] = Field(default_factory=list, max_length=100)
    post_type: PostType
    relevance_score: float = Field(ge=0, le=1)
    score: int = Field(default=0, ge=0)
    comment_count: int = Field(default=0, ge=0)
    source_created_at: datetime
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    pii_scrub_version: str = Field(min_length=1, max_length=32)
    source_metadata: dict[str, object] = Field(default_factory=dict)

    _source_url_validator = field_validator("source_url")(_validated_source_url)

    @property
    def post_date(self) -> date:
        return self.source_created_at.date()

    def source_text(self) -> str:
        return "\n".join(
            (
                self.title,
                self.sanitized_text,
                *(comment.body for comment in self.top_comments),
            )
        )

    def model_payload(self) -> dict[str, object]:
        """Return only the author-free fields the model needs."""

        return {
            "source_post_id": self.id,
            "source_platform": self.source_platform.value,
            "source_url": self.source_url,
            "post_date": self.post_date.isoformat(),
            "filter_post_type": self.post_type.value,
            "subreddit": self.subreddit,
            "title": self.title,
            "post_text": self.sanitized_text,
            "post_score": self.score,
            "comments": [
                {
                    "comment_ref": f"comment_{index}",
                    "body": comment.body,
                    "score": comment.score,
                    "is_submitter": comment.is_submitter,
                }
                for index, comment in enumerate(self.top_comments)
            ],
        }


class ProfileConditions(StrictCorpusModel):
    """Structured applicability constraints for heuristics and advice."""

    degree_levels: list[DegreeLevel] = Field(default_factory=list, max_length=8)
    work_experience_bands: list[WorkExperienceBand] = Field(default_factory=list, max_length=5)
    funding_types: list[FundingType] = Field(default_factory=list, max_length=8)
    program_fields: list[str] = Field(default_factory=list, max_length=12)
    home_countries: list[str] = Field(default_factory=list, max_length=12)
    prior_refusal: bool | None = None
    career_change: bool | None = None
    academic_gap: bool | None = None

    @field_validator("degree_levels", "work_experience_bands", "funding_types")
    @classmethod
    def deduplicate_enums(cls, values: list[StrEnum]) -> list[StrEnum]:
        return list(dict.fromkeys(values))

    @field_validator("program_fields", "home_countries")
    @classmethod
    def normalize_string_lists(cls, values: list[str]) -> list[str]:
        return _deduplicated_strings(values)


class TriggerPattern(StrictCorpusModel):
    """What must be present in an answer before a heuristic is applicable."""

    summary: ShortText
    answer_signals: list[str] = Field(min_length=1, max_length=12)
    exclusions: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("answer_signals", "exclusions")
    @classmethod
    def normalize_signals(cls, values: list[str]) -> list[str]:
        return _deduplicated_strings(values)


class TipQualitySignals(StrictCorpusModel):
    post_score: int = Field(default=0, ge=0)
    comment_score: int | None = Field(default=None, ge=0)
    author_credibility_markers: list[str] = Field(default_factory=list, max_length=8)
    community_agreement_signals: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("author_credibility_markers", "community_agreement_signals")
    @classmethod
    def normalize_markers(cls, values: list[str]) -> list[str]:
        return _deduplicated_strings(values)


class ApplicantProfileSketch(StrictCorpusModel):
    degree_level: DegreeLevel | None = None
    program_field: str | None = Field(default=None, max_length=160)
    university: str | None = Field(default=None, max_length=200)
    work_experience_years: float | None = Field(default=None, ge=0, le=60)
    work_experience_band: WorkExperienceBand | None = None
    funding_types: list[FundingType] = Field(default_factory=list, max_length=8)
    prior_refusals: int | None = Field(default=None, ge=0, le=20)
    home_country: str | None = Field(default=None, max_length=100)
    career_plan: str | None = Field(default=None, max_length=500)

    @field_validator("funding_types")
    @classmethod
    def deduplicate_funding(cls, values: list[FundingType]) -> list[FundingType]:
        return list(dict.fromkeys(values))


class PostClassification(StrictCorpusModel):
    source_url: str | None = Field(default=None, min_length=8, max_length=2_048)
    post_date: date | None = None
    primary_visa_class: PrimaryVisaClass
    post_type: PostType
    usable: bool = Field(strict=True)
    experience_bearing: bool = Field(strict=True)
    confidence: float = Field(ge=0, le=1, strict=True)
    rationale: str = Field(min_length=1, max_length=500)
    evidence_quote: EvidenceQuote

    _source_url_validator = field_validator("source_url")(_validated_optional_source_url)
    _quote_validator = field_validator("evidence_quote")(_validated_quote)


class ExtractedQuestion(StrictCorpusModel):
    question_ref: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    canonical_question: str = Field(min_length=3, max_length=500)
    phrasing_variants: list[str] = Field(min_length=1, max_length=20)
    topic: Topic
    typical_position: TypicalPosition
    sequence_index: int = Field(ge=0, strict=True)
    followup_of: str | None = Field(default=None, max_length=128)
    consulate: str | None = Field(default=None, max_length=128)
    is_security_question: bool = Field(default=False, strict=True)
    security_question_kind: SecurityQuestionKind | None = None
    post_date: date | None = None
    source_url: str | None = Field(default=None, min_length=8, max_length=2_048)
    evidence_quote: EvidenceQuote

    _source_url_validator = field_validator("source_url")(_validated_optional_source_url)
    _quote_validator = field_validator("evidence_quote")(_validated_quote)

    @field_validator("phrasing_variants")
    @classmethod
    def normalize_variants(cls, values: list[str]) -> list[str]:
        return _deduplicated_strings(values)

    @model_validator(mode="after")
    def validate_security_and_followup(self) -> ExtractedQuestion:
        if self.followup_of == self.question_ref:
            raise PydanticCustomError(
                "question_self_followup",
                "a question cannot follow up on itself",
            )
        if self.is_security_question != (self.security_question_kind is not None):
            raise PydanticCustomError(
                "security_flag_mismatch",
                "security_question_kind must be present exactly when is_security_question is true",
            )
        return self


class ExtractedHeuristic(StrictCorpusModel):
    claim: str = Field(min_length=3, max_length=1_000)
    direction: HeuristicDirection
    topic: Topic
    profile_conditions: ProfileConditions
    trigger_pattern: TriggerPattern
    source_kind: HeuristicSourceKind
    evidence_quotes: list[EvidenceQuote] = Field(min_length=1, max_length=5)
    post_outcome: InterviewOutcome | None = None
    post_date: date | None = None
    source_url: str | None = Field(default=None, min_length=8, max_length=2_048)

    _source_url_validator = field_validator("source_url")(_validated_optional_source_url)

    @field_validator("evidence_quotes")
    @classmethod
    def normalize_quotes(cls, values: list[str]) -> list[str]:
        return _deduplicated_strings([_validated_quote(value) for value in values])


class ExtractedTip(StrictCorpusModel):
    advice: str = Field(min_length=3, max_length=1_000)
    topic: Topic
    applies_to_profile: ProfileConditions
    quality_signals: TipQualitySignals
    evidence_quotes: list[EvidenceQuote] = Field(min_length=1, max_length=5)
    post_date: date | None = None
    source_url: str | None = Field(default=None, min_length=8, max_length=2_048)

    _source_url_validator = field_validator("source_url")(_validated_optional_source_url)

    @field_validator("evidence_quotes")
    @classmethod
    def normalize_quotes(cls, values: list[str]) -> list[str]:
        return _deduplicated_strings([_validated_quote(value) for value in values])


class ExtractedOutcome(StrictCorpusModel):
    profile_sketch: ApplicantProfileSketch
    consulate: str | None = Field(default=None, max_length=128)
    interview_month: date | None = None
    outcome: InterviewOutcome
    refusal_reason_stated: str | None = Field(default=None, max_length=1_000)
    security_questions_present: bool
    duration_hint: str | None = Field(default=None, max_length=128)
    post_date: date | None = None
    source_url: str | None = Field(default=None, min_length=8, max_length=2_048)
    evidence_quote: EvidenceQuote

    _source_url_validator = field_validator("source_url")(_validated_optional_source_url)
    _quote_validator = field_validator("evidence_quote")(_validated_quote)

    @field_validator("interview_month")
    @classmethod
    def month_must_be_first_day(cls, value: date | None) -> date | None:
        if value is not None and value.day != 1:
            raise PydanticCustomError(
                "interview_month_not_first_day",
                "interview_month must use the first day of the month",
            )
        return value

    @model_validator(mode="after")
    def validate_refusal_reason(self) -> ExtractedOutcome:
        if self.outcome is InterviewOutcome.APPROVED and self.refusal_reason_stated is not None:
            raise PydanticCustomError(
                "approved_with_refusal_reason",
                "approved outcomes cannot have a stated refusal reason",
            )
        return self


class CorpusExtractionEnvelope(StrictCorpusModel):
    schema_version: Literal[CORPUS_EXTRACTION_SCHEMA_VERSION]
    classification: PostClassification
    questions: list[ExtractedQuestion] = Field(default_factory=list, max_length=100)
    heuristics: list[ExtractedHeuristic] = Field(default_factory=list, max_length=50)
    tips: list[ExtractedTip] = Field(default_factory=list, max_length=50)
    outcome: ExtractedOutcome | None = None

    @model_validator(mode="after")
    def validate_artifact_relationships(self) -> CorpusExtractionEnvelope:
        has_artifacts = bool(
            self.questions or self.heuristics or self.tips or self.outcome is not None
        )
        if self.classification.primary_visa_class is not PrimaryVisaClass.F1 and (
            self.classification.usable or self.classification.experience_bearing or has_artifacts
        ):
            raise PydanticCustomError(
                "non_f1_must_be_inert",
                "non-F1 and unclear classifications must be inert",
            )
        if self.classification.usable and not has_artifacts:
            raise PydanticCustomError(
                "usable_requires_artifact",
                "a usable post must contain at least one grounded artifact",
            )
        if self.classification.experience_bearing and not self.classification.usable:
            raise PydanticCustomError(
                "experience_requires_usable",
                "an experience-bearing post must be usable",
            )
        if (
            self.questions or self.heuristics or self.tips or self.outcome is not None
        ) and not self.classification.usable:
            raise PydanticCustomError(
                "artifacts_require_usable",
                "a post with extracted artifacts must be usable",
            )
        if self.outcome is not None and not self.classification.experience_bearing:
            raise PydanticCustomError(
                "outcome_requires_experience",
                "an extracted outcome requires an experience-bearing post",
            )
        if self.classification.experience_bearing and not (
            self.questions or self.outcome is not None
        ):
            raise PydanticCustomError(
                "experience_requires_interview_artifact",
                "an experience-bearing post requires a question or outcome",
            )

        question_refs: dict[str, ExtractedQuestion] = {}
        sequence_indexes: set[int] = set()
        for question in self.questions:
            if question.question_ref in question_refs:
                raise PydanticCustomError(
                    "duplicate_question_ref",
                    "question_ref values must be unique",
                )
            if question.sequence_index in sequence_indexes:
                raise PydanticCustomError(
                    "duplicate_question_sequence",
                    "question sequence_index values must be unique",
                )
            question_refs[question.question_ref] = question
            sequence_indexes.add(question.sequence_index)

        if sequence_indexes != set(range(len(self.questions))):
            raise PydanticCustomError(
                "question_sequence_not_contiguous",
                "question sequence_index values must start at zero and be contiguous",
            )

        for question in self.questions:
            if question.followup_of is None:
                continue
            parent = question_refs.get(question.followup_of)
            if parent is None:
                raise PydanticCustomError(
                    "followup_reference_missing",
                    "followup_of must reference a question in the same extraction",
                )
            if parent.sequence_index >= question.sequence_index:
                raise PydanticCustomError(
                    "followup_not_earlier",
                    "followup_of must reference an earlier question",
                )

        expected_url = self.classification.source_url
        expected_date = self.classification.post_date
        artifacts: list[
            ExtractedQuestion | ExtractedHeuristic | ExtractedTip | ExtractedOutcome
        ] = [
            *self.questions,
            *self.heuristics,
            *self.tips,
        ]
        if self.outcome is not None:
            artifacts.append(self.outcome)
        for artifact in artifacts:
            if (
                expected_url is not None
                and artifact.source_url is not None
                and artifact.source_url != expected_url
            ) or (
                expected_date is not None
                and artifact.post_date is not None
                and artifact.post_date != expected_date
            ):
                raise PydanticCustomError(
                    "artifact_provenance_conflict",
                    "all supplied artifact provenance must match the classification",
                )
        return self

    def artifact_counts(self) -> dict[str, int]:
        return {
            "questions": len(self.questions),
            "heuristics": len(self.heuristics),
            "tips": len(self.tips),
            "outcomes": int(self.outcome is not None),
        }


_RETURN_HARM_OR_PERSECUTION_PATTERN = re.compile(
    r"\b(?:fear|afraid|compelled|threatened|unsafe)\b.{0,60}"
    r"\b(?:return(?:ing)?|go(?:ing)?\s+back)\b|"
    r"\b(?:return(?:ing)?|go(?:ing)?\s+back)\b.{0,60}"
    r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|threat(?:en(?:ed|ing)?)?|"
    r"unsafe|danger)\b|"
    r"\b(?:will|would|could|might|do\s+you\s+think)\b.{0,60}"
    r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|threat(?:en(?:ed|ing)?)?|"
    r"unsafe|danger)\b.{0,60}\b(?:if|when)\b.{0,30}"
    r"\b(?:return|go\s+back)\b",
    re.IGNORECASE,
)
_PAST_HARM_OR_PERSECUTION_PATTERN = re.compile(
    r"\b(?:have|had|did|are|were)\s+you\b.{0,60}"
    r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|threat(?:en(?:ed|ing)?)?|"
    r"persecut(?:ed|ion)|discriminat(?:ed|ion))\b|"
    r"\b(?:face|faced|facing|experience|experienced)\b.{0,40}"
    r"\b(?:harm|threat|mistreatment|persecution|discrimination)\b|"
    r"\bdo\s+you\s+(?:feel\s+)?threatened\b|"
    r"\bany\s+(?:type\s+of\s+)?(?:harm|threat|mistreatment|persecution|"
    r"discrimination)\b",
    re.IGNORECASE,
)

_SECURITY_PATTERNS: tuple[tuple[SecurityQuestionKind, re.Pattern[str]], ...] = (
    (
        SecurityQuestionKind.WEAPONS_OR_EXPLOSIVES,
        re.compile(
            r"\b(?:weapon|firearm|gun|bomb|explosive|ammunition)s?\b|"
            r"\b(?:make|build|assemble).{0,40}(?:bomb|explosive|weapon)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SecurityQuestionKind.TERRORISM_OR_EXTREMISM,
        re.compile(r"\b(?:terroris(?:m|t)|extremis(?:m|t)|militant)\b", re.IGNORECASE),
    ),
    (
        SecurityQuestionKind.CRIMINAL_HISTORY,
        re.compile(
            r"\b(?:arrested|convicted|criminal\s+(?:record|history)|committed\s+a\s+crime)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SecurityQuestionKind.HARM_OR_THREAT,
        re.compile(
            r"\b(?:harm|hurt|attack|kill|threaten|danger(?:ous)?)\b.{0,50}"
            r"\b(?:anyone|someone|people|person|united\s+states|u\.?s\.?)\b|"
            r"\b(?:intend|plan|want).{0,40}(?:harm|hurt|attack|kill|threaten)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SecurityQuestionKind.IMMIGRATION_OR_VISA_VIOLATION,
        re.compile(
            r"\b(?:overstay|deport(?:ed|ation)|immigration\s+violation|visa\s+violation|"
            r"entered\s+illegally)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SecurityQuestionKind.OTHER_SECURITY_SCREENING,
        re.compile(r"\bsecurity(?:/harm|\s+screening)?\s+questions?\b", re.IGNORECASE),
    ),
)


def detect_security_question_kind(text: str) -> SecurityQuestionKind | None:
    """Conservatively identify explicit harm/security-screening language."""

    normalized = unicodedata.normalize("NFKC", text)
    if _PAST_HARM_OR_PERSECUTION_PATTERN.search(
        normalized
    ) or _RETURN_HARM_OR_PERSECUTION_PATTERN.search(normalized):
        return SecurityQuestionKind.HARM_OR_THREAT
    for kind, pattern in _SECURITY_PATTERNS:
        if pattern.search(normalized):
            return kind
    return None


def detect_security_question_kinds(text: str) -> frozenset[str]:
    """Classify evidence-level screening intents without changing the extraction schema."""

    normalized = unicodedata.normalize("NFKC", text)
    kinds: set[str] = set()
    if _PAST_HARM_OR_PERSECUTION_PATTERN.search(normalized):
        kinds.add("past_harm_or_persecution")
    if _RETURN_HARM_OR_PERSECUTION_PATTERN.search(normalized):
        kinds.add("return_harm_or_persecution")
    for kind, pattern in _SECURITY_PATTERNS:
        if pattern.search(normalized):
            kinds.add(kind.value)
    return frozenset(kinds)
