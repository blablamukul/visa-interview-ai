from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from backend.app.database import Base
from backend.app.models import (
    AIInvocation,
    CaseDocument,
    CaseFieldClaim,
    CaseFile,
    CaseFileVersion,
    DocumentExtractionRun,
    InterviewPlan,
    InterviewSession,
    ModelRegistryEntry,
    Persona,
    PromptRegistryEntry,
    QuestionBankEntry,
    User,
)

REQUIRED_M2_TABLES = {
    "case_files",
    "case_file_versions",
    "case_documents",
    "document_extraction_runs",
    "case_field_claims",
    "question_bank_entries",
    "personas",
    "model_registry",
    "prompt_registry",
    "interview_plans",
    "ai_invocations",
}


def _foreign_key_signatures(table_name: str) -> set[tuple[tuple[str, ...], tuple[str, ...]]]:
    table = Base.metadata.tables[table_name]
    return {
        (
            tuple(constraint.column_keys),
            tuple(element.target_fullname for element in constraint.elements),
        )
        for constraint in table.constraints
        if isinstance(constraint, ForeignKeyConstraint)
    }


def _unique_signatures(table_name: str) -> set[tuple[str, ...]]:
    table = Base.metadata.tables[table_name]
    return {
        tuple(constraint.columns.keys())
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _check_names(table_name: str) -> set[str | None]:
    table = Base.metadata.tables[table_name]
    return {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }


def test_m2_model_registry_exposes_every_case_and_plan_table() -> None:
    assert REQUIRED_M2_TABLES <= set(Base.metadata.tables)
    assert {
        CaseFile.__tablename__,
        CaseFileVersion.__tablename__,
        CaseDocument.__tablename__,
        DocumentExtractionRun.__tablename__,
        CaseFieldClaim.__tablename__,
        QuestionBankEntry.__tablename__,
        Persona.__tablename__,
        ModelRegistryEntry.__tablename__,
        PromptRegistryEntry.__tablename__,
        InterviewPlan.__tablename__,
        AIInvocation.__tablename__,
    } == REQUIRED_M2_TABLES


def test_case_versions_and_claims_are_append_only_conflict_aware_snapshots() -> None:
    version_columns = set(CaseFileVersion.__table__.columns.keys())
    claim_columns = set(CaseFieldClaim.__table__.columns.keys())

    assert "updated_at" not in version_columns
    assert "updated_at" not in claim_columns
    assert {
        "claim_ids",
        "resolved_data",
        "conflicts",
        "archetypes",
        "content_sha256",
    } <= version_columns
    assert {
        "field_key",
        "entity_key",
        "value_json",
        "normalized_value",
        "source_kind",
        "document_id",
        "extraction_run_id",
        "introduced_in_version",
        "fingerprint_sha256",
    } <= claim_columns
    assert (
        "case_file_id",
        "org_id",
        "version",
    ) in _unique_signatures("case_file_versions")
    assert (
        "case_file_id",
        "fingerprint_sha256",
    ) in _unique_signatures("case_field_claims")
    assert "ck_case_field_claims_extracted_provenance" in _check_names("case_field_claims")

    # Competing values for one field remain legal rows. Only an identical
    # source/value fingerprint is deduplicated.
    uniqueness = _unique_signatures("case_field_claims")
    assert ("case_file_id", "field_key", "entity_key") not in uniqueness
    documented = CaseFieldClaim(
        id="claim-documented",
        org_id="org-arjun",
        case_file_id="case-arjun",
        introduced_in_version=1,
        field_key="finances.education_loan",
        entity_key="bank-of-ashwapur",
        value_json={"amount_inr": 3_800_000},
        normalized_value="3800000 INR",
        display_value="₹38 lakh",
        source_kind="extracted",
        document_id="doc-loan",
        extraction_run_id="run-loan",
        confidence=0.98,
        fingerprint_sha256="1" * 64,
    )
    self_reported = CaseFieldClaim(
        id="claim-user",
        org_id="org-arjun",
        case_file_id="case-arjun",
        introduced_in_version=2,
        field_key="finances.education_loan",
        entity_key="bank-of-ashwapur",
        value_json={"amount_inr": 4_000_000},
        normalized_value="4000000 INR",
        display_value="₹40 lakh",
        source_kind="user_entered",
        source_context="gap_fill",
        confidence=1,
        fingerprint_sha256="2" * 64,
    )
    assert documented.normalized_value != self_reported.normalized_value


def test_user_preferences_and_session_references_are_tenant_safe_and_version_exact() -> None:
    assert "preferences" in User.__table__.columns
    session_columns = set(InterviewSession.__table__.columns.keys())
    assert {
        "case_file_id",
        "case_file_version",
        "case_snapshot",
        "persona_version",
        "persona_snapshot",
        "plan_schema_version",
        "plan_snapshot",
        "prompt_snapshot",
        "prompt_snapshot_sha256",
    } <= session_columns

    session_fks = _foreign_key_signatures("interview_sessions")
    assert (
        ("case_file_id", "org_id", "case_file_version"),
        (
            "case_file_versions.case_file_id",
            "case_file_versions.org_id",
            "case_file_versions.version",
        ),
    ) in session_fks
    assert (
        ("plan_id", "org_id"),
        ("interview_plans.id", "interview_plans.org_id"),
    ) in session_fks
    assert (
        ("persona_id", "persona_version"),
        ("personas.id", "personas.version"),
    ) in session_fks
    assert "ck_interview_sessions_case_version_pair" in _check_names("interview_sessions")
    assert "ck_interview_sessions_persona_version_pair" in _check_names("interview_sessions")
    assert "ck_interview_sessions_plan_version_pair" in _check_names("interview_sessions")
    assert "ck_interview_sessions_transcript_status" in _check_names("interview_sessions")
    assert "ck_interview_sessions_announced_verdict" in _check_names("interview_sessions")


def test_every_user_owned_m2_reference_keeps_org_in_its_foreign_key() -> None:
    expected = {
        "case_files": (
            ("user_id", "org_id"),
            ("users.id", "users.org_id"),
        ),
        "case_file_versions": (
            ("case_file_id", "org_id"),
            ("case_files.id", "case_files.org_id"),
        ),
        "case_documents": (
            ("case_file_id", "org_id"),
            ("case_files.id", "case_files.org_id"),
        ),
        "document_extraction_runs": (
            ("case_document_id", "org_id"),
            ("case_documents.id", "case_documents.org_id"),
        ),
        "case_field_claims": (
            ("case_file_id", "org_id", "introduced_in_version"),
            (
                "case_file_versions.case_file_id",
                "case_file_versions.org_id",
                "case_file_versions.version",
            ),
        ),
        "interview_plans": (
            ("user_id", "org_id"),
            ("users.id", "users.org_id"),
        ),
        "ai_invocations": (
            ("session_id", "org_id"),
            ("interview_sessions.id", "interview_sessions.org_id"),
        ),
    }
    for table_name, signature in expected.items():
        assert signature in _foreign_key_signatures(table_name)


def test_versioned_global_configuration_uses_positive_versions() -> None:
    for table in (
        QuestionBankEntry.__table__,
        Persona.__table__,
        ModelRegistryEntry.__table__,
        PromptRegistryEntry.__table__,
    ):
        assert "version" in table.columns
        assert "updated_at" not in table.columns
        assert any(
            isinstance(constraint, CheckConstraint)
            and constraint.name is not None
            and constraint.name.endswith("version_positive")
            for constraint in table.constraints
        )


def test_pending_plan_can_be_reserved_before_structured_output_is_ready() -> None:
    plan = InterviewPlan(
        id="plan-pending",
        org_id="org-arjun",
        user_id="user-arjun",
        reserved_session_id="session-reserved",
        case_file_id="case-arjun",
        case_file_version=2,
        persona_id="neutral",
        persona_version=1,
        input_sha256="a" * 64,
    )

    assert plan.output_sha256 is None
    assert str(InterviewPlan.__table__.columns.status.server_default.arg) == "pending"
    assert InterviewPlan.__table__.columns.plan_json.server_default is not None
    assert InterviewPlan.__table__.columns.output_sha256.nullable is True
