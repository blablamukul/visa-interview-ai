"""Add M3 rubric registry and durable judgment reports.

Revision ID: 0004_judgment_reports
Revises: 0003_case_and_plan
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_judgment_reports"
down_revision: str | None = "0003_case_and_plan"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "rubric_registry",
        sa.Column("rubric_key", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("visa_type", sa.String(length=32), server_default="F1", nullable=False),
        sa.Column("definition_json", JSON_DOCUMENT, nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(content_sha256) = 64",
            name="ck_rubric_registry_content_sha256_length",
        ),
        sa.CheckConstraint("version > 0", name="ck_rubric_registry_version_positive"),
        sa.PrimaryKeyConstraint("rubric_key", "version", name="pk_rubric_registry"),
    )
    op.create_index(
        "ix_rubric_registry_key_active",
        "rubric_registry",
        ["rubric_key", "active"],
        unique=False,
    )

    op.create_table(
        "reports",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="queued", nullable=False),
        sa.Column(
            "schema_version",
            sa.String(length=64),
            server_default="report.v1",
            nullable=False,
        ),
        sa.Column("derived_metrics", JSON_DOCUMENT, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("report_json", JSON_DOCUMENT, nullable=True),
        sa.Column("model_role", sa.String(length=64), nullable=True),
        sa.Column("model_registry_version", sa.Integer(), nullable=True),
        sa.Column("model_snapshot", JSON_DOCUMENT, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("prompt_key", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.Integer(), nullable=True),
        sa.Column("prompt_snapshot_sha256", sa.String(length=64), nullable=True),
        sa.Column("rubric_key", sa.String(length=128), nullable=True),
        sa.Column("rubric_version", sa.Integer(), nullable=True),
        sa.Column("rubric_snapshot", JSON_DOCUMENT, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("rubric_snapshot_sha256", sa.String(length=64), nullable=True),
        sa.Column("input_sha256", sa.String(length=64), nullable=True),
        sa.Column("output_sha256", sa.String(length=64), nullable=True),
        sa.Column("task_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("provider_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_microusd", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column(
            "queued_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("task_enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("cost_microusd >= 0", name="ck_reports_cost_nonnegative"),
        sa.CheckConstraint(
            "provider_attempts >= 0",
            name="ck_reports_provider_attempts_nonnegative",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'deriving', 'judging', 'validating', "
            "'ready', 'delayed', 'failed')",
            name="ck_reports_status",
        ),
        sa.CheckConstraint("task_attempts >= 0", name="ck_reports_task_attempts_nonnegative"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["model_role", "model_registry_version"],
            ["model_registry.role", "model_registry.version"],
            name="fk_reports_model_version",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_key", "prompt_version"],
            ["prompt_registry.prompt_key", "prompt_registry.version"],
            name="fk_reports_prompt_version",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rubric_key", "rubric_version"],
            ["rubric_registry.rubric_key", "rubric_registry.version"],
            name="fk_reports_rubric_version",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            name="fk_reports_session_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_reports_user_org",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "org_id", name="uq_reports_id_org"),
        sa.UniqueConstraint("session_id", "org_id", name="uq_reports_session_org"),
    )
    op.create_index(op.f("ix_reports_org_id"), "reports", ["org_id"], unique=False)
    op.create_index(op.f("ix_reports_session_id"), "reports", ["session_id"], unique=False)
    op.create_index(op.f("ix_reports_user_id"), "reports", ["user_id"], unique=False)
    op.create_index(
        "ix_reports_org_status_updated",
        "reports",
        ["org_id", "status", "updated_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_reports_org_status_updated", table_name="reports")
    op.drop_index(op.f("ix_reports_user_id"), table_name="reports")
    op.drop_index(op.f("ix_reports_session_id"), table_name="reports")
    op.drop_index(op.f("ix_reports_org_id"), table_name="reports")
    op.drop_table("reports")
    op.drop_index("ix_rubric_registry_key_active", table_name="rubric_registry")
    op.drop_table("rubric_registry")
