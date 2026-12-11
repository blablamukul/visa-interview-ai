from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_case_intake_service import (
    ChangingLoanExtractor,
    EmptyLoanExtractor,
    LoanExtractor,
    RecordingDispatcher,
    _pdf,
)
from test_ds160 import DS160ConfirmationExtractor

from backend.app.case_intake.extraction import (
    DocumentType,
    ExtractionResult,
    LoanSanctionClaim,
)
from backend.app.case_intake.repository import SqlAlchemyCaseIntakeRepository
from backend.app.case_intake.service import (
    DOCUMENT_DETACHMENT_LEASE_DURATION,
    EXTRACTION_RUN_LEASE_DURATION,
    CaseActor,
    CaseFieldUpdate,
    CaseIntakeService,
)
from backend.app.case_intake.storage import LocalDocumentStorage
from backend.app.database import Base
from backend.app.ds160.service import DS160ModuleService, DS160Update
from backend.app.models import (
    CaseConflictExposure,
    CaseDocument,
    CaseFile,
    DocumentExtractionRun,
    Organization,
    User,
)

_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set PLANNER_TEST_DATABASE_URL to run isolated PostgreSQL case-intake tests",
)


@dataclass
class MutableClock:
    current: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __call__(self) -> datetime:
        return self.current

    def advance(self, duration: timedelta) -> None:
        self.current += duration


async def _seed_actor(
    repository_sessions: async_sessionmaker[AsyncSession],
    actor: CaseActor,
) -> None:
    async with repository_sessions() as session:
        session.add(
            Organization(
                id=actor.org_id,
                name="Case Intake Concurrency Test",
                slug=f"case-intake-{uuid.uuid4().hex}",
                settings={},
            )
        )
        session.add(
            User(
                id=actor.user_id,
                org_id=actor.org_id,
                firebase_uid=f"firebase-{uuid.uuid4().hex}",
                email=f"{actor.user_id}@example.test",
                display_name="Case Intake Tester",
                role="member",
                quotas={},
                preferences={},
            )
        )
        await session.commit()


@pytest.fixture
async def repository_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    schema = f"case_intake_test_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(_DATABASE_URL)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _DATABASE_URL,
        connect_args={"server_settings": {"search_path": schema}},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield sessions
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def test_concurrent_case_file_creation_converges_on_one_row(
    repository_sessions: async_sessionmaker[AsyncSession],
) -> None:
    actor = CaseActor(org_id="org-concurrent", user_id="user-concurrent")
    async with repository_sessions() as session:
        session.add(
            Organization(
                id=actor.org_id,
                name="Concurrent Case Test",
                slug=f"concurrent-{uuid.uuid4().hex}",
                settings={},
            )
        )
        session.add(
            User(
                id=actor.user_id,
                org_id=actor.org_id,
                firebase_uid=f"firebase-{uuid.uuid4().hex}",
                email="concurrent@example.test",
                display_name="Concurrent Tester",
                role="member",
                quotas={},
                preferences={},
            )
        )
        await session.commit()

    async def get_or_create() -> str:
        async with repository_sessions() as session:
            case_file = await SqlAlchemyCaseIntakeRepository(session).get_or_create_case_file(actor)
            return case_file.case_file_id

    case_file_ids = await asyncio.gather(*(get_or_create() for _ in range(8)))

    assert len(set(case_file_ids)) == 1
    async with repository_sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(CaseFile)
            .where(
                CaseFile.org_id == actor.org_id,
                CaseFile.user_id == actor.user_id,
                CaseFile.visa_type == "F1",
            )
        )
    assert count == 1


