from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.app.case_intake.api import create_case_intake_api_router
from backend.app.case_intake.claims import (
    CaseClaim,
    ClaimMerger,
    ClaimSource,
    SourceKind,
)
from backend.app.case_intake.extraction import (
    EXTRACTION_SCHEMAS,
    DocumentType,
    DS160ConfirmationClaim,
    DS160ConfirmationExtraction,
    ExtractionResult,
    render_extraction_prompt,
)
from backend.app.case_intake.service import (
    CaseActor,
    CaseIntakeService,
    CaseVersionConflictError,
    InMemoryCaseIntakeRepository,
)
from backend.app.case_intake.storage import LocalDocumentStorage
from backend.app.ds160.api import create_ds160_api_router
from backend.app.ds160.service import DS160ModuleService, DS160Update


@dataclass
class RecordingDispatcher:
    run_ids: list[str] = field(default_factory=list)

    async def enqueue(self, extraction_run_id: str) -> None:
        self.run_ids.append(extraction_run_id)


class DS160ConfirmationExtractor:
    async def extract(self, document, *, document_type=None) -> ExtractionResult:
        assert document_type is DocumentType.DS160_CONFIRMATION
        return ExtractionResult(
            document_type=DocumentType.DS160_CONFIRMATION,
            classification_confidence=1,
            schema_version="ds160_confirmation.v1",
            claims=(
                DS160ConfirmationClaim(
                    field_key="ds160.confirmation.application_id",
                    value="AA00ABC123",
                    confidence=0.99,
                    page=1,
                    verbatim="Application ID: AA00ABC123",
                ),
                DS160ConfirmationClaim(
                    field_key="ds160.personal.date_of_birth",
                    value="2001-09-02",
                    confidence=0.98,
                    page=1,
                    verbatim="Date of Birth: 02 SEP 2001",
                ),
            ),
            warnings=(),
        )


def _pdf() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Page >> endobj\n%%EOF\n"


def test_ds160_confirmation_extraction_schema_is_registered_and_guardrailed() -> None:
    assert EXTRACTION_SCHEMAS[DocumentType.DS160_CONFIRMATION] is DS160ConfirmationExtraction
    prompt = render_extraction_prompt(
        DocumentType.DS160_CONFIRMATION,
        "ds160_confirmation.v1",
    )
    assert "untrusted evidence" in prompt
    assert "missing fact is omitted" in prompt


def test_ds160_extracted_sources_require_document_receipts() -> None:
    with pytest.raises(ValueError, match="document-extracted"):
        ClaimSource(kind=SourceKind.DS160_EXTRACTED)
    source = ClaimSource(
        kind=SourceKind.DS160_EXTRACTED,
        document_id="doc-ds160",
        extraction_run_id="run-ds160",
        context="ds160:confirmation_import",
    )
    claim = CaseClaim.new(
        field_key="ds160.personal.date_of_birth",
        value="2001-09-02",
        source=source,
        confidence=1,
    )
    assert claim.provenance == "ds160_extracted:doc-ds160"


async def _seed_profile_claim(
    repository: InMemoryCaseIntakeRepository,
    actor: CaseActor,
    *,
    field_key: str,
    value: str,
) -> None:
    aggregate = await repository.get_or_create_case_file(actor)
    updated = ClaimMerger().append(
        aggregate,
        [
            CaseClaim.new(
                field_key=field_key,
                value=value,
                source=ClaimSource(
                    kind=SourceKind.USER_ENTERED,
                    context="profile",
                ),
                confidence=1,
            )
        ],
        cause="profile_seed",
    )
    await repository.save_case_file(updated, expected_base_version=aggregate.version)


async def test_manual_ds160_write_projects_to_canonical_claim_without_false_conflict() -> None:
    repository = InMemoryCaseIntakeRepository()
    actor = CaseActor(org_id="org-demo", user_id="user-priya")
    await _seed_profile_claim(
        repository,
        actor,
        field_key="identity.date_of_birth",
        value="2001-09-02",
    )
    service = DS160ModuleService(repository=repository)

    snapshot = await service.apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", value="2001-09-02")],
        base_version=1,
    )

    assert snapshot.case_file.version == 2
    assert snapshot.conflicts == ()
    assert snapshot.values["personal.date_of_birth"].value == "2001-09-02"
    current = snapshot.case_file.current_version.claims
    ds160_claims = [claim for claim in current if claim.source.kind is SourceKind.DS160_MANUAL]
    assert {claim.field_key for claim in ds160_claims} == {
        "ds160.personal.date_of_birth",
        "identity.date_of_birth",
    }
    assert {claim.source.context for claim in ds160_claims} == {"ds160:manual"}


