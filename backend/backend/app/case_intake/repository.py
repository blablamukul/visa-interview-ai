from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urlparse

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    CaseFileAggregate,
    CaseFileVersion,
    ClaimMerger,
    ClaimOperation,
    ClaimSource,
    SourceKind,
)
from backend.app.case_intake.extraction import (
    DEFAULT_EXTRACTOR_MODEL,
    DocumentType,
    ExtractionResult,
    InvocationRecord,
)
from backend.app.case_intake.service import (
    DOCUMENT_DETACHMENT_LEASE_DURATION,
    EXTRACTION_RUN_LEASE_DURATION,
    CaseActor,
    CaseConflictExposureRecord,
    CaseDocumentRecord,
    CaseFinalizationBlockedError,
    CaseVersionConflictError,
    ClaimedExtractionRun,
    DocumentDetachment,
    DocumentExtractionRunConflictError,
    DocumentProcessingError,
    DS160FormRecord,
    ExtractionRunRecord,
)
from backend.app.case_intake.storage import StoredDocument
from backend.app.models.case_plan import (
    AIInvocation,
    CaseConflictExposure,
    CaseDocument,
    CaseFieldClaim,
    CaseFile,
    DocumentExtractionRun,
)
from backend.app.models.case_plan import (
    CaseFileVersion as StoredCaseFileVersion,
)
from backend.app.models.ds160 import DS160Form