async def test_postgres_empty_extraction_keeps_version_zero_and_needs_review(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-empty-extraction", user_id="user-empty-extraction")
    await _seed_actor(repository_sessions, actor)
    async with repository_sessions() as session:
        service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=LocalDocumentStorage(tmp_path),
            extractor=EmptyLoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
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


async def test_postgres_document_detach_preserves_history_and_allows_same_sha_reattach(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-lifecycle", user_id="user-lifecycle")
    async with repository_sessions() as session:
        session.add(
            Organization(
                id=actor.org_id,
                name="Document Lifecycle Test",
                slug=f"lifecycle-{uuid.uuid4().hex}",
                settings={},
            )
        )
        session.add(
            User(
                id=actor.user_id,
                org_id=actor.org_id,
                firebase_uid=f"firebase-{uuid.uuid4().hex}",
                email="lifecycle@example.test",
                display_name="Lifecycle Tester",
                role="member",
                quotas={},
                preferences={},
            )
        )
        await session.commit()

    async with repository_sessions() as session:
        storage = LocalDocumentStorage(tmp_path)
        service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=storage,
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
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
        detached_review = await service.review(actor)
        retained_bytes = await storage.read(first.document.stored)

        revived = await service.upload_document(
            actor=actor,
            filename="loan-letter-corrected.pdf",
            declared_content_type="application/pdf",
            data=_pdf(),
        )
        await service.process_extraction(revived.extraction_run.id)
        revived_review = await service.review(actor)

        document_count = await session.scalar(select(func.count()).select_from(CaseDocument))
        run_count = await session.scalar(select(func.count()).select_from(DocumentExtractionRun))

    assert detached_review.documents == ()
    assert detached_review.case_file.version == 2
    assert detached_review.case_file.current_version.claims == ()
    assert retained_bytes == _pdf()
    assert revived.document.id == first.document.id
    assert revived.extraction_run.id != first.extraction_run.id
    assert len(revived_review.case_file.claims) == 2
    assert len(revived_review.case_file.current_version.claims) == 1
    assert document_count == 1
    assert run_count == 2


async def test_postgres_merges_five_concurrent_document_completions(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-five-docs", user_id="user-five-docs")
    await _seed_actor(repository_sessions, actor)
    all_extractions_ready = asyncio.Event()

    class BarrierExtractor:
        calls = 0

        async def extract(self, document, *, document_type=None) -> ExtractionResult:
            self.calls += 1
            if self.calls == 5:
                all_extractions_ready.set()
            await all_extractions_ready.wait()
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

    storage = LocalDocumentStorage(tmp_path)
    extractor = BarrierExtractor()
    async with repository_sessions() as session:
        service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=storage,
            extractor=extractor,
            task_dispatcher=RecordingDispatcher(),
        )
        uploads = [
            await service.upload_document(
                actor=actor,
                filename=f"loan-letter-{index}.pdf",
                declared_content_type="application/pdf",
                data=_pdf() + f"\n% document {index}".encode(),
            )
            for index in range(5)
        ]

    async def process(run_id: str):
        async with repository_sessions() as session:
            return await CaseIntakeService(
                repository=SqlAlchemyCaseIntakeRepository(session),
                storage=storage,
                extractor=extractor,
                task_dispatcher=RecordingDispatcher(),
            ).process_extraction(run_id)

    completed = await asyncio.gather(*(process(upload.extraction_run.id) for upload in uploads))

    async with repository_sessions() as session:
        review = await CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=storage,
            extractor=extractor,
            task_dispatcher=RecordingDispatcher(),
        ).review(actor)

    assert {run.status for run in completed} == {"succeeded"}
    assert extractor.calls == 5
    assert review.case_file.version == 5
    assert len(review.case_file.current_version.claims) == 5
    assert {claim.source.document_id for claim in review.case_file.current_version.claims} == {
        upload.document.id for upload in uploads
    }


async def test_postgres_user_edit_retries_over_a_concurrent_document_completion(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-edit-race", user_id="user-edit-race")
    await _seed_actor(repository_sessions, actor)
    storage = LocalDocumentStorage(tmp_path)
    async with repository_sessions() as session:
        uploaded = await CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=storage,
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        ).upload_document(
            actor=actor,
            filename="loan-letter.pdf",
            declared_content_type="application/pdf",
            data=_pdf(),
        )

    edit_ready = asyncio.Event()
    release_edit = asyncio.Event()

    class BlockingSaveRepository(SqlAlchemyCaseIntakeRepository):
        async def save_case_file(self, case_file, **kwargs):
            edit_ready.set()
            await release_edit.wait()
            return await super().save_case_file(case_file, **kwargs)

    async with repository_sessions() as edit_session, repository_sessions() as run_session:
        editing_service = CaseIntakeService(
            repository=BlockingSaveRepository(edit_session),
            storage=storage,
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
        processing_service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(run_session),
            storage=storage,
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
        editing = asyncio.create_task(
            editing_service.apply_updates(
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
        completed = await processing_service.process_extraction(uploaded.extraction_run.id)
        release_edit.set()
        edited = await editing

    async with repository_sessions() as session:
        review = await CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=storage,
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        ).review(actor)

    assert completed.status == "succeeded"
    assert edited.version == 2
    assert review.case_file.version == 2
    assert review.case_file.current_version.resolved_data["ties.family_in_india"]["value"] == (
        "Parents live in Pune"
    )
    assert review.case_file.current_version.resolved_data["finances.education_loan"]["value"] == (
        "3800000"
    )


async def test_postgres_reclaims_an_expired_running_extraction(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-expired-run", user_id="user-expired-run")
    await _seed_actor(repository_sessions, actor)
    clock = MutableClock()
    async with repository_sessions() as session:
        repository = SqlAlchemyCaseIntakeRepository(session, clock=clock)
        service = CaseIntakeService(
            repository=repository,
            storage=LocalDocumentStorage(tmp_path),
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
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
        review = await service.review(actor)

    assert completed.status == "succeeded"
    assert completed.attempt_count == 2
    assert review.documents[0].status == "done"


async def test_postgres_conflict_resolution_round_trips_targets_and_selected_receipt(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-conflict-resolution", user_id="user-conflict-resolution")
    await _seed_actor(repository_sessions, actor)
    async with repository_sessions() as session:
        service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=LocalDocumentStorage(tmp_path),
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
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
        selected = next(claim for claim in conflict.claims if claim.value == "3800000")
        await service.resolve_conflict(
            actor,
            base_version=conflicted.version,
            field_key=conflict.field_key,
            entity_key=conflict.entity_key,
            selected_claim_id=selected.id,
        )

    async with repository_sessions() as session:
        persisted = await CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=LocalDocumentStorage(tmp_path),
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        ).review(actor)

    resolver = persisted.case_file.current_version.claims[-1]
    assert persisted.case_file.current_version.conflicts[0].status == "resolved"
    assert persisted.case_file.current_version.resolved_data[conflict.field_key]["value"] == (
        selected.value
    )
    assert resolver.source.document_id == selected.source.document_id
    assert resolver.source.extraction_run_id == selected.source.extraction_run_id
    assert resolver.page == selected.page
    assert resolver.verbatim == selected.verbatim
    assert set(resolver.resolves_claim_ids) == {claim.id for claim in conflict.claims}


async def test_postgres_ds160_import_confirmation_preserves_canonical_receipt(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-ds160-postgres", user_id="user-ds160-postgres")
    await _seed_actor(repository_sessions, actor)
    async with repository_sessions() as session:
        repository = SqlAlchemyCaseIntakeRepository(session)
        intake = CaseIntakeService(
            repository=repository,
            storage=LocalDocumentStorage(tmp_path),
            extractor=DS160ConfirmationExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
        await intake.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key="identity.date_of_birth",
                    value="2001-09-03",
                    source_context="profile",
                )
            ],
            base_version=0,
        )
        uploaded = await intake.upload_document(
            actor=actor,
            filename="ds160-confirmation.pdf",
            declared_content_type="application/pdf",
            data=_pdf(),
            declared_document_type=DocumentType.DS160_CONFIRMATION,
        )
        await intake.process_extraction(uploaded.extraction_run.id)
        confirmed = await DS160ModuleService(repository=repository).apply_updates(
            actor,
            [DS160Update(field_id="personal.date_of_birth", value="2001-09-02")],
            base_version=2,
        )

        [conflict] = confirmed.conflicts
        canonical = next(
            claim for claim in conflict.claims if claim.source.kind.value == "ds160_manual"
        )
        assert canonical.source.document_id == uploaded.document.id
        assert canonical.source.extraction_run_id == uploaded.extraction_run.id
        assert canonical.page == 1
        assert canonical.verbatim == "Date of Birth: 02 SEP 2001"

    async with repository_sessions() as session:
        reloaded = await DS160ModuleService(
            repository=SqlAlchemyCaseIntakeRepository(session)
        ).current(actor)

    [reloaded_conflict] = reloaded.conflicts
    reloaded_claim = next(
        claim for claim in reloaded_conflict.claims if claim.source.kind.value == "ds160_manual"
    )
    assert reloaded_claim.source.document_id == uploaded.document.id
    assert reloaded_claim.source.extraction_run_id == uploaded.extraction_run.id
    assert reloaded_claim.page == 1
    assert reloaded_claim.verbatim == "Date of Birth: 02 SEP 2001"
    assert reloaded.values["personal.date_of_birth"].receipts[0].verbatim == (
        "Date of Birth: 02 SEP 2001"
    )


async def test_postgres_conflict_exposure_is_idempotent_and_owner_scoped(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-conflict-exposure", user_id="user-conflict-exposure")
    await _seed_actor(repository_sessions, actor)
    async with repository_sessions() as session:
        service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=LocalDocumentStorage(tmp_path),
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
        conflicted = await service.apply_updates(
            actor,
            [
                CaseFieldUpdate(
                    field_key="finances.education_loan",
                    value="3800000",
                    currency="INR",
                    source_context="review",
                ),
                CaseFieldUpdate(
                    field_key="finances.education_loan",
                    value="4000000",
                    currency="INR",
                    source_context="gap_fill",
                ),
            ],
            base_version=0,
        )
        [conflict] = conflicted.current_version.conflicts
        claim_ids = tuple(sorted(claim.id for claim in conflict.claims))
        first = await service.record_conflict_exposure(
            actor,
            field_key=conflict.field_key,
            entity_key=conflict.entity_key,
            claim_ids=claim_ids,
        )
        repeated = await service.record_conflict_exposure(
            actor,
            field_key=conflict.field_key,
            entity_key=conflict.entity_key,
            claim_ids=tuple(reversed(claim_ids)),
        )

        rows = (
            (
                await session.execute(
                    select(CaseConflictExposure).where(
                        CaseConflictExposure.org_id == actor.org_id,
                        CaseConflictExposure.user_id == actor.user_id,
                        CaseConflictExposure.case_file_id == conflicted.case_file_id,
                    )
                )
            )
            .scalars()
            .all()
        )

    assert first == repeated
    assert len(rows) == 1
    assert rows[0].claim_ids == list(claim_ids)
    assert rows[0].conflict_fingerprint == first.conflict_fingerprint


async def test_postgres_review_recovers_an_expired_abandoned_detachment(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-expired-detach", user_id="user-expired-detach")
    await _seed_actor(repository_sessions, actor)
    clock = MutableClock()
    async with repository_sessions() as session:
        repository = SqlAlchemyCaseIntakeRepository(session, clock=clock)
        service = CaseIntakeService(
            repository=repository,
            storage=LocalDocumentStorage(tmp_path),
            extractor=LoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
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
        assert (await service.review(actor)).documents == ()
        clock.advance(DOCUMENT_DETACHMENT_LEASE_DURATION + timedelta(seconds=1))

        recovered = await service.review(actor)

    assert [document.id for document in recovered.documents] == [uploaded.document.id]
    assert recovered.documents[0].status == "done"
    assert [claim.value for claim in recovered.case_file.current_version.claims] == ["3800000"]


async def test_postgres_reextraction_keeps_history_but_only_latest_evidence_active(
    repository_sessions: async_sessionmaker[AsyncSession],
    tmp_path,
) -> None:
    actor = CaseActor(org_id="org-reextract", user_id="user-reextract")
    await _seed_actor(repository_sessions, actor)
    async with repository_sessions() as session:
        service = CaseIntakeService(
            repository=SqlAlchemyCaseIntakeRepository(session),
            storage=LocalDocumentStorage(tmp_path),
            extractor=ChangingLoanExtractor(),
            task_dispatcher=RecordingDispatcher(),
        )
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

    assert [claim.value for claim in review.case_file.claims] == ["3800000", "4200000"]
    assert [claim.value for claim in review.case_file.current_version.claims] == ["4200000"]
    assert review.case_file.current_version.conflicts == ()
