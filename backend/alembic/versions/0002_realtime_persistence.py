"""Add the M1 tenant, session timeline, and recording persistence schema.

Revision ID: 0002_realtime_persistence
Revises: 0001_bootstrap
Create Date: 2026-07-18 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_realtime_persistence"
down_revision: str | Sequence[str] | None = "0001_bootstrap"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EMPTY_JSON = sa.text("'{}'::jsonb")


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=128), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_JSON,
            nullable=False,
        ),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_organizations_slug", "organizations", ["slug"], unique=True)

    op.create_table(
        "users",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("firebase_uid", sa.String(length=128), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("role", sa.String(length=32), server_default="member", nullable=False),
        sa.Column(
            "quotas",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_JSON,
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "org_id", name="uq_users_id_org"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=False)
    op.create_index("ix_users_firebase_uid", "users", ["firebase_uid"], unique=True)
    op.create_index("ix_users_org_id", "users", ["org_id"], unique=False)

    op.create_table(
        "interview_sessions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("visa_type", sa.String(length=32), server_default="F1", nullable=False),
        sa.Column("session_kind", sa.String(length=32), server_default="interview", nullable=False),
        sa.Column("channel", sa.String(length=32), server_default="browser", nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("persona_id", sa.String(length=64), nullable=True),
        sa.Column("plan_id", sa.String(length=32), nullable=True),
        sa.Column("realism_level", sa.String(length=32), server_default="standard", nullable=False),
        sa.Column(
            "model_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_JSON,
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="connecting", nullable=False),
        sa.Column("end_reason", sa.String(length=128), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("recording_manifest_uri", sa.String(length=2048), nullable=True),
        sa.Column("recording_manifest", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_JSON,
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_interview_sessions_user_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "org_id", name="uq_interview_sessions_id_org"),
    )
    op.create_index(
        "ix_interview_sessions_org_status_started",
        "interview_sessions",
        ["org_id", "status", "started_at"],
        unique=False,
    )
    op.create_index("ix_interview_sessions_org_id", "interview_sessions", ["org_id"], unique=False)
    op.create_index(
        "ix_interview_sessions_plan_id", "interview_sessions", ["plan_id"], unique=False
    )
    op.create_index("ix_interview_sessions_status", "interview_sessions", ["status"], unique=False)
    op.create_index(
        "ix_interview_sessions_user_id", "interview_sessions", ["user_id"], unique=False
    )

    op.create_table(
        "session_turns",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("transcript", sa.Text(), server_default="", nullable=False),
        sa.Column("start_ms", sa.BigInteger(), nullable=False),
        sa.Column("end_ms", sa.BigInteger(), nullable=False),
        sa.Column("interrupted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("audio_track", sa.String(length=32), nullable=True),
        sa.Column("audio_uri", sa.String(length=2048), nullable=True),
        sa.Column("audio_byte_start", sa.BigInteger(), nullable=True),
        sa.Column("audio_byte_end", sa.BigInteger(), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_JSON,
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("start_ms >= 0", name="ck_session_turns_start_ms_nonnegative"),
        sa.CheckConstraint("end_ms >= start_ms", name="ck_session_turns_end_after_start"),
        sa.CheckConstraint(
            "(audio_byte_start IS NULL AND audio_byte_end IS NULL) OR "
            "(audio_byte_start >= 0 AND audio_byte_end >= audio_byte_start)",
            name="ck_session_turns_audio_offsets",
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            name="fk_session_turns_session_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "sequence", name="uq_session_turns_session_sequence"),
    )
    op.create_index("ix_session_turns_org_id", "session_turns", ["org_id"], unique=False)
    op.create_index("ix_session_turns_session_id", "session_turns", ["session_id"], unique=False)
    op.create_index(
        "ix_session_turns_session_time",
        "session_turns",
        ["session_id", "start_ms", "end_ms"],
        unique=False,
    )

    op.create_table(
        "session_events",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("occurred_ms", sa.BigInteger(), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_JSON,
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("occurred_ms >= 0", name="ck_session_events_occurred_ms_nonnegative"),
        sa.ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            name="fk_session_events_session_org",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "sequence", name="uq_session_events_session_sequence"),
    )
    op.create_index("ix_session_events_event_type", "session_events", ["event_type"], unique=False)
    op.create_index(
        "ix_session_events_org_type_created",
        "session_events",
        ["org_id", "event_type", "created_at"],
        unique=False,
    )
    op.create_index("ix_session_events_org_id", "session_events", ["org_id"], unique=False)
    op.create_index("ix_session_events_session_id", "session_events", ["session_id"], unique=False)
    op.create_index(
        "ix_session_events_session_time",
        "session_events",
        ["session_id", "occurred_ms", "sequence"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_session_events_session_time", table_name="session_events")
    op.drop_index("ix_session_events_session_id", table_name="session_events")
    op.drop_index("ix_session_events_org_id", table_name="session_events")
    op.drop_index("ix_session_events_org_type_created", table_name="session_events")
    op.drop_index("ix_session_events_event_type", table_name="session_events")
    op.drop_table("session_events")

    op.drop_index("ix_session_turns_session_time", table_name="session_turns")
    op.drop_index("ix_session_turns_session_id", table_name="session_turns")
    op.drop_index("ix_session_turns_org_id", table_name="session_turns")
    op.drop_table("session_turns")

    op.drop_index("ix_interview_sessions_user_id", table_name="interview_sessions")
    op.drop_index("ix_interview_sessions_status", table_name="interview_sessions")
    op.drop_index("ix_interview_sessions_plan_id", table_name="interview_sessions")
    op.drop_index("ix_interview_sessions_org_id", table_name="interview_sessions")
    op.drop_index("ix_interview_sessions_org_status_started", table_name="interview_sessions")
    op.drop_table("interview_sessions")

    op.drop_index("ix_users_org_id", table_name="users")
    op.drop_index("ix_users_firebase_uid", table_name="users")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")

    op.drop_index("ix_organizations_slug", table_name="organizations")
    op.drop_table("organizations")