class SqlAlchemyCaseIntakeRepository:
    """Tenant-scoped persistence adapter for the M2 case-plan schema."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = session
        self._claims = ClaimMerger()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def get_or_create_case_file(self, actor: CaseActor) -> CaseFileAggregate:
        row = await self._case_row(actor)
        if row is None:
            await self._db.execute(
                postgresql_insert(CaseFile)
                .values(
                    id=uuid.uuid4().hex,
                    org_id=actor.org_id,
                    user_id=actor.user_id,
                    visa_type="F1",
                    status="draft",
                    current_version=0,
                    completeness=0,
                    onboarding_step=1,
                )
                .on_conflict_do_nothing(constraint="uq_case_files_user_org_visa_type")
            )
            await self._db.commit()
            row = await self._case_row(actor)
            if row is None:
                raise RuntimeError("case file upsert did not return a row")
        return await self._hydrate_case_file(row)

    async def get_or_create_ds160_form(
        self,
        actor: CaseActor,
        case_file_id: str,
    ) -> DS160FormRecord:
        case_row = await self._case_row(actor)
        if case_row is None or case_row.id != case_file_id:
            raise LookupError("case file not found")
        await self._db.execute(
            postgresql_insert(DS160Form)
            .values(
                id=uuid.uuid4().hex,
                org_id=actor.org_id,
                user_id=actor.user_id,
                case_file_id=case_file_id,
                schema_version=1,
            )
            .on_conflict_do_nothing(constraint="uq_ds160_forms_case_org")
        )
        await self._db.commit()
        row = (
            await self._db.execute(
                select(DS160Form).where(
                    DS160Form.org_id == actor.org_id,
                    DS160Form.user_id == actor.user_id,
                    DS160Form.case_file_id == case_file_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError("DS-160 form belongs to another case file")
        return DS160FormRecord(
            id=row.id,
            org_id=row.org_id,
            user_id=row.user_id,
            case_file_id=row.case_file_id,
            schema_version=row.schema_version,
        )

    async def find_document_by_sha(
        self,
        actor: CaseActor,
        sha256: str,
    ) -> CaseDocumentRecord | None:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseDocument.sha256 == sha256,
                )
            )
        ).first()
        return await self._document_record(*row) if row else None

    async def add_upload(
        self,
        document: CaseDocumentRecord,
        run: ExtractionRunRecord,
    ) -> None:
        case_row = await self._lock_case_for_document(document)
        case_row.status = "draft"
        metadata = {
            "page_count": document.page_count,
            "object_name": document.stored.object_name,
            "content_type": document.stored.content_type,
            "review_required": False,
            "latest_extraction_run_id": run.id,
        }
        self._db.add(
            CaseDocument(
                id=document.id,
                org_id=document.org_id,
                case_file_id=document.case_file_id,
                original_filename=document.filename,
                safe_filename=document.safe_filename,
                media_type=document.media_type,
                size_bytes=document.size_bytes,
                sha256=document.sha256,
                gcs_uri=document.stored.uri,
                object_generation=document.stored.generation,
                declared_doc_type=(
                    document.declared_document_type.value
                    if document.declared_document_type
                    else None
                ),
                detected_doc_type=None,
                status="queued",
                metadata_json=metadata,
            )
        )
        self._db.add(_new_extraction_row(document, run))
        await self._db.commit()

    async def add_extraction_run(
        self,
        document: CaseDocumentRecord,
        run: ExtractionRunRecord,
        *,
        expected_current_run_id: str,
    ) -> None:
        row = (
            await self._db.execute(
                select(CaseDocument)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseDocument.id == document.id,
                    CaseDocument.org_id == document.org_id,
                    CaseDocument.case_file_id == document.case_file_id,
                    CaseFile.user_id == document.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError("case document not found")
        actual_run_id = (row.metadata_json or {}).get("latest_extraction_run_id")
        if actual_run_id != expected_current_run_id:
            await self._db.rollback()
            raise DocumentExtractionRunConflictError(
                expected_run_id=expected_current_run_id,
                actual_run_id=actual_run_id if isinstance(actual_run_id, str) else None,
            )
        if row.status in {"queued", "extracting", "detaching"}:
            await self._db.rollback()
            raise DocumentProcessingError(
                actual_run_id=actual_run_id if isinstance(actual_run_id, str) else None
            )
        reattaching_archived = row.status == "archived"
        case_row = await self._lock_case_for_document(document)
        case_row.status = "draft"
        if reattaching_archived:
            row.original_filename = document.filename
            row.safe_filename = document.safe_filename
            row.media_type = document.media_type
            row.size_bytes = document.size_bytes
            row.sha256 = document.sha256
            row.gcs_uri = document.stored.uri
            row.object_generation = document.stored.generation
            row.detected_doc_type = None
        row.declared_doc_type = (
            document.declared_document_type.value if document.declared_document_type else None
        )
        row.status = "queued"
        row.metadata_json = {
            **(
                {
                    key: value
                    for key, value in (row.metadata_json or {}).items()
                    if not key.startswith("detachment_") and key != "archived_at"
                }
                if reattaching_archived
                else (row.metadata_json or {})
            ),
            "page_count": document.page_count,
            "object_name": document.stored.object_name,
            "content_type": document.stored.content_type,
            "review_required": False,
            "latest_extraction_run_id": run.id,
        }
        self._db.add(_new_extraction_row(document, run))
        await self._db.commit()

    async def get_document_for_actor(
        self,
        actor: CaseActor,
        document_id: str,
    ) -> CaseDocumentRecord | None:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseDocument.id == document_id,
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseDocument.status.not_in(("archived", "detaching")),
                )
            )
        ).first()
        return await self._document_record(*row) if row else None

    async def get_document_for_lifecycle(
        self,
        actor: CaseActor,
        document_id: str,
    ) -> CaseDocumentRecord | None:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseDocument.id == document_id,
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseDocument.status != "archived",
                )
            )
        ).first()
        return await self._document_record(*row) if row else None

    async def get_run(self, run_id: str) -> ExtractionRunRecord | None:
        row = (
            await self._db.execute(
                select(DocumentExtractionRun, CaseDocument)
                .join(
                    CaseDocument,
                    (CaseDocument.id == DocumentExtractionRun.case_document_id)
                    & (CaseDocument.org_id == DocumentExtractionRun.org_id),
                )
                .where(DocumentExtractionRun.id == run_id)
            )
        ).first()
        return _run_record(*row) if row else None

    async def get_document_for_run(self, run_id: str) -> CaseDocumentRecord | None:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    DocumentExtractionRun,
                    (DocumentExtractionRun.case_document_id == CaseDocument.id)
                    & (DocumentExtractionRun.org_id == CaseDocument.org_id),
                )
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(DocumentExtractionRun.id == run_id)
            )
        ).first()
        return await self._document_record(*row) if row else None

    async def claim_run(self, run_id: str) -> ClaimedExtractionRun | None:
        now = self._clock()
        expired_before = now - EXTRACTION_RUN_LEASE_DURATION
        claimed = (
            await self._db.execute(
                update(DocumentExtractionRun)
                .where(
                    DocumentExtractionRun.id == run_id,
                    or_(
                        DocumentExtractionRun.status.in_(("queued", "failed")),
                        and_(
                            DocumentExtractionRun.status == "running",
                            or_(
                                DocumentExtractionRun.started_at.is_(None),
                                DocumentExtractionRun.started_at <= expired_before,
                            ),
                        ),
                    ),
                )
                .values(
                    status="running",
                    attempt=case(
                        (
                            DocumentExtractionRun.status.in_(("failed", "running")),
                            DocumentExtractionRun.attempt + 1,
                        ),
                        else_=DocumentExtractionRun.attempt,
                    ),
                    started_at=now,
                    completed_at=None,
                    error_code=None,
                    error_detail=None,
                )
                .returning(DocumentExtractionRun.id)
            )
        ).scalar_one_or_none()
        if claimed is not None:
            row = await self._db.get(DocumentExtractionRun, run_id)
            assert row is not None
            await self._db.refresh(row)
            row.started_at = now
            document = (
                await self._db.execute(
                    select(CaseDocument)
                    .where(
                        CaseDocument.id == row.case_document_id,
                        CaseDocument.org_id == row.org_id,
                    )
                    .with_for_update()
                )
            ).scalar_one()
            latest_run_id = (document.metadata_json or {}).get("latest_extraction_run_id")
            if latest_run_id != run_id or document.status in {"archived", "detaching"}:
                row.status = "failed"
                row.error_code = "stale_extraction_run"
                row.completed_at = now
                await self._db.commit()
                return ClaimedExtractionRun(run=_run_record(row, document), acquired=False)
            case_row = (
                await self._db.execute(
                    select(CaseFile)
                    .where(
                        CaseFile.id == document.case_file_id,
                        CaseFile.org_id == document.org_id,
                    )
                    .with_for_update()
                )
            ).scalar_one()
            case_row.status = "draft"
            document.status = "extracting"
            await self._db.commit()
            return ClaimedExtractionRun(
                run=_run_record(row, document),
                acquired=True,
                lease_attempt=row.attempt,
                lease_started_at=now,
            )
        current = await self.get_run(run_id)
        return ClaimedExtractionRun(run=current, acquired=False) if current else None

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
        run_and_document = (
            await self._db.execute(
                select(DocumentExtractionRun, CaseDocument)
                .join(
                    CaseDocument,
                    (CaseDocument.id == DocumentExtractionRun.case_document_id)
                    & (CaseDocument.org_id == DocumentExtractionRun.org_id),
                )
                .where(
                    DocumentExtractionRun.id == run_id,
                    DocumentExtractionRun.org_id == case_file.org_id,
                    CaseDocument.case_file_id == case_file.case_file_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).first()
        if run_and_document is None:
            raise LookupError("extraction run not found")
        run, document = run_and_document
        if run.status == "succeeded":
            record = _run_record(run, document)
            await self._db.rollback()
            return record
        if (
            run.status != "running"
            or run.attempt != expected_attempt
            or run.started_at != lease_started_at
        ):
            record = _run_record(run, document)
            await self._db.rollback()
            return record
        latest_run_id = (document.metadata_json or {}).get("latest_extraction_run_id")
        if latest_run_id != run.id or document.status != "extracting":
            run.status = "failed"
            run.error_code = "stale_extraction_run"
            run.completed_at = self._clock()
            await self._db.commit()
            return _run_record(run, document)
        case_row = (
            await self._db.execute(
                select(CaseFile)
                .where(
                    CaseFile.id == case_file.case_file_id,
                    CaseFile.org_id == case_file.org_id,
                    CaseFile.user_id == case_file.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        current_case = await self._hydrate_case_file(case_row)
        current_claim_ids = {claim.id for claim in current_case.claims}
        additions = tuple(claim for claim in case_file.claims if claim.id not in current_claim_ids)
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
        if merged_case.version > current_case.version:
            await self._persist_new_version(case_row, merged_case)

        document.detected_doc_type = result.document_type.value
        merged_review_required = review_required or _case_file_has_document_conflict(
            merged_case,
            document.id,
        )
        document.status = "needs_review" if merged_review_required else "done"
        document.metadata_json = {
            **(document.metadata_json or {}),
            "review_required": merged_review_required,
            "classification_confidence": result.classification_confidence,
            "latest_extraction_run_id": run.id,
        }
        result_json = _result_json(result)
        run.status = "succeeded"
        run.classification_confidence = Decimal(str(result.classification_confidence))
        run.result_json = result_json
        run.warnings_json = list(result.warnings)
        run.extraction_schema_version = result.schema_version
        run.output_sha256 = _json_sha256(result_json)
        run.completed_at = self._clock()
        run.error_code = None
        run.error_detail = None
        await self._db.commit()
        return _run_record(run, document)

    async def fail_run(
        self,
        run_id: str,
        *,
        error_code: str,
        expected_attempt: int | None = None,
        lease_started_at: datetime | None = None,
    ) -> None:
        row = (
            await self._db.execute(
                select(DocumentExtractionRun, CaseDocument)
                .join(
                    CaseDocument,
                    (CaseDocument.id == DocumentExtractionRun.case_document_id)
                    & (CaseDocument.org_id == DocumentExtractionRun.org_id),
                )
                .where(DocumentExtractionRun.id == run_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).first()
        if row is None:
            return
        run, document = row
        if run.status == "succeeded":
            await self._db.rollback()
            return
        if expected_attempt is not None and (
            run.status != "running"
            or run.attempt != expected_attempt
            or run.started_at != lease_started_at
        ):
            await self._db.rollback()
            return
        run.status = "failed"
        run.error_code = error_code[:128]
        run.completed_at = self._clock()
        if (document.metadata_json or {}).get("latest_extraction_run_id") == run.id:
            document.status = "failed"
        await self._db.commit()

    async def list_documents(self, actor: CaseActor) -> tuple[CaseDocumentRecord, ...]:
        rows = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseDocument.status.not_in(("archived", "detaching")),
                )
                .order_by(CaseDocument.created_at)
            )
        ).all()
        return tuple([await self._document_record(*row) for row in rows])

    async def recover_expired_detachments(self, actor: CaseActor) -> None:
        rows = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseDocument.status == "detaching",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
        cutoff = self._clock() - DOCUMENT_DETACHMENT_LEASE_DURATION
        for document, case_file in rows:
            metadata = dict(document.metadata_json or {})
            started_at = _metadata_datetime(metadata.get("detachment_started_at"))
            base_run_id = metadata.get("detachment_base_extraction_run_id")
            latest_run_id = metadata.get("latest_extraction_run_id")
            if (
                (started_at is None or started_at <= cutoff)
                and isinstance(base_run_id, str)
                and base_run_id == latest_run_id
            ):
                self._restore_detaching_document(document, case_file, metadata)
        await self._db.commit()

    async def begin_document_detachment(
        self,
        actor: CaseActor,
        document_id: str,
        *,
        base_extraction_run_id: str,
    ) -> DocumentDetachment:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseDocument.id == document_id,
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).first()
        if row is None:
            await self._db.rollback()
            raise LookupError("case document not found")
        document, case_file = row
        current_case_status = case_file.status
        current_case_version = case_file.current_version
        current_intake_step = case_file.onboarding_step
        metadata = dict(document.metadata_json or {})
        now = self._clock()
        actual_run_id = metadata.get("latest_extraction_run_id")
        normalized_actual = actual_run_id if isinstance(actual_run_id, str) else None
        if normalized_actual != base_extraction_run_id:
            await self._db.rollback()
            raise DocumentExtractionRunConflictError(
                expected_run_id=base_extraction_run_id,
                actual_run_id=normalized_actual,
            )
        if document.status == "archived":
            record = await self._document_record(document, case_file)
            await self._db.commit()
            return DocumentDetachment(
                document=record,
                previous_status="archived",
                previous_case_status=current_case_status,
                previous_case_version=current_case_version,
                previous_intake_step=current_intake_step,
                base_extraction_run_id=base_extraction_run_id,
            )
        if document.status == "detaching":
            started_at = _metadata_datetime(metadata.get("detachment_started_at"))
            detachment_run_id = metadata.get("detachment_base_extraction_run_id")
            if (
                started_at is not None and started_at > now - DOCUMENT_DETACHMENT_LEASE_DURATION
            ) or detachment_run_id != normalized_actual:
                await self._db.rollback()
                raise DocumentProcessingError(actual_run_id=normalized_actual)
            self._restore_detaching_document(document, case_file, metadata)
            current_case_status = case_file.status
            current_case_version = case_file.current_version
            current_intake_step = case_file.onboarding_step
            metadata = dict(document.metadata_json or {})
        if document.status in {"queued", "extracting"}:
            await self._db.rollback()
            raise DocumentProcessingError(actual_run_id=normalized_actual)
        previous_status = document.status
        previous_case_status = current_case_status
        document.status = "detaching"
        document.metadata_json = {
            **metadata,
            "detachment_base_extraction_run_id": base_extraction_run_id,
            "detachment_previous_status": previous_status,
            "detachment_previous_case_status": previous_case_status,
            "detachment_previous_case_version": current_case_version,
            "detachment_previous_intake_step": current_intake_step,
            "detachment_started_at": now.isoformat(),
        }
        case_file.status = "draft"
        record = await self._document_record(document, case_file)
        await self._db.commit()
        record.status = "detaching"
        return DocumentDetachment(
            document=record,
            previous_status=previous_status,
            previous_case_status=previous_case_status,
            previous_case_version=current_case_version,
            previous_intake_step=current_intake_step,
            base_extraction_run_id=base_extraction_run_id,
            lease_started_at=now,
        )

    async def complete_document_detachment(
        self,
        detachment: DocumentDetachment,
        *,
        case_file: CaseFileAggregate,
    ) -> None:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseDocument.id == detachment.document.id,
                    CaseDocument.org_id == detachment.document.org_id,
                    CaseFile.user_id == detachment.document.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).first()
        if row is None:
            await self._db.rollback()
            raise LookupError("case document not found")
        document, case_row = row
        if document.status == "archived":
            await self._db.commit()
            return
        metadata = dict(document.metadata_json or {})
        actual_run_id = metadata.get("latest_extraction_run_id")
        detachment_run_id = metadata.get("detachment_base_extraction_run_id")
        started_at = _metadata_datetime(metadata.get("detachment_started_at"))
        if actual_run_id != detachment.base_extraction_run_id:
            await self._db.rollback()
            raise DocumentExtractionRunConflictError(
                expected_run_id=detachment.base_extraction_run_id or "",
                actual_run_id=actual_run_id if isinstance(actual_run_id, str) else None,
            )
        if (
            document.status != "detaching"
            or detachment_run_id != detachment.base_extraction_run_id
            or started_at != detachment.lease_started_at
            or started_at is None
            or started_at <= self._clock() - DOCUMENT_DETACHMENT_LEASE_DURATION
        ):
            await self._db.rollback()
            raise DocumentProcessingError(
                actual_run_id=actual_run_id if isinstance(actual_run_id, str) else None
            )
        if case_file.version < case_row.current_version:
            await self._db.rollback()
            raise CaseVersionConflictError(
                expected=case_file.version,
                actual=case_row.current_version,
            )
        same_version_changed = False
        if case_file.version == case_row.current_version and case_row.current_version > 0:
            stored_content_sha256 = (
                await self._db.execute(
                    select(StoredCaseFileVersion.content_sha256).where(
                        StoredCaseFileVersion.case_file_id == case_row.id,
                        StoredCaseFileVersion.org_id == case_row.org_id,
                        StoredCaseFileVersion.version == case_row.current_version,
                    )
                )
            ).scalar_one_or_none()
            proposed_content_sha256 = (
                case_file.current_version.content_sha256 if case_file.versions else None
            )
            same_version_changed = stored_content_sha256 != proposed_content_sha256
        if same_version_changed:
            await self._db.rollback()
            raise CaseVersionConflictError(
                expected=max(case_file.version - 1, 0),
                actual=case_row.current_version,
            )
        if case_file.intake_step != case_row.onboarding_step:
            await self._db.rollback()
            raise CaseVersionConflictError(
                expected=case_file.version,
                actual=case_row.current_version,
            )
        if case_file.version > case_row.current_version:
            await self._persist_new_version(case_row, case_file)
        case_row.status = "draft"
        document.status = "archived"
        document.metadata_json = {
            **{key: value for key, value in metadata.items() if not key.startswith("detachment_")},
            "archived_at": self._clock().isoformat(),
            "review_required": False,
        }
        await self._db.commit()

    async def abort_document_detachment(self, detachment: DocumentDetachment) -> None:
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(
                    CaseDocument.id == detachment.document.id,
                    CaseDocument.org_id == detachment.document.org_id,
                    CaseFile.user_id == detachment.document.user_id,
                )
                .with_for_update()
            )
        ).first()
        if row is None:
            await self._db.rollback()
            return
        document, case_file = row
        metadata = dict(document.metadata_json or {})
        if (
            document.status == "detaching"
            and metadata.get("detachment_base_extraction_run_id")
            == detachment.base_extraction_run_id
            and _metadata_datetime(metadata.get("detachment_started_at"))
            == detachment.lease_started_at
        ):
            self._restore_detaching_document(document, case_file, metadata)
        await self._db.commit()

    async def save_case_file(
        self,
        case_file: CaseFileAggregate,
        *,
        expected_base_version: int | None = None,
    ) -> CaseFileAggregate:
        case_row = (
            await self._db.execute(
                select(CaseFile)
                .where(
                    CaseFile.id == case_file.case_file_id,
                    CaseFile.org_id == case_file.org_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if expected_base_version is None:
            if case_file.version < case_row.current_version:
                actual_version = case_row.current_version
                await self._db.rollback()
                raise CaseVersionConflictError(
                    expected=case_file.version,
                    actual=actual_version,
                )
        elif case_row.current_version != expected_base_version:
            actual_version = case_row.current_version
            await self._db.rollback()
            raise CaseVersionConflictError(
                expected=expected_base_version,
                actual=actual_version,
            )
        persisted = case_file
        intake_step_changed = persisted.intake_step != case_row.onboarding_step
        if persisted.version > case_row.current_version:
            await self._persist_new_version(case_row, persisted)
        elif intake_step_changed:
            case_row.status = "draft"
        case_row.onboarding_step = persisted.intake_step
        await self._db.commit()
        return replace(persisted, status=case_row.status)

    async def finalize_case_file(
        self,
        actor: CaseActor,
        *,
        base_version: int,
    ) -> CaseFileAggregate:
        case_row = (
            await self._db.execute(
                select(CaseFile)
                .where(
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseFile.visa_type == "F1",
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if case_row is None:
            raise LookupError("case file not found")
        if case_row.current_version != base_version:
            raise CaseVersionConflictError(
                expected=base_version,
                actual=case_row.current_version,
            )
        if case_row.current_version < 1:
            raise CaseFinalizationBlockedError(
                "case_file_empty",
                "Add at least one case-file detail before starting an interview.",
            )
        if case_row.onboarding_step != 5:
            raise CaseFinalizationBlockedError(
                "intake_summary_incomplete",
                "Review the case summary before starting an interview.",
            )
        processing_document_id = (
            await self._db.execute(
                select(CaseDocument.id)
                .where(
                    CaseDocument.case_file_id == case_row.id,
                    CaseDocument.org_id == case_row.org_id,
                    CaseDocument.status.in_(("queued", "extracting", "detaching")),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if processing_document_id is not None:
            raise CaseFinalizationBlockedError(
                "case_documents_processing",
                "Wait for document extraction to finish before starting an interview.",
                retryable=True,
            )
        case_row.status = "ready"
        await self._db.commit()
        return await self._hydrate_case_file(case_row)

    async def record_conflict_exposure(
        self,
        actor: CaseActor,
        exposure: CaseConflictExposureRecord,
        *,
        expected_case_version: int,
    ) -> CaseConflictExposureRecord:
        case_row = (
            await self._db.execute(
                select(CaseFile)
                .where(
                    CaseFile.id == exposure.case_file_id,
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if case_row is None or (exposure.org_id, exposure.user_id) != (
            actor.org_id,
            actor.user_id,
        ):
            await self._db.rollback()
            raise LookupError("case file not found")
        if case_row.current_version != expected_case_version:
            actual_version = case_row.current_version
            await self._db.rollback()
            raise CaseVersionConflictError(
                expected=expected_case_version,
                actual=actual_version,
            )
        await self._db.execute(
            postgresql_insert(CaseConflictExposure)
            .values(
                id=exposure.id,
                org_id=exposure.org_id,
                user_id=exposure.user_id,
                case_file_id=exposure.case_file_id,
                case_file_version=exposure.case_file_version,
                field_key=exposure.field_key,
                entity_key=exposure.entity_key,
                claim_ids=list(exposure.claim_ids),
                conflict_fingerprint=exposure.conflict_fingerprint,
                exposed_at=exposure.exposed_at,
            )
            .on_conflict_do_nothing(constraint="uq_case_conflict_exposures_owner_fingerprint")
        )
        row = (
            await self._db.execute(
                select(CaseConflictExposure).where(
                    CaseConflictExposure.org_id == actor.org_id,
                    CaseConflictExposure.user_id == actor.user_id,
                    CaseConflictExposure.case_file_id == exposure.case_file_id,
                    CaseConflictExposure.conflict_fingerprint == exposure.conflict_fingerprint,
                )
            )
        ).scalar_one()
        await self._db.commit()
        persisted = _conflict_exposure_record(row)
        if (
            persisted.field_key != exposure.field_key
            or persisted.entity_key != exposure.entity_key
            or persisted.claim_ids != exposure.claim_ids
        ):
            raise RuntimeError("conflict exposure fingerprint collision")
        return persisted

    def _restore_detaching_document(
        self,
        document: CaseDocument,
        case_file: CaseFile,
        metadata: dict[str, Any],
    ) -> None:
        document.status = str(metadata.get("detachment_previous_status") or "done")
        previous_case_version = int(metadata.get("detachment_previous_case_version") or 0)
        previous_intake_step = int(metadata.get("detachment_previous_intake_step") or 1)
        if (
            case_file.current_version == previous_case_version
            and case_file.onboarding_step == previous_intake_step
        ):
            case_file.status = str(metadata.get("detachment_previous_case_status") or "draft")
        document.metadata_json = {
            key: value for key, value in metadata.items() if not key.startswith("detachment_")
        }

    async def _case_row(self, actor: CaseActor) -> CaseFile | None:
        return (
            await self._db.execute(
                select(CaseFile).where(
                    CaseFile.org_id == actor.org_id,
                    CaseFile.user_id == actor.user_id,
                    CaseFile.visa_type == "F1",
                )
            )
        ).scalar_one_or_none()

    async def _lock_case_for_document(
        self,
        document: CaseDocumentRecord,
    ) -> CaseFile:
        row = (
            await self._db.execute(
                select(CaseFile)
                .where(
                    CaseFile.id == document.case_file_id,
                    CaseFile.org_id == document.org_id,
                    CaseFile.user_id == document.user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError("case file not found")
        return row

    async def _hydrate_case_file(self, row: CaseFile) -> CaseFileAggregate:
        claim_rows = (
            await self._db.execute(
                select(CaseFieldClaim)
                .where(
                    CaseFieldClaim.case_file_id == row.id,
                    CaseFieldClaim.org_id == row.org_id,
                )
                .order_by(CaseFieldClaim.introduced_in_version, CaseFieldClaim.created_at)
            )
        ).scalars()
        claims = tuple(_claim_from_row(claim) for claim in claim_rows)
        claims_by_id = {claim.id: claim for claim in claims}
        version_rows = (
            await self._db.execute(
                select(StoredCaseFileVersion)
                .where(
                    StoredCaseFileVersion.case_file_id == row.id,
                    StoredCaseFileVersion.org_id == row.org_id,
                )
                .order_by(StoredCaseFileVersion.version)
            )
        ).scalars()
        versions = tuple(_version_from_row(version, claims_by_id) for version in version_rows)
        return CaseFileAggregate(
            case_file_id=row.id,
            org_id=row.org_id,
            user_id=row.user_id,
            visa_type=row.visa_type,
            status=row.status,
            intake_step=row.onboarding_step,
            version=row.current_version,
            claims=claims,
            versions=versions,
        )

    async def _document_record(
        self,
        document: CaseDocument,
        case_file: CaseFile,
    ) -> CaseDocumentRecord:
        metadata = document.metadata_json or {}
        latest_run_id = metadata.get("latest_extraction_run_id")
        latest_query = select(DocumentExtractionRun).where(
            DocumentExtractionRun.case_document_id == document.id,
            DocumentExtractionRun.org_id == document.org_id,
        )
        if isinstance(latest_run_id, str) and latest_run_id:
            latest_query = latest_query.where(DocumentExtractionRun.id == latest_run_id)
        else:
            latest_query = latest_query.order_by(
                DocumentExtractionRun.created_at.desc(),
                DocumentExtractionRun.id.desc(),
            ).limit(1)
        latest = (await self._db.execute(latest_query)).scalar_one_or_none()
        content_type = str(metadata.get("content_type") or document.media_type)
        object_name = str(metadata.get("object_name") or _object_name(document.gcs_uri))
        stored = StoredDocument(
            uri=document.gcs_uri,
            object_name=object_name,
            size_bytes=document.size_bytes,
            content_type=content_type,
            generation=document.object_generation,
        )
        return CaseDocumentRecord(
            id=document.id,
            org_id=document.org_id,
            user_id=case_file.user_id,
            case_file_id=document.case_file_id,
            filename=document.original_filename,
            safe_filename=document.safe_filename,
            media_type=document.media_type,
            size_bytes=document.size_bytes,
            sha256=document.sha256,
            page_count=_optional_int(metadata.get("page_count")),
            stored=stored,
            declared_document_type=_document_type(document.declared_doc_type),
            detected_document_type=_document_type(document.detected_doc_type),
            classification_confidence=(
                float(latest.classification_confidence)
                if latest and latest.classification_confidence is not None
                else None
            ),
            status=document.status,
            review_required=bool(metadata.get("review_required", False)),
            latest_extraction_run_id=latest.id if latest else None,
            latest_extraction_status=latest.status if latest else None,
            latest_extraction_error_code=latest.error_code if latest else None,
            created_at=document.created_at,
        )

    async def _persist_new_version(
        self,
        case_row: CaseFile,
        case_file: CaseFileAggregate,
    ) -> None:
        if case_file.version != case_row.current_version + 1:
            raise CaseVersionConflictError(
                expected=case_row.current_version + 1,
                actual=case_file.version,
            )
        current = case_file.current_version
        self._db.add(
            StoredCaseFileVersion(
                id=current.id,
                org_id=case_file.org_id,
                case_file_id=case_file.case_file_id,
                version=current.version,
                schema_version=1,
                claim_ids=[claim.id for claim in current.claims],
                resolved_data=dict(current.resolved_data),
                conflicts=[_conflict_json(conflict) for conflict in current.conflicts],
                archetypes=list(current.archetypes),
                completeness=current.completeness,
                cause=current.cause,
                content_sha256=current.content_sha256,
                created_at=current.created_at,
            )
        )
        await self._db.flush()
        existing_ids = set(
            (
                await self._db.execute(
                    select(CaseFieldClaim.id).where(
                        CaseFieldClaim.case_file_id == case_file.case_file_id,
                        CaseFieldClaim.org_id == case_file.org_id,
                    )
                )
            ).scalars()
        )
        for claim in current.claims:
            if claim.id in existing_ids:
                continue
            self._db.add(
                CaseFieldClaim(
                    id=claim.id,
                    org_id=case_file.org_id,
                    case_file_id=case_file.case_file_id,
                    introduced_in_version=current.version,
                    field_key=claim.field_key,
                    entity_key=claim.entity_key,
                    value_json=claim.value_json,
                    normalized_value=claim.normalized_value,
                    display_value=claim.value,
                    currency=claim.currency,
                    source_kind=claim.source.kind.value,
                    document_id=claim.source.document_id,
                    extraction_run_id=claim.source.extraction_run_id,
                    source_context=claim.source.context,
                    confidence=Decimal(str(claim.confidence)),
                    page=claim.page,
                    verbatim=claim.verbatim,
                    user_confirmed=bool(claim.resolves_claim_ids),
                    resolves_claim_ids=list(claim.resolves_claim_ids),
                    fingerprint_sha256=claim.fingerprint_sha256,
                    created_at=claim.created_at,
                )
            )
        case_row.current_version = current.version
        case_row.completeness = current.completeness
        case_row.onboarding_step = case_file.intake_step
        case_row.status = "draft"


class SqlAlchemyInvocationRecorder:
    """Persist extractor accounting and fingerprints without copying bytes or prompts."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        org_id: str | None = None,
        user_id: str | None = None,
    ) -> None:
        if (org_id is None) != (user_id is None):
            raise ValueError("org_id and user_id must be supplied together")
        self._db = session
        self._org_id = org_id
        self._user_id = user_id

    async def record(self, invocation: InvocationRecord) -> None:
        filters = [CaseDocument.id == invocation.document_id]
        if self._org_id is not None and self._user_id is not None:
            filters.extend(
                (
                    CaseDocument.org_id == self._org_id,
                    CaseFile.user_id == self._user_id,
                )
            )
        row = (
            await self._db.execute(
                select(CaseDocument, CaseFile)
                .join(
                    CaseFile,
                    (CaseFile.id == CaseDocument.case_file_id)
                    & (CaseFile.org_id == CaseDocument.org_id),
                )
                .where(*filters)
            )
        ).first()
        if row is None:
            return
        document, case_file = row
        run = (
            await self._db.execute(
                select(DocumentExtractionRun)
                .where(
                    DocumentExtractionRun.case_document_id == document.id,
                    DocumentExtractionRun.org_id == document.org_id,
                    DocumentExtractionRun.status == "running",
                )
                .order_by(DocumentExtractionRun.started_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if run is not None:
            run.prompt_version = invocation.prompt_version
            run.extraction_schema_version = invocation.schema_version
            run.input_tokens += invocation.input_tokens
            run.output_tokens += invocation.output_tokens
            run.cost_microusd += invocation.cost_microusd
            run.latency_ms = (run.latency_ms or 0) + invocation.latency_ms
        self._db.add(
            AIInvocation(
                org_id=document.org_id,
                user_id=case_file.user_id,
                case_file_id=case_file.id if case_file.current_version > 0 else None,
                case_file_version=(
                    case_file.current_version if case_file.current_version > 0 else None
                ),
                case_document_id=document.id,
                extraction_run_id=run.id if run else None,
                role=invocation.role,
                operation=invocation.operation,
                provider=invocation.provider,
                model_id=invocation.model,
                params_json={
                    "prompt_artifact": invocation.prompt_version,
                    "schema_version": invocation.schema_version,
                },
                prompt_snapshot_sha256=invocation.prompt_sha256,
                input_sha256=document.sha256,
                output_sha256=invocation.output_sha256,
                input_tokens=invocation.input_tokens,
                output_tokens=invocation.output_tokens,
                cost_microusd=invocation.cost_microusd,
                latency_ms=invocation.latency_ms,
                status=invocation.status,
                error_code=invocation.error_code,
                completed_at=datetime.now(UTC),
            )
        )
        await self._db.commit()


def _new_extraction_row(
    document: CaseDocumentRecord,
    run: ExtractionRunRecord,
) -> DocumentExtractionRun:
    return DocumentExtractionRun(
        id=run.id,
        org_id=run.org_id,
        case_document_id=run.document_id,
        idempotency_key=run.id,
        status=run.status,
        attempt=1,
        provider="gemini",
        model_id=DEFAULT_EXTRACTOR_MODEL,
        prompt_version="case-document-dynamic.v1",
        extraction_schema_version="pending.v1",
        input_sha256=document.sha256,
    )


def _run_record(
    row: DocumentExtractionRun,
    document: CaseDocument,
) -> ExtractionRunRecord:
    return ExtractionRunRecord(
        id=row.id,
        org_id=row.org_id,
        document_id=row.case_document_id,
        requested_document_type=_document_type(document.declared_doc_type),
        status=row.status,
        attempt_count=row.attempt,
        error_code=row.error_code,
        created_at=row.created_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
    )


def _conflict_exposure_record(row: CaseConflictExposure) -> CaseConflictExposureRecord:
    return CaseConflictExposureRecord(
        id=row.id,
        org_id=row.org_id,
        user_id=row.user_id,
        case_file_id=row.case_file_id,
        case_file_version=row.case_file_version,
        field_key=row.field_key,
        entity_key=row.entity_key,
        claim_ids=tuple(row.claim_ids),
        conflict_fingerprint=row.conflict_fingerprint,
        exposed_at=row.exposed_at,
    )


def _claim_from_row(row: CaseFieldClaim) -> CaseClaim:
    value_json = row.value_json
    operation = (
        ClaimOperation.CLEAR
        if isinstance(value_json, dict)
        and value_json.get("operation") == ClaimOperation.CLEAR.value
        else ClaimOperation.SET
    )
    if isinstance(value_json, dict) and value_json.get("value") is not None:
        value = str(value_json["value"])
    else:
        value = row.display_value
    return CaseClaim(
        id=row.id,
        field_key=row.field_key,
        value=value,
        currency=row.currency,
        entity_key=row.entity_key,
        source=ClaimSource(
            kind=SourceKind(row.source_kind),
            document_id=row.document_id,
            extraction_run_id=row.extraction_run_id,
            context=row.source_context,
        ),
        confidence=float(row.confidence),
        operation=operation,
        page=row.page,
        verbatim=row.verbatim,
        resolves_claim_ids=tuple(row.resolves_claim_ids or ()),
        created_at=row.created_at,
    )


def _version_from_row(
    row: StoredCaseFileVersion,
    claims: dict[str, CaseClaim],
) -> CaseFileVersion:
    version_claims = tuple(claims[claim_id] for claim_id in row.claim_ids if claim_id in claims)
    return CaseFileVersion(
        id=row.id,
        version=row.version,
        claims=version_claims,
        resolved_data=row.resolved_data,
        conflicts=tuple(_conflict_from_json(item, claims) for item in row.conflicts),
        archetypes=tuple(row.archetypes),
        completeness=row.completeness,
        cause=row.cause,
        content_sha256=row.content_sha256,
        created_at=row.created_at,
    )


def _conflict_json(conflict: CaseConflict) -> dict[str, Any]:
    return {
        "field_key": conflict.field_key,
        "entity_key": conflict.entity_key,
        "status": conflict.status,
        "claim_ids": [claim.id for claim in conflict.claims],
        "selected_claim_id": conflict.selected_claim_id,
    }


def _conflict_from_json(
    payload: dict[str, Any],
    claims: dict[str, CaseClaim],
) -> CaseConflict:
    return CaseConflict(
        field_key=str(payload.get("field_key") or ""),
        entity_key=payload.get("entity_key"),
        status="resolved" if payload.get("status") == "resolved" else "unresolved",
        claims=tuple(
            claims[claim_id] for claim_id in payload.get("claim_ids", []) if claim_id in claims
        ),
        selected_claim_id=payload.get("selected_claim_id"),
    )


def _case_file_has_document_conflict(
    case_file: CaseFileAggregate,
    document_id: str,
) -> bool:
    if not case_file.versions:
        return False
    return any(
        any(claim.source.document_id == document_id for claim in conflict.claims)
        for conflict in case_file.current_version.conflicts
        if conflict.status == "unresolved"
    )


def _result_json(result: ExtractionResult) -> dict[str, Any]:
    return {
        "document_type": result.document_type.value,
        "classification_confidence": result.classification_confidence,
        "schema_version": result.schema_version,
        "claims": [claim.model_dump(mode="json") for claim in result.claims],
        "warnings": list(result.warnings),
    }


def _json_sha256(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _document_type(value: str | None) -> DocumentType | None:
    if not value:
        return None
    try:
        return DocumentType(value)
    except ValueError:
        return DocumentType.UNKNOWN


def _object_name(uri: str) -> str:
    if uri.startswith("gs://"):
        _, _, remainder = uri.partition("gs://")
        _, _, object_name = remainder.partition("/")
        return object_name
    if uri.startswith("file://"):
        return unquote(urlparse(uri).path)
    return uri


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _metadata_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
