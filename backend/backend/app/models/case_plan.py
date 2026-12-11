from __future__ import annotations

from datetime import datetime
from decimal import Decimal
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
    Numeric,
    PrimaryKeyConstraint,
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
EMPTY_JSON = text("'{}'::jsonb")
EMPTY_ARRAY = text("'[]'::jsonb")


class CaseFile(Base):
    __tablename__ = "case_files"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_case_files_user_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "org_id", name="uq_case_files_id_org"),
        UniqueConstraint("id", "user_id", "org_id", name="uq_case_files_id_user_org"),
        UniqueConstraint(
            "user_id",
            "org_id",
            "visa_type",
            name="uq_case_files_user_org_visa_type",
        ),
        CheckConstraint("current_version >= 0", name="ck_case_files_current_version_nonnegative"),
        CheckConstraint(
            "completeness >= 0 AND completeness <= 100",
            name="ck_case_files_completeness_range",
        ),
        Index("ix_case_files_org_status_updated", "org_id", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    visa_type: Mapped[str] = mapped_column(String(32), default="F1", server_default="F1")
    status: Mapped[str] = mapped_column(String(32), default="draft", server_default="draft")
    current_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    completeness: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    onboarding_step: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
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


class CaseFileVersion(Base):
    """Immutable materialized case snapshot used by plans, sessions, and judges."""

    __tablename__ = "case_file_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["case_file_id", "org_id"],
            ["case_files.id", "case_files.org_id"],
            name="fk_case_file_versions_case_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "org_id", name="uq_case_file_versions_id_org"),
        UniqueConstraint(
            "case_file_id",
            "org_id",
            "version",
            name="uq_case_file_versions_case_org_version",
        ),
        CheckConstraint("version > 0", name="ck_case_file_versions_version_positive"),
        CheckConstraint("schema_version > 0", name="ck_case_file_versions_schema_positive"),
        CheckConstraint(
            "completeness >= 0 AND completeness <= 100",
            name="ck_case_file_versions_completeness_range",
        ),
        CheckConstraint(
            "char_length(content_sha256) = 64",
            name="ck_case_file_versions_content_sha256_length",
        ),
        Index("ix_case_file_versions_org_created", "org_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    case_file_id: Mapped[str] = mapped_column(String(32), index=True)
    version: Mapped[int] = mapped_column(Integer)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    claim_ids: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    resolved_data: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    conflicts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    archetypes: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    completeness: Mapped[int] = mapped_column(Integer)
    cause: Mapped[str] = mapped_column(String(128))
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CaseDocument(Base):
    __tablename__ = "case_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["case_file_id", "org_id"],
            ["case_files.id", "case_files.org_id"],
            name="fk_case_documents_case_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "org_id", name="uq_case_documents_id_org"),
        UniqueConstraint(
            "case_file_id",
            "sha256",
            name="uq_case_documents_case_sha256",
        ),
        CheckConstraint("size_bytes > 0", name="ck_case_documents_size_positive"),
        CheckConstraint("char_length(sha256) = 64", name="ck_case_documents_sha256_length"),
        Index("ix_case_documents_org_status_created", "org_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    case_file_id: Mapped[str] = mapped_column(String(32), index=True)
    original_filename: Mapped[str] = mapped_column(String(512))
    safe_filename: Mapped[str] = mapped_column(String(160))
    media_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    gcs_uri: Mapped[str] = mapped_column(String(2048))
    object_generation: Mapped[str | None] = mapped_column(String(64), nullable=True)
    declared_doc_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detected_doc_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="uploaded", server_default="uploaded")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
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


class DocumentExtractionRun(Base):
    __tablename__ = "document_extraction_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["case_document_id", "org_id"],
            ["case_documents.id", "case_documents.org_id"],
            name="fk_document_extraction_runs_document_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "org_id", name="uq_document_extraction_runs_id_org"),
        UniqueConstraint(
            "id",
            "case_document_id",
            "org_id",
            name="uq_document_extraction_runs_id_document_org",
        ),
        UniqueConstraint(
            "case_document_id",
            "idempotency_key",
            name="uq_document_extraction_runs_document_idempotency",
        ),
        CheckConstraint("attempt > 0", name="ck_document_extraction_runs_attempt_positive"),
        CheckConstraint(
            "classification_confidence IS NULL OR "
            "(classification_confidence >= 0 AND classification_confidence <= 1)",
            name="ck_document_extraction_runs_confidence_range",
        ),
        Index(
            "ix_document_extraction_runs_org_status_created",
            "org_id",
            "status",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    case_document_id: Mapped[str] = mapped_column(String(32), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="queued", server_default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    provider: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(255))
    prompt_version: Mapped[str] = mapped_column(String(64))
    extraction_schema_version: Mapped[str] = mapped_column(String(64))
    classification_confidence: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 4),
        nullable=True,
    )
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOCUMENT, nullable=True)
    warnings_json: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    input_sha256: Mapped[str] = mapped_column(String(64))
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_microusd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    latency_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CaseFieldClaim(Base):
    """Append-only evidence claim; competing values intentionally coexist."""

    __tablename__ = "case_field_claims"
    __table_args__ = (
        ForeignKeyConstraint(
            ["case_file_id", "org_id", "introduced_in_version"],
            [
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ],
            name="fk_case_field_claims_case_version_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["document_id", "org_id"],
            ["case_documents.id", "case_documents.org_id"],
            name="fk_case_field_claims_document_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["extraction_run_id", "document_id", "org_id"],
            [
                "document_extraction_runs.id",
                "document_extraction_runs.case_document_id",
                "document_extraction_runs.org_id",
            ],
            name="fk_case_field_claims_extraction_document_org",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "org_id", name="uq_case_field_claims_id_org"),
        UniqueConstraint(
            "case_file_id",
            "fingerprint_sha256",
            name="uq_case_field_claims_fingerprint",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_case_field_claims_confidence_range",
        ),
        CheckConstraint(
            "page IS NULL OR page > 0",
            name="ck_case_field_claims_page_positive",
        ),
        CheckConstraint(
            "(source_kind <> 'extracted' OR "
            "(document_id IS NOT NULL AND extraction_run_id IS NOT NULL)) AND "
            "(source_kind <> 'ds160_extracted' OR "
            "(document_id IS NOT NULL AND extraction_run_id IS NOT NULL "
            "AND page IS NOT NULL AND verbatim IS NOT NULL))",
            name="ck_case_field_claims_extracted_provenance",
        ),
        CheckConstraint(
            "char_length(fingerprint_sha256) = 64",
            name="ck_case_field_claims_fingerprint_length",
        ),
        Index(
            "ix_case_field_claims_case_field_entity",
            "case_file_id",
            "field_key",
            "entity_key",
        ),
        Index("ix_case_field_claims_org_created", "org_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    case_file_id: Mapped[str] = mapped_column(String(32), index=True)
    introduced_in_version: Mapped[int] = mapped_column(Integer)
    field_key: Mapped[str] = mapped_column(String(160))
    entity_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    value_json: Mapped[Any] = mapped_column(JSON_DOCUMENT)
    normalized_value: Mapped[str] = mapped_column(Text)
    display_value: Mapped[str] = mapped_column(Text)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(32))
    document_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    extraction_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_context: Mapped[str | None] = mapped_column(String(128), nullable=True)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verbatim: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_confirmed: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
    )
    resolves_claim_ids: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    fingerprint_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class CaseConflictExposure(Base):
    """Evidence that the owner was rendered one exact actionable conflict."""

    __tablename__ = "case_conflict_exposures"
    __table_args__ = (
        ForeignKeyConstraint(
            ["case_file_id", "org_id", "case_file_version"],
            [
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ],
            name="fk_case_conflict_exposures_case_version_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_case_conflict_exposures_user_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "org_id",
            "user_id",
            "case_file_id",
            "conflict_fingerprint",
            name="uq_case_conflict_exposures_owner_fingerprint",
        ),
        CheckConstraint(
            "case_file_version > 0",
            name="ck_case_conflict_exposures_version_positive",
        ),
        CheckConstraint(
            "char_length(conflict_fingerprint) = 64",
            name="ck_case_conflict_exposures_fingerprint_length",
        ),
        Index(
            "ix_case_conflict_exposures_case_fingerprint",
            "org_id",
            "case_file_id",
            "conflict_fingerprint",
        ),
        Index(
            "ix_case_conflict_exposures_owner_case",
            "org_id",
            "user_id",
            "case_file_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    case_file_id: Mapped[str] = mapped_column(String(32), index=True)
    case_file_version: Mapped[int] = mapped_column(Integer)
    field_key: Mapped[str] = mapped_column(String(160))
    entity_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    claim_ids: Mapped[list[str]] = mapped_column(JSON_DOCUMENT)
    conflict_fingerprint: Mapped[str] = mapped_column(String(64))
    exposed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class QuestionBankEntry(Base):
    __tablename__ = "question_bank_entries"
    __table_args__ = (
        PrimaryKeyConstraint("id", "version", name="pk_question_bank_entries"),
        CheckConstraint("version > 0", name="ck_question_bank_entries_version_positive"),
        CheckConstraint(
            "difficulty >= 1 AND difficulty <= 5",
            name="ck_question_bank_entries_difficulty_range",
        ),
        Index(
            "ix_question_bank_visa_category_active",
            "visa_type",
            "category",
            "active",
        ),
    )

    id: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    visa_type: Mapped[str] = mapped_column(String(32), default="F1", server_default="F1")
    category: Mapped[str] = mapped_column(String(64))
    question_text: Mapped[str] = mapped_column(Text)
    intent: Mapped[str] = mapped_column(Text)
    follow_up_chains: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    trigger_conditions: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    red_flag_mappings: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    difficulty: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    source_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class Persona(Base):
    __tablename__ = "personas"
    __table_args__ = (
        PrimaryKeyConstraint("id", "version", name="pk_personas"),
        CheckConstraint("version > 0", name="ck_personas_version_positive"),
        CheckConstraint("patience_ms > 0", name="ck_personas_patience_positive"),
        CheckConstraint("want_grace_ms >= 0", name="ck_personas_want_grace_nonnegative"),
        Index("ix_personas_active", "active"),
    )

    id: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    display_name: Mapped[str] = mapped_column(String(128))
    temperament: Mapped[str] = mapped_column(String(255))
    prompt_fragment: Mapped[str] = mapped_column(Text)
    patience_ms: Mapped[int] = mapped_column(Integer)
    want_grace_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    interruption_style: Mapped[str] = mapped_column(String(128))
    pace: Mapped[str] = mapped_column(String(32))
    provider_voices: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    default_realism: Mapped[str] = mapped_column(
        String(32),
        default="standard",
        server_default="standard",
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class ModelRegistryEntry(Base):
    __tablename__ = "model_registry"
    __table_args__ = (
        PrimaryKeyConstraint("role", "version", name="pk_model_registry"),
        CheckConstraint("version > 0", name="ck_model_registry_version_positive"),
        Index("ix_model_registry_role_active", "role", "active"),
    )

    role: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(255))
    params: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    fallback_chain: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    pricing: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    kill_switched: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class PromptRegistryEntry(Base):
    __tablename__ = "prompt_registry"
    __table_args__ = (
        PrimaryKeyConstraint("prompt_key", "version", name="pk_prompt_registry"),
        CheckConstraint("version > 0", name="ck_prompt_registry_version_positive"),
        CheckConstraint(
            "char_length(content_sha256) = 64",
            name="ck_prompt_registry_content_sha256_length",
        ),
        Index("ix_prompt_registry_role_active", "role", "active"),
    )

    prompt_key: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(64))
    template: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )


class InterviewPlan(Base):
    __tablename__ = "interview_plans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_interview_plans_user_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["case_file_id", "org_id", "case_file_version"],
            [
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ],
            name="fk_interview_plans_case_version_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["persona_id", "persona_version"],
            ["personas.id", "personas.version"],
            name="fk_interview_plans_persona_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["planner_model_role", "planner_model_version"],
            ["model_registry.role", "model_registry.version"],
            name="fk_interview_plans_model_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["planner_prompt_key", "planner_prompt_version"],
            ["prompt_registry.prompt_key", "prompt_registry.version"],
            name="fk_interview_plans_prompt_version",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "org_id", name="uq_interview_plans_id_org"),
        UniqueConstraint(
            "reserved_session_id",
            "org_id",
            name="uq_interview_plans_reserved_session_org",
        ),
        CheckConstraint("plan_schema_version > 0", name="ck_interview_plans_schema_positive"),
        CheckConstraint(
            "time_budget_sec > 0 AND time_budget_sec <= 480",
            name="ck_interview_plans_time_budget",
        ),
        CheckConstraint(
            "(planner_model_role IS NULL AND planner_model_version IS NULL) OR "
            "(planner_model_role IS NOT NULL AND planner_model_version IS NOT NULL)",
            name="ck_interview_plans_model_version_pair",
        ),
        CheckConstraint(
            "(planner_prompt_key IS NULL AND planner_prompt_version IS NULL) OR "
            "(planner_prompt_key IS NOT NULL AND planner_prompt_version IS NOT NULL)",
            name="ck_interview_plans_prompt_version_pair",
        ),
        Index("ix_interview_plans_org_status_created", "org_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    reserved_session_id: Mapped[str] = mapped_column(String(32))
    case_file_id: Mapped[str] = mapped_column(String(32), index=True)
    case_file_version: Mapped[int] = mapped_column(Integer)
    persona_id: Mapped[str] = mapped_column(String(64))
    persona_version: Mapped[int] = mapped_column(Integer)
    session_kind: Mapped[str] = mapped_column(
        String(32),
        default="interview",
        server_default="interview",
    )
    status: Mapped[str] = mapped_column(String(32), default="pending", server_default="pending")
    plan_schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    time_budget_sec: Mapped[int] = mapped_column(Integer, default=240, server_default="240")
    plan_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    selected_question_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    selected_claim_refs: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT,
        default=list,
        server_default=EMPTY_ARRAY,
    )
    planner_model_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    planner_model_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    planner_model_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    planner_prompt_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    planner_prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    planner_prompt_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    input_sha256: Mapped[str] = mapped_column(String(64))
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AIInvocation(Base):
    __tablename__ = "ai_invocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["users.id", "users.org_id"],
            name="fk_ai_invocations_user_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["session_id", "org_id"],
            ["interview_sessions.id", "interview_sessions.org_id"],
            name="fk_ai_invocations_session_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["plan_id", "org_id"],
            ["interview_plans.id", "interview_plans.org_id"],
            name="fk_ai_invocations_plan_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["case_document_id", "org_id"],
            ["case_documents.id", "case_documents.org_id"],
            name="fk_ai_invocations_document_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["extraction_run_id", "case_document_id", "org_id"],
            [
                "document_extraction_runs.id",
                "document_extraction_runs.case_document_id",
                "document_extraction_runs.org_id",
            ],
            name="fk_ai_invocations_extraction_document_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["case_file_id", "org_id", "case_file_version"],
            [
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ],
            name="fk_ai_invocations_case_version_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["role", "model_registry_version"],
            ["model_registry.role", "model_registry.version"],
            name="fk_ai_invocations_model_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["prompt_key", "prompt_version"],
            ["prompt_registry.prompt_key", "prompt_registry.version"],
            name="fk_ai_invocations_prompt_version",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "org_id", name="uq_ai_invocations_id_org"),
        CheckConstraint("input_tokens >= 0", name="ck_ai_invocations_input_tokens_nonnegative"),
        CheckConstraint("output_tokens >= 0", name="ck_ai_invocations_output_tokens_nonnegative"),
        CheckConstraint("cost_microusd >= 0", name="ck_ai_invocations_cost_nonnegative"),
        CheckConstraint("latency_ms >= 0", name="ck_ai_invocations_latency_nonnegative"),
        CheckConstraint(
            "(model_registry_version IS NULL) OR (role IS NOT NULL)",
            name="ck_ai_invocations_model_version_pair",
        ),
        CheckConstraint(
            "(prompt_key IS NULL AND prompt_version IS NULL) OR "
            "(prompt_key IS NOT NULL AND prompt_version IS NOT NULL)",
            name="ck_ai_invocations_prompt_version_pair",
        ),
        Index("ix_ai_invocations_org_role_created", "org_id", "role", "created_at"),
        Index("ix_ai_invocations_session_created", "session_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    plan_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    case_file_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    case_file_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    case_document_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    extraction_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    role: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(255))
    model_registry_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT,
        default=dict,
        server_default=EMPTY_JSON,
    )
    prompt_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_snapshot_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_sha256: Mapped[str] = mapped_column(String(64))
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_microusd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    latency_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
