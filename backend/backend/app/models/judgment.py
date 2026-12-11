from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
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

JSON_DOCUMENT = JSON().with_variant(JSONB, "postgresql")
EMPTY_JSON = text("'{}'")


class RubricRegistryEntry(Base):
    __tablename__ = "rubric_registry"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_rubric_registry_version_positive"),
        CheckConstraint(
            "char_length(content_sha256) = 64",
            name="ck_rubric_registry_content_sha256_length",
        ),
        Index("ix_rubric_registry_key_active", "rubric_key", "active"),
    )

    rubric_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    visa_type: Mapped[str] = mapped_column(String(32), default="F1", server_default="F1")
    definition_json: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)
    content_sha256: Mapped[str] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_reports_user_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            name="fk_reports_session_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["model_role", "model_registry_version"],
            ["model_registry.role", "model_registry.version"],
            name="fk_reports_model_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["prompt_key", "prompt_version"],
            ["prompt_registry.prompt_key", "prompt_registry.version"],
            name="fk_reports_prompt_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rubric_key", "rubric_version"],
            ["rubric_registry.rubric_key", "rubric_registry.version"],
            name="fk_reports_rubric_version",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "org_id", name="uq_reports_id_org"),
        UniqueConstraint("session_id", "org_id", name="uq_reports_session_org"),
        CheckConstraint(
            "status IN ('queued', 'deriving', 'judging', 'validating', "
            "'ready', 'delayed', 'failed')",
            name="ck_reports_status",
        ),
        CheckConstraint("task_attempts >= 0", name="ck_reports_task_attempts_nonnegative"),
        CheckConstraint("provider_attempts >= 0", name="ck_reports_provider_attempts_nonnegative"),
        CheckConstraint("cost_microusd >= 0", name="ck_reports_cost_nonnegative"),
        Index("ix_reports_org_status_updated", "org_id", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", server_default="queued")
    schema_version: Mapped[str] = mapped_column(
        String(64),
        default="report.v1",
        server_default="report.v1",
    )
    derived_metrics: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    report_json: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOCUMENT, nullable=True)
    model_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_registry_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    prompt_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_snapshot_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rubric_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    rubric_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rubric_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    rubric_snapshot_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    task_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    provider_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_microusd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    task_enqueued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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
