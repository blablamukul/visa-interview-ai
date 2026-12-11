"""Initialize Alembic ownership of the VisaVoice schema.

Revision ID: 0001_bootstrap
Revises:
Create Date: 2026-07-17 00:00:00+00:00

M0 owns deployable infrastructure, not product-domain records. Product tables
are added by the milestone that first defines and verifies their behavior.
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0001_bootstrap"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
