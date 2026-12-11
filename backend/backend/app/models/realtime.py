from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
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


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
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


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("id", "org_id", name="uq_users_id_org"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    firebase_uid: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(32), default="member", server_default="member")
    quotas: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    preferences: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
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


class InterviewSession(Base):
    __tablename__ = "interview_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            ondelete="CASCADE",
            name="fk_interview_sessions_user_org",
        ),
        ForeignKeyConstraint(
            ["case_file_id", "org_id", "case_file_version"],
            [
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ],
            ondelete="RESTRICT",
            name="fk_interview_sessions_case_version_org",
        ),
        ForeignKeyConstraint(
            ["persona_id", "persona_version"],
            ["personas.id", "personas.version"],
            ondelete="RESTRICT",
            name="fk_interview_sessions_persona_version",
        ),
        ForeignKeyConstraint(
            ["plan_id", "org_id"],
            ["interview_plans.id", "interview_plans.org_id"],
            ondelete="RESTRICT",
            name="fk_interview_sessions_plan_org",
        ),
        UniqueConstraint("id", "org_id", name="uq_interview_sessions_id_org"),
        CheckConstraint(
            "(case_file_id IS NULL AND case_file_version IS NULL) OR "
            "(case_file_id IS NOT NULL AND case_file_version IS NOT NULL)",
            name="ck_interview_sessions_case_version_pair",
        ),
        CheckConstraint(
            "(persona_id IS NULL AND persona_version IS NULL) OR "
            "(persona_id IS NOT NULL AND persona_version IS NOT NULL)",
            name="ck_interview_sessions_persona_version_pair",
        ),
        CheckConstraint(
            "(plan_id IS NULL AND plan_schema_version IS NULL) OR "
            "(plan_id IS NOT NULL AND plan_schema_version IS NOT NULL)",
            name="ck_interview_sessions_plan_version_pair",
        ),
        CheckConstraint(
            "transcript_status IN ('pending', 'processing', 'ready', 'failed')",
            name="ck_interview_sessions_transcript_status",
        ),
        CheckConstraint(
            "announced_verdict IS NULL OR announced_verdict IN ('approved', 'refused_214b')",
            name="ck_interview_sessions_announced_verdict",
        ),
        Index("ix_interview_sessions_org_status_started", "org_id", "status", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    visa_type: Mapped[str] = mapped_column(String(32), default="F1", server_default="F1")
    session_kind: Mapped[str] = mapped_column(
        String(32),
        default="interview",
        server_default="interview",
    )
    channel: Mapped[str] = mapped_column(String(32), default="browser", server_default="browser")
    provider: Mapped[str] = mapped_column(String(64))
    case_file_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    case_file_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    case_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    persona_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    persona_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    persona_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    plan_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    plan_schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    plan_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    prompt_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    prompt_snapshot_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    realism_level: Mapped[str] = mapped_column(
        String(32),
        default="standard",
        server_default="standard",
    )
    model_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default="connecting",
        server_default="connecting",
        index=True,
    )
    end_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recording_manifest_uri: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    recording_manifest: Mapped[dict[str, Any] | None] = mapped_column(
        JSON_DOCUMENT,
        nullable=True,
    )
    transcript_status: Mapped[str] = mapped_column(
        String(32),
        default="pending",
        server_default="pending",
    )
    transcript_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    canonical_transcript: Mapped[dict[str, Any] | None] = mapped_column(
        JSON_DOCUMENT,
        nullable=True,
    )
    announced_verdict: Mapped[str | None] = mapped_column(String(32), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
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


class SessionTurn(Base):
    __tablename__ = "session_turns"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            ondelete="CASCADE",
            name="fk_session_turns_session_org",
        ),
        UniqueConstraint("session_id", "sequence", name="uq_session_turns_session_sequence"),
        CheckConstraint("start_ms >= 0", name="ck_session_turns_start_ms_nonnegative"),
        CheckConstraint("end_ms >= start_ms", name="ck_session_turns_end_after_start"),
        CheckConstraint(
            "(audio_byte_start IS NULL AND audio_byte_end IS NULL) OR "
            "(audio_byte_start >= 0 AND audio_byte_end >= audio_byte_start)",
            name="ck_session_turns_audio_offsets",
        ),
        Index("ix_session_turns_session_time", "session_id", "start_ms", "end_ms"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(32))
    transcript: Mapped[str] = mapped_column(Text, default="", server_default="")
    start_ms: Mapped[int] = mapped_column(BigInteger)
    end_ms: Mapped[int] = mapped_column(BigInteger)
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    audio_track: Mapped[str | None] = mapped_column(String(32), nullable=True)
    audio_uri: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    audio_byte_start: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    audio_byte_end: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class SessionEvent(Base):
    """Append-only realtime event suitable for inspector timeline reconstruction."""

    __tablename__ = "session_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            ondelete="CASCADE",
            name="fk_session_events_session_org",
        ),
        UniqueConstraint("session_id", "sequence", name="uq_session_events_session_sequence"),
        CheckConstraint("occurred_ms >= 0", name="ck_session_events_occurred_ms_nonnegative"),
        Index("ix_session_events_session_time", "session_id", "occurred_ms", "sequence"),
        Index("ix_session_events_org_type_created", "org_id", "event_type", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(128), index=True)
    source: Mapped[str] = mapped_column(String(64))
    occurred_ms: Mapped[int] = mapped_column(BigInteger)
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
