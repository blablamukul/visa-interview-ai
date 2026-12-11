from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from backend.app.case_intake.claims import SourceKind
from backend.app.case_intake.extraction import (
    DocumentType,
    ExtractionResult,
    LoanSanctionClaim,
)
from backend.app.case_intake.service import (
    DOCUMENT_DETACHMENT_LEASE_DURATION,
    EXTRACTION_RUN_LEASE_DURATION,
    CaseActor,
    CaseConflictResolutionError,
    CaseFieldUpdate,
    CaseFinalizationBlockedError,
    CaseIntakeService,
    CaseVersionConflictError,
    DocumentExtractionRunConflictError,
    DocumentProcessingError,
    ExtractionRunInProgressError,
    InMemoryCaseIntakeRepository,
)
from backend.app.case_intake.storage import LocalDocumentStorage


@dataclass
class RecordingDispatcher:
    run_ids: list[str] = field(default_factory=list)

    async def enqueue(self, extraction_run_id: str) -> None:
        self.run_ids.append(extraction_run_id)


@dataclass
class MutableClock:
    current: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __call__(self) -> datetime:
        return self.current

    def advance(self, duration: timedelta) -> None:
        self.current += duration


class LoanExtractor:
    async def extract(self, document, *, document_type=None) -> ExtractionResult:
        assert document_type in {None, DocumentType.LOAN_SANCTION_LETTER}
        return ExtractionResult(
            document_type=DocumentType.LOAN_SANCTION_LETTER,
            classification_confidence=0.99,
            schema_version="loan_sanction_letter.v1",
            claims=(
                LoanSanctionClaim(
                    field_key="finances.education_loan",
                    value="3800000",
                    currency="INR",
                    entity_key="bank-of-ashwapur",
                    confidence=0.98,
                    page=1,
                    verbatim="Education loan sanctioned: INR 38,00,000",
                ),
            ),
            warnings=(),
        )


class ChangingLoanExtractor:
    def __init__(self) -> None:
        self.values = iter(("3800000", "4200000"))

    async def extract(self, document, *, document_type=None) -> ExtractionResult:
        value = next(self.values)
        return ExtractionResult(
            document_type=DocumentType.LOAN_SANCTION_LETTER,
            classification_confidence=0.99,
            schema_version="loan_sanction_letter.v1",
            claims=(
                LoanSanctionClaim(
                    field_key="finances.education_loan",
                    value=value,
                    currency="INR",
                    entity_key="bank-of-ashwapur",
                    confidence=0.98,
                    page=1,
                    verbatim=f"Education loan sanctioned: INR {value}",
                ),
            ),
            warnings=(),
        )


class EmptyLoanExtractor:
    async def extract(self, document, *, document_type=None) -> ExtractionResult:
        assert document_type in {None, DocumentType.LOAN_SANCTION_LETTER}
        return ExtractionResult(
            document_type=DocumentType.LOAN_SANCTION_LETTER,
            classification_confidence=0.99,
            schema_version="loan_sanction_letter.v1",
            claims=(),
            warnings=(),
        )


def _pdf() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Page >> endobj\n%%EOF\n"


async def test_upload_and_worker_processing_are_idempotent_and_version_the_case(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    dispatcher = RecordingDispatcher()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")

    first = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    duplicate = await service.upload_document(
        actor=actor,
        filename="same-loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    assert duplicate.document.id == first.document.id
    assert duplicate.extraction_run.id == first.extraction_run.id
    assert dispatcher.run_ids == [first.extraction_run.id]

    completed = await service.process_extraction(first.extraction_run.id)
    repeated = await service.process_extraction(first.extraction_run.id)

    assert completed.status == "succeeded"
    assert repeated.status == "succeeded"
    review = await service.review(actor)
    assert review.case_file.version == 1
    assert len(review.case_file.claims) == 1
    assert review.documents[0].status == "done"


async def test_empty_extraction_completes_without_materializing_a_case_version(
    tmp_path,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=EmptyLoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-empty", user_id="user-empty")
    uploaded = await service.upload_document(
        actor=actor,
        filename="empty-loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    completed = await service.process_extraction(uploaded.extraction_run.id)
    review = await service.review(actor)

    assert completed.status == "succeeded"
    assert review.case_file.version == 0
    assert review.case_file.versions == ()
    assert review.documents[0].status == "needs_review"
    assert review.documents[0].review_required is True


async def test_gap_fill_adds_a_new_source_claim_without_overwriting_extraction(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    dispatcher = RecordingDispatcher()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    await service.process_extraction(uploaded.extraction_run.id)

    updated = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="4000000",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source_context="gap_fill",
            )
        ],
    )

    assert updated.version == 2
    assert len(updated.claims) == 2
    conflict = updated.current_version.conflicts[0]
    assert conflict.status == "unresolved"
    assert {claim.value for claim in conflict.claims} == {"3800000", "4000000"}


async def test_conflict_resolution_derives_the_selected_claim_and_targets_every_active_claim(
    tmp_path,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-conflict-resolution")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    await service.process_extraction(uploaded.extraction_run.id)
    conflicted = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan_sanctioned_amount",
                value="4000000",
                currency="INR",
                source_context="gap_fill",
            ),
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="4000000",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source_context="gap_fill",
            ),
        ],
        base_version=1,
    )
    conflict = conflicted.current_version.conflicts[0]
    selected = next(claim for claim in conflict.claims if claim.source.kind is SourceKind.EXTRACTED)

    review = await service.resolve_conflict(
        actor,
        base_version=conflicted.version,
        field_key=conflict.field_key,
        entity_key=conflict.entity_key,
        selected_claim_id=selected.id,
    )

    resolved = review.case_file
    resolver = resolved.current_version.claims[-1]
    projected = next(
        claim
        for claim in resolved.current_version.claims
        if claim.field_key == "finances.education_loan_sanctioned_amount"
        and claim.source.context == "conflict_resolution_projection"
    )
    assert resolved.version == conflicted.version + 1
    assert resolved.current_version.resolved_data[conflict.field_key]["value"] == selected.value
    assert (
        resolved.current_version.resolved_data["finances.education_loan_sanctioned_amount"]["value"]
        == selected.value
    )
    assert resolved.current_version.conflicts[0].status == "resolved"
    assert resolver.value == selected.value
    assert resolver.currency == selected.currency
    assert resolver.source.document_id == selected.source.document_id
    assert resolver.source.extraction_run_id == selected.source.extraction_run_id
    assert resolver.page == selected.page
    assert resolver.verbatim == selected.verbatim
    assert set(resolver.resolves_claim_ids) == {claim.id for claim in conflict.claims}
    assert projected.value == selected.value
    assert projected.currency == selected.currency
    assert projected.source.kind is selected.source.kind
    assert projected.source.document_id == selected.source.document_id
    assert projected.page == selected.page
    assert projected.verbatim == selected.verbatim
    assert projected.resolves_claim_ids


