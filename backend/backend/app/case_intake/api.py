import inspect
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    CaseFileAggregate,
    ClaimOperation,
    conflict_exposure_claim_ids,
    conflict_exposure_fingerprint,
    conflict_options,
)
from backend.app.case_intake.extraction import DocumentType
from backend.app.case_intake.service import (
    CaseActor,
    CaseConflictExposureError,
    CaseConflictExposureRecord,
    CaseConflictResolutionError,
    CaseDocumentRecord,
    CaseFieldUpdate,
    CaseFinalizationBlockedError,
    CaseIntakeService,
    CaseReview,
    CaseVersionConflictError,
    DocumentExtractionRunConflictError,
    DocumentProcessingError,
)
from backend.app.case_intake.validation import DocumentValidationError

_DOCUMENT_TYPE_ALIASES = {
    "admit_letter": DocumentType.ADMISSION_LETTER.value,
    "loan_sanction": DocumentType.LOAN_SANCTION_LETTER.value,
    "other": DocumentType.UNKNOWN.value,
}


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseFieldUpdateRequest(_StrictRequest):
    field_key: str = Field(min_length=1, max_length=128)
    operation: Literal["set", "clear"] = "set"
    value: str | None = Field(default=None, max_length=2000)
    source_context: str = Field(min_length=1, max_length=64)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    entity_key: str | None = Field(default=None, max_length=160)
    source_document_id: str | None = Field(default=None, min_length=1, max_length=128)
    resolves_claim_ids: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_operation_value(self) -> Self:
        if self.operation == ClaimOperation.SET and not (self.value or "").strip():
            raise ValueError("set updates require a non-empty value")
        if self.operation == ClaimOperation.CLEAR and self.value not in {None, ""}:
            raise ValueError("clear updates must not include a value")
        return self


class CaseFilePatchRequest(_StrictRequest):
    base_version: int = Field(ge=0)
    updates: list[CaseFieldUpdateRequest] = Field(default_factory=list, max_length=30)
    intake_step: int | None = Field(default=None, ge=1, le=5)

    @model_validator(mode="after")
    def require_update_or_intake_step(self) -> Self:
        if not self.updates and self.intake_step is None:
            raise ValueError("at least one field update or intake_step is required")
        return self


class DocumentTypePatchRequest(_StrictRequest):
    document_type: DocumentType
    base_extraction_run_id: str = Field(min_length=1, max_length=128)

    @field_validator("document_type", mode="before")
    @classmethod
    def normalize_document_type(cls, value: Any) -> Any:
        return _canonical_document_type(value) if isinstance(value, str) else value


class DocumentLifecycleRequest(_StrictRequest):
    base_extraction_run_id: str = Field(min_length=1, max_length=128)


class FinalizeCaseFileRequest(_StrictRequest):
    base_version: int = Field(ge=0)


class ConflictResolutionRequest(_StrictRequest):
    base_version: int = Field(ge=0)
    field_key: str = Field(min_length=1, max_length=128)
    entity_key: str | None = Field(default=None, max_length=160)
    selected_claim_id: str = Field(min_length=1, max_length=128)


class ConflictExposureRequest(_StrictRequest):
    field_key: str = Field(min_length=1, max_length=128)
    entity_key: str | None = Field(default=None, max_length=160)
    claim_ids: list[str] = Field(min_length=2, max_length=50)

    @field_validator("claim_ids")
    @classmethod
    def require_unique_claim_ids(cls, value: list[str]) -> list[str]:
        normalized = [claim_id.strip() for claim_id in value]
        if any(not claim_id or len(claim_id) > 128 for claim_id in normalized):
            raise ValueError("claim IDs must contain 1 to 128 characters")
        if len(set(normalized)) != len(normalized):
            raise ValueError("claim IDs must be unique")
        return normalized


ServiceDependency = Callable[[Request], CaseIntakeService | Awaitable[CaseIntakeService]]
ActorDependency = Callable[[Request], CaseActor | Awaitable[CaseActor]]


async def _service_from_state(request: Request) -> CaseIntakeService:
    service = getattr(request.app.state, "case_intake_service", None)
    if not isinstance(service, CaseIntakeService):
        raise HTTPException(status_code=503, detail="Case intake is not configured")
    return service


