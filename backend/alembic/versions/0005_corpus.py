"""Add the M3.5 Reddit corpus schema.

Revision ID: 0005_corpus
Revises: 0004_judgment_reports
Create Date: 2026-07-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_corpus"
down_revision: str | Sequence[str] | None = "0004_judgment_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
EMPTY_JSON = sa.text("'{}'::jsonb")
EMPTY_ARRAY = sa.text("'[]'::jsonb")


def upgrade() -> None:
    op.create_table(
        "corpus_curation_events",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", sa.String(length=32), nullable=False),
        sa.Column("before_json", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("after_json", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "entity_type IN ('heuristic', 'question_archetype')",
            name="ck_corpus_curation_events_entity_type",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_corpus_curation_events_entity",
        "corpus_curation_events",
        ["entity_type", "entity_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "corpus_heuristics",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("claim", sa.Text(), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("topic", sa.String(length=64), nullable=False),
        sa.Column("profile_conditions", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("trigger_pattern", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("corroboration_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("source_post_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("direction_consistency", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("source_kind_counts", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("era_distribution", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("automated_confidence_tier", sa.String(length=16), nullable=False),
        sa.Column("manual_tier_override", sa.String(length=16), nullable=True),
        sa.Column("confidence_tier", sa.String(length=16), nullable=False),
        sa.Column(
            "killed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("kill_reason", sa.Text(), nullable=True),
        sa.Column("curated_by_user_id", sa.String(length=32), nullable=True),
        sa.Column("curated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "direction IN ('raises', 'lowers')",
            name="ck_corpus_heuristics_direction",
        ),
        sa.CheckConstraint(
            "confidence_tier IN ('high', 'medium', 'low')",
            name="ck_corpus_heuristics_confidence_tier",
        ),
        sa.CheckConstraint(
            "automated_confidence_tier IN ('high', 'medium', 'low')",
            name="ck_corpus_heuristics_automated_tier",
        ),
        sa.CheckConstraint(
            "manual_tier_override IS NULL OR manual_tier_override IN ('high', 'medium', 'low')",
            name="ck_corpus_heuristics_manual_tier",
        ),
        sa.CheckConstraint(
            "corroboration_count >= 0",
            name="ck_corpus_heuristics_corroboration_nonnegative",
        ),
        sa.CheckConstraint(
            "source_post_count >= 0",
            name="ck_corpus_heuristics_source_count_nonnegative",
        ),
        sa.CheckConstraint(
            "direction_consistency >= 0 AND direction_consistency <= 1",
            name="ck_corpus_heuristics_direction_consistency",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_corpus_heuristics_tier_killed",
        "corpus_heuristics",
        ["confidence_tier", "killed"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_heuristics_topic",
        "corpus_heuristics",
        ["topic"],
        unique=False,
    )

    op.create_table(
        "corpus_pipeline_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("run_kind", sa.String(length=32), server_default="refresh", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="running", nullable=False),
        sa.Column("source_config", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("counters", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("cost_microusd", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("git_sha", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'complete', 'failed')",
            name="ck_corpus_pipeline_runs_status",
        ),
        sa.CheckConstraint(
            "cost_microusd >= 0",
            name="ck_corpus_pipeline_runs_cost_nonnegative",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_corpus_pipeline_runs_started",
        "corpus_pipeline_runs",
        ["started_at"],
        unique=False,
    )

    op.create_table(
        "corpus_posts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source_platform", sa.String(length=32), server_default="reddit", nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("subreddit", sa.String(length=128), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("sanitized_text", sa.Text(), nullable=False),
        sa.Column("top_comments", JSON_DOCUMENT, server_default=EMPTY_ARRAY, nullable=False),
        sa.Column("post_type", sa.String(length=32), nullable=False),
        sa.Column("relevance_score", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("comment_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("source_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "harvest_date",
            sa.Date(),
            server_default=sa.text("CURRENT_DATE"),
            nullable=False,
        ),
        sa.Column(
            "last_harvested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("pii_scrub_version", sa.String(length=32), nullable=False),
        sa.Column("source_metadata", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column(
            "extraction_status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("extraction_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("extracted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "post_type IN ('interview_experience', 'tips', 'question_compilation', "
            "'rejection_analysis', 'officer_ama', 'discussion')",
            name="ck_corpus_posts_post_type",
        ),
        sa.CheckConstraint(
            "extraction_status IN ('pending', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_corpus_posts_extraction_status",
        ),
        sa.CheckConstraint(
            "relevance_score >= 0 AND relevance_score <= 1",
            name="ck_corpus_posts_relevance_score",
        ),
        sa.CheckConstraint(
            "comment_count >= 0",
            name="ck_corpus_posts_comment_count_nonnegative",
        ),
        sa.CheckConstraint(
            "char_length(content_sha256) = 64",
            name="ck_corpus_posts_content_sha256_length",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_platform", "source_id", name="uq_corpus_posts_source"),
        sa.UniqueConstraint("source_url", name="uq_corpus_posts_source_url"),
    )
    op.create_index(
        "ix_corpus_posts_extraction_status",
        "corpus_posts",
        ["extraction_status"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_posts_subreddit_created",
        "corpus_posts",
        ["subreddit", "source_created_at"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_posts_type_created",
        "corpus_posts",
        ["post_type", "source_created_at"],
        unique=False,
    )

    op.create_table(
        "corpus_era_metrics",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("pipeline_run_id", sa.String(length=32), nullable=False),
        sa.Column("metric_type", sa.String(length=64), nullable=False),
        sa.Column("era_label", sa.String(length=64), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("dimensions", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("dimensions_sha256", sa.String(length=64), nullable=False),
        sa.Column("sample_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("raw_value", sa.Numeric(precision=14, scale=6), nullable=False),
        sa.Column("weighted_value", sa.Numeric(precision=14, scale=6), nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sample_count >= 0",
            name="ck_corpus_era_metrics_sample_nonnegative",
        ),
        sa.CheckConstraint(
            "raw_value >= 0",
            name="ck_corpus_era_metrics_raw_nonnegative",
        ),
        sa.CheckConstraint(
            "weighted_value >= 0",
            name="ck_corpus_era_metrics_weighted_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["corpus_pipeline_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "metric_type",
            "era_label",
            "dimensions_sha256",
            name="uq_corpus_era_metrics_key",
        ),
    )
    op.create_index(
        op.f("ix_corpus_era_metrics_pipeline_run_id"),
        "corpus_era_metrics",
        ["pipeline_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_era_metrics_type_era",
        "corpus_era_metrics",
        ["metric_type", "era_label"],
        unique=False,
    )

    op.create_table(
        "corpus_question_archetypes",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("visa_type", sa.String(length=32), server_default="F1", nullable=False),
        sa.Column("version", sa.Integer(), server_default="2", nullable=False),
        sa.Column("canonical_question", sa.Text(), nullable=False),
        sa.Column("topic", sa.String(length=64), nullable=False),
        sa.Column("phrasing_variants", JSON_DOCUMENT, server_default=EMPTY_ARRAY, nullable=False),
        sa.Column("frequency_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("source_post_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "weighted_frequency",
            sa.Numeric(precision=14, scale=6),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "position_distribution",
            JSON_DOCUMENT,
            server_default=EMPTY_JSON,
            nullable=False,
        ),
        sa.Column(
            "followup_distribution",
            JSON_DOCUMENT,
            server_default=EMPTY_JSON,
            nullable=False,
        ),
        sa.Column("era_distribution", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("question_bank_entry_id", sa.String(length=64), nullable=True),
        sa.Column("question_bank_version", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "version > 0",
            name="ck_corpus_question_archetypes_version_positive",
        ),
        sa.CheckConstraint(
            "frequency_count >= 0",
            name="ck_corpus_question_archetypes_frequency_nonnegative",
        ),
        sa.CheckConstraint(
            "source_post_count >= 0",
            name="ck_corpus_question_archetypes_source_count_nonnegative",
        ),
        sa.CheckConstraint(
            "weighted_frequency >= 0",
            name="ck_corpus_question_archetypes_weight_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["question_bank_entry_id", "question_bank_version"],
            ["question_bank_entries.id", "question_bank_entries.version"],
            name="fk_corpus_question_archetypes_bank_entry",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_corpus_question_archetypes_topic_active",
        "corpus_question_archetypes",
        ["topic", "active"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_question_archetypes_weight",
        "corpus_question_archetypes",
        ["weighted_frequency"],
        unique=False,
    )

    op.create_table(
        "corpus_extraction_runs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("pipeline_run_id", sa.String(length=32), nullable=False),
        sa.Column("post_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="running", nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=255), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("input_sha256", sa.String(length=64), nullable=False),
        sa.Column("output_sha256", sa.String(length=64), nullable=True),
        sa.Column("ai_invocation_id", sa.String(length=32), nullable=True),
        sa.Column("artifact_counts", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')",
            name="ck_corpus_extraction_runs_status",
        ),
        sa.CheckConstraint(
            "attempt > 0",
            name="ck_corpus_extraction_runs_attempt_positive",
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["corpus_pipeline_runs.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["post_id"], ["corpus_posts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ai_invocation_id"],
            ["ai_invocations.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_corpus_extraction_runs_idempotency",
        ),
        sa.UniqueConstraint(
            "ai_invocation_id",
            name="uq_corpus_extraction_runs_ai_invocation",
        ),
    )
    op.create_index(
        op.f("ix_corpus_extraction_runs_pipeline_run_id"),
        "corpus_extraction_runs",
        ["pipeline_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_extraction_runs_post_created",
        "corpus_extraction_runs",
        ["post_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_extraction_runs_post_id"),
        "corpus_extraction_runs",
        ["post_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_extraction_runs_status",
        "corpus_extraction_runs",
        ["status"],
        unique=False,
    )

    op.create_table(
        "corpus_heuristic_evidence",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("heuristic_id", sa.String(length=64), nullable=True),
        sa.Column("source_post_id", sa.String(length=64), nullable=False),
        sa.Column("extraction_run_id", sa.String(length=32), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("claim", sa.Text(), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("topic", sa.String(length=64), nullable=False),
        sa.Column("profile_conditions", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("trigger_pattern", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column("evidence_quotes", JSON_DOCUMENT, server_default=EMPTY_ARRAY, nullable=False),
        sa.Column("post_outcome", sa.String(length=32), nullable=True),
        sa.Column("post_date", sa.Date(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "direction IN ('raises', 'lowers')",
            name="ck_corpus_heuristic_evidence_direction",
        ),
        sa.CheckConstraint(
            "source_kind IN ('officer_stated', 'ama_expert', 'commenter_diagnosis', "
            "'op_self_diagnosis')",
            name="ck_corpus_heuristic_evidence_source_kind",
        ),
        sa.ForeignKeyConstraint(
            ["heuristic_id"],
            ["corpus_heuristics.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_post_id"],
            ["corpus_posts.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_run_id"],
            ["corpus_extraction_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_post_id",
            "content_sha256",
            name="uq_corpus_heuristic_evidence_post_content",
        ),
    )
    op.create_index(
        op.f("ix_corpus_heuristic_evidence_extraction_run_id"),
        "corpus_heuristic_evidence",
        ["extraction_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_heuristic_evidence_heuristic",
        "corpus_heuristic_evidence",
        ["heuristic_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_heuristic_evidence_source_post_id"),
        "corpus_heuristic_evidence",
        ["source_post_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_heuristic_evidence_topic_date",
        "corpus_heuristic_evidence",
        ["topic", "post_date"],
        unique=False,
    )

    op.create_table(
        "corpus_outcomes",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source_post_id", sa.String(length=64), nullable=False),
        sa.Column("extraction_run_id", sa.String(length=32), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("evidence_quote", sa.Text(), nullable=False),
        sa.Column("profile_sketch", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("consulate", sa.String(length=128), nullable=True),
        sa.Column("interview_month", sa.Date(), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("refusal_reason_stated", sa.Text(), nullable=True),
        sa.Column(
            "security_questions_present",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("duration_hint", sa.String(length=128), nullable=True),
        sa.Column("post_date", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "outcome IN ('approved', 'refused_214b', 'refused_other', 'ap')",
            name="ck_corpus_outcomes_outcome",
        ),
        sa.ForeignKeyConstraint(
            ["source_post_id"],
            ["corpus_posts.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_run_id"],
            ["corpus_extraction_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_post_id", name="uq_corpus_outcomes_source_post"),
    )
    op.create_index(
        "ix_corpus_outcomes_consulate",
        "corpus_outcomes",
        ["consulate"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_outcomes_extraction_run_id"),
        "corpus_outcomes",
        ["extraction_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_outcomes_month_outcome",
        "corpus_outcomes",
        ["interview_month", "outcome"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_outcomes_source_post_id"),
        "corpus_outcomes",
        ["source_post_id"],
        unique=False,
    )

    op.create_table(
        "corpus_questions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source_post_id", sa.String(length=64), nullable=False),
        sa.Column("extraction_run_id", sa.String(length=32), nullable=False),
        sa.Column("archetype_id", sa.String(length=64), nullable=True),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("evidence_quote", sa.Text(), nullable=False),
        sa.Column("canonical_question", sa.Text(), nullable=False),
        sa.Column("phrasing_variants", JSON_DOCUMENT, server_default=EMPTY_ARRAY, nullable=False),
        sa.Column("topic", sa.String(length=64), nullable=False),
        sa.Column("typical_position", sa.String(length=16), nullable=False),
        sa.Column("sequence_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("followup_of_ref", sa.String(length=128), nullable=True),
        sa.Column("consulate", sa.String(length=128), nullable=True),
        sa.Column("post_date", sa.Date(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "typical_position IN ('opener', 'mid', 'closer')",
            name="ck_corpus_questions_position",
        ),
        sa.CheckConstraint(
            "sequence_index >= 0",
            name="ck_corpus_questions_sequence_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["source_post_id"],
            ["corpus_posts.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_run_id"],
            ["corpus_extraction_runs.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["archetype_id"],
            ["corpus_question_archetypes.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_post_id",
            "content_sha256",
            name="uq_corpus_questions_post_content",
        ),
    )
    op.create_index(
        "ix_corpus_questions_archetype",
        "corpus_questions",
        ["archetype_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_questions_extraction_run_id"),
        "corpus_questions",
        ["extraction_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_questions_source_post_id"),
        "corpus_questions",
        ["source_post_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_questions_topic_date",
        "corpus_questions",
        ["topic", "post_date"],
        unique=False,
    )

    op.create_table(
        "corpus_tips",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source_post_id", sa.String(length=64), nullable=False),
        sa.Column("extraction_run_id", sa.String(length=32), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("advice", sa.Text(), nullable=False),
        sa.Column("topic", sa.String(length=64), nullable=False),
        sa.Column("applies_to_profile", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("quality_signals", JSON_DOCUMENT, server_default=EMPTY_JSON, nullable=False),
        sa.Column("evidence_quotes", JSON_DOCUMENT, server_default=EMPTY_ARRAY, nullable=False),
        sa.Column("post_date", sa.Date(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["source_post_id"],
            ["corpus_posts.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_run_id"],
            ["corpus_extraction_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_post_id",
            "content_sha256",
            name="uq_corpus_tips_post_content",
        ),
    )
    op.create_index(
        op.f("ix_corpus_tips_extraction_run_id"),
        "corpus_tips",
        ["extraction_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_corpus_tips_source_post_id"),
        "corpus_tips",
        ["source_post_id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_tips_topic_date",
        "corpus_tips",
        ["topic", "post_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_corpus_tips_topic_date", table_name="corpus_tips")
    op.drop_index(op.f("ix_corpus_tips_source_post_id"), table_name="corpus_tips")
    op.drop_index(op.f("ix_corpus_tips_extraction_run_id"), table_name="corpus_tips")
    op.drop_table("corpus_tips")
    op.drop_index("ix_corpus_questions_topic_date", table_name="corpus_questions")
    op.drop_index(op.f("ix_corpus_questions_source_post_id"), table_name="corpus_questions")
    op.drop_index(op.f("ix_corpus_questions_extraction_run_id"), table_name="corpus_questions")
    op.drop_index("ix_corpus_questions_archetype", table_name="corpus_questions")
    op.drop_table("corpus_questions")
    op.drop_index(op.f("ix_corpus_outcomes_source_post_id"), table_name="corpus_outcomes")
    op.drop_index("ix_corpus_outcomes_month_outcome", table_name="corpus_outcomes")
    op.drop_index(op.f("ix_corpus_outcomes_extraction_run_id"), table_name="corpus_outcomes")
    op.drop_index("ix_corpus_outcomes_consulate", table_name="corpus_outcomes")
    op.drop_table("corpus_outcomes")
    op.drop_index(
        "ix_corpus_heuristic_evidence_topic_date",
        table_name="corpus_heuristic_evidence",
    )
    op.drop_index(
        op.f("ix_corpus_heuristic_evidence_source_post_id"),
        table_name="corpus_heuristic_evidence",
    )
    op.drop_index(
        "ix_corpus_heuristic_evidence_heuristic",
        table_name="corpus_heuristic_evidence",
    )
    op.drop_index(
        op.f("ix_corpus_heuristic_evidence_extraction_run_id"),
        table_name="corpus_heuristic_evidence",
    )
    op.drop_table("corpus_heuristic_evidence")
    op.drop_index("ix_corpus_extraction_runs_status", table_name="corpus_extraction_runs")
    op.drop_index(op.f("ix_corpus_extraction_runs_post_id"), table_name="corpus_extraction_runs")
    op.drop_index("ix_corpus_extraction_runs_post_created", table_name="corpus_extraction_runs")
    op.drop_index(
        op.f("ix_corpus_extraction_runs_pipeline_run_id"),
        table_name="corpus_extraction_runs",
    )
    op.drop_table("corpus_extraction_runs")
    op.drop_index(
        "ix_corpus_question_archetypes_weight",
        table_name="corpus_question_archetypes",
    )
    op.drop_index(
        "ix_corpus_question_archetypes_topic_active",
        table_name="corpus_question_archetypes",
    )
    op.drop_table("corpus_question_archetypes")
    op.drop_index("ix_corpus_era_metrics_type_era", table_name="corpus_era_metrics")
    op.drop_index(op.f("ix_corpus_era_metrics_pipeline_run_id"), table_name="corpus_era_metrics")
    op.drop_table("corpus_era_metrics")
    op.drop_index("ix_corpus_posts_type_created", table_name="corpus_posts")
    op.drop_index("ix_corpus_posts_subreddit_created", table_name="corpus_posts")
    op.drop_index("ix_corpus_posts_extraction_status", table_name="corpus_posts")
    op.drop_table("corpus_posts")
    op.drop_index("ix_corpus_pipeline_runs_started", table_name="corpus_pipeline_runs")
    op.drop_table("corpus_pipeline_runs")
    op.drop_index("ix_corpus_heuristics_topic", table_name="corpus_heuristics")
    op.drop_index("ix_corpus_heuristics_tier_killed", table_name="corpus_heuristics")
    op.drop_table("corpus_heuristics")
    op.drop_index("ix_corpus_curation_events_entity", table_name="corpus_curation_events")
    op.drop_table("corpus_curation_events")
