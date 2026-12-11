from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseFileAggregate,
    ClaimMerger,
    ClaimOperation,
    ClaimSource,
    SourceKind,
)
from backend.app.case_intake.extraction import InvocationRecord
from backend.app.case_intake.repository import (
    SqlAlchemyCaseIntakeRepository,
    SqlAlchemyInvocationRecorder,
)
from backend.app.case_intake.service import (
    CaseActor,
    CaseDocumentRecord,
    CaseFinalizationBlockedError,
    CaseVersionConflictError,
    DocumentDetachment,
    DocumentExtractionRunConflictError,
    DocumentProcessingError,
    ExtractionRunRecord,
)
from backend.app.case_intake.storage import LocalDocumentStorage, StoredDocument
from backend.app.models.case_plan import (
    AIInvocation,
    CaseDocument,
    CaseFieldClaim,
    CaseFile,
    CaseFileVersion,
    DocumentExtractionRun,
)


class _Result:
    def __init__(
        self,
        *,
        scalar: Any = None,
        scalars: Iterable[Any] = (),
        first: Any = None,
    ) -> None:
        self._scalar = scalar
        self._scalars = tuple(scalars)
        self._first = first

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def scalar_one(self) -> Any:
        if self._scalar is None:
            raise AssertionError("expected one scalar result")
        return self._scalar

    def scalars(self) -> tuple[Any, ...]:
        return self._scalars

    def all(self) -> tuple[Any, ...]:
        return self._scalars

    def first(self) -> Any:
        return self._first


class _QueuedSession:
    def __init__(self, results: Iterable[_Result]) -> None:
        self._results = list(results)
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        return self._results.pop(0)