async def test_generic_updates_cannot_resolve_an_existing_active_conflict(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-conflict-backdoor")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    conflicted = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                value="4000000",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source_context="gap_fill",
            )
        ],
        base_version=1,
    )
    conflict = conflicted.current_version.conflicts[0]
    selected = conflict.claims[0]

    with pytest.raises(CaseConflictResolutionError):
        await service.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key=conflict.field_key,
                    value=selected.value,
                    currency=selected.currency,
                    entity_key=conflict.entity_key,
                    source_document_id=selected.source.document_id,
                    source_context="conflict_resolution",
                    resolves_claim_ids=tuple(claim.id for claim in conflict.claims),
                )
            ],
            base_version=conflicted.version,
        )

    review = await service.review(actor)
    assert review.case_file.version == conflicted.version
    assert review.case_file.current_version.conflicts[0].status == "unresolved"


async def test_explicit_clear_omits_an_extracted_field_from_the_next_snapshot(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    await service.process_extraction(uploaded.extraction_run.id)

    cleared = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                operation="clear",
                source_context="review",
            )
        ],
        base_version=1,
    )

    assert cleared.version == 2
    assert "finances.education_loan" not in cleared.current_version.resolved_data
    assert cleared.current_version.conflicts == ()
    assert len(cleared.claims) == 2
    assert cleared.claims[-1].operation == "clear"
    assert cleared.claims[-1].resolves_claim_ids == (cleared.claims[0].id,)
    assert cleared.versions[0].resolved_data["finances.education_loan"]["value"] == "3800000"

    restored = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                entity_key="bank-of-ashwapur",
                source_context="review",
                value="4000000",
            )
        ],
        base_version=cleared.version,
    )
    cleared_again = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                operation="clear",
                source_context="review",
            )
        ],
        base_version=restored.version,
    )

    assert restored.current_version.resolved_data["finances.education_loan"]["value"] == ("4000000")
    assert cleared_again.version == 4
    assert "finances.education_loan" not in cleared_again.current_version.resolved_data
    assert cleared.claims[-1].fingerprint_sha256 != cleared_again.claims[-1].fingerprint_sha256


