from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base
from backend.app.models.base import new_id, utcnow

JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")
EMPTY_JSON = text("'{}'::jsonb")
EMPTY_ARRAY = text("'[]'::jsonb")


class CorpusPipelineRun(Base):
    __tablename__ = "corpus_pipeline_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'complete', 'failed')",
            name="ck_corpus_pipeline_runs_status",
        ),
        CheckConstraint("cost_microusd >= 0", name="ck_corpus_pipeline_runs_cost_nonnegative"),
        Index("ix_corpus_pipeline_runs_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    run_kind: Mapped[str] = mapped_column(String(32), default="refresh", server_default="refresh")
    status: Mapped[str] = mapped_column(String(32), default="running", server_default="running")
    source_config: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    counters: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    cost_microusd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    git_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CorpusPost(Base):
    __tablename__ = "corpus_posts"
    __table_args__ = (
        UniqueConstraint(
            "source_platform",
            "source_id",
            name="uq_corpus_posts_source",
        ),
        UniqueConstraint("source_url", name="uq_corpus_posts_source_url"),
        CheckConstraint(
            "post_type IN ('interview_experience', 'tips', 'question_compilation', "
            "'rejection_analysis', 'officer_ama', 'discussion')",
            name="ck_corpus_posts_post_type",
        ),
        CheckConstraint(
            "extraction_status IN ('pending', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_corpus_posts_extraction_status",
        ),
        CheckConstraint(
            "relevance_score >= 0 AND relevance_score <= 1",
            name="ck_corpus_posts_relevance_score",
        ),
        CheckConstraint(
            "comment_count >= 0",
            name="ck_corpus_posts_comment_count_nonnegative",
        ),
        CheckConstraint(
            "char_length(content_sha256) = 64",
            name="ck_corpus_posts_content_sha256_length",
        ),
        Index("ix_corpus_posts_type_created", "post_type", "source_created_at"),
        Index("ix_corpus_posts_subreddit_created", "subreddit", "source_created_at"),
        Index("ix_corpus_posts_extraction_status", "extraction_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_platform: Mapped[str] = mapped_column(
        String(32),
        default="reddit",
        server_default="reddit",
    )
    source_id: Mapped[str] = mapped_column(String(64))
    source_url: Mapped[str] = mapped_column(String(2048))
    subreddit: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str] = mapped_column(Text)
    sanitized_text: Mapped[str] = mapped_column(Text)
    top_comments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    post_type: Mapped[str] = mapped_column(String(32))
    relevance_score: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    score: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    comment_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    harvest_date: Mapped[date] = mapped_column(
        Date,
        default=date.today,
        server_default=func.current_date(),
    )
    last_harvested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    content_sha256: Mapped[str] = mapped_column(String(64))
    pii_scrub_version: Mapped[str] = mapped_column(String(32))
    source_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    extraction_status: Mapped[str] = mapped_column(
        String(32),
        default="pending",
        server_default="pending",
    )
    extraction_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CorpusExtractionRun(Base):
    __tablename__ = "corpus_extraction_runs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_corpus_extraction_runs_idempotency"),
        UniqueConstraint("ai_invocation_id", name="uq_corpus_extraction_runs_ai_invocation"),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')",
            name="ck_corpus_extraction_runs_status",
        ),
        CheckConstraint("attempt > 0", name="ck_corpus_extraction_runs_attempt_positive"),
        Index("ix_corpus_extraction_runs_post_created", "post_id", "created_at"),
        Index("ix_corpus_extraction_runs_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    pipeline_run_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_pipeline_runs.id", ondelete="CASCADE"),
        index=True,
    )
    post_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_posts.id", ondelete="CASCADE"),
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(32), default="running", server_default="running")
    provider: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(255))
    prompt_version: Mapped[str] = mapped_column(String(64))
    input_sha256: Mapped[str] = mapped_column(String(64))
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ai_invocation_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_invocations.id", ondelete="SET NULL"),
        nullable=True,
    )
    artifact_counts: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CorpusQuestionArchetype(Base):
    __tablename__ = "corpus_question_archetypes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["question_bank_entry_id", "question_bank_version"],
            ["question_bank_entries.id", "question_bank_entries.version"],
            name="fk_corpus_question_archetypes_bank_entry",
            ondelete="SET NULL",
        ),
        CheckConstraint("version > 0", name="ck_corpus_question_archetypes_version_positive"),
        CheckConstraint(
            "frequency_count >= 0",
            name="ck_corpus_question_archetypes_frequency_nonnegative",
        ),
        CheckConstraint(
            "source_post_count >= 0",
            name="ck_corpus_question_archetypes_source_count_nonnegative",
        ),
        CheckConstraint(
            "weighted_frequency >= 0",
            name="ck_corpus_question_archetypes_weight_nonnegative",
        ),
        Index("ix_corpus_question_archetypes_topic_active", "topic", "active"),
        Index(
            "ix_corpus_question_archetypes_weight",
            "weighted_frequency",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    visa_type: Mapped[str] = mapped_column(String(32), default="F1", server_default="F1")
    version: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    canonical_question: Mapped[str] = mapped_column(Text)
    topic: Mapped[str] = mapped_column(String(64))
    phrasing_variants: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    frequency_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_post_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    weighted_frequency: Mapped[Decimal] = mapped_column(
        Numeric(14, 6),
        default=0,
        server_default="0",
    )
    position_distribution: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    followup_distribution: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    era_distribution: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    question_bank_entry_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    question_bank_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
        onupdate=utcnow,
    )


