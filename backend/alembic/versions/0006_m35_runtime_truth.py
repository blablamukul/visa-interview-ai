"""Add M3.5 canonical transcript and spoken-verdict state.

Revision ID: 0006_m35_runtime_truth
Revises: 0005_corpus
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_m35_runtime_truth"
down_revision: str | None = "0005_corpus"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "interview_sessions",
        sa.Column(
            "transcript_status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "interview_sessions",
        sa.Column("transcript_model", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "interview_sessions",
        sa.Column("canonical_transcript", JSON_DOCUMENT, nullable=True),
    )
    op.add_column(
        "interview_sessions",
        sa.Column("announced_verdict", sa.String(length=32), nullable=True),
    )
    op.create_check_constraint(
        "ck_interview_sessions_transcript_status",
        "interview_sessions",
        "transcript_status IN ('pending', 'processing', 'ready', 'failed')",
    )
    op.create_check_constraint(
        "ck_interview_sessions_announced_verdict",
        "interview_sessions",
        "announced_verdict IS NULL OR announced_verdict IN ('approved', 'refused_214b')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_interview_sessions_announced_verdict",
        "interview_sessions",
        type_="check",
    )
    op.drop_constraint(
        "ck_interview_sessions_transcript_status",
        "interview_sessions",
        type_="check",
    )
    op.drop_column("interview_sessions", "announced_verdict")
    op.drop_column("interview_sessions", "canonical_transcript")
    op.drop_column("interview_sessions", "transcript_model")
    op.drop_column("interview_sessions", "transcript_status")