async def test_a_new_extraction_after_clear_becomes_the_active_field_value(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    await service.process_extraction(uploaded.extraction_run.id)
    cleared = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="finances.education_loan",
                operation="clear",
                source_context="review",
            )
        ],
        base_version=1,
    )

    rerun = await service.request_reextraction(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    await service.process_extraction(rerun.id)
    refreshed = await service.review(actor)

    assert cleared.version == 2
    assert refreshed.case_file.version == 3
    assert (
        refreshed.case_file.current_version.resolved_data["finances.education_loan"]["value"]
        == "3800000"
    )
    assert refreshed.case_file.current_version.conflicts == ()


async def test_reextraction_replaces_prior_extracted_evidence_without_erasing_history(
    tmp_path,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=ChangingLoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-reextraction-history")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    rerun = await service.request_reextraction(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )

    await service.process_extraction(rerun.id)

    review = await service.review(actor)
    assert review.case_file.version == 2
    assert [claim.value for claim in review.case_file.claims] == ["3800000", "4200000"]
    assert [claim.value for claim in review.case_file.current_version.claims] == ["4200000"]
    assert review.case_file.current_version.conflicts == ()
    assert review.case_file.current_version.resolved_data["finances.education_loan"]["value"] == (
        "4200000"
    )


async def test_five_concurrent_document_completions_merge_without_losing_claims(tmp_path) -> None:
    all_completions_ready = asyncio.Event()

    class RacingRepository(InMemoryCaseIntakeRepository):
        completion_count = 0

        async def complete_run(self, **kwargs):
            self.completion_count += 1
            if self.completion_count == 5:
                all_completions_ready.set()
            await all_completions_ready.wait()
            return await super().complete_run(**kwargs)

    class DocumentIdentityExtractor:
        async def extract(self, document, *, document_type=None) -> ExtractionResult:
            return ExtractionResult(
                document_type=DocumentType.LOAN_SANCTION_LETTER,
                classification_confidence=0.99,
                schema_version="loan_sanction_letter.v1",
                claims=(
                    LoanSanctionClaim(
                        field_key="finances.loan_bank",
                        value=f"Bank {document.document_id}",
                        entity_key=document.document_id,
                        confidence=0.99,
                        page=1,
                        verbatim=f"Bank {document.document_id}",
                    ),
                ),
                warnings=(),
            )

    service = CaseIntakeService(
        repository=RacingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=DocumentIdentityExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-five-documents")
    uploads = [
        await service.upload_document(
            actor=actor,
            filename=f"loan-letter-{index}.pdf",
            declared_content_type="application/pdf",
            data=_pdf() + f"\n% document {index}".encode(),
        )
        for index in range(5)
    ]

    completed = await asyncio.gather(
        *(service.process_extraction(upload.extraction_run.id) for upload in uploads)
    )

    review = await service.review(actor)
    assert {run.status for run in completed} == {"succeeded"}
    assert review.case_file.version == 5
    assert len(review.case_file.current_version.claims) == 5
    assert {claim.source.document_id for claim in review.case_file.current_version.claims} == {
        upload.document.id for upload in uploads
    }


async def test_document_completion_rebases_over_a_concurrent_user_edit(tmp_path) -> None:
    completion_ready = asyncio.Event()
    release_completion = asyncio.Event()

    class RacingRepository(InMemoryCaseIntakeRepository):
        async def complete_run(self, **kwargs):
            completion_ready.set()
            await release_completion.wait()
            return await super().complete_run(**kwargs)

    service = CaseIntakeService(
        repository=RacingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-completion-edit-race")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    completing = asyncio.create_task(service.process_extraction(uploaded.extraction_run.id))
    await completion_ready.wait()
    edited = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="ties.family_in_india",
                value="Parents live in Pune",
                source_context="review",
            )
        ],
        base_version=0,
    )
    release_completion.set()
    completed = await completing

    review = await service.review(actor)
    assert edited.version == 1
    assert completed.status == "succeeded"
    assert review.case_file.version == 2
    assert review.case_file.current_version.resolved_data["ties.family_in_india"]["value"] == (
        "Parents live in Pune"
    )
    assert review.case_file.current_version.resolved_data["finances.education_loan"]["value"] == (
        "3800000"
    )


async def test_user_edit_rebases_over_a_concurrent_document_completion(tmp_path) -> None:
    edit_ready = asyncio.Event()
    release_edit = asyncio.Event()

    class RacingRepository(InMemoryCaseIntakeRepository):
        async def save_case_file(self, case_file, **kwargs):
            edit_ready.set()
            await release_edit.wait()
            return await super().save_case_file(case_file, **kwargs)

    service = CaseIntakeService(
        repository=RacingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-edit-completion-race")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    editing = asyncio.create_task(
        service.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key="ties.family_in_india",
                    value="Parents live in Pune",
                    source_context="review",
                )
            ],
            base_version=0,
        )
    )
    await edit_ready.wait()
    completed = await service.process_extraction(uploaded.extraction_run.id)
    release_edit.set()
    edited = await editing

    review = await service.review(actor)
    assert completed.status == "succeeded"
    assert edited.version == 2
    assert review.case_file.version == 2
    assert review.case_file.current_version.resolved_data["ties.family_in_india"]["value"] == (
        "Parents live in Pune"
    )
    assert review.case_file.current_version.resolved_data["finances.education_loan"]["value"] == (
        "3800000"
    )


async def test_two_user_updates_from_the_same_base_do_not_auto_merge(tmp_path) -> None:
    both_updates_ready = asyncio.Event()

    class RacingRepository(InMemoryCaseIntakeRepository):
        update_count = 0

        async def save_case_file(self, case_file, **kwargs):
            self.update_count += 1
            if self.update_count == 2:
                both_updates_ready.set()
            await both_updates_ready.wait()
            return await super().save_case_file(case_file, **kwargs)

    service = CaseIntakeService(
        repository=RacingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-concurrent-updates")
    await service.review(actor)

    outcomes = await asyncio.gather(
        service.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key="ties.family_in_india",
                    value="Parents live in Pune",
                    source_context="review",
                )
            ],
            base_version=0,
        ),
        service.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key="ties.family_in_india",
                    value="Parents live in Delhi",
                    source_context="review",
                )
            ],
            base_version=0,
        ),
        return_exceptions=True,
    )

    assert sum(isinstance(outcome, CaseVersionConflictError) for outcome in outcomes) == 1
    review = await service.review(actor)
    assert review.case_file.version == 1
    assert review.case_file.current_version.conflicts == ()
    assert review.case_file.current_version.resolved_data["ties.family_in_india"]["value"] in {
        "Parents live in Pune",
        "Parents live in Delhi",
    }


async def test_user_edit_rebase_does_not_restore_superseded_extraction_claims(tmp_path) -> None:
    edit_ready = asyncio.Event()
    release_edit = asyncio.Event()

    class RacingRepository(InMemoryCaseIntakeRepository):
        async def save_case_file(self, case_file, **kwargs):
            edit_ready.set()
            await release_edit.wait()
            return await super().save_case_file(case_file, **kwargs)

    service = CaseIntakeService(
        repository=RacingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=ChangingLoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-rebase-reextraction")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    rerun = await service.request_reextraction(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    editing = asyncio.create_task(
        service.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key="finances.education_loan",
                    value="4000000",
                    currency="INR",
                    entity_key="bank-of-ashwapur",
                    source_context="review",
                )
            ],
            base_version=1,
        )
    )
    await edit_ready.wait()
    await service.process_extraction(rerun.id)
    release_edit.set()
    await editing

    review = await service.review(actor)
    assert [claim.value for claim in review.case_file.claims] == [
        "3800000",
        "4200000",
        "4000000",
    ]
    assert {claim.value for claim in review.case_file.current_version.claims} == {
        "4200000",
        "4000000",
    }
    conflict = review.case_file.current_version.conflicts[0]
    assert conflict.status == "unresolved"
    assert {claim.value for claim in conflict.claims} == {"4200000", "4000000"}