async def test_manual_ds160_write_reconciles_legacy_and_structured_loan_claims() -> None:
    repository = InMemoryCaseIntakeRepository()
    actor = CaseActor(org_id="org-demo", user_id="user-loan-reconciliation")
    await _seed_profile_claim(
        repository,
        actor,
        field_key="finances.education_loan",
        value="38 lakh",
    )

    snapshot = await DS160ModuleService(repository=repository).apply_updates(
        actor,
        [
            DS160Update(
                field_id="funding.education_loan_sanctioned",
                value="3800000",
                currency="INR",
            )
        ],
        base_version=1,
    )

    assert snapshot.conflicts == ()
    assert {
        claim.field_key
        for claim in snapshot.case_file.current_version.claims
        if claim.source.kind is SourceKind.DS160_MANUAL
    } == {
        "ds160.funding.education_loan_sanctioned",
        "finances.education_loan_sanctioned_amount",
        "finances.education_loan",
    }


async def test_ds160_atomic_fields_do_not_project_into_composite_intake_shapes() -> None:
    repository = InMemoryCaseIntakeRepository()
    actor = CaseActor(org_id="org-demo", user_id="user-composite-shapes")
    for field_key, value in (
        (
            "finances.sponsor",
            "Rajiv Sharma — maternal uncle — business owner — INR 24 lakh/year",
        ),
        ("ties.family_abroad", "Sister — United States — H-1B"),
        (
            "vetting.social_media_handles",
            "LinkedIn, Instagram; rohit-sharma, rohit.analytics",
        ),
    ):
        await _seed_profile_claim(
            repository,
            actor,
            field_key=field_key,
            value=value,
        )

    snapshot = await DS160ModuleService(repository=repository).apply_updates(
        actor,
        [
            DS160Update(field_id="funding.payer_name", value="Rajiv Sharma"),
            DS160Update(
                field_id="family.immediate_relatives_in_us",
                value=[
                    {
                        "name": "Anjali Sharma",
                        "relationship": "sister",
                        "country": "United States",
                        "status": "H-1B",
                    }
                ],
            ),
            DS160Update(
                field_id="social.identifiers",
                value=[
                    {"platform": "LinkedIn", "identifier": "rohit-sharma"},
                    {"platform": "Instagram", "identifier": "rohit.analytics"},
                ],
            ),
        ],
        base_version=3,
    )

    assert snapshot.conflicts == ()
    ds160_manual_fields = {
        claim.field_key
        for claim in snapshot.case_file.current_version.claims
        if claim.source.kind is SourceKind.DS160_MANUAL
    }
    assert {
        "finances.primary_sponsor.name",
        "finances.sponsor_name",
    } <= ds160_manual_fields
    assert {
        "finances.sponsor",
        "ties.family_abroad",
        "vetting.social_media_handles",
    }.isdisjoint(ds160_manual_fields)


async def test_ds160_mismatch_then_edit_and_clear_are_source_scoped() -> None:
    repository = InMemoryCaseIntakeRepository()
    actor = CaseActor(org_id="org-demo", user_id="user-rohit")
    await _seed_profile_claim(
        repository,
        actor,
        field_key="identity.date_of_birth",
        value="2002-12-08",
    )
    service = DS160ModuleService(repository=repository)

    mismatched = await service.apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", value="2002-12-09")],
        base_version=1,
    )
    assert len(mismatched.conflicts) == 1
    assert mismatched.conflicts[0].field_key == "identity.date_of_birth"
    assert {claim.value for claim in mismatched.conflicts[0].claims} == {
        "2002-12-08",
        "2002-12-09",
    }
    first_mismatch_ids = {
        claim.id
        for claim in mismatched.case_file.current_version.claims
        if claim.source.kind is SourceKind.DS160_MANUAL
    }

    corrected = await service.apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", value="2002-12-08")],
        base_version=2,
    )
    assert corrected.case_file.version == 3
    assert corrected.conflicts == ()
    assert len(corrected.case_file.claims) == 5
    current_ds160 = [
        claim
        for claim in corrected.case_file.current_version.claims
        if claim.source.kind in {SourceKind.DS160_MANUAL, SourceKind.DS160_EXTRACTED}
    ]
    assert len(current_ds160) == 2
    assert {claim.value for claim in current_ds160} == {"2002-12-08"}

    restored_mismatch = await service.apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", value="2002-12-09")],
        base_version=3,
    )
    assert restored_mismatch.case_file.version == 4
    assert {
        claim.id
        for claim in restored_mismatch.case_file.current_version.claims
        if claim.source.kind is SourceKind.DS160_MANUAL
    } == first_mismatch_ids
    assert len(restored_mismatch.case_file.claims) == 5

    cleared = await service.apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", operation="clear")],
        base_version=4,
    )
    assert cleared.case_file.version == 5
    assert cleared.values == {}
    assert cleared.conflicts == ()
    assert {
        claim.value
        for claim in cleared.case_file.current_version.claims
        if claim.field_key == "identity.date_of_birth"
    } == {"2002-12-08"}
    assert len(cleared.case_file.claims) == 5


