"""Persist exact per-conflict UI exposure truth.

Revision ID: 0007_m35_conflict_exposure
Revises: 0006_m35_runtime_truth
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_m35_conflict_exposure"
down_revision: str | None = "0006_m35_runtime_truth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "case_conflict_exposures",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("case_file_id", sa.String(length=32), nullable=False),
        sa.Column("case_file_version", sa.Integer(), nullable=False),
        sa.Column("field_key", sa.String(length=160), nullable=False),
        sa.Column("entity_key", sa.String(length=160), nullable=True),
        sa.Column("claim_ids", JSON_DOCUMENT, nullable=False),
        sa.Column("conflict_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "exposed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "case_file_version > 0",
            name="ck_case_conflict_exposures_version_positive",
        ),
        sa.CheckConstraint(
            "char_length(conflict_fingerprint) = 64",
            name="ck_case_conflict_exposures_fingerprint_length",
        ),
        sa.ForeignKeyConstraint(
            ["case_file_id", "org_id", "case_file_version"],
            [
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ],
            name="fk_case_conflict_exposures_case_version_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_case_conflict_exposures_user_org",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id",
            "user_id",
            "case_file_id",
            "conflict_fingerprint",
            name="uq_case_conflict_exposures_owner_fingerprint",
        ),
    )
    op.create_index(
        "ix_case_conflict_exposures_case_file_id",
        "case_conflict_exposures",
        ["case_file_id"],
    )
    op.create_index(
        "ix_case_conflict_exposures_case_fingerprint",
        "case_conflict_exposures",
        ["org_id", "case_file_id", "conflict_fingerprint"],
    )
    op.create_index(
        "ix_case_conflict_exposures_org_id",
        "case_conflict_exposures",
        ["org_id"],
    )
    op.create_index(
        "ix_case_conflict_exposures_owner_case",
        "case_conflict_exposures",
        ["org_id", "user_id", "case_file_id"],
    )
    op.create_index(
        "ix_case_conflict_exposures_user_id",
        "case_conflict_exposures",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_case_conflict_exposures_user_id",
        table_name="case_conflict_exposures",
    )
    op.drop_index(
        "ix_case_conflict_exposures_owner_case",
        table_name="case_conflict_exposures",
    )
    op.drop_index(
        "ix_case_conflict_exposures_org_id",
        table_name="case_conflict_exposures",
    )
    op.drop_index(
        "ix_case_conflict_exposures_case_fingerprint",
        table_name="case_conflict_exposures",
    )
    op.drop_index(
        "ix_case_conflict_exposures_case_file_id",
        table_name="case_conflict_exposures",
    )
    op.drop_table("case_conflict_exposures")