async def test_removing_a_document_retains_its_bytes_and_hides_current_evidence(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    storage = LocalDocumentStorage(tmp_path)
    service = CaseIntakeService(
        repository=repository,
        storage=storage,
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    await service.process_extraction(uploaded.extraction_run.id)

    await service.remove_document(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )

    assert await storage.read(uploaded.document.stored) == _pdf()
    review = await service.review(actor)
    assert review.documents == ()
    assert review.case_file.version == 2
    assert review.case_file.current_version.claims == ()
    assert review.case_file.current_version.resolved_data == {}
    assert review.case_file.versions[0].resolved_data["finances.education_loan"]["value"] == (
        "3800000"
    )


async def test_remove_rejects_processing_or_stale_document_runs_without_removing_bytes(
    tmp_path,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    storage = LocalDocumentStorage(tmp_path)
    service = CaseIntakeService(
        repository=repository,
        storage=storage,
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    with pytest.raises(DocumentProcessingError):
        await service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    assert await storage.read(uploaded.document.stored) == _pdf()

    await service.process_extraction(uploaded.extraction_run.id)
    rerun = await service.request_reextraction(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    with pytest.raises(DocumentExtractionRunConflictError) as stale:
        await service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    assert stale.value.actual_run_id == rerun.id
    assert await storage.read(uploaded.document.stored) == _pdf()


async def test_reuploading_archived_bytes_reattaches_the_document_with_a_new_run(tmp_path) -> None:
    class CountingStorage(LocalDocumentStorage):
        puts = 0

        async def put(self, object_name, data, *, content_type):
            self.puts += 1
            return await super().put(object_name, data, content_type=content_type)

    repository = InMemoryCaseIntakeRepository()
    storage = CountingStorage(tmp_path)
    dispatcher = RecordingDispatcher()
    service = CaseIntakeService(
        repository=repository,
        storage=storage,
        extractor=LoanExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    first = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(first.extraction_run.id)
    await service.remove_document(
        actor,
        first.document.id,
        base_extraction_run_id=first.extraction_run.id,
    )

    revived = await service.upload_document(
        actor=actor,
        filename="loan-letter-corrected.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    assert not revived.duplicate
    assert revived.document.id == first.document.id
    assert revived.extraction_run.id != first.extraction_run.id
    assert revived.document.stored == first.document.stored
    assert storage.puts == 1
    assert revived.document.status == "queued"
    assert await storage.read(revived.document.stored) == _pdf()
    before_extraction = await service.review(actor)
    assert [document.id for document in before_extraction.documents] == [first.document.id]
    assert before_extraction.case_file.current_version.claims == ()

    await service.process_extraction(revived.extraction_run.id)
    completed = await service.review(actor)
    assert completed.case_file.version == 3
    assert len(completed.case_file.claims) == 2
    assert len(completed.case_file.current_version.claims) == 1
    assert completed.case_file.current_version.claims[0].source.extraction_run_id == (
        revived.extraction_run.id
    )


async def test_reextraction_cannot_race_a_document_detachment(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    storage = LocalDocumentStorage(tmp_path)
    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=storage,
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    try:
        with pytest.raises(DocumentProcessingError):
            await service.request_reextraction(
                actor,
                uploaded.document.id,
                base_extraction_run_id=uploaded.extraction_run.id,
            )
    finally:
        release_detach.set()
        await asyncio.gather(detaching, return_exceptions=True)

    assert (await service.review(actor)).documents == ()
    assert await storage.read(uploaded.document.stored) == _pdf()


async def test_review_recovers_an_expired_abandoned_detachment(tmp_path) -> None:
    clock = MutableClock()
    repository = InMemoryCaseIntakeRepository(clock=clock)
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-expired-detachment")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    await repository.begin_document_detachment(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    hidden = await service.review(actor)
    assert hidden.documents == ()
    assert hidden.case_file.current_version.claims == ()
    clock.advance(DOCUMENT_DETACHMENT_LEASE_DURATION + timedelta(seconds=1))

    recovered = await service.review(actor)

    assert [document.id for document in recovered.documents] == [uploaded.document.id]
    assert recovered.documents[0].status == "done"
    assert [claim.value for claim in recovered.case_file.current_version.claims] == ["3800000"]


async def test_fresh_duplicate_detachment_remains_guarded(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-fresh-detachment")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    await repository.begin_document_detachment(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )

    with pytest.raises(DocumentProcessingError):
        await repository.begin_document_detachment(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )


async def test_same_sha_upload_recovers_an_expired_abandoned_detachment(tmp_path) -> None:
    clock = MutableClock()
    repository = InMemoryCaseIntakeRepository(clock=clock)
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-upload-recovery")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    await repository.begin_document_detachment(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    clock.advance(DOCUMENT_DETACHMENT_LEASE_DURATION + timedelta(seconds=1))

    recovered = await service.upload_document(
        actor=actor,
        filename="loan-letter-retry.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    assert recovered.duplicate
    assert recovered.document.id == uploaded.document.id
    assert recovered.document.status == "done"
    assert recovered.extraction_run.id == uploaded.extraction_run.id


async def test_finalize_recovers_an_expired_abandoned_detachment(tmp_path) -> None:
    clock = MutableClock()
    repository = InMemoryCaseIntakeRepository(clock=clock)
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-finalize-recovery")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    await service.apply_updates(actor, [], base_version=1, intake_step=5)
    await repository.begin_document_detachment(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    clock.advance(DOCUMENT_DETACHMENT_LEASE_DURATION + timedelta(seconds=1))

    finalized = await service.finalize(actor, base_version=1)

    assert finalized.status == "ready"
    review = await service.review(actor)
    assert review.documents[0].status == "done"


async def test_detaching_document_is_hidden_from_active_reads(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-hidden-detachment")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    try:
        review = await service.review(actor)
        assert review.documents == ()
        assert review.case_file.current_version.claims == ()
        assert review.case_file.current_version.resolved_data == {}
        with pytest.raises(LookupError):
            await service.get_document(actor, uploaded.document.id)
        with pytest.raises(LookupError):
            await service.create_preview(actor, uploaded.document.id)
    finally:
        release_detach.set()
        await detaching


async def test_same_sha_upload_waits_for_document_detachment(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    class CountingStorage(LocalDocumentStorage):
        puts = 0

        async def put(self, object_name, data, *, content_type):
            self.puts += 1
            return await super().put(object_name, data, content_type=content_type)

    storage = CountingStorage(tmp_path)
    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=storage,
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-upload-detachment")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    try:
        with pytest.raises(DocumentProcessingError):
            await service.upload_document(
                actor=actor,
                filename="loan-letter-retry.pdf",
                declared_content_type="application/pdf",
                data=_pdf(),
            )
    finally:
        release_detach.set()
        await detaching

    reattached = await service.upload_document(
        actor=actor,
        filename="loan-letter-retry.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    assert reattached.document.id == uploaded.document.id
    assert reattached.extraction_run.id != uploaded.extraction_run.id
    assert storage.puts == 1


async def test_concurrent_archived_reuploads_converge_on_one_extraction_run(tmp_path) -> None:
    both_reattachments_started = asyncio.Event()

    class RacingRepository(InMemoryCaseIntakeRepository):
        reattachment_count = 0

        async def add_extraction_run(
            self,
            document,
            run,
            *,
            expected_current_run_id,
        ) -> None:
            if document.status == "archived":
                self.reattachment_count += 1
                if self.reattachment_count == 2:
                    both_reattachments_started.set()
                await both_reattachments_started.wait()
            await super().add_extraction_run(
                document,
                run,
                expected_current_run_id=expected_current_run_id,
            )

    repository = RacingRepository()
    dispatcher = RecordingDispatcher()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-concurrent-reattach")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    await service.remove_document(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )

    first, second = await asyncio.gather(
        service.upload_document(
            actor=actor,
            filename="loan-letter-first.pdf",
            declared_content_type="application/pdf",
            data=_pdf(),
        ),
        service.upload_document(
            actor=actor,
            filename="loan-letter-second.pdf",
            declared_content_type="application/pdf",
            data=_pdf(),
        ),
    )

    assert first.document.id == second.document.id == uploaded.document.id
    assert first.extraction_run.id == second.extraction_run.id
    assert {first.duplicate, second.duplicate} == {False, True}
    assert dispatcher.run_ids.count(first.extraction_run.id) == 1


async def test_finalization_cannot_race_document_detachment(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-finalize-detachment")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    summarized = await service.apply_updates(
        actor,
        [],
        base_version=1,
        intake_step=5,
    )

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    try:
        with pytest.raises(CaseFinalizationBlockedError) as processing:
            await service.finalize(actor, base_version=summarized.version)
        assert processing.value.code == "case_documents_processing"
        assert processing.value.retryable
    finally:
        release_detach.set()
        await detaching

    review = await service.review(actor)
    ready = await service.finalize(actor, base_version=review.case_file.version)
    assert ready.status == "ready"


async def test_document_detachment_preserves_a_concurrent_case_edit(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-concurrent-edit")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    edited = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="ties.family_in_india",
                value="Parents live in Pune",
                source_context="review",
            )
        ],
        base_version=1,
    )
    release_detach.set()
    await detaching

    review = await service.review(actor)
    assert edited.version == 2
    assert review.case_file.version == 3
    assert review.case_file.current_version.resolved_data == {
        "ties.family_in_india": {
            "value": "Parents live in Pune",
            "currency": None,
            "entity_key": None,
            "claim_id": edited.current_version.resolved_data["ties.family_in_india"]["claim_id"],
            "provenance": "user_entered",
        }
    }


async def test_document_detachment_preserves_a_concurrent_intake_step_change(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class BlockingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            await super().complete_document_detachment(detachment, case_file=case_file)

    service = CaseIntakeService(
        repository=BlockingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-concurrent-step")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    stepped = await service.apply_updates(
        actor,
        [],
        base_version=1,
        intake_step=5,
    )
    release_detach.set()
    await detaching

    review = await service.review(actor)
    assert stepped.version == 1
    assert stepped.intake_step == 5
    assert review.case_file.version == 2
    assert review.case_file.intake_step == 5


async def test_failed_detachment_does_not_restore_ready_over_a_concurrent_edit(tmp_path) -> None:
    detach_started = asyncio.Event()
    release_detach = asyncio.Event()

    class FailingRepository(InMemoryCaseIntakeRepository):
        async def complete_document_detachment(self, detachment, *, case_file) -> None:
            detach_started.set()
            await release_detach.wait()
            raise RuntimeError("detachment failed")

    service = CaseIntakeService(
        repository=FailingRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-abort-edit")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    summarized = await service.apply_updates(actor, [], base_version=1, intake_step=5)
    await service.finalize(actor, base_version=summarized.version)

    detaching = asyncio.create_task(
        service.remove_document(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    )
    await detach_started.wait()
    edited = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="ties.family_in_india",
                value="Parents live in Pune",
                source_context="review",
            )
        ],
        base_version=1,
    )
    release_detach.set()
    with pytest.raises(RuntimeError, match="detachment failed"):
        await detaching

    review = await service.review(actor)
    assert edited.version == 2
    assert review.case_file.status == "draft"
    assert review.case_file.version == 2
    assert review.case_file.current_version.resolved_data["ties.family_in_india"]["value"] == (
        "Parents live in Pune"
    )
    assert review.documents[0].status == "done"


async def test_repeated_remove_of_archived_document_does_not_invalidate_ready_case(
    tmp_path,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-repeat-remove")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await service.process_extraction(uploaded.extraction_run.id)
    await service.remove_document(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    summarized = await service.apply_updates(actor, [], base_version=2, intake_step=5)
    ready = await service.finalize(actor, base_version=summarized.version)

    await service.remove_document(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )

    review = await service.review(actor)
    assert ready.status == "ready"
    assert review.case_file.status == "ready"
    assert review.case_file.version == 2


async def test_stale_failed_run_cannot_resurrect_a_reattached_document(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-stale-worker")
    first = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    await repository.fail_run(first.extraction_run.id, error_code="dispatch_failed")
    await service.remove_document(
        actor,
        first.document.id,
        base_extraction_run_id=first.extraction_run.id,
    )
    reattached = await service.upload_document(
        actor=actor,
        filename="loan-letter-retry.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    stale = await service.process_extraction(first.extraction_run.id)
    review = await service.review(actor)

    assert stale.status == "failed"
    assert stale.error_code == "stale_extraction_run"
    assert review.case_file.version == 0
    assert review.case_file.claims == ()
    assert review.documents[0].status == "queued"
    assert review.documents[0].latest_extraction_run_id == reattached.extraction_run.id


async def test_duplicate_worker_delivery_does_not_run_extraction_twice(tmp_path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class BlockingExtractor(LoanExtractor):
        calls = 0

        async def extract(self, document, *, document_type=None) -> ExtractionResult:
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
            return await super().extract(document, document_type=document_type)

    extractor = BlockingExtractor()
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=extractor,
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    first = asyncio.create_task(service.process_extraction(uploaded.extraction_run.id))
    await started.wait()
    with pytest.raises(ExtractionRunInProgressError) as duplicate:
        await service.process_extraction(uploaded.extraction_run.id)
    assert duplicate.value.run_id == uploaded.extraction_run.id
    release.set()
    completed = await first

    assert completed.status == "succeeded"
    assert extractor.calls == 1


async def test_expired_running_extraction_is_reclaimed_on_redelivery(tmp_path) -> None:
    clock = MutableClock()
    repository = InMemoryCaseIntakeRepository(clock=clock)
    extractor = LoanExtractor()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=extractor,
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-expired-extraction")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    first_claim = await repository.claim_run(uploaded.extraction_run.id)
    assert first_claim is not None and first_claim.acquired
    clock.advance(EXTRACTION_RUN_LEASE_DURATION + timedelta(seconds=1))

    completed = await service.process_extraction(uploaded.extraction_run.id)

    assert completed.status == "succeeded"
    assert completed.attempt_count == 2
    review = await service.review(actor)
    assert review.documents[0].status == "done"


async def test_reclaimed_extraction_fences_the_expired_worker(tmp_path) -> None:
    clock = MutableClock()
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()

    class FencedExtractor:
        calls = 0

        async def extract(self, document, *, document_type=None) -> ExtractionResult:
            self.calls += 1
            if self.calls == 1:
                first_started.set()
                await release_first.wait()
                value = "3800000"
            else:
                second_started.set()
                await release_second.wait()
                value = "4200000"
            return ExtractionResult(
                document_type=DocumentType.LOAN_SANCTION_LETTER,
                classification_confidence=0.99,
                schema_version="loan_sanction_letter.v1",
                claims=(
                    LoanSanctionClaim(
                        field_key="finances.education_loan",
                        value=value,
                        currency="INR",
                        entity_key="bank-of-ashwapur",
                        confidence=0.99,
                        page=1,
                        verbatim=value,
                    ),
                ),
                warnings=(),
            )

    repository = InMemoryCaseIntakeRepository(clock=clock)
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=FencedExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-fenced-extraction")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    first = asyncio.create_task(service.process_extraction(uploaded.extraction_run.id))
    await first_started.wait()
    clock.advance(EXTRACTION_RUN_LEASE_DURATION + timedelta(seconds=1))
    second = asyncio.create_task(service.process_extraction(uploaded.extraction_run.id))
    await second_started.wait()
    release_first.set()
    with pytest.raises(ExtractionRunInProgressError):
        await first
    assert repository.runs[uploaded.extraction_run.id].status == "running"
    assert repository.runs[uploaded.extraction_run.id].attempt_count == 2
    release_second.set()

    completed = await second

    assert completed.status == "succeeded"
    review = await service.review(actor)
    assert [claim.value for claim in review.case_file.current_version.claims] == ["4200000"]


async def test_expired_worker_stays_retryable_when_the_reclaimed_attempt_fails(
    tmp_path,
) -> None:
    clock = MutableClock()
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()

    class FailingReclaimedExtractor(LoanExtractor):
        calls = 0

        async def extract(self, document, *, document_type=None) -> ExtractionResult:
            self.calls += 1
            if self.calls == 1:
                first_started.set()
                await release_first.wait()
                return await super().extract(document, document_type=document_type)
            second_started.set()
            await release_second.wait()
            raise RuntimeError("reclaimed attempt failed")

    repository = InMemoryCaseIntakeRepository(clock=clock)
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=FailingReclaimedExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-fenced-failure")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )
    first = asyncio.create_task(service.process_extraction(uploaded.extraction_run.id))
    await first_started.wait()
    clock.advance(EXTRACTION_RUN_LEASE_DURATION + timedelta(seconds=1))
    second = asyncio.create_task(service.process_extraction(uploaded.extraction_run.id))
    await second_started.wait()
    release_second.set()
    with pytest.raises(RuntimeError, match="reclaimed attempt failed"):
        await second
    assert repository.runs[uploaded.extraction_run.id].status == "failed"
    release_first.set()

    with pytest.raises(ExtractionRunInProgressError):
        await first

    assert repository.runs[uploaded.extraction_run.id].status == "failed"
    assert repository.runs[uploaded.extraction_run.id].attempt_count == 2


async def test_reextraction_uses_the_current_terminal_run_as_a_concurrency_token(tmp_path) -> None:
    repository = InMemoryCaseIntakeRepository()
    dispatcher = RecordingDispatcher()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
    )

    with pytest.raises(DocumentProcessingError) as processing:
        await service.request_reextraction(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    assert processing.value.actual_run_id == uploaded.extraction_run.id

    await service.process_extraction(uploaded.extraction_run.id)
    rerun = await service.request_reextraction(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )

    with pytest.raises(DocumentExtractionRunConflictError) as stale:
        await service.request_reextraction(
            actor,
            uploaded.document.id,
            base_extraction_run_id=uploaded.extraction_run.id,
        )
    assert stale.value.expected_run_id == uploaded.extraction_run.id
    assert stale.value.actual_run_id == rerun.id
    assert dispatcher.run_ids == [uploaded.extraction_run.id, rerun.id]


async def test_retrying_an_upload_recovers_from_a_failed_initial_task_dispatch(tmp_path) -> None:
    class FailsOnceDispatcher(RecordingDispatcher):
        async def enqueue(self, extraction_run_id: str) -> None:
            self.run_ids.append(extraction_run_id)
            if len(self.run_ids) == 1:
                raise RuntimeError("temporary task dispatch failure")

    repository = InMemoryCaseIntakeRepository()
    dispatcher = FailsOnceDispatcher()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=dispatcher,
    )
    actor = CaseActor(org_id="org-demo", user_id="user-arjun")

    with pytest.raises(RuntimeError, match="temporary task dispatch failure"):
        await service.upload_document(
            actor=actor,
            filename="loan-letter.pdf",
            declared_content_type="application/pdf",
            data=_pdf(),
            declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
        )
    failed_run_id = dispatcher.run_ids[0]

    recovered = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    assert recovered.duplicate
    assert recovered.extraction_run.status == "queued"
    assert recovered.extraction_run.id != failed_run_id
    assert dispatcher.run_ids == [failed_run_id, recovered.extraction_run.id]
    assert repository.documents[recovered.document.id].status == "queued"


@pytest.mark.parametrize(
    "declared_content_type",
    [None, "", "image/x-heic", "image/heic-sequence", "image/x-heif"],
)
async def test_mobile_heic_uploads_keep_backend_content_validation(
    tmp_path,
    declared_content_type: str | None,
) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )

    uploaded = await service.upload_document(
        actor=CaseActor(org_id="org-demo", user_id="user-mobile"),
        filename="visa-photo.HEIC",
        declared_content_type=declared_content_type,
        data=b"\x00\x00\x00\x18ftypheicimage",
    )

    assert uploaded.document.media_type == "image/heic"
    assert uploaded.document.safe_filename == "visa-photo.heic"


async def test_finalize_requires_a_materialized_summary_and_completed_extractions(
    tmp_path,
) -> None:
    repository = InMemoryCaseIntakeRepository()
    service = CaseIntakeService(
        repository=repository,
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-fresh")

    with pytest.raises(CaseFinalizationBlockedError) as empty_error:
        await service.finalize(actor, base_version=0)
    assert empty_error.value.code == "case_file_empty"

    updated = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Middlebrook State University",
                source_context="gap_fill",
            )
        ],
        base_version=0,
        intake_step=4,
    )
    with pytest.raises(CaseFinalizationBlockedError) as summary_error:
        await service.finalize(actor, base_version=updated.version)
    assert summary_error.value.code == "intake_summary_incomplete"

    summarized = await service.apply_updates(
        actor,
        [],
        base_version=updated.version,
        intake_step=5,
    )
    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )

    with pytest.raises(CaseFinalizationBlockedError) as processing_error:
        await service.finalize(actor, base_version=summarized.version)
    assert processing_error.value.code == "case_documents_processing"
    assert processing_error.value.retryable

    await service.process_extraction(uploaded.extraction_run.id)
    review = await service.review(actor)
    ready = await service.finalize(actor, base_version=review.case_file.version)
    repeated = await service.finalize(actor, base_version=review.case_file.version)

    assert ready.status == "ready"
    assert repeated == ready
    assert ready.intake_step == 5


async def test_case_edits_after_finalize_invalidate_readiness_until_refinalized(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-finalized-edit")
    summarized = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Middlebrook State University",
                source_context="gap_fill",
            )
        ],
        base_version=0,
        intake_step=5,
    )
    ready = await service.finalize(actor, base_version=summarized.version)

    edited = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.program_major",
                value="Computer Science",
                source_context="review",
            )
        ],
        base_version=ready.version,
    )

    assert ready.status == "ready"
    assert edited.status == "draft"
    assert edited.version == ready.version + 1
    with pytest.raises(CaseVersionConflictError):
        await service.finalize(actor, base_version=ready.version)

    reviewed = await service.finalize(actor, base_version=edited.version)
    cleared = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.program_major",
                operation="clear",
                source_context="review",
            )
        ],
        base_version=reviewed.version,
    )

    assert reviewed.status == "ready"
    assert cleared.status == "draft"
    assert cleared.version == reviewed.version + 1


async def test_university_ranking_tier_is_derived_and_replaced_on_change(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-ranking")

    first = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Middlebrook State University",
                source_context="gap_fill",
            )
        ],
        base_version=0,
    )
    second = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Northbridge Institute of Biosciences",
                source_context="gap_fill",
            )
        ],
        base_version=first.version,
    )

    first_ranking = first.current_version.resolved_data["admission.ranking_tier"]
    second_ranking = second.current_version.resolved_data["admission.ranking_tier"]
    assert first_ranking["value"] == "regional_mid"
    assert first_ranking["provenance"] == "system_derived"
    assert second_ranking["value"] == "research_specialist"
    ranking_conflict = next(
        conflict
        for conflict in second.current_version.conflicts
        if conflict.field_key == "admission.ranking_tier"
    )
    assert ranking_conflict.status == "resolved"
    assert ranking_conflict.selected_claim_id == second_ranking["claim_id"]