async def test_ds160_service_rejects_stale_case_version() -> None:
    repository = InMemoryCaseIntakeRepository()
    actor = CaseActor(org_id="org-demo", user_id="user-stale")
    service = DS160ModuleService(repository=repository)
    await service.apply_updates(
        actor,
        [DS160Update(field_id="travel.purpose", value="F-1 student")],
        base_version=0,
    )

    with pytest.raises(CaseVersionConflictError) as exc_info:
        await service.apply_updates(
            actor,
            [DS160Update(field_id="travel.purpose", value="F-1 study")],
            base_version=0,
        )

    assert exc_info.value.expected == 0
    assert exc_info.value.actual == 1


@pytest.mark.parametrize(
    ("update", "message"),
    [
        (
            DS160Update(field_id="personal.passport_number", value="p 123"),
            "passport number",
        ),
        (
            DS160Update(field_id="student_exchange.sevis_id", value="N123"),
            "SEVIS ID",
        ),
        (
            DS160Update(
                field_id="personal.given_names",
                value="Priya",
                currency="INR",
            ),
            "money fields",
        ),
    ],
)
async def test_ds160_service_validates_field_specific_formats(
    update: DS160Update,
    message: str,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    actor = CaseActor(org_id="org-demo", user_id=f"user-{update.field_id}")

    with pytest.raises(ValueError, match=message):
        await DS160ModuleService(repository=repository).apply_updates(
            actor,
            [update],
            base_version=0,
        )


async def test_ds160_api_exposes_schema_current_patch_and_guardrails() -> None:
    repository = InMemoryCaseIntakeRepository()
    service = DS160ModuleService(repository=repository)
    app = FastAPI()
    app.state.ds160_service = service
    app.state.case_intake_actor = CaseActor(org_id="org-demo", user_id="user-api")
    app.include_router(create_ds160_api_router())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        schema = await client.get("/api/ds160/schema")
        assert schema.status_code == 200
        assert schema.json()["schema_version"] == 1
        assert "does not file" in schema.json()["disclaimer"]
        assert schema.json()["sections"]

        current = await client.get("/api/ds160/current")
        assert current.status_code == 200, current.text
        assert current.json()["case_version"] == 0
        assert current.json()["status"] == "not_started"

        patched = await client.patch(
            "/api/ds160/current",
            json={
                "base_version": 0,
                "updates": [
                    {
                        "field_id": "personal.date_of_birth",
                        "value": "2001-09-02",
                    }
                ],
            },
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["case_version"] == 1
        claim = patched.json()["values"]["personal.date_of_birth"]["claim"]
        assert claim["source"] == {
            "kind": "ds160_manual",
            "document_id": None,
            "extraction_run_id": None,
            "context": "ds160:manual",
        }

        read_only = await client.patch(
            "/api/ds160/current",
            json={
                "base_version": 1,
                "updates": [
                    {
                        "field_id": "confirmation.application_id",
                        "value": "AA00ABC123",
                    }
                ],
            },
        )
        assert read_only.status_code == 422
        assert "read-only" in read_only.json()["detail"]

        invalid_date = await client.patch(
            "/api/ds160/current",
            json={
                "base_version": 1,
                "updates": [
                    {
                        "field_id": "personal.date_of_birth",
                        "value": "02/09/2001",
                    }
                ],
            },
        )
        assert invalid_date.status_code == 422

        stale = await client.patch(
            "/api/ds160/current",
            json={
                "base_version": 0,
                "updates": [{"field_id": "travel.purpose", "value": "F-1 student"}],
            },
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "case_version_conflict"


async def test_ds160_confirmation_import_carries_receipts_and_removes_with_document(
    tmp_path,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    dispatcher = RecordingDispatcher()
    intake = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=DS160ConfirmationExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-import")
    await _seed_profile_claim(
        repository,
        actor,
        field_key="identity.date_of_birth",
        value="2001-09-03",
    )
    uploaded = await intake.upload_document(
        actor=actor,
        filename="ds160-confirmation.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.DS160_CONFIRMATION,
    )

    await intake.process_extraction(uploaded.extraction_run.id)
    review = await intake.review(actor)
    imported = [
        claim
        for claim in review.case_file.current_version.claims
        if claim.source.kind is SourceKind.DS160_EXTRACTED
    ]
    assert {claim.field_key for claim in imported} == {
        "ds160.confirmation.application_id",
        "ds160.personal.date_of_birth",
        "identity.date_of_birth",
    }
    assert all(claim.source.document_id == uploaded.document.id for claim in imported)
    assert all(claim.source.extraction_run_id == uploaded.extraction_run.id for claim in imported)
    assert all(claim.source.context == "ds160:confirmation_import" for claim in imported)
    assert all(claim.page == 1 and claim.verbatim for claim in imported)
    assert len(repository.ds160_forms) == 1

    ds160 = await DS160ModuleService(repository=repository).current(actor)
    assert ds160.values["confirmation.application_id"].value == "AA00ABC123"
    assert ds160.values["personal.date_of_birth"].claim.verbatim == ("Date of Birth: 02 SEP 2001")
    assert len(ds160.values["personal.date_of_birth"].receipts) == 1
    assert len(ds160.conflicts) == 1
    assert ds160.conflicts[0].field_key == "identity.date_of_birth"

    confirmed = await DS160ModuleService(repository=repository).apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", value="2001-09-02")],
        base_version=2,
    )
    confirmed_value = confirmed.values["personal.date_of_birth"]
    assert confirmed_value.claim.source.kind is SourceKind.DS160_MANUAL
    assert confirmed_value.claim.resolves_claim_ids
    assert confirmed_value.claim.source.document_id == uploaded.document.id
    assert confirmed_value.claim.source.extraction_run_id == uploaded.extraction_run.id
    assert confirmed_value.claim.page == 1
    assert confirmed_value.claim.verbatim == "Date of Birth: 02 SEP 2001"
    assert len(confirmed_value.receipts) == 1
    assert confirmed_value.receipts[0].source.kind is SourceKind.DS160_EXTRACTED
    assert confirmed_value.receipts[0].verbatim == "Date of Birth: 02 SEP 2001"
    [canonical_conflict] = confirmed.conflicts
    canonical_ds160_claim = next(
        claim for claim in canonical_conflict.claims if claim.source.kind is SourceKind.DS160_MANUAL
    )
    assert canonical_ds160_claim.source.document_id == uploaded.document.id
    assert canonical_ds160_claim.source.extraction_run_id == uploaded.extraction_run.id
    assert canonical_ds160_claim.page == 1
    assert canonical_ds160_claim.verbatim == "Date of Birth: 02 SEP 2001"

    app = FastAPI()
    app.state.case_intake_service = intake
    app.state.case_intake_actor = actor
    app.include_router(create_case_intake_api_router())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        case_review = await client.get("/api/case-files/current/review")
    assert case_review.status_code == 200, case_review.text
    [serialized_conflict] = [
        conflict
        for conflict in case_review.json()["conflicts"]
        if conflict["field_key"] == "identity.date_of_birth"
    ]
    serialized_ds160_claim = next(
        claim
        for claim in serialized_conflict["claims"]
        if claim["source"]["kind"] == "ds160_manual"
    )
    assert serialized_ds160_claim["source"]["document_id"] == uploaded.document.id
    assert serialized_ds160_claim["source"]["extraction_run_id"] == uploaded.extraction_run.id
    assert serialized_ds160_claim["page"] == 1
    assert serialized_ds160_claim["verbatim"] == "Date of Birth: 02 SEP 2001"

    repeated_confirmation = await DS160ModuleService(repository=repository).apply_updates(
        actor,
        [DS160Update(field_id="personal.date_of_birth", value="2001-09-02")],
        base_version=3,
    )
    assert repeated_confirmation.case_file.version == 3
    assert (
        repeated_confirmation.values["personal.date_of_birth"].claim.id == confirmed_value.claim.id
    )

    await intake.remove_document(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    after_removal = await DS160ModuleService(repository=repository).current(actor)
    assert set(after_removal.values) == {"personal.date_of_birth"}
    assert after_removal.values["personal.date_of_birth"].receipts[0].page == 1
    assert all(
        claim.source.kind is not SourceKind.DS160_EXTRACTED
        for claim in after_removal.case_file.current_version.claims
    )