def _case_file(*, current_version: int = 1) -> CaseFile:
    return CaseFile(
        id="case".ljust(32, "0"),
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
        status="draft",
        current_version=current_version,
        completeness=8,
        onboarding_step=3,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _document(*, uri: str, metadata: dict[str, Any]) -> CaseDocument:
    return CaseDocument(
        id="doc".ljust(32, "0"),
        org_id="org-demo",
        case_file_id="case".ljust(32, "0"),
        original_filename="loan letter.pdf",
        safe_filename="loan-letter.pdf",
        media_type="application/pdf",
        size_bytes=12,
        sha256="a" * 64,
        gcs_uri=uri,
        object_generation=None,
        declared_doc_type="loan_sanction_letter",
        detected_doc_type="loan_sanction_letter",
        status="done",
        metadata_json=metadata,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _run(*, status: str = "succeeded", attempt: int = 1) -> DocumentExtractionRun:
    return DocumentExtractionRun(
        id="run".ljust(32, "0"),
        org_id="org-demo",
        case_document_id="doc".ljust(32, "0"),
        idempotency_key="run".ljust(32, "0"),
        status=status,
        attempt=attempt,
        provider="gemini",
        model_id="gemini-3.5-flash",
        prompt_version="case-document-dynamic.v1",
        extraction_schema_version="loan_sanction_letter.v1",
        classification_confidence=Decimal("0.9900"),
        result_json=None,
        warnings_json=[],
        input_sha256="a" * 64,
        output_sha256=None,
        input_tokens=0,
        output_tokens=0,
        cost_microusd=0,
        latency_ms=None,
        error_code=None,
        error_detail=None,
        created_at=datetime.now(UTC),
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC) if status != "running" else None,
    )


async def test_repository_hydrates_append_only_claims_and_versions() -> None:
    case_row = _case_file()
    claim_row = CaseFieldClaim(
        id="claim".ljust(32, "0"),
        org_id=case_row.org_id,
        case_file_id=case_row.id,
        introduced_in_version=1,
        field_key="finances.education_loan",
        entity_key="bank-of-ashwapur",
        value_json={"value": "3800000", "currency": "INR"},
        normalized_value="3800000 INR",
        display_value="3800000",
        currency="INR",
        source_kind="extracted",
        document_id="doc".ljust(32, "0"),
        extraction_run_id="run".ljust(32, "0"),
        source_context=None,
        confidence=Decimal("0.9800"),
        page=1,
        verbatim="Education loan sanctioned: INR 38,00,000",
        user_confirmed=False,
        resolves_claim_ids=[],
        fingerprint_sha256="b" * 64,
        created_at=datetime.now(UTC),
    )
    version_row = CaseFileVersion(
        id="version".ljust(32, "0"),
        org_id=case_row.org_id,
        case_file_id=case_row.id,
        version=1,
        schema_version=1,
        claim_ids=[claim_row.id],
        resolved_data={"finances.education_loan": {"value": "3800000"}},
        conflicts=[],
        archetypes=["loan_funded"],
        completeness=8,
        cause="document_extracted:doc",
        content_sha256="c" * 64,
        created_at=datetime.now(UTC),
    )
    session = _QueuedSession(
        [
            _Result(scalar=case_row),
            _Result(scalars=[claim_row]),
            _Result(scalars=[version_row]),
        ]
    )

    aggregate = await SqlAlchemyCaseIntakeRepository(session).get_or_create_case_file(
        CaseActor(org_id=case_row.org_id, user_id=case_row.user_id)
    )

    assert aggregate.version == 1
    assert aggregate.claims[0].source.kind is SourceKind.EXTRACTED
    assert aggregate.current_version.claims == aggregate.claims
    assert aggregate.current_version.archetypes == ("loan_funded",)


async def test_repository_hydrates_a_clear_tombstone_from_existing_value_json() -> None:
    case_row = _case_file()
    claim_row = CaseFieldClaim(
        id="clear".ljust(32, "0"),
        org_id=case_row.org_id,
        case_file_id=case_row.id,
        introduced_in_version=1,
        field_key="ties.property",
        entity_key=None,
        value_json={"operation": "clear", "value": None, "currency": None},
        normalized_value="operation:clear:old-claim",
        display_value="",
        currency=None,
        source_kind="user_entered",
        document_id=None,
        extraction_run_id=None,
        source_context="review",
        confidence=Decimal("1.0000"),
        page=None,
        verbatim=None,
        user_confirmed=True,
        resolves_claim_ids=["old-claim"],
        fingerprint_sha256="d" * 64,
        created_at=datetime.now(UTC),
    )
    version_row = CaseFileVersion(
        id="version".ljust(32, "0"),
        org_id=case_row.org_id,
        case_file_id=case_row.id,
        version=1,
        schema_version=1,
        claim_ids=[claim_row.id],
        resolved_data={},
        conflicts=[],
        archetypes=[],
        completeness=0,
        cause="user_updates:review",
        content_sha256="e" * 64,
        created_at=datetime.now(UTC),
    )
    session = _QueuedSession(
        [
            _Result(scalar=case_row),
            _Result(scalars=[claim_row]),
            _Result(scalars=[version_row]),
        ]
    )

    aggregate = await SqlAlchemyCaseIntakeRepository(session).get_or_create_case_file(
        CaseActor(org_id=case_row.org_id, user_id=case_row.user_id)
    )

    assert aggregate.claims[0].operation is ClaimOperation.CLEAR
    assert aggregate.claims[0].value == ""


async def test_repository_local_uri_fallback_round_trips_through_local_storage(tmp_path) -> None:
    payload = b"%PDF-1.7\n%%EOF\n"
    path = tmp_path / "case docs" / "loan-letter.pdf"
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    case_row = _case_file()
    run_row = _run()
    document_row = _document(
        uri=path.as_uri(),
        metadata={"latest_extraction_run_id": run_row.id, "page_count": 1},
    )
    document_row.size_bytes = len(payload)
    session = _QueuedSession(
        [
            _Result(first=(document_row, case_row)),
            _Result(scalar=run_row),
        ]
    )

    document = await SqlAlchemyCaseIntakeRepository(session).get_document_for_actor(
        CaseActor(org_id=case_row.org_id, user_id=case_row.user_id),
        document_row.id,
    )

    assert document is not None
    assert document.stored.object_name == str(path)
    assert document.latest_extraction_run_id == run_row.id
    assert await LocalDocumentStorage(tmp_path).read(document.stored) == payload


async def test_repository_separates_active_reads_from_lifecycle_lookups() -> None:
    case_row = _case_file()
    actor = CaseActor(org_id=case_row.org_id, user_id=case_row.user_id)
    session = _QueuedSession([_Result(first=None), _Result(first=None), _Result(scalars=[])])
    repository = SqlAlchemyCaseIntakeRepository(session)

    assert await repository.get_document_for_actor(actor, "doc-id") is None
    assert await repository.get_document_for_lifecycle(actor, "doc-id") is None
    assert await repository.list_documents(actor) == ()

    active_sql = str(
        session.statements[0].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    lifecycle_sql = str(
        session.statements[1].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    list_sql = str(
        session.statements[2].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "case_documents.status NOT IN ('archived', 'detaching')" in active_sql
    assert "case_documents.status != 'archived'" in lifecycle_sql
    assert "detaching" not in lifecycle_sql
    assert "case_documents.status NOT IN ('archived', 'detaching')" in list_sql


class _ClaimSession:
    def __init__(
        self,
        run: DocumentExtractionRun,
        document: CaseDocument,
        case_file: CaseFile,
    ) -> None:
        self.run = run
        self.document = document
        self.case_file = case_file
        self.statement: Any = None
        self.execute_count = 0
        self.committed = False

    async def execute(self, statement: Any) -> _Result:
        self.execute_count += 1
        if self.execute_count == 1:
            self.statement = statement
            return _Result(scalar=self.run.id)
        if self.execute_count == 2:
            return _Result(scalar=self.document)
        return _Result(scalar=self.case_file)

    async def get(self, model: type[Any], row_id: str) -> Any:
        if model is DocumentExtractionRun and row_id == self.run.id:
            return self.run
        if model is CaseDocument and row_id == self.document.id:
            return self.document
        return None

    async def refresh(self, row: DocumentExtractionRun) -> None:
        if row.status == "failed":
            row.attempt += 1
        row.status = "running"
        row.completed_at = None
        row.error_code = None

    async def commit(self) -> None:
        self.committed = True


async def test_repository_retry_claim_increments_only_a_failed_run_attempt() -> None:
    run_row = _run(status="failed", attempt=1)
    document_row = _document(
        uri="gs://bucket/object.pdf",
        metadata={"latest_extraction_run_id": run_row.id},
    )
    case_row = _case_file()
    case_row.status = "ready"
    session = _ClaimSession(run_row, document_row, case_row)

    claimed = await SqlAlchemyCaseIntakeRepository(session).claim_run(run_row.id)

    assert claimed is not None and claimed.acquired
    assert claimed.run.attempt_count == 2
    assert case_row.status == "draft"
    assert session.committed
    sql = str(
        session.statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "CASE WHEN (document_extraction_runs.status IN ('failed', 'running'))" in sql
    assert "document_extraction_runs.attempt + 1" in sql
    assert "RETURNING document_extraction_runs.id" in sql


async def test_repository_rejects_a_stale_run_for_an_archived_document() -> None:
    run_row = _run(status="failed", attempt=1)
    document_row = _document(
        uri="gs://bucket/object.pdf",
        metadata={"latest_extraction_run_id": run_row.id},
    )
    document_row.status = "archived"
    case_row = _case_file()
    case_row.status = "ready"
    session = _ClaimSession(run_row, document_row, case_row)

    claimed = await SqlAlchemyCaseIntakeRepository(session).claim_run(run_row.id)

    assert claimed is not None and not claimed.acquired
    assert claimed.run.status == "failed"
    assert claimed.run.error_code == "stale_extraction_run"
    assert document_row.status == "archived"
    assert case_row.status == "ready"
    assert session.committed


class _InvocationSession(_QueuedSession):
    def __init__(self, results: Iterable[_Result]) -> None:
        super().__init__(results)
        self.added: list[Any] = []
        self.committed = False

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        self.committed = True


class _DocumentMutationSession(_InvocationSession):
    def __init__(
        self,
        results: Iterable[_Result],
        *,
        document: CaseDocument | None = None,
    ) -> None:
        super().__init__(results)
        self.document = document

    async def get(self, model: type[Any], row_id: str) -> Any:
        if model is CaseDocument and self.document is not None and row_id == self.document.id:
            return self.document
        return None


class _LifecycleSession(_DocumentMutationSession):
    def __init__(self, results: Iterable[_Result]) -> None:
        super().__init__(results)
        self.rolled_back = False

    async def rollback(self) -> None:
        self.rolled_back = True

    async def flush(self) -> None:
        return None


def _document_record(case_row: CaseFile) -> CaseDocumentRecord:
    return CaseDocumentRecord(
        id="doc".ljust(32, "0"),
        org_id=case_row.org_id,
        user_id=case_row.user_id,
        case_file_id=case_row.id,
        filename="loan-letter.pdf",
        safe_filename="loan-letter.pdf",
        media_type="application/pdf",
        size_bytes=12,
        sha256="a" * 64,
        page_count=1,
        stored=StoredDocument(
            uri="gs://private-user-docs/org-demo/loan-letter.pdf",
            object_name="orgs/org-demo/loan-letter.pdf",
            size_bytes=12,
            content_type="application/pdf",
        ),
        declared_document_type=None,
    )


async def test_repository_document_processing_invalidates_only_the_tenant_case() -> None:
    case_row = _case_file()
    case_row.status = "ready"
    document = _document_record(case_row)
    run = ExtractionRunRecord(
        id="new-run".ljust(32, "0"),
        org_id=case_row.org_id,
        document_id=document.id,
        requested_document_type=None,
    )
    upload_session = _DocumentMutationSession([_Result(scalar=case_row)])

    await SqlAlchemyCaseIntakeRepository(upload_session).add_upload(document, run)

    assert case_row.status == "draft"
    assert case_row.current_version == 1
    assert upload_session.committed
    upload_sql = str(
        upload_session.statements[0].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert f"case_files.org_id = '{case_row.org_id}'" in upload_sql
    assert f"case_files.user_id = '{case_row.user_id}'" in upload_sql

    case_row.status = "ready"
    document_row = _document(
        uri=document.stored.uri,
        metadata={"latest_extraction_run_id": run.id},
    )
    rerun = ExtractionRunRecord(
        id="rerun".ljust(32, "0"),
        org_id=case_row.org_id,
        document_id=document.id,
        requested_document_type=None,
    )
    rerun_session = _DocumentMutationSession(
        [_Result(scalar=document_row), _Result(scalar=case_row)],
        document=document_row,
    )

    await SqlAlchemyCaseIntakeRepository(rerun_session).add_extraction_run(
        document,
        rerun,
        expected_current_run_id=run.id,
    )

    assert case_row.status == "draft"
    assert case_row.current_version == 1
    assert rerun_session.committed


async def test_repository_reextraction_locks_and_checks_the_current_run() -> None:
    case_row = _case_file()
    document = _document_record(case_row)
    document_row = _document(
        uri=document.stored.uri,
        metadata={"latest_extraction_run_id": "current-run"},
    )
    rerun = ExtractionRunRecord(
        id="rerun".ljust(32, "0"),
        org_id=case_row.org_id,
        document_id=document.id,
        requested_document_type=None,
    )
    stale_session = _LifecycleSession([_Result(scalar=document_row)])

    with pytest.raises(DocumentExtractionRunConflictError) as stale:
        await SqlAlchemyCaseIntakeRepository(stale_session).add_extraction_run(
            document,
            rerun,
            expected_current_run_id="stale-run",
        )

    assert stale.value.actual_run_id == "current-run"
    assert stale_session.rolled_back
    sql = str(
        stale_session.statements[0].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert f"case_documents.id = '{document.id}'" in sql
    assert f"case_files.user_id = '{case_row.user_id}'" in sql
    assert "FOR UPDATE" in sql

    document_row.status = "extracting"
    busy_session = _LifecycleSession([_Result(scalar=document_row)])
    with pytest.raises(DocumentProcessingError):
        await SqlAlchemyCaseIntakeRepository(busy_session).add_extraction_run(
            document,
            rerun,
            expected_current_run_id="current-run",
        )
    assert busy_session.rolled_back


async def test_repository_same_sha_reattach_reuses_the_retained_object() -> None:
    case_row = _case_file()
    case_row.status = "ready"
    retained_uri = "gs://private-user-docs/orgs/org-demo/loan.pdf"
    document_row = _document(
        uri=retained_uri,
        metadata={
            "latest_extraction_run_id": "old-run",
            "object_name": "orgs/org-demo/loan.pdf",
            "content_type": "application/pdf",
            "archived_at": datetime.now(UTC).isoformat(),
        },
    )
    document_row.status = "archived"
    document_row.object_generation = "42"
    document = _document_record(case_row)
    document.filename = "loan-letter-corrected.pdf"
    document.safe_filename = "loan-letter-corrected.pdf"
    document.stored = StoredDocument(
        uri=retained_uri,
        object_name="orgs/org-demo/loan.pdf",
        size_bytes=document.size_bytes,
        content_type=document.media_type,
        generation="42",
    )
    rerun = ExtractionRunRecord(
        id="reattach-run".ljust(32, "0"),
        org_id=case_row.org_id,
        document_id=document.id,
        requested_document_type=None,
    )
    session = _DocumentMutationSession(
        [_Result(scalar=document_row), _Result(scalar=case_row)],
        document=document_row,
    )

    await SqlAlchemyCaseIntakeRepository(session).add_extraction_run(
        document,
        rerun,
        expected_current_run_id="old-run",
    )

    assert document_row.status == "queued"
    assert document_row.gcs_uri == retained_uri
    assert document_row.object_generation == "42"
    assert document_row.original_filename == "loan-letter-corrected.pdf"
    assert document_row.metadata_json["latest_extraction_run_id"] == rerun.id
    assert "archived_at" not in document_row.metadata_json
    assert session.committed


async def test_repository_document_detachment_reserves_and_can_restore_the_tenant_row() -> None:
    case_row = _case_file()
    case_row.status = "ready"
    run_row = _run()
    document_row = _document(
        uri="gs://private-user-docs/orgs/org-demo/loan.pdf",
        metadata={
            "latest_extraction_run_id": run_row.id,
            "object_name": "orgs/org-demo/loan.pdf",
            "content_type": "application/pdf",
        },
    )
    begin_session = _LifecycleSession(
        [_Result(first=(document_row, case_row)), _Result(scalar=run_row)]
    )
    repository = SqlAlchemyCaseIntakeRepository(begin_session)

    detachment = await repository.begin_document_detachment(
        CaseActor(org_id=case_row.org_id, user_id=case_row.user_id),
        document_row.id,
        base_extraction_run_id=run_row.id,
    )

    assert document_row.status == "detaching"
    assert case_row.status == "draft"
    assert detachment.previous_status == "done"
    assert detachment.previous_case_status == "ready"
    begin_sql = str(
        begin_session.statements[0].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert f"case_documents.id = '{document_row.id}'" in begin_sql
    assert f"case_files.org_id = '{case_row.org_id}'" in begin_sql
    assert f"case_files.user_id = '{case_row.user_id}'" in begin_sql
    assert "FOR UPDATE" in begin_sql

    abort_session = _LifecycleSession([_Result(first=(document_row, case_row))])
    await SqlAlchemyCaseIntakeRepository(abort_session).abort_document_detachment(detachment)

    assert document_row.status == "done"
    assert case_row.status == "ready"
    assert not any(key.startswith("detachment_") for key in document_row.metadata_json)
    assert abort_session.committed


async def test_repository_document_detachment_archives_without_deleting_history() -> None:
    case_row = _case_file(current_version=1)
    case_row.status = "ready"
    case_row.onboarding_step = 1
    run_row = _run()
    document_row = _document(
        uri="gs://private-user-docs/orgs/org-demo/loan.pdf",
        metadata={
            "latest_extraction_run_id": run_row.id,
            "object_name": "orgs/org-demo/loan.pdf",
            "content_type": "application/pdf",
        },
    )
    begin_session = _LifecycleSession(
        [_Result(first=(document_row, case_row)), _Result(scalar=run_row)]
    )
    detachment = await SqlAlchemyCaseIntakeRepository(begin_session).begin_document_detachment(
        CaseActor(org_id=case_row.org_id, user_id=case_row.user_id),
        document_row.id,
        base_extraction_run_id=run_row.id,
    )
    claim = CaseClaim.new(
        field_key="finances.education_loan",
        value="3800000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id=document_row.id,
            extraction_run_id=run_row.id,
        ),
        confidence=0.98,
    )
    aggregate = CaseFileAggregate.new(
        case_file_id=case_row.id,
        org_id=case_row.org_id,
        user_id=case_row.user_id,
        visa_type=case_row.visa_type,
    )
    with_document = ClaimMerger().append(
        aggregate,
        [claim],
        cause=f"document_extracted:{document_row.id}",
    )
    without_document = ClaimMerger().remove_document(
        with_document,
        document_row.id,
        cause=f"document_detached:{document_row.id}",
    )
    complete_session = _LifecycleSession(
        [_Result(first=(document_row, case_row)), _Result(scalars=[claim.id])]
    )

    await SqlAlchemyCaseIntakeRepository(complete_session).complete_document_detachment(
        detachment,
        case_file=without_document,
    )

    assert document_row.status == "archived"
    assert document_row.gcs_uri == "gs://private-user-docs/orgs/org-demo/loan.pdf"
    assert document_row.metadata_json["archived_at"]
    assert case_row.current_version == 2
    version = next(row for row in complete_session.added if isinstance(row, CaseFileVersion))
    assert version.claim_ids == []
    assert complete_session.committed


async def test_repository_document_detachment_rejects_a_divergent_same_version() -> None:
    case_row = _case_file(current_version=2)
    run_row = _run()
    lease_started_at = datetime.now(UTC)
    document_row = _document(
        uri="gs://private-user-docs/orgs/org-demo/loan.pdf",
        metadata={
            "latest_extraction_run_id": run_row.id,
            "detachment_base_extraction_run_id": run_row.id,
            "detachment_started_at": lease_started_at.isoformat(),
        },
    )
    document_row.status = "detaching"
    document = _document_record(case_row)
    document.id = document_row.id
    document.status = "detaching"
    document.latest_extraction_run_id = run_row.id
    detachment = DocumentDetachment(
        document=document,
        previous_status="done",
        previous_case_status="draft",
        base_extraction_run_id=run_row.id,
        lease_started_at=lease_started_at,
    )
    aggregate = CaseFileAggregate.new(
        case_file_id=case_row.id,
        org_id=case_row.org_id,
        user_id=case_row.user_id,
        visa_type=case_row.visa_type,
    )
    with_document = ClaimMerger().append(
        aggregate,
        [
            CaseClaim.new(
                field_key="finances.education_loan",
                value="3800000",
                currency="INR",
                source=ClaimSource(
                    kind=SourceKind.EXTRACTED,
                    document_id=document_row.id,
                    extraction_run_id=run_row.id,
                ),
                confidence=0.98,
            )
        ],
        cause=f"document_extracted:{document_row.id}",
    )
    proposed = ClaimMerger().remove_document(
        with_document,
        document_row.id,
        cause=f"document_detached:{document_row.id}",
    )
    session = _LifecycleSession(
        [
            _Result(first=(document_row, case_row)),
            _Result(scalar="f" * 64),
        ]
    )

    with pytest.raises(CaseVersionConflictError) as conflict:
        await SqlAlchemyCaseIntakeRepository(session).complete_document_detachment(
            detachment,
            case_file=proposed,
        )

    assert conflict.value.expected == 1
    assert conflict.value.actual == 2
    assert document_row.status == "detaching"
    assert session.rolled_back


async def test_repository_finalization_treats_detachment_as_processing() -> None:
    case_row = _case_file(current_version=1)
    case_row.onboarding_step = 5
    session = _QueuedSession(
        [
            _Result(scalar=case_row),
            _Result(scalar="detaching-document-id"),
        ]
    )

    with pytest.raises(CaseFinalizationBlockedError) as blocked:
        await SqlAlchemyCaseIntakeRepository(session).finalize_case_file(
            CaseActor(org_id=case_row.org_id, user_id=case_row.user_id),
            base_version=case_row.current_version,
        )

    assert blocked.value.code == "case_documents_processing"
    processing_sql = str(
        session.statements[1].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "case_documents.status IN ('queued', 'extracting', 'detaching')" in processing_sql


async def test_invocation_recorder_persists_safe_composite_references_and_run_totals() -> None:
    case_row = _case_file()
    run_row = _run(status="running")
    run_row.extraction_schema_version = "pending.v1"
    document_row = _document(
        uri="gs://private-user-docs/orgs/org-demo/loan.pdf",
        metadata={"latest_extraction_run_id": run_row.id},
    )
    session = _InvocationSession(
        [
            _Result(first=(document_row, case_row)),
            _Result(scalar=run_row),
        ]
    )

    await SqlAlchemyInvocationRecorder(session).record(
        InvocationRecord(
            role="extractor",
            operation="extract",
            document_id=document_row.id,
            provider="gemini",
            model="gemini-3.5-flash",
            prompt_version="case-document-loan-sanction-letter.v1",
            schema_version="loan_sanction_letter.v1",
            prompt_sha256="b" * 64,
            output_sha256="c" * 64,
            input_tokens=120,
            output_tokens=40,
            cost_microusd=17,
            latency_ms=250,
            status="succeeded",
        )
    )

    assert session.committed
    assert run_row.input_tokens == 120
    assert run_row.output_tokens == 40
    assert run_row.cost_microusd == 17
    assert run_row.latency_ms == 250
    assert run_row.prompt_version == "case-document-loan-sanction-letter.v1"
    assert run_row.extraction_schema_version == "loan_sanction_letter.v1"
    invocation = session.added[0]
    assert isinstance(invocation, AIInvocation)
    assert invocation.case_file_id == case_row.id
    assert invocation.case_file_version == case_row.current_version
    assert invocation.case_document_id == document_row.id
    assert invocation.extraction_run_id == run_row.id
    assert invocation.model_registry_version is None
    assert invocation.prompt_key is None
    assert invocation.prompt_version is None
    assert invocation.prompt_snapshot_sha256 == "b" * 64
    assert invocation.input_sha256 == document_row.sha256
    assert invocation.output_sha256 == "c" * 64


class _VersionSession:
    def __init__(self, case_row: CaseFile) -> None:
        self.case_row = case_row
        self.execute_count = 0
        self.events: list[str] = []

    async def execute(self, statement: Any) -> _Result:
        del statement
        self.execute_count += 1
        if self.execute_count == 1:
            return _Result(scalar=self.case_row)
        return _Result(scalars=[])

    def add(self, row: Any) -> None:
        self.events.append(f"add:{type(row).__name__}")

    async def flush(self) -> None:
        self.events.append("flush")

    async def commit(self) -> None:
        self.events.append("commit")

    async def rollback(self) -> None:
        return None


async def test_repository_flushes_version_before_claims_and_rejects_stale_save() -> None:
    case_row = _case_file(current_version=0)
    case_row.status = "ready"
    aggregate = CaseFileAggregate.new(
        case_file_id=case_row.id,
        org_id=case_row.org_id,
        user_id=case_row.user_id,
        visa_type="F1",
    )
    updated = ClaimMerger().append(
        aggregate,
        [
            CaseClaim.new(
                field_key="finances.education_loan",
                value="3800000",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source=ClaimSource(
                    kind=SourceKind.EXTRACTED,
                    document_id="doc".ljust(32, "0"),
                    extraction_run_id="run".ljust(32, "0"),
                ),
                confidence=0.98,
                page=1,
            )
        ],
        cause="document_extracted:doc",
    )
    session = _VersionSession(case_row)

    await SqlAlchemyCaseIntakeRepository(session).save_case_file(updated)

    assert session.events == [
        "add:CaseFileVersion",
        "flush",
        "add:CaseFieldClaim",
        "commit",
    ]
    assert case_row.status == "draft"

    stale_row = _case_file(current_version=2)
    stale_session = _VersionSession(stale_row)
    with pytest.raises(CaseVersionConflictError) as error:
        await SqlAlchemyCaseIntakeRepository(stale_session).save_case_file(updated)
    assert error.value.expected == 1
    assert error.value.actual == 2
    assert stale_session.events == []
