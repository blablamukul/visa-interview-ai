from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    CaseFileAggregate,
    ClaimMerger,
    ClaimOperation,
    ClaimSource,
    SourceKind,
    active_claims,
    conflict_exposure_claim_ids,
    conflict_exposure_fingerprint,
)
from backend.app.case_intake.derivations import derive_university_ranking_tier
from backend.app.case_intake.extraction import (
    DocumentPayload,
    DocumentType,
    ExtractionResult,
)
from backend.app.case_intake.storage import (
    DocumentStorage,
    SignedPreview,
    StoredDocument,
    build_document_object_name,
)
from backend.app.case_intake.validation import DocumentUploadValidator
from backend.app.ds160.registry import (
    ds160_field_by_key,
    ds160_reconciliation_field_keys,
)

_BROWSER_HEIF_CONTENT_TYPES = frozenset(
    {
        "image/heic-sequence",
        "image/heif-sequence",
        "image/x-heic",
        "image/x-heic-sequence",
        "image/x-heif",
        "image/x-heif-sequence",
    }
)
_SYSTEM_DERIVED_FIELD_KEYS = frozenset({"admission.ranking_tier"})
_CONFLICT_RESOLUTION_PROJECTIONS: dict[str, tuple[str, ...]] = {
    "academics.english_test": ("academics.english_test_name",),
    "academics.gre_gmat": ("academics.standardized_test_name",),
    "admission.other_application": ("admission.other_application_institutions",),
    "finances.education_loan": ("finances.education_loan_sanctioned_amount",),
    "finances.loan_cosigner": ("finances.loan_cosigner_name",),
    "finances.savings": ("finances.savings_owner",),
    "finances.sponsor": ("finances.sponsor_name",),
    "identity.name": ("identity.given_names",),
    "vetting.social_media_handles": ("vetting.social_media_identifiers",),
}
CASE_MUTATION_MAX_ATTEMPTS = 16
EXTRACTION_RUN_LEASE_DURATION = timedelta(minutes=15)
DOCUMENT_DETACHMENT_LEASE_DURATION = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class CaseActor:
    org_id: str
    user_id: str

    def __post_init__(self) -> None:
        if not self.org_id.strip() or not self.user_id.strip():
            raise ValueError("case actor identity is required")


@dataclass(frozen=True, slots=True)
class DS160FormRecord:
    id: str
    org_id: str
    user_id: str
    case_file_id: str
    schema_version: int


@dataclass(slots=True)
class CaseDocumentRecord:
    id: str
    org_id: str
    user_id: str
    case_file_id: str
    filename: str
    safe_filename: str
    media_type: str
    size_bytes: int
    sha256: str
    page_count: int | None
    stored: StoredDocument
    declared_document_type: DocumentType | None
    detected_document_type: DocumentType | None = None
    classification_confidence: float | None = None
    status: str = "queued"
    review_required: bool = False
    latest_extraction_run_id: str | None = None
    latest_extraction_status: str | None = None
    latest_extraction_error_code: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(slots=True)
class ExtractionRunRecord:
    id: str
    org_id: str
    document_id: str
    requested_document_type: DocumentType | None
    status: str = "queued"
    attempt_count: int = 0
    result: ExtractionResult | None = None
    error_code: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ClaimedExtractionRun:
    run: ExtractionRunRecord
    acquired: bool
    lease_attempt: int | None = None
    lease_started_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class UploadResult:
    document: CaseDocumentRecord
    extraction_run: ExtractionRunRecord
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class DocumentDetachment:
    document: CaseDocumentRecord
    previous_status: str
    previous_case_status: str
    previous_case_version: int = 0
    previous_intake_step: int = 1
    base_extraction_run_id: str | None = None
    lease_started_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class _DocumentDetachmentLease:
    previous_status: str
    previous_case_status: str
    previous_case_version: int
    previous_intake_step: int
    base_extraction_run_id: str
    started_at: datetime


@dataclass(frozen=True, slots=True)
class CaseReview:
    case_file: CaseFileAggregate
    documents: tuple[CaseDocumentRecord, ...]


@dataclass(frozen=True, slots=True)
class CaseConflictExposureRecord:
    id: str
    org_id: str
    user_id: str
    case_file_id: str
    case_file_version: int
    field_key: str
    entity_key: str | None
    claim_ids: tuple[str, ...]
    conflict_fingerprint: str
    exposed_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class CaseFieldUpdate:
    field_key: str
    source_context: str
    value: str | None = None
    operation: ClaimOperation | str = ClaimOperation.SET
    currency: str | None = None
    entity_key: str | None = None
    source_document_id: str | None = None
    resolves_claim_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        operation = ClaimOperation(self.operation)
        object.__setattr__(self, "operation", operation)
        if not self.field_key.strip() or not self.source_context.strip():
            raise ValueError("case field update requires field and source context")
        if operation is ClaimOperation.SET and not (self.value or "").strip():
            raise ValueError("set case field updates require a value")
        if operation is ClaimOperation.CLEAR and self.value not in {None, ""}:
            raise ValueError("clear case field updates must not carry a value")


class CaseVersionConflictError(ValueError):
    def __init__(self, *, expected: int, actual: int) -> None:
        super().__init__(f"case file changed from version {expected} to {actual}")
        self.expected = expected
        self.actual = actual


class CaseConflictResolutionError(ValueError):
    def __init__(self, message: str = "The selected conflict is no longer actionable") -> None:
        super().__init__(message)


class CaseConflictExposureError(ValueError):
    def __init__(self, message: str = "The rendered conflict is no longer actionable") -> None:
        super().__init__(message)


class CaseFinalizationBlockedError(ValueError):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class DocumentExtractionRunConflictError(ValueError):
    def __init__(self, *, expected_run_id: str, actual_run_id: str | None) -> None:
        super().__init__(f"document extraction changed from {expected_run_id} to {actual_run_id}")
        self.expected_run_id = expected_run_id
        self.actual_run_id = actual_run_id


class DocumentProcessingError(ValueError):
    def __init__(self, *, actual_run_id: str | None) -> None:
        super().__init__("case document extraction is still processing")
        self.actual_run_id = actual_run_id


class ExtractionRunInProgressError(RuntimeError):
    def __init__(self, *, run_id: str) -> None:
        super().__init__("extraction run is active or this worker no longer owns its lease")
        self.run_id = run_id


class ExtractionTaskDispatcher(Protocol):
    async def enqueue(self, extraction_run_id: str) -> None: ...


class CaseDocumentExtractor(Protocol):
    async def extract(
        self,
        document: DocumentPayload,
        *,
        document_type: DocumentType | None = None,
    ) -> ExtractionResult: ...