async def test_direct_ranking_updates_cannot_override_or_suppress_derivation(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-ranking-guard")

    initial = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Middlebrook State University",
                source_context="gap_fill",
            )
        ],
        base_version=0,
    )
    attacked = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.ranking_tier",
                value="world_top_10",
                source_context="direct_api",
            ),
            CaseFieldUpdate(
                field_key="admission.ranking_tier",
                operation="clear",
                source_context="direct_api",
            ),
        ],
        base_version=initial.version,
    )
    changed = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Northbridge Institute of Biosciences",
                source_context="gap_fill",
            ),
            CaseFieldUpdate(
                field_key="admission.ranking_tier",
                value="world_top_10",
                source_context="direct_api",
            ),
        ],
        base_version=attacked.version,
    )
    cleared = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                operation="clear",
                source_context="gap_fill",
            )
        ],
        base_version=changed.version,
    )

    assert attacked.version == initial.version
    assert attacked.current_version.resolved_data["admission.ranking_tier"]["value"] == (
        "regional_mid"
    )
    assert changed.current_version.resolved_data["admission.ranking_tier"]["value"] == (
        "research_specialist"
    )
    assert "admission.university" not in cleared.current_version.resolved_data
    assert cleared.current_version.resolved_data["admission.ranking_tier"]["value"] == (
        "unclassified"
    )
    assert all(
        claim.source.kind is SourceKind.SYSTEM_DERIVED
        for claim in cleared.claims
        if claim.field_key == "admission.ranking_tier"
    )