async def _actor_from_state(request: Request) -> CaseActor:
    actor = getattr(request.state, "case_intake_actor", None) or getattr(
        request.app.state,
        "case_intake_actor",
        None,
    )
    if isinstance(actor, CaseActor):
        return actor
    resolver = getattr(request.app.state, "case_intake_actor_resolver", None)
    if callable(resolver):
        resolved = resolver(request)
        if inspect.isawaitable(resolved):
            resolved = await resolved
        if isinstance(resolved, CaseActor):
            return resolved
    raise HTTPException(status_code=401, detail="Authentication is required")


def create_case_intake_api_router(
    *,
    service_dependency: ServiceDependency = _service_from_state,
    actor_dependency: ActorDependency = _actor_from_state,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["case-intake"])

    @router.post("/case-documents", status_code=status.HTTP_202_ACCEPTED)
    async def upload_case_document(
        request: Request,
        x_filename: Annotated[str, Header(alias="X-Filename", min_length=1, max_length=255)],
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
        x_declared_document_type: Annotated[
            str | None,
            Header(alias="X-Declared-Document-Type"),
        ] = None,
    ) -> dict[str, Any]:
        try:
            document_type = (
                DocumentType(_canonical_document_type(x_declared_document_type))
                if x_declared_document_type
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Unsupported document type") from exc
        try:
            data = await _read_bounded_body(request, max_bytes=service.max_upload_bytes)
            uploaded = await service.upload_document(
                actor=actor,
                filename=x_filename,
                declared_content_type=request.headers.get("content-type"),
                data=data,
                declared_document_type=document_type,
            )
        except DocumentValidationError as exc:
            raise HTTPException(
                status_code=413 if exc.code == "document_too_large" else 422,
                detail={"code": exc.code, "message": exc.message, "retryable": False},
            ) from exc
        except DocumentProcessingError as exc:
            raise _document_processing_conflict(exc) from exc
        return {
            "document": _serialize_document(uploaded.document),
            "extraction_run_id": uploaded.extraction_run.id,
            "case_file_id": uploaded.document.case_file_id,
            "duplicate": uploaded.duplicate,
        }

    @router.get("/case-documents/{document_id}")
    async def get_case_document(
        document_id: str,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            document = await service.get_document(actor, document_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Case document not found") from exc
        return {"document": _serialize_document(document)}

    @router.get("/case-documents/{document_id}/preview-url")
    async def get_case_document_preview(
        document_id: str,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, str]:
        try:
            preview = await service.create_preview(actor, document_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Case document not found") from exc
        return {"url": preview.url, "expires_at": preview.expires_at.isoformat()}

    @router.post(
        "/case-documents/{document_id}/re-extractions",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def reextract_case_document(
        document_id: str,
        payload: DocumentLifecycleRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            run = await service.request_reextraction(
                actor,
                document_id,
                base_extraction_run_id=payload.base_extraction_run_id,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Case document not found") from exc
        except DocumentExtractionRunConflictError as exc:
            raise _document_run_conflict(exc) from exc
        except DocumentProcessingError as exc:
            raise _document_processing_conflict(exc) from exc
        return {
            "document_id": document_id,
            "extraction_run_id": run.id,
            "status": run.status,
        }

    @router.delete("/case-documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def remove_case_document(
        document_id: str,
        payload: DocumentLifecycleRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> None:
        try:
            await service.remove_document(
                actor,
                document_id,
                base_extraction_run_id=payload.base_extraction_run_id,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Case document not found") from exc
        except DocumentExtractionRunConflictError as exc:
            raise _document_run_conflict(exc) from exc
        except DocumentProcessingError as exc:
            raise _document_processing_conflict(exc) from exc

    @router.patch(
        "/case-documents/{document_id}/document-type",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def correct_case_document_type(
        document_id: str,
        payload: DocumentTypePatchRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            run = await service.request_reextraction(
                actor,
                document_id,
                base_extraction_run_id=payload.base_extraction_run_id,
                document_type=payload.document_type,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Case document not found") from exc
        except DocumentExtractionRunConflictError as exc:
            raise _document_run_conflict(exc) from exc
        except DocumentProcessingError as exc:
            raise _document_processing_conflict(exc) from exc
        return {
            "document_id": document_id,
            "document_type": payload.document_type.value,
            "extraction_run_id": run.id,
            "status": run.status,
        }

    @router.get("/case-files/current/review")
    async def review_case_file(
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        review = await service.review(actor)
        return _serialize_review(review)

    @router.post("/case-files/current/conflict-resolutions")
    async def resolve_case_file_conflict(
        payload: ConflictResolutionRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            review = await service.resolve_conflict(
                actor,
                base_version=payload.base_version,
                field_key=payload.field_key,
                entity_key=payload.entity_key,
                selected_claim_id=payload.selected_claim_id,
            )
        except CaseVersionConflictError as exc:
            raise _case_version_conflict(exc) from exc
        except CaseConflictResolutionError as exc:
            raise _conflict_resolution_conflict(exc) from exc
        return _serialize_review(review)

    @router.post("/case-files/current/conflict-exposures")
    async def record_case_file_conflict_exposure(
        payload: ConflictExposureRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            exposure = await service.record_conflict_exposure(
                actor,
                field_key=payload.field_key,
                entity_key=payload.entity_key,
                claim_ids=tuple(payload.claim_ids),
            )
        except CaseConflictExposureError as exc:
            raise _conflict_exposure_conflict(exc) from exc
        return {"exposure": _serialize_conflict_exposure(exposure)}

    @router.patch("/case-files/current")
    async def patch_case_file(
        payload: CaseFilePatchRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            case_file = await service.apply_updates(
                actor,
                [
                    CaseFieldUpdate(
                        field_key=update.field_key,
                        value=update.value,
                        operation=update.operation,
                        currency=update.currency,
                        entity_key=update.entity_key,
                        source_document_id=update.source_document_id,
                        source_context=update.source_context,
                        resolves_claim_ids=tuple(update.resolves_claim_ids),
                    )
                    for update in payload.updates
                ],
                base_version=payload.base_version,
                intake_step=payload.intake_step,
            )
        except CaseVersionConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "case_version_conflict",
                    "expected_version": exc.expected,
                    "actual_version": exc.actual,
                },
            ) from exc
        except CaseConflictResolutionError as exc:
            raise _conflict_resolution_conflict(exc) from exc
        return _serialize_case_file(case_file)

    @router.post("/case-files/current/finalize")
    async def finalize_case_file(
        payload: FinalizeCaseFileRequest,
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            case_file = await service.finalize(
                actor,
                base_version=payload.base_version,
            )
        except CaseVersionConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "case_version_conflict",
                    "expected_version": exc.expected,
                    "actual_version": exc.actual,
                    "retryable": False,
                },
            ) from exc
        except CaseFinalizationBlockedError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": exc.code,
                    "message": str(exc),
                    "retryable": exc.retryable,
                },
            ) from exc
        return _serialize_case_file(case_file)

    return router


async def _read_bounded_body(request: Request, *, max_bytes: int) -> bytes:
    raw_length = request.headers.get("content-length")
    if raw_length:
        try:
            content_length = int(raw_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header") from exc
        if content_length > max_bytes:
            raise DocumentValidationError(
                "document_too_large",
                f"The selected file exceeds the {max_bytes // (1024 * 1024)} MiB limit.",
            )
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise DocumentValidationError(
                "document_too_large",
                f"The selected file exceeds the {max_bytes // (1024 * 1024)} MiB limit.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _serialize_document(document: CaseDocumentRecord) -> dict[str, Any]:
    document_type = document.detected_document_type or document.declared_document_type
    latest_extraction = None
    if document.latest_extraction_run_id:
        error = None
        if document.latest_extraction_status == "failed":
            error = {
                "code": "document_extraction_failed",
                "message": ("We could not read this document. Try again or upload a clearer copy."),
                "retryable": True,
            }
        latest_extraction = {
            "id": document.latest_extraction_run_id,
            "status": document.latest_extraction_status or document.status,
            "error": error,
        }
    return {
        "id": document.id,
        "case_file_id": document.case_file_id,
        "filename": document.filename,
        "media_type": document.media_type,
        "size_bytes": document.size_bytes,
        "sha256": document.sha256,
        "page_count": document.page_count,
        "document_type": document_type.value if document_type else None,
        "classification_confidence": document.classification_confidence,
        "status": document.status,
        "review_required": document.review_required,
        "latest_extraction_run_id": document.latest_extraction_run_id,
        "latest_extraction": latest_extraction,
    }


def _document_run_conflict(exc: DocumentExtractionRunConflictError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "extraction_run_conflict",
            "actual_extraction_run_id": exc.actual_run_id,
            "retryable": False,
        },
    )


def _case_version_conflict(exc: CaseVersionConflictError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "case_version_conflict",
            "expected_version": exc.expected,
            "actual_version": exc.actual,
            "retryable": False,
        },
    )


def _conflict_resolution_conflict(exc: CaseConflictResolutionError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "conflict_resolution_conflict",
            "message": str(exc),
            "retryable": False,
        },
    )


def _conflict_exposure_conflict(exc: CaseConflictExposureError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "conflict_exposure_conflict",
            "message": str(exc),
            "retryable": False,
        },
    )


def _document_processing_conflict(exc: DocumentProcessingError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "document_processing",
            "actual_extraction_run_id": exc.actual_run_id,
            "retryable": True,
        },
    )


def _serialize_case_file(case_file: CaseFileAggregate) -> dict[str, Any]:
    current = case_file.current_version if case_file.versions else None
    return {
        "id": case_file.case_file_id,
        "org_id": case_file.org_id,
        "user_id": case_file.user_id,
        "visa_type": case_file.visa_type,
        "status": case_file.status,
        "intake_step": case_file.intake_step,
        "version": case_file.version,
        "completeness": current.completeness if current else 0,
        "data": dict(current.resolved_data) if current else {},
    }


def _serialize_review(review: CaseReview) -> dict[str, Any]:
    current = review.case_file.current_version if review.case_file.versions else None
    return {
        "case_file": _serialize_case_file(review.case_file),
        "documents": [_serialize_document(document) for document in review.documents],
        "claims": [_serialize_claim(claim) for claim in (current.claims if current else ())],
        "conflicts": [
            _serialize_conflict(conflict)
            for conflict in (current.conflicts if current else ())
            if conflict.status == "unresolved"
        ],
    }


def _serialize_claim(claim: CaseClaim) -> dict[str, Any]:
    return {
        "id": claim.id,
        "field_key": claim.field_key,
        "entity_key": claim.entity_key,
        "operation": claim.operation.value,
        "value": claim.value if claim.operation is ClaimOperation.SET else None,
        "currency": claim.currency,
        "confidence": claim.confidence,
        "page": claim.page,
        "verbatim": claim.verbatim,
        "provenance": claim.provenance,
        "source": {
            "kind": claim.source.kind.value,
            "document_id": claim.source.document_id,
            "extraction_run_id": claim.source.extraction_run_id,
            "context": claim.source.context,
        },
        "resolves_claim_ids": list(claim.resolves_claim_ids),
    }


def _serialize_conflict(conflict: CaseConflict) -> dict[str, Any]:
    claim_ids = conflict_exposure_claim_ids(conflict)
    return {
        "field_key": conflict.field_key,
        "entity_key": conflict.entity_key,
        "claim_ids": list(claim_ids),
        "conflict_fingerprint": conflict_exposure_fingerprint(
            field_key=conflict.field_key,
            entity_key=conflict.entity_key,
            claim_ids=claim_ids,
        ),
        "status": conflict.status,
        "selected_claim_id": conflict.selected_claim_id,
        "claims": [_serialize_claim(claim) for claim in conflict.claims],
        "options": [
            {
                "value": option.value,
                "currency": option.currency,
                "selected_claim_id": option.selected_claim_id,
                "claims": [_serialize_claim(claim) for claim in option.claims],
            }
            for option in conflict_options(conflict)
        ],
    }


def _serialize_conflict_exposure(
    exposure: CaseConflictExposureRecord,
) -> dict[str, Any]:
    return {
        "id": exposure.id,
        "case_file_id": exposure.case_file_id,
        "case_file_version": exposure.case_file_version,
        "field_key": exposure.field_key,
        "entity_key": exposure.entity_key,
        "claim_ids": list(exposure.claim_ids),
        "conflict_fingerprint": exposure.conflict_fingerprint,
        "exposed_at": exposure.exposed_at.isoformat(),
    }


def _canonical_document_type(value: str) -> str:
    normalized = value.strip().lower()
    return _DOCUMENT_TYPE_ALIASES.get(normalized, normalized)


router = create_case_intake_api_router()