class CaseIntakeRepository(Protocol):
    async def get_or_create_case_file(self, actor: CaseActor) -> CaseFileAggregate: ...

    async def get_or_create_ds160_form(
        self,
        actor: CaseActor,
        case_file_id: str,
    ) -> DS160FormRecord: ...

    async def find_document_by_sha(
        self,
        actor: CaseActor,
        sha256: str,
    ) -> CaseDocumentRecord | None: ...

    async def add_upload(
        self,
        document: CaseDocumentRecord,
        run: ExtractionRunRecord,
    ) -> None: ...

    async def add_extraction_run(
        self,
        document: CaseDocumentRecord,
        run: ExtractionRunRecord,
        *,
        expected_current_run_id: str,
    ) -> None: ...

    async def get_document_for_actor(
        self,
        actor: CaseActor,
        document_id: str,
    ) -> CaseDocumentRecord | None: ...

    async def get_document_for_lifecycle(
        self,
        actor: CaseActor,
        document_id: str,
    ) -> CaseDocumentRecord | None: ...

    async def get_run(self, run_id: str) -> ExtractionRunRecord | None: ...

    async def get_document_for_run(self, run_id: str) -> CaseDocumentRecord | None: ...

    async def claim_run(self, run_id: str) -> ClaimedExtractionRun | None: ...

    async def complete_run(
        self,
        *,
        run_id: str,
        result: ExtractionResult,
        case_file: CaseFileAggregate,
        review_required: bool,
        expected_attempt: int,
        lease_started_at: datetime,
    ) -> ExtractionRunRecord: ...

    async def fail_run(
        self,
        run_id: str,
        *,
        error_code: str,
        expected_attempt: int | None = None,
        lease_started_at: datetime | None = None,
    ) -> None: ...

    async def list_documents(self, actor: CaseActor) -> tuple[CaseDocumentRecord, ...]: ...

    async def recover_expired_detachments(self, actor: CaseActor) -> None: ...

    async def begin_document_detachment(
        self,
        actor: CaseActor,
        document_id: str,
        *,
        base_extraction_run_id: str,
    ) -> DocumentDetachment: ...

    async def complete_document_detachment(
        self,
        detachment: DocumentDetachment,
        *,
        case_file: CaseFileAggregate,
    ) -> None: ...

    async def abort_document_detachment(self, detachment: DocumentDetachment) -> None: ...

    async def save_case_file(
        self,
        case_file: CaseFileAggregate,
        *,
        expected_base_version: int | None = None,
    ) -> CaseFileAggregate: ...

    async def finalize_case_file(
        self,
        actor: CaseActor,
        *,
        base_version: int,
    ) -> CaseFileAggregate: ...

    async def record_conflict_exposure(
        self,
        actor: CaseActor,
        exposure: CaseConflictExposureRecord,
        *,
        expected_case_version: int,
    ) -> CaseConflictExposureRecord: ...


