"""Add the structured DS-160 form anchor and extracted provenance kind.

Revision ID: 0008_m35_ds160
Revises: 0007_m35_conflict_exposure
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_m35_ds160"
down_revision: str | None = "0007_m35_conflict_exposure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_case_field_claims_extracted_provenance",
        "case_field_claims",
        type_="check",
    )
    op.create_check_constraint(
        "ck_case_field_claims_extracted_provenance",
        "case_field_claims",
        "(source_kind <> 'extracted' OR "
        "(document_id IS NOT NULL AND extraction_run_id IS NOT NULL)) AND "
        "(source_kind <> 'ds160_extracted' OR "
        "(document_id IS NOT NULL AND extraction_run_id IS NOT NULL "
        "AND page IS NOT NULL AND verbatim IS NOT NULL))",
    )
    op.create_unique_constraint(
        "uq_case_files_id_user_org",
        "case_files",
        ["id", "user_id", "org_id"],
    )
    op.create_table(
        "ds160_forms",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("case_file_id", sa.String(length=32), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default="1", nullable=False),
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
        sa.CheckConstraint(
            "schema_version > 0",
            name="ck_ds160_forms_schema_version_positive",
        ),
        sa.ForeignKeyConstraint(
            ["case_file_id", "user_id", "org_id"],
            ["case_files.id", "case_files.user_id", "case_files.org_id"],
            name="fk_ds160_forms_case_user_org",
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
            name="fk_ds160_forms_user_org",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "org_id", name="uq_ds160_forms_id_org"),
        sa.UniqueConstraint("case_file_id", "org_id", name="uq_ds160_forms_case_org"),
    )
    op.create_index("ix_ds160_forms_org_id", "ds160_forms", ["org_id"])
    op.create_index("ix_ds160_forms_user_id", "ds160_forms", ["user_id"])
    op.create_index("ix_ds160_forms_case_file_id", "ds160_forms", ["case_file_id"])
    op.create_index(
        "ix_ds160_forms_owner_case",
        "ds160_forms",
        ["org_id", "user_id", "case_file_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_ds160_forms_owner_case", table_name="ds160_forms")
    op.drop_index("ix_ds160_forms_case_file_id", table_name="ds160_forms")
    op.drop_index("ix_ds160_forms_user_id", table_name="ds160_forms")
    op.drop_index("ix_ds160_forms_org_id", table_name="ds160_forms")
    op.drop_table("ds160_forms")
    op.drop_constraint("uq_case_files_id_user_org", "case_files", type_="unique")
    op.drop_constraint(
        "ck_case_field_claims_extracted_provenance",
        "case_field_claims",
        type_="check",
    )
    op.create_check_constraint(
        "ck_case_field_claims_extracted_provenance",
        "case_field_claims",
        "source_kind <> 'extracted' OR (document_id IS NOT NULL AND extraction_run_id IS NOT NULL)",
    )