async def test_upload_and_reextraction_invalidate_a_finalized_case(tmp_path) -> None:
    service = CaseIntakeService(
        repository=InMemoryCaseIntakeRepository(),
        storage=LocalDocumentStorage(tmp_path),
        extractor=LoanExtractor(),
        task_dispatcher=RecordingDispatcher(),
    )
    actor = CaseActor(org_id="org-demo", user_id="user-finalized-document")
    summarized = await service.apply_updates(
        actor,
        [
            CaseFieldUpdate(
                field_key="admission.university",
                value="Middlebrook State University",
                source_context="gap_fill",
            )
        ],
        base_version=0,
        intake_step=5,
    )
    ready = await service.finalize(actor, base_version=summarized.version)

    uploaded = await service.upload_document(
        actor=actor,
        filename="loan-letter.pdf",
        declared_content_type="application/pdf",
        data=_pdf(),
        declared_document_type=DocumentType.LOAN_SANCTION_LETTER,
    )
    after_upload = await service.review(actor)

    assert ready.status == "ready"
    assert after_upload.case_file.status == "draft"
    assert after_upload.case_file.version == ready.version

    await service.process_extraction(uploaded.extraction_run.id)
    extracted = await service.review(actor)
    assert extracted.case_file.status == "draft"
    assert extracted.case_file.version == ready.version + 1

    reviewed = await service.finalize(actor, base_version=extracted.case_file.version)
    rerun = await service.request_reextraction(
        actor,
        uploaded.document.id,
        base_extraction_run_id=uploaded.extraction_run.id,
    )
    after_reextraction_request = await service.review(actor)

    assert reviewed.status == "ready"
    assert after_reextraction_request.case_file.status == "draft"
    assert after_reextraction_request.case_file.version == reviewed.version

    await service.process_extraction(rerun.id)
    reextracted = await service.review(actor)
    assert reextracted.case_file.status == "draft"
    assert reextracted.case_file.version == reviewed.version + 1
