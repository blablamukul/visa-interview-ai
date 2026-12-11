from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from backend.app.database import Base
from backend.app.ds160.registry import (
    DS160_DISCLAIMER,
    ds160_fields,
    ds160_sections,
)
from backend.app.models import CaseFieldClaim, CaseFile, DS160Form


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


def test_ds160_registry_is_unique_complete_and_guardrailed() -> None:
    sections = ds160_sections()
    fields = ds160_fields()
    required_sections = {
        "personal",
        "travel",
        "student_exchange",
        "contact",
        "family",
        "work_education",
        "funding",
        "history",
        "social",
    }

    assert len(sections) == 10
    assert len(fields) == 33
    assert sum(field.required for field in fields) == 15
    assert required_sections <= {section.id for section in sections}
    assert "confirmation" in {section.id for section in sections}
    assert len({field.id for field in fields}) == len(fields)
    assert len({field.field_key for field in fields}) == len(fields)
    assert all(field.field_key == f"ds160.{field.id}" for field in fields)
    assert all(
        field.what
        and field.expected_format
        and field.example
        and field.ds160_item
        and field.document_sources
        for field in fields
    )
    assert all(not field.editable for field in fields if field.section_id == "confirmation")
    assert "does not file" in DS160_DISCLAIMER
    assert "legal advice" in DS160_DISCLAIMER


def test_ds160_form_is_one_per_tenant_case_and_keeps_owner_fks() -> None:
    assert DS160Form.__tablename__ == "ds160_forms"
    assert set(DS160Form.__table__.columns.keys()) >= {
        "id",
        "org_id",
        "user_id",
        "case_file_id",
        "schema_version",
        "created_at",
        "updated_at",
    }
    assert (
        ("case_file_id", "user_id", "org_id"),
        ("case_files.id", "case_files.user_id", "case_files.org_id"),
    ) in _foreign_key_signatures("ds160_forms")
    assert (
        ("user_id", "org_id"),
        ("users.id", "users.org_id"),
    ) in _foreign_key_signatures("ds160_forms")
    assert ("case_file_id", "org_id") in _unique_signatures("ds160_forms")
    assert ("user_id", "org_id") not in _unique_signatures("ds160_forms")
    assert ("id", "user_id", "org_id") in _unique_signatures(CaseFile.__tablename__)
    checks = {
        constraint.name
        for constraint in DS160Form.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert "ck_ds160_forms_schema_version_positive" in checks


def test_case_claim_model_requires_receipts_for_ds160_extraction() -> None:
    assert CaseFieldClaim.__tablename__ == "case_field_claims"
    constraint = next(
        constraint
        for constraint in CaseFieldClaim.__table__.constraints
        if isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_case_field_claims_extracted_provenance"
    )
    sql = str(constraint.sqltext)
    assert "ds160_extracted" in sql
    assert "page IS NOT NULL" in sql
    assert "verbatim IS NOT NULL" in sql
