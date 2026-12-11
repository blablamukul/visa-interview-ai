from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base
from backend.app.models.base import new_id, utcnow


class DS160Form(Base):
    """One schema-version anchor for a case's append-only DS-160 claims."""

    __tablename__ = "ds160_forms"
    __table_args__ = (
        ForeignKeyConstraint(
            ["case_file_id", "user_id", "org_id"],
            ["case_files.id", "case_files.user_id", "case_files.org_id"],
            name="fk_ds160_forms_case_user_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_ds160_forms_user_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "org_id", name="uq_ds160_forms_id_org"),
        UniqueConstraint("case_file_id", "org_id", name="uq_ds160_forms_case_org"),
        CheckConstraint("schema_version > 0", name="ck_ds160_forms_schema_version_positive"),
        Index("ix_ds160_forms_owner_case", "org_id", "user_id", "case_file_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    case_file_id: Mapped[str] = mapped_column(String(32), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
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