class InMemoryCaseIntakeRepository:
    """Behavioral reference repository used by focused tests and local adapters."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._lock = asyncio.Lock()
        self._claims = ClaimMerger()
        self._clock = clock or (lambda: datetime.now(UTC))
        self.case_files: dict[tuple[str, str], CaseFileAggregate] = {}
        self.ds160_forms: dict[tuple[str, str], DS160FormRecord] = {}
        self.documents: dict[str, CaseDocumentRecord] = {}
        self.runs: dict[str, ExtractionRunRecord] = {}
        self.conflict_exposures: dict[
            tuple[str, str, str, str],
            CaseConflictExposureRecord,
        ] = {}
        self._detachments: dict[str, _DocumentDetachmentLease] = {}

    async def get_or_create_case_file(self, actor: CaseActor) -> CaseFileAggregate:
        key = (actor.org_id, actor.user_id)
        async with self._lock:
            aggregate = self.case_files.get(key)
            if aggregate is None:
                aggregate = CaseFileAggregate.new(
                    case_file_id=uuid.uuid4().hex,
                    org_id=actor.org_id,
                    user_id=actor.user_id,
                    visa_type="F1",
                )
                self.case_files[key] = aggregate
            return aggregate

    async def get_or_create_ds160_form(
        self,
        actor: CaseActor,
        case_file_id: str,
    ) -> DS160FormRecord:
        aggregate = await self.get_or_create_case_file(actor)
        if aggregate.case_file_id != case_file_id:
            raise LookupError("case file not found")
        key = (actor.org_id, case_file_id)
        async with self._lock:
            form = self.ds160_forms.get(key)
            if form is None:
                form = DS160FormRecord(
                    id=uuid.uuid4().hex,
                    org_id=actor.org_id,
                    user_id=actor.user_id,
                    case_file_id=case_file_id,
                    schema_version=1,
                )
                self.ds160_forms[key] = form
            elif form.case_file_id != case_file_id:
                raise LookupError("DS-160 form belongs to another case file")
            return form

    async def find_document_by_sha(
        self,
        actor: CaseActor,
        sha256: str,
    ) -> CaseDocumentRecord | None:
        return next(
            (
                document
                for document in self.documents.values()
                if document.org_id == actor.org_id
                and document.user_id == actor.user_id
                and document.sha256 == sha256
            ),
            None,
        )

    async def add_upload(
        self,
        document: CaseDocumentRecord,
        run: ExtractionRunRecord,
    ) -> None:
        async with self._lock:
            self._invalidate_case_for_document(document)
            document.latest_extraction_status = run.status
            document.latest_extraction_error_code = run.error_code
            self.documents[document.id] = document
            self.runs[run.id] = run

    async def add_extraction_run(
        self,
        document: CaseDocumentRecord,
        run: ExtractionRunRecord,
        *,
        expected_current_run_id: str,
    ) -> None:
        async with self._lock:
            current = self.documents.get(document.id)
            if current is None or (current.org_id, current.user_id) != (
                document.org_id,
                document.user_id,
            ):
                raise LookupError("case document not found")
            if current.latest_extraction_run_id != expected_current_run_id:
                raise DocumentExtractionRunConflictError(
                    expected_run_id=expected_current_run_id,
                    actual_run_id=current.latest_extraction_run_id,
                )
            if current.status in {"queued", "extracting", "detaching"}:
                raise DocumentProcessingError(actual_run_id=current.latest_extraction_run_id)
            self._invalidate_case_for_document(current)
            if current.status == "archived":
                current.filename = document.filename
                current.safe_filename = document.safe_filename
                current.media_type = document.media_type
                current.size_bytes = document.size_bytes
                current.page_count = document.page_count
                current.stored = document.stored
                current.detected_document_type = None
                current.classification_confidence = None
            current.declared_document_type = document.declared_document_type
            current.latest_extraction_run_id = run.id
            current.latest_extraction_status = run.status
            current.latest_extraction_error_code = None
            current.status = "queued"
            current.review_required = False
            self.runs[run.id] = run

    async def get_document_for_actor(
        self,
        actor: CaseActor,
        document_id: str,
    ) -> CaseDocumentRecord | None:
        document = self.documents.get(document_id)
        if (
            document is None
            or (document.org_id, document.user_id)
            != (
                actor.org_id,
                actor.user_id,
            )
            or document.status in {"archived", "detaching"}
        ):
            return None
        return document

    async def get_document_for_lifecycle(
        self,
        actor: CaseActor,
        document_id: str,
    ) -> CaseDocumentRecord | None:
        document = self.documents.get(document_id)
        if (
            document is None
            or (document.org_id, document.user_id)
            != (
                actor.org_id,
                actor.user_id,
            )
            or document.status == "archived"
        ):
            return None
        return document

    async def get_run(self, run_id: str) -> ExtractionRunRecord | None:
        return self.runs.get(run_id)

    async def get_document_for_run(self, run_id: str) -> CaseDocumentRecord | None:
        run = self.runs.get(run_id)
        return self.documents.get(run.document_id) if run is not None else None

    async def claim_run(self, run_id: str) -> ClaimedExtractionRun | None:
        async with self._lock:
            run = self.runs.get(run_id)
            if run is None:
                return None
            now = self._clock()
            if run.status == "succeeded":
                return ClaimedExtractionRun(run=run, acquired=False)
            if (
                run.status == "running"
                and run.started_at is not None
                and run.started_at > now - EXTRACTION_RUN_LEASE_DURATION
            ):
                return ClaimedExtractionRun(run=run, acquired=False)
            document = self.documents[run.document_id]
            if document.latest_extraction_run_id != run.id or document.status in {
                "archived",
                "detaching",
            }:
                run.status = "failed"
                run.error_code = "stale_extraction_run"
                run.completed_at = datetime.now(UTC)
                return ClaimedExtractionRun(run=run, acquired=False)
            run.status = "running"
            run.attempt_count += 1
            run.started_at = now
            run.completed_at = None
            run.error_code = None
            self._invalidate_case_for_document(document)
            document.status = "extracting"
            document.latest_extraction_status = run.status
            document.latest_extraction_error_code = None
            return ClaimedExtractionRun(
                run=run,
                acquired=True,
                lease_attempt=run.attempt_count,
                lease_started_at=now,
            )

    async def complete_run(
        self,
        *,
        run_id: str,
        result: ExtractionResult,
        case_file: CaseFileAggregate,
        review_required: bool,
        expected_attempt: int,
        lease_started_at: datetime,
    ) -> ExtractionRunRecord:
        async with self._lock:
            run = self.runs[run_id]
            if run.status == "succeeded":
                return run
            if (
                run.status != "running"
                or run.attempt_count != expected_attempt
                or run.started_at != lease_started_at
            ):
                return run
            document = self.documents[run.document_id]
            if (
                document.org_id != run.org_id
                or document.latest_extraction_run_id != run.id
                or document.status != "extracting"
            ):
                run.status = "failed"
                run.error_code = "stale_extraction_run"
                run.completed_at = self._clock()
                return run
            current_case = self.case_files[(document.org_id, document.user_id)]
            current_claim_ids = {claim.id for claim in current_case.claims}
            additions = tuple(
                claim for claim in case_file.claims if claim.id not in current_claim_ids
            )
            merged_case = self._claims.replace_document_extraction(
                current_case,
                document.id,
                additions,
                cause=(
                    case_file.current_version.cause
                    if case_file.versions
                    else f"document_extracted:{document.id}"
                ),
            )
            run.status = "succeeded"
            run.result = result
            run.completed_at = self._clock()
            document.detected_document_type = result.document_type
            document.classification_confidence = result.classification_confidence
            merged_review_required = review_required or _document_has_conflict(
                merged_case,
                document.id,
            )
            document.review_required = merged_review_required
            document.status = "needs_review" if merged_review_required else "done"
            document.latest_extraction_status = run.status
            document.latest_extraction_error_code = None
            self.case_files[(document.org_id, document.user_id)] = replace(
                merged_case,
                status="draft",
            )
            return run

    async def fail_run(
        self,
        run_id: str,
        *,
        error_code: str,
        expected_attempt: int | None = None,
        lease_started_at: datetime | None = None,
    ) -> None:
        async with self._lock:
            run = self.runs[run_id]
            if expected_attempt is not None and (
                run.status != "running"
                or run.attempt_count != expected_attempt
                or run.started_at != lease_started_at
            ):
                return
            if run.status == "succeeded":
                return
            run.status = "failed"
            run.error_code = error_code
            run.completed_at = self._clock()
            document = self.documents[run.document_id]
            if document.latest_extraction_run_id == run.id:
                document.status = "failed"
                document.latest_extraction_status = run.status
                document.latest_extraction_error_code = error_code

    async def list_documents(self, actor: CaseActor) -> tuple[CaseDocumentRecord, ...]:
        return tuple(
            sorted(
                (
                    document
                    for document in self.documents.values()
                    if (document.org_id, document.user_id) == (actor.org_id, actor.user_id)
                    and document.status not in {"archived", "detaching"}
                ),
                key=lambda document: document.created_at,
            )
        )

    async def begin_document_detachment(
        self,
        actor: CaseActor,
        document_id: str,
        *,
        base_extraction_run_id: str,
    ) -> DocumentDetachment:
        async with self._lock:
            document = self.documents.get(document_id)
            if document is None or (document.org_id, document.user_id) != (
                actor.org_id,
                actor.user_id,
            ):
                raise LookupError("case document not found")
            if document.latest_extraction_run_id != base_extraction_run_id:
                raise DocumentExtractionRunConflictError(
                    expected_run_id=base_extraction_run_id,
                    actual_run_id=document.latest_extraction_run_id,
                )
            case_key = (document.org_id, document.user_id)
            current_case = self.case_files[case_key]
            now = self._clock()
            if document.status == "archived":
                return DocumentDetachment(
                    document=document,
                    previous_status="archived",
                    previous_case_status=current_case.status,
                    previous_case_version=current_case.version,
                    previous_intake_step=current_case.intake_step,
                    base_extraction_run_id=base_extraction_run_id,
                )
            if document.status == "detaching":
                lease = self._detachments.get(document.id)
                if (
                    lease is None
                    or lease.started_at > now - DOCUMENT_DETACHMENT_LEASE_DURATION
                    or lease.base_extraction_run_id != document.latest_extraction_run_id
                ):
                    raise DocumentProcessingError(actual_run_id=document.latest_extraction_run_id)
                self._restore_detachment(document, lease)
                current_case = self.case_files[case_key]
            if document.status in {"queued", "extracting"}:
                raise DocumentProcessingError(actual_run_id=document.latest_extraction_run_id)
            previous_status = document.status
            previous_case_status = current_case.status
            lease = _DocumentDetachmentLease(
                previous_status=previous_status,
                previous_case_status=previous_case_status,
                previous_case_version=current_case.version,
                previous_intake_step=current_case.intake_step,
                base_extraction_run_id=base_extraction_run_id,
                started_at=now,
            )
            self._detachments[document.id] = lease
            self._invalidate_case_for_document(document)
            document.status = "detaching"
            return DocumentDetachment(
                document=document,
                previous_status=previous_status,
                previous_case_status=previous_case_status,
                previous_case_version=current_case.version,
                previous_intake_step=current_case.intake_step,
                base_extraction_run_id=base_extraction_run_id,
                lease_started_at=now,
            )

    async def complete_document_detachment(
        self,
        detachment: DocumentDetachment,
        *,
        case_file: CaseFileAggregate,
    ) -> None:
        async with self._lock:
            document = self.documents.get(detachment.document.id)
            if document is None:
                raise LookupError("case document not found")
            if document.status == "archived":
                return
            lease = self._detachments.get(document.id)
            if (
                lease is None
                or detachment.base_extraction_run_id != document.latest_extraction_run_id
                or lease.base_extraction_run_id != detachment.base_extraction_run_id
                or lease.started_at != detachment.lease_started_at
                or lease.started_at <= self._clock() - DOCUMENT_DETACHMENT_LEASE_DURATION
            ):
                raise DocumentProcessingError(actual_run_id=document.latest_extraction_run_id)
            if document.status != "detaching":
                raise DocumentProcessingError(actual_run_id=document.latest_extraction_run_id)
            case_key = (document.org_id, document.user_id)
            current_case = self.case_files[case_key]
            same_version_changed = case_file.version == current_case.version and (
                bool(case_file.versions) != bool(current_case.versions)
                or (
                    case_file.versions
                    and current_case.versions
                    and case_file.current_version.content_sha256
                    != current_case.current_version.content_sha256
                )
            )
            intake_step_changed = case_file.intake_step != current_case.intake_step
            if (
                case_file.version < current_case.version
                or same_version_changed
                or intake_step_changed
            ):
                raise CaseVersionConflictError(
                    expected=(
                        max(case_file.version - 1, 0) if same_version_changed else case_file.version
                    ),
                    actual=current_case.version,
                )
            document.status = "archived"
            self._detachments.pop(document.id, None)
            self.case_files[case_key] = replace(
                case_file,
                status="draft",
            )

    async def abort_document_detachment(self, detachment: DocumentDetachment) -> None:
        async with self._lock:
            document = self.documents.get(detachment.document.id)
            if document is not None and document.status == "detaching":
                lease = self._detachments.get(document.id)
                if (
                    lease is not None
                    and lease.base_extraction_run_id == detachment.base_extraction_run_id
                    and lease.started_at == detachment.lease_started_at
                ):
                    self._restore_detachment(document, lease)

    async def recover_expired_detachments(self, actor: CaseActor) -> None:
        async with self._lock:
            cutoff = self._clock() - DOCUMENT_DETACHMENT_LEASE_DURATION
            for document in self.documents.values():
                if (document.org_id, document.user_id) != (
                    actor.org_id,
                    actor.user_id,
                ) or document.status != "detaching":
                    continue
                lease = self._detachments.get(document.id)
                if (
                    lease is not None
                    and lease.started_at <= cutoff
                    and lease.base_extraction_run_id == document.latest_extraction_run_id
                ):
                    self._restore_detachment(document, lease)

    async def save_case_file(
        self,
        case_file: CaseFileAggregate,
        *,
        expected_base_version: int | None = None,
    ) -> CaseFileAggregate:
        async with self._lock:
            key = (case_file.org_id, case_file.user_id)
            current = self.case_files.get(key)
            if current is None:
                raise LookupError("case file not found")
            if expected_base_version is None:
                if case_file.version < current.version:
                    raise CaseVersionConflictError(
                        expected=case_file.version,
                        actual=current.version,
                    )
            elif current.version != expected_base_version:
                raise CaseVersionConflictError(
                    expected=expected_base_version,
                    actual=current.version,
                )
            persisted = case_file
            material_change = (
                persisted.version != current.version or persisted.intake_step != current.intake_step
            )
            persisted = replace(persisted, status="draft") if material_change else persisted
            self.case_files[key] = persisted
            return persisted

    async def finalize_case_file(
        self,
        actor: CaseActor,
        *,
        base_version: int,
    ) -> CaseFileAggregate:
        key = (actor.org_id, actor.user_id)
        async with self._lock:
            aggregate = self.case_files.get(key)
            if aggregate is None:
                raise LookupError("case file not found")
            if aggregate.version != base_version:
                raise CaseVersionConflictError(
                    expected=base_version,
                    actual=aggregate.version,
                )
            if aggregate.version < 1 or not aggregate.versions:
                raise CaseFinalizationBlockedError(
                    "case_file_empty",
                    "Add at least one case-file detail before starting an interview.",
                )
            if aggregate.intake_step != 5:
                raise CaseFinalizationBlockedError(
                    "intake_summary_incomplete",
                    "Review the case summary before starting an interview.",
                )
            if any(
                document.status in {"queued", "extracting", "detaching"}
                and (document.org_id, document.user_id) == key
                for document in self.documents.values()
            ):
                raise CaseFinalizationBlockedError(
                    "case_documents_processing",
                    "Wait for document extraction to finish before starting an interview.",
                    retryable=True,
                )
            ready = replace(aggregate, status="ready")
            self.case_files[key] = ready
            return ready

    async def record_conflict_exposure(
        self,
        actor: CaseActor,
        exposure: CaseConflictExposureRecord,
        *,
        expected_case_version: int,
    ) -> CaseConflictExposureRecord:
        async with self._lock:
            aggregate = self.case_files.get((actor.org_id, actor.user_id))
            if (
                aggregate is None
                or aggregate.case_file_id != exposure.case_file_id
                or exposure.org_id != actor.org_id
                or exposure.user_id != actor.user_id
            ):
                raise LookupError("case file not found")
            if aggregate.version != expected_case_version:
                raise CaseVersionConflictError(
                    expected=expected_case_version,
                    actual=aggregate.version,
                )
            key = (
                actor.org_id,
                actor.user_id,
                exposure.case_file_id,
                exposure.conflict_fingerprint,
            )
            existing = self.conflict_exposures.get(key)
            if existing is not None:
                return existing
            self.conflict_exposures[key] = exposure
            return exposure

    def _invalidate_case_for_document(self, document: CaseDocumentRecord) -> None:
        key = (document.org_id, document.user_id)
        aggregate = self.case_files.get(key)
        if aggregate is None or aggregate.case_file_id != document.case_file_id:
            raise LookupError("case file not found")
        self.case_files[key] = replace(aggregate, status="draft")

    def _restore_detachment(
        self,
        document: CaseDocumentRecord,
        lease: _DocumentDetachmentLease,
    ) -> None:
        document.status = lease.previous_status
        case_key = (document.org_id, document.user_id)
        aggregate = self.case_files.get(case_key)
        if (
            aggregate is not None
            and aggregate.version == lease.previous_case_version
            and aggregate.intake_step == lease.previous_intake_step
        ):
            self.case_files[case_key] = replace(
                aggregate,
                status=lease.previous_case_status,
            )
        self._detachments.pop(document.id, None)


class CaseIntakeService:
    def __init__(
        self,
        *,
        repository: CaseIntakeRepository,
        storage: DocumentStorage,
        extractor: CaseDocumentExtractor,
        task_dispatcher: ExtractionTaskDispatcher,
        validator: DocumentUploadValidator | None = None,
        claim_merger: ClaimMerger | None = None,
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._extractor = extractor
        self._tasks = task_dispatcher
        self._validator = validator or DocumentUploadValidator()
        self._claims = claim_merger or ClaimMerger()

    @property
    def max_upload_bytes(self) -> int:
        return self._validator.max_bytes

    async def upload_document(
        self,
        *,
        actor: CaseActor,
        filename: str,
        declared_content_type: str | None,
        data: bytes,
        declared_document_type: DocumentType | None = None,
    ) -> UploadResult:
        validated = self._validator.validate(
            filename=filename,
            declared_content_type=_normalized_browser_content_type(declared_content_type),
            data=data,
        )
        await self._repository.recover_expired_detachments(actor)
        existing = await self._repository.find_document_by_sha(actor, validated.sha256)
        if existing is not None and existing.status == "detaching":
            raise DocumentProcessingError(actual_run_id=existing.latest_extraction_run_id)
        if existing is not None and existing.latest_extraction_run_id:
            run = await self._repository.get_run(existing.latest_extraction_run_id)
            if run is not None:
                if existing.status == "archived":
                    retry = ExtractionRunRecord(
                        id=uuid.uuid4().hex,
                        org_id=actor.org_id,
                        document_id=existing.id,
                        requested_document_type=(
                            declared_document_type or existing.declared_document_type
                        ),
                    )
                    candidate = replace(
                        existing,
                        filename=validated.original_filename,
                        safe_filename=validated.safe_filename,
                        media_type=validated.media_type,
                        size_bytes=validated.size_bytes,
                        page_count=validated.page_count,
                        declared_document_type=(
                            declared_document_type or existing.declared_document_type
                        ),
                    )
                    try:
                        await self._repository.add_extraction_run(
                            candidate,
                            retry,
                            expected_current_run_id=run.id,
                        )
                    except DocumentExtractionRunConflictError as exc:
                        current = await self._repository.get_document_for_lifecycle(
                            actor,
                            existing.id,
                        )
                        if current is None:
                            raise
                        if current.status == "detaching":
                            raise DocumentProcessingError(
                                actual_run_id=current.latest_extraction_run_id
                            ) from exc
                        current_run_id = current.latest_extraction_run_id
                        current_run = (
                            await self._repository.get_run(current_run_id)
                            if current_run_id
                            else None
                        )
                        if current.sha256 != validated.sha256 or current_run is None:
                            raise
                        return UploadResult(
                            document=current,
                            extraction_run=current_run,
                            duplicate=True,
                        )
                    try:
                        await self._tasks.enqueue(retry.id)
                    except Exception as exc:
                        await self._repository.fail_run(retry.id, error_code=type(exc).__name__)
                        raise
                    refreshed = await self.get_document(actor, existing.id)
                    return UploadResult(document=refreshed, extraction_run=retry)
                if run.status != "failed":
                    return UploadResult(document=existing, extraction_run=run, duplicate=True)
                retry = ExtractionRunRecord(
                    id=uuid.uuid4().hex,
                    org_id=actor.org_id,
                    document_id=existing.id,
                    requested_document_type=(
                        declared_document_type or existing.declared_document_type
                    ),
                )
                if declared_document_type is not None:
                    existing.declared_document_type = declared_document_type
                await self._repository.add_extraction_run(
                    existing,
                    retry,
                    expected_current_run_id=run.id,
                )
                try:
                    await self._tasks.enqueue(retry.id)
                except Exception as exc:
                    await self._repository.fail_run(retry.id, error_code=type(exc).__name__)
                    raise
                return UploadResult(document=existing, extraction_run=retry, duplicate=True)

        case_file = await self._repository.get_or_create_case_file(actor)
        document_id = uuid.uuid4().hex
        object_name = build_document_object_name(
            org_id=actor.org_id,
            user_id=actor.user_id,
            document_id=document_id,
            safe_filename=validated.safe_filename,
        )
        stored = await self._storage.put(
            object_name,
            data,
            content_type=validated.media_type,
        )
        run_id = uuid.uuid4().hex
        document = CaseDocumentRecord(
            id=document_id,
            org_id=actor.org_id,
            user_id=actor.user_id,
            case_file_id=case_file.case_file_id,
            filename=validated.original_filename,
            safe_filename=validated.safe_filename,
            media_type=validated.media_type,
            size_bytes=validated.size_bytes,
            sha256=validated.sha256,
            page_count=validated.page_count,
            stored=stored,
            declared_document_type=declared_document_type,
            latest_extraction_run_id=run_id,
            latest_extraction_status="queued",
        )
        run = ExtractionRunRecord(
            id=run_id,
            org_id=actor.org_id,
            document_id=document_id,
            requested_document_type=declared_document_type,
        )
        await self._repository.add_upload(document, run)
        try:
            await self._tasks.enqueue(run.id)
        except Exception as exc:
            await self._repository.fail_run(run.id, error_code=type(exc).__name__)
            raise
        return UploadResult(document=document, extraction_run=run)

    async def process_extraction(self, extraction_run_id: str) -> ExtractionRunRecord:
        existing = await self._repository.get_run(extraction_run_id)
        if existing is None:
            raise LookupError("extraction run not found")
        if existing.status == "succeeded":
            return existing
        claim = await self._repository.claim_run(extraction_run_id)
        if claim is None:
            raise LookupError("extraction run not found")
        claimed = claim.run
        if not claim.acquired:
            if claimed.status == "running":
                raise ExtractionRunInProgressError(run_id=claimed.id)
            return claimed
        if claim.lease_attempt is None or claim.lease_started_at is None:
            raise RuntimeError("claimed extraction run is missing its lease fence")

        document = await self._repository.get_document_for_run(claimed.id)
        if document is None:
            await self._repository.fail_run(claimed.id, error_code="document_not_found")
            raise LookupError("case document for extraction run not found")
        try:
            raw = await self._storage.read(document.stored)
            result = await self._extractor.extract(
                DocumentPayload(
                    document_id=document.id,
                    media_type=document.media_type,
                    data=raw,
                    page_count=document.page_count,
                ),
                document_type=claimed.requested_document_type,
            )
            aggregate = await self._repository.get_or_create_case_file(
                CaseActor(org_id=document.org_id, user_id=document.user_id)
            )
            if result.document_type is DocumentType.DS160_CONFIRMATION:
                await self._repository.get_or_create_ds160_form(
                    CaseActor(org_id=document.org_id, user_id=document.user_id),
                    aggregate.case_file_id,
                )
            aggregate = self._claims.project_without_documents(aggregate, (document.id,))
            source = ClaimSource(
                kind=(
                    SourceKind.DS160_EXTRACTED
                    if result.document_type is DocumentType.DS160_CONFIRMATION
                    else SourceKind.EXTRACTED
                ),
                document_id=document.id,
                extraction_run_id=claimed.id,
                context=(
                    "ds160:confirmation_import"
                    if result.document_type is DocumentType.DS160_CONFIRMATION
                    else None
                ),
            )
            claims: list[CaseClaim] = []
            for extracted_claim in result.claims:
                claims.append(
                    CaseClaim.new(
                        field_key=extracted_claim.field_key,
                        value=extracted_claim.value,
                        currency=extracted_claim.currency,
                        entity_key=extracted_claim.entity_key,
                        source=source,
                        confidence=extracted_claim.confidence,
                        page=extracted_claim.page,
                        verbatim=extracted_claim.verbatim,
                    )
                )
                if result.document_type is not DocumentType.DS160_CONFIRMATION:
                    continue
                field = ds160_field_by_key(extracted_claim.field_key)
                for reconciliation_field_key in ds160_reconciliation_field_keys(field):
                    claims.append(
                        CaseClaim.new(
                            field_key=reconciliation_field_key,
                            value=extracted_claim.value,
                            currency=extracted_claim.currency,
                            entity_key=extracted_claim.entity_key,
                            source=source,
                            confidence=extracted_claim.confidence,
                            page=extracted_claim.page,
                            verbatim=extracted_claim.verbatim,
                        )
                    )
            university = next(
                (
                    claim.value
                    for claim in result.claims
                    if claim.field_key == "admission.university"
                ),
                None,
            )
            if university:
                claims.append(_derived_ranking_claim(aggregate, university))
            updated = self._claims.append(
                aggregate,
                claims,
                cause=f"document_extracted:{document.id}",
            )
            updated = replace(updated, status="draft")
            review_required = (
                not result.claims
                or result.classification_confidence < 0.8
                or bool(result.warnings)
                or any(claim.confidence < 0.8 for claim in result.claims)
                or _document_has_conflict(updated, document.id)
            )
            completed = await self._repository.complete_run(
                run_id=claimed.id,
                result=result,
                case_file=updated,
                review_required=review_required,
                expected_attempt=claim.lease_attempt,
                lease_started_at=claim.lease_started_at,
            )
            if completed.status != "succeeded":
                raise ExtractionRunInProgressError(run_id=completed.id)
            return completed
        except ExtractionRunInProgressError:
            raise
        except Exception as exc:
            await self._repository.fail_run(
                claimed.id,
                error_code=type(exc).__name__,
                expected_attempt=claim.lease_attempt,
                lease_started_at=claim.lease_started_at,
            )
            raise

    async def request_reextraction(
        self,
        actor: CaseActor,
        document_id: str,
        *,
        base_extraction_run_id: str,
        document_type: DocumentType | None = None,
    ) -> ExtractionRunRecord:
        document = await self._repository.get_document_for_lifecycle(actor, document_id)
        if document is None:
            raise LookupError("case document not found")
        run = ExtractionRunRecord(
            id=uuid.uuid4().hex,
            org_id=actor.org_id,
            document_id=document.id,
            requested_document_type=document_type or document.declared_document_type,
        )
        candidate = (
            replace(document, declared_document_type=document_type)
            if document_type is not None
            else document
        )
        await self._repository.add_extraction_run(
            candidate,
            run,
            expected_current_run_id=base_extraction_run_id,
        )
        try:
            await self._tasks.enqueue(run.id)
        except Exception as exc:
            await self._repository.fail_run(run.id, error_code=type(exc).__name__)
            raise
        return run

    async def review(self, actor: CaseActor) -> CaseReview:
        await self._repository.recover_expired_detachments(actor)
        case_file = await self._repository.get_or_create_case_file(actor)
        documents = await self._repository.list_documents(actor)
        active_document_ids = {document.id for document in documents}
        hidden_document_ids = {
            claim.source.document_id
            for claim in (case_file.current_version.claims if case_file.versions else ())
            if claim.source.document_id and claim.source.document_id not in active_document_ids
        }
        return CaseReview(
            case_file=self._claims.project_without_documents(case_file, hidden_document_ids),
            documents=documents,
        )

    async def record_conflict_exposure(
        self,
        actor: CaseActor,
        *,
        field_key: str,
        entity_key: str | None,
        claim_ids: tuple[str, ...],
    ) -> CaseConflictExposureRecord:
        normalized_field_key = field_key.strip()
        normalized_entity_key = entity_key.strip().casefold() if entity_key else None
        requested_claim_ids = tuple(sorted(set(claim_ids)))
        if len(requested_claim_ids) != len(claim_ids):
            raise CaseConflictExposureError("Conflict claim IDs must be unique")

        for attempt in range(3):
            aggregate = (await self.review(actor)).case_file
            conflict = _actionable_conflict(
                aggregate,
                field_key=normalized_field_key,
                entity_key=normalized_entity_key,
            )
            if conflict is None:
                raise CaseConflictExposureError()
            current_claim_ids = conflict_exposure_claim_ids(conflict)
            if current_claim_ids != requested_claim_ids:
                raise CaseConflictExposureError(
                    "The rendered conflict evidence changed before exposure was recorded"
                )
            fingerprint = conflict_exposure_fingerprint(
                field_key=conflict.field_key,
                entity_key=conflict.entity_key,
                claim_ids=current_claim_ids,
            )
            exposure = CaseConflictExposureRecord(
                id=uuid.uuid4().hex,
                org_id=actor.org_id,
                user_id=actor.user_id,
                case_file_id=aggregate.case_file_id,
                case_file_version=aggregate.version,
                field_key=conflict.field_key,
                entity_key=conflict.entity_key,
                claim_ids=current_claim_ids,
                conflict_fingerprint=fingerprint,
            )
            try:
                return await self._repository.record_conflict_exposure(
                    actor,
                    exposure,
                    expected_case_version=aggregate.version,
                )
            except CaseVersionConflictError:
                if attempt == 2:
                    raise CaseConflictExposureError(
                        "The case changed before exposure could be recorded"
                    ) from None
        raise AssertionError("conflict exposure retry loop exhausted")

    async def resolve_conflict(
        self,
        actor: CaseActor,
        *,
        base_version: int,
        field_key: str,
        entity_key: str | None,
        selected_claim_id: str,
    ) -> CaseReview:
        aggregate = await self._repository.get_or_create_case_file(actor)
        if aggregate.version != base_version:
            raise CaseVersionConflictError(expected=base_version, actual=aggregate.version)
        normalized_field_key = field_key.strip()
        normalized_entity_key = entity_key.strip().casefold() if entity_key else None
        conflict = next(
            (
                item
                for item in (aggregate.current_version.conflicts if aggregate.versions else ())
                if item.status == "unresolved"
                and item.field_key == normalized_field_key
                and item.entity_key == normalized_entity_key
            ),
            None,
        )
        if conflict is None:
            raise CaseConflictResolutionError()
        selected = next(
            (claim for claim in conflict.claims if claim.id == selected_claim_id),
            None,
        )
        if selected is None:
            raise CaseConflictResolutionError("The selected claim is not part of this conflict")
        resolver = CaseClaim.new(
            field_key=conflict.field_key,
            value=selected.value,
            currency=selected.currency,
            entity_key=conflict.entity_key,
            source=ClaimSource(
                kind=SourceKind.USER_ENTERED,
                document_id=selected.source.document_id,
                extraction_run_id=selected.source.extraction_run_id,
                context="conflict_resolution",
            ),
            confidence=1,
            page=selected.page,
            verbatim=selected.verbatim,
            resolves_claim_ids=tuple(claim.id for claim in conflict.claims),
        )
        projections = _conflict_resolution_projections(
            aggregate,
            field_key=conflict.field_key,
            selected=selected,
        )
        updated = self._claims.append(
            aggregate,
            [*projections, resolver],
            cause="conflict_resolved",
        )
        if updated.version == aggregate.version:
            raise CaseConflictResolutionError()
        await self._repository.save_case_file(
            updated,
            expected_base_version=aggregate.version,
        )
        return await self.review(actor)

    async def apply_updates(
        self,
        actor: CaseActor,
        updates: list[CaseFieldUpdate],
        *,
        base_version: int | None = None,
        intake_step: int | None = None,
    ) -> CaseFileAggregate:
        if intake_step is not None and not 1 <= intake_step <= 5:
            raise ValueError("intake step must be between 1 and 5")
        material_updates = [
            update for update in updates if update.field_key not in _SYSTEM_DERIVED_FIELD_KEYS
        ]
        for attempt in range(CASE_MUTATION_MAX_ATTEMPTS):
            aggregate = await self._repository.get_or_create_case_file(actor)
            if attempt == 0 and base_version is not None and aggregate.version != base_version:
                raise CaseVersionConflictError(expected=base_version, actual=aggregate.version)
            _reject_generic_conflict_resolutions(aggregate, material_updates)
            updated = self._apply_updates_to_case_file(
                aggregate,
                material_updates,
                intake_step=intake_step,
            )
            try:
                return await self._repository.save_case_file(
                    updated,
                    expected_base_version=aggregate.version,
                )
            except CaseVersionConflictError:
                latest = await self._repository.get_or_create_case_file(actor)
                if (
                    attempt + 1 == CASE_MUTATION_MAX_ATTEMPTS
                    or not _only_document_extractions_since(aggregate, latest)
                ):
                    raise
        raise AssertionError("case update retry loop exhausted")

    def _apply_updates_to_case_file(
        self,
        aggregate: CaseFileAggregate,
        material_updates: list[CaseFieldUpdate],
        *,
        intake_step: int | None,
    ) -> CaseFileAggregate:
        if not material_updates:
            next_intake_step = intake_step if intake_step is not None else aggregate.intake_step
            updated = replace(aggregate, intake_step=next_intake_step)
            if next_intake_step != aggregate.intake_step:
                updated = replace(updated, status="draft")
            return updated
        claims: list[CaseClaim] = []
        current_claims = (
            aggregate.current_version.claims if aggregate.versions else aggregate.claims
        )
        for update in material_updates:
            resolved_source_document_ids = {
                claim.source.document_id
                for claim in current_claims
                if claim.id in update.resolves_claim_ids and claim.source.document_id
            }
            source = ClaimSource(
                kind=SourceKind.USER_ENTERED,
                context=update.source_context,
                document_id=(
                    update.source_document_id
                    if update.source_document_id in resolved_source_document_ids
                    else None
                ),
            )
            if update.operation is ClaimOperation.SET:
                claims.append(
                    CaseClaim.new(
                        field_key=update.field_key,
                        value=update.value,
                        currency=update.currency,
                        entity_key=update.entity_key,
                        source=source,
                        confidence=1,
                        resolves_claim_ids=update.resolves_claim_ids,
                    )
                )
                continue
            groups: dict[str | None, list[CaseClaim]] = {}
            for claim in current_claims:
                if claim.field_key != update.field_key:
                    continue
                if update.entity_key is not None and claim.entity_key != update.entity_key:
                    continue
                groups.setdefault(claim.entity_key, []).append(claim)
            for entity_key, history in groups.items():
                targets = active_claims(history)
                if not targets:
                    continue
                claims.append(
                    CaseClaim.new(
                        field_key=update.field_key,
                        operation=ClaimOperation.CLEAR,
                        entity_key=entity_key,
                        source=source,
                        confidence=1,
                        resolves_claim_ids=tuple(claim.id for claim in targets),
                    )
                )
        university_update = next(
            (
                update
                for update in reversed(material_updates)
                if update.field_key == "admission.university"
            ),
            None,
        )
        if university_update is not None:
            claims.append(
                _derived_ranking_claim(
                    aggregate,
                    university_update.value or "",
                )
            )
        updated = self._claims.append(
            aggregate,
            claims,
            cause=f"user_updates:{material_updates[0].source_context}",
        )
        if intake_step is not None:
            updated = replace(updated, intake_step=intake_step)
        if updated.version != aggregate.version or updated.intake_step != aggregate.intake_step:
            updated = replace(updated, status="draft")
        return updated

    async def finalize(
        self,
        actor: CaseActor,
        *,
        base_version: int,
    ) -> CaseFileAggregate:
        await self._repository.recover_expired_detachments(actor)
        aggregate = await self._repository.get_or_create_case_file(actor)
        if aggregate.version != base_version:
            raise CaseVersionConflictError(expected=base_version, actual=aggregate.version)
        if aggregate.version < 1 or not aggregate.versions:
            raise CaseFinalizationBlockedError(
                "case_file_empty",
                "Add at least one case-file detail before starting an interview.",
            )
        if aggregate.intake_step != 5:
            raise CaseFinalizationBlockedError(
                "intake_summary_incomplete",
                "Review the case summary before starting an interview.",
            )
        documents = await self._repository.list_documents(actor)
        if any(document.status in {"queued", "extracting", "detaching"} for document in documents):
            raise CaseFinalizationBlockedError(
                "case_documents_processing",
                "Wait for document extraction to finish before starting an interview.",
                retryable=True,
            )
        return await self._repository.finalize_case_file(
            actor,
            base_version=base_version,
        )

    async def get_document(self, actor: CaseActor, document_id: str) -> CaseDocumentRecord:
        document = await self._repository.get_document_for_actor(actor, document_id)
        if document is None:
            raise LookupError("case document not found")
        return document

    async def create_preview(
        self,
        actor: CaseActor,
        document_id: str,
        *,
        expires_in_seconds: int = 300,
    ) -> SignedPreview:
        document = await self.get_document(actor, document_id)
        return await self._storage.create_signed_preview(
            document.stored,
            expires_in_seconds=expires_in_seconds,
        )

    async def remove_document(
        self,
        actor: CaseActor,
        document_id: str,
        *,
        base_extraction_run_id: str,
    ) -> None:
        detachment = await self._repository.begin_document_detachment(
            actor,
            document_id,
            base_extraction_run_id=base_extraction_run_id,
        )
        try:
            for attempt in range(3):
                aggregate = await self._repository.get_or_create_case_file(actor)
                updated = self._claims.remove_document(
                    aggregate,
                    detachment.document.id,
                    cause=f"document_detached:{detachment.document.id}",
                )
                try:
                    await self._repository.complete_document_detachment(
                        detachment,
                        case_file=updated,
                    )
                    return
                except CaseVersionConflictError:
                    if attempt == 2:
                        raise
        except Exception:
            await self._repository.abort_document_detachment(detachment)
            raise


def _derived_ranking_claim(
    aggregate: CaseFileAggregate,
    university: str,
) -> CaseClaim:
    derived = derive_university_ranking_tier(university)
    previous = active_claims(
        claim for claim in aggregate.claims if claim.field_key == "admission.ranking_tier"
    )
    return CaseClaim.new(
        field_key="admission.ranking_tier",
        value=derived.value,
        source=ClaimSource(
            kind=SourceKind.SYSTEM_DERIVED,
            context="university_ranking_derivation.v1",
        ),
        confidence=derived.confidence,
        resolves_claim_ids=tuple(claim.id for claim in previous),
    )


def _document_has_conflict(case_file: CaseFileAggregate, document_id: str) -> bool:
    if not case_file.versions:
        return False
    return any(
        any(claim.source.document_id == document_id for claim in conflict.claims)
        for conflict in case_file.current_version.conflicts
        if conflict.status == "unresolved"
    )


def _actionable_conflict(
    aggregate: CaseFileAggregate,
    *,
    field_key: str,
    entity_key: str | None,
) -> CaseConflict | None:
    if not aggregate.versions:
        return None
    return next(
        (
            conflict
            for conflict in aggregate.current_version.conflicts
            if conflict.status == "unresolved"
            and conflict.field_key == field_key
            and conflict.entity_key == entity_key
            and len(conflict_exposure_claim_ids(conflict)) >= 2
        ),
        None,
    )


def _conflict_resolution_projections(
    aggregate: CaseFileAggregate,
    *,
    field_key: str,
    selected: CaseClaim,
) -> list[CaseClaim]:
    current_claims = aggregate.current_version.claims if aggregate.versions else aggregate.claims
    projections: list[CaseClaim] = []
    for target_field_key in _CONFLICT_RESOLUTION_PROJECTIONS.get(field_key, ()):
        targets = active_claims(
            [
                claim
                for claim in current_claims
                if claim.field_key == target_field_key and claim.entity_key is None
            ]
        )
        projections.append(
            CaseClaim.new(
                field_key=target_field_key,
                value=selected.value,
                currency=selected.currency,
                source=ClaimSource(
                    kind=selected.source.kind,
                    document_id=selected.source.document_id,
                    extraction_run_id=selected.source.extraction_run_id,
                    context="conflict_resolution_projection",
                ),
                confidence=selected.confidence,
                page=selected.page,
                verbatim=selected.verbatim,
                resolves_claim_ids=tuple(claim.id for claim in targets),
            )
        )
    return projections


def _reject_generic_conflict_resolutions(
    aggregate: CaseFileAggregate,
    updates: list[CaseFieldUpdate],
) -> None:
    if not aggregate.versions:
        return
    unresolved = tuple(
        conflict
        for conflict in aggregate.current_version.conflicts
        if conflict.status == "unresolved"
    )
    for update in updates:
        if not update.resolves_claim_ids:
            continue
        normalized_entity_key = update.entity_key.strip().casefold() if update.entity_key else None
        targeted_ids = set(update.resolves_claim_ids)
        for conflict in unresolved:
            if (
                conflict.field_key == update.field_key.strip()
                and conflict.entity_key == normalized_entity_key
                and targeted_ids.intersection(claim.id for claim in conflict.claims)
            ):
                raise CaseConflictResolutionError(
                    "Active conflicts must be resolved through the conflict-resolution action"
                )


def _only_document_extractions_since(
    previous: CaseFileAggregate,
    current: CaseFileAggregate,
) -> bool:
    return current.version > previous.version and all(
        version.cause.startswith("document_extracted:")
        for version in current.versions
        if version.version > previous.version
    )


def _normalized_browser_content_type(value: str | None) -> str | None:
    media_type = (value or "").partition(";")[0].strip().lower()
    if media_type in _BROWSER_HEIF_CONTENT_TYPES:
        return "application/octet-stream"
    return value