class CorpusQuestion(Base):
    __tablename__ = "corpus_questions"
    __table_args__ = (
        UniqueConstraint(
            "source_post_id",
            "content_sha256",
            name="uq_corpus_questions_post_content",
        ),
        CheckConstraint(
            "typical_position IN ('opener', 'mid', 'closer')",
            name="ck_corpus_questions_position",
        ),
        CheckConstraint("sequence_index >= 0", name="ck_corpus_questions_sequence_nonnegative"),
        Index("ix_corpus_questions_topic_date", "topic", "post_date"),
        Index("ix_corpus_questions_archetype", "archetype_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_post_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_posts.id", ondelete="CASCADE"),
        index=True,
    )
    extraction_run_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_extraction_runs.id", ondelete="CASCADE"),
        index=True,
    )
    archetype_id: Mapped[str | None] = mapped_column(
        ForeignKey("corpus_question_archetypes.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_url: Mapped[str] = mapped_column(String(2048))
    evidence_quote: Mapped[str] = mapped_column(Text)
    canonical_question: Mapped[str] = mapped_column(Text)
    phrasing_variants: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    topic: Mapped[str] = mapped_column(String(64))
    typical_position: Mapped[str] = mapped_column(String(16))
    sequence_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    followup_of_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    consulate: Mapped[str | None] = mapped_column(String(128), nullable=True)
    post_date: Mapped[date] = mapped_column(Date)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CorpusHeuristic(Base):
    __tablename__ = "corpus_heuristics"
    __table_args__ = (
        CheckConstraint(
            "direction IN ('raises', 'lowers')",
            name="ck_corpus_heuristics_direction",
        ),
        CheckConstraint(
            "confidence_tier IN ('high', 'medium', 'low')",
            name="ck_corpus_heuristics_confidence_tier",
        ),
        CheckConstraint(
            "automated_confidence_tier IN ('high', 'medium', 'low')",
            name="ck_corpus_heuristics_automated_tier",
        ),
        CheckConstraint(
            "manual_tier_override IS NULL OR manual_tier_override IN ('high', 'medium', 'low')",
            name="ck_corpus_heuristics_manual_tier",
        ),
        CheckConstraint(
            "corroboration_count >= 0",
            name="ck_corpus_heuristics_corroboration_nonnegative",
        ),
        CheckConstraint(
            "source_post_count >= 0",
            name="ck_corpus_heuristics_source_count_nonnegative",
        ),
        CheckConstraint(
            "direction_consistency >= 0 AND direction_consistency <= 1",
            name="ck_corpus_heuristics_direction_consistency",
        ),
        Index("ix_corpus_heuristics_tier_killed", "confidence_tier", "killed"),
        Index("ix_corpus_heuristics_topic", "topic"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    claim: Mapped[str] = mapped_column(Text)
    direction: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str] = mapped_column(String(64))
    profile_conditions: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    trigger_pattern: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    corroboration_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_post_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    direction_consistency: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    source_kind_counts: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    era_distribution: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    automated_confidence_tier: Mapped[str] = mapped_column(String(16))
    manual_tier_override: Mapped[str | None] = mapped_column(String(16), nullable=True)
    confidence_tier: Mapped[str] = mapped_column(String(16))
    killed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    kill_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    curated_by_user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    curated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
        onupdate=utcnow,
    )


class CorpusHeuristicEvidence(Base):
    __tablename__ = "corpus_heuristic_evidence"
    __table_args__ = (
        UniqueConstraint(
            "source_post_id",
            "content_sha256",
            name="uq_corpus_heuristic_evidence_post_content",
        ),
        CheckConstraint(
            "direction IN ('raises', 'lowers')",
            name="ck_corpus_heuristic_evidence_direction",
        ),
        CheckConstraint(
            "source_kind IN ('officer_stated', 'ama_expert', 'commenter_diagnosis', "
            "'op_self_diagnosis')",
            name="ck_corpus_heuristic_evidence_source_kind",
        ),
        Index("ix_corpus_heuristic_evidence_topic_date", "topic", "post_date"),
        Index("ix_corpus_heuristic_evidence_heuristic", "heuristic_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    heuristic_id: Mapped[str | None] = mapped_column(
        ForeignKey("corpus_heuristics.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_post_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_posts.id", ondelete="CASCADE"),
        index=True,
    )
    extraction_run_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_extraction_runs.id", ondelete="CASCADE"),
        index=True,
    )
    source_url: Mapped[str] = mapped_column(String(2048))
    claim: Mapped[str] = mapped_column(Text)
    direction: Mapped[str] = mapped_column(String(16))
    topic: Mapped[str] = mapped_column(String(64))
    profile_conditions: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    trigger_pattern: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    source_kind: Mapped[str] = mapped_column(String(32))
    evidence_quotes: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    post_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    post_date: Mapped[date] = mapped_column(Date)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CorpusTip(Base):
    __tablename__ = "corpus_tips"
    __table_args__ = (
        UniqueConstraint(
            "source_post_id",
            "content_sha256",
            name="uq_corpus_tips_post_content",
        ),
        Index("ix_corpus_tips_topic_date", "topic", "post_date"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_post_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_posts.id", ondelete="CASCADE"),
        index=True,
    )
    extraction_run_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_extraction_runs.id", ondelete="CASCADE"),
        index=True,
    )
    source_url: Mapped[str] = mapped_column(String(2048))
    advice: Mapped[str] = mapped_column(Text)
    topic: Mapped[str] = mapped_column(String(64))
    applies_to_profile: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    quality_signals: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    evidence_quotes: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    post_date: Mapped[date] = mapped_column(Date)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CorpusOutcome(Base):
    __tablename__ = "corpus_outcomes"
    __table_args__ = (
        UniqueConstraint("source_post_id", name="uq_corpus_outcomes_source_post"),
        CheckConstraint(
            "outcome IN ('approved', 'refused_214b', 'refused_other', 'ap')",
            name="ck_corpus_outcomes_outcome",
        ),
        Index("ix_corpus_outcomes_month_outcome", "interview_month", "outcome"),
        Index("ix_corpus_outcomes_consulate", "consulate"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_post_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_posts.id", ondelete="CASCADE"),
        index=True,
    )
    extraction_run_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_extraction_runs.id", ondelete="CASCADE"),
        index=True,
    )
    source_url: Mapped[str] = mapped_column(String(2048))
    evidence_quote: Mapped[str] = mapped_column(Text)
    profile_sketch: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    consulate: Mapped[str | None] = mapped_column(String(128), nullable=True)
    interview_month: Mapped[date | None] = mapped_column(Date, nullable=True)
    outcome: Mapped[str] = mapped_column(String(32))
    refusal_reason_stated: Mapped[str | None] = mapped_column(Text, nullable=True)
    security_questions_present: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
    )
    duration_hint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    post_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CorpusEraMetric(Base):
    __tablename__ = "corpus_era_metrics"
    __table_args__ = (
        UniqueConstraint(
            "metric_type",
            "era_label",
            "dimensions_sha256",
            name="uq_corpus_era_metrics_key",
        ),
        CheckConstraint("sample_count >= 0", name="ck_corpus_era_metrics_sample_nonnegative"),
        CheckConstraint("raw_value >= 0", name="ck_corpus_era_metrics_raw_nonnegative"),
        CheckConstraint(
            "weighted_value >= 0",
            name="ck_corpus_era_metrics_weighted_nonnegative",
        ),
        Index("ix_corpus_era_metrics_type_era", "metric_type", "era_label"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    pipeline_run_id: Mapped[str] = mapped_column(
        ForeignKey("corpus_pipeline_runs.id", ondelete="CASCADE"),
        index=True,
    )
    metric_type: Mapped[str] = mapped_column(String(64))
    era_label: Mapped[str] = mapped_column(String(64))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    dimensions: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    dimensions_sha256: Mapped[str] = mapped_column(String(64))
    sample_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    raw_value: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    weighted_value: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CorpusCurationEvent(Base):
    __tablename__ = "corpus_curation_events"
    __table_args__ = (
        CheckConstraint(
            "entity_type IN ('heuristic', 'question_archetype')",
            name="ck_corpus_curation_events_entity_type",
        ),
        Index("ix_corpus_curation_events_entity", "entity_type", "entity_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    actor_user_id: Mapped[str] = mapped_column(String(32))
    before_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    after_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
