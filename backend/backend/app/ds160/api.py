import inspect
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    conflict_exposure_claim_ids,
    conflict_exposure_fingerprint,
    conflict_options,
)
from backend.app.case_intake.service import CaseActor, CaseVersionConflictError
from backend.app.ds160.registry import (
    DS160_DISCLAIMER,
    DS160_SCHEMA_VERSION,
    ds160_sections,
)
from backend.app.ds160.schemas import DS160PatchRequest
from backend.app.ds160.service import DS160ModuleService, DS160Snapshot, DS160Update

DS160ServiceDependency = Callable[
    [Request],
    DS160ModuleService | Awaitable[DS160ModuleService],
]
ActorDependency = Callable[[Request], CaseActor | Awaitable[CaseActor]]


async def _service_from_state(request: Request) -> DS160ModuleService:
    service = getattr(request.app.state, "ds160_service", None)
    if not isinstance(service, DS160ModuleService):
        raise HTTPException(status_code=503, detail="DS-160 module is not configured")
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


def create_ds160_api_router(
    *,
    service_dependency: DS160ServiceDependency = _service_from_state,
    actor_dependency: ActorDependency = _actor_from_state,
) -> APIRouter:
    router = APIRouter(prefix="/api/ds160", tags=["ds160"])

    @router.get("/schema")
    async def get_ds160_schema() -> dict[str, Any]:
        return _serialize_schema()

    @router.get("/current")
    async def get_current_ds160(
        service: Annotated[DS160ModuleService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        return _serialize_snapshot(await service.current(actor))

    @router.patch("/current")
    async def patch_current_ds160(
        payload: DS160PatchRequest,
        service: Annotated[DS160ModuleService, Depends(service_dependency)],
        actor: Annotated[CaseActor, Depends(actor_dependency)],
    ) -> dict[str, Any]:
        try:
            snapshot = await service.apply_updates(
                actor,
                [
                    DS160Update(
                        field_id=update.field_id,
                        operation=update.operation,
                        value=update.value,
                        currency=update.currency,
                    )
                    for update in payload.updates
                ],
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
        except (LookupError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _serialize_snapshot(snapshot)

    return router


def _serialize_schema() -> dict[str, Any]:
    return {
        "schema_version": DS160_SCHEMA_VERSION,
        "disclaimer": DS160_DISCLAIMER,
        "sections": [
            {
                "id": section.id,
                "title": section.title,
                "description": section.description,
                "fields": [
                    {
                        "id": field.id,
                        "field_key": field.field_key,
                        "section_id": field.section_id,
                        "label": field.label,
                        "what": field.what,
                        "expected_format": field.expected_format,
                        "example": field.example,
                        "ds160_item": field.ds160_item,
                        "document_sources": list(field.document_sources),
                        "value_kind": field.value_kind.value,
                        "reconcile_field_key": field.reconcile_field_key,
                        "required": field.required,
                        "editable": field.editable,
                    }
                    for field in section.fields
                ],
            }
            for section in ds160_sections()
        ],
    }


def _serialize_snapshot(snapshot: DS160Snapshot) -> dict[str, Any]:
    return {
        "form": {
            "id": snapshot.form.id,
            "case_file_id": snapshot.form.case_file_id,
            "schema_version": snapshot.form.schema_version,
        },
        "case_version": snapshot.case_file.version,
        "status": snapshot.status,
        "completion": snapshot.completion,
        "disclaimer": DS160_DISCLAIMER,
        "values": {
            field_id: {
                "value": record.value,
                "currency": record.currency,
                "claim": _serialize_claim(record.claim),
                "receipts": [_serialize_claim(claim) for claim in record.receipts],
            }
            for field_id, record in snapshot.values.items()
        },
        "conflicts": [_serialize_conflict(conflict) for conflict in snapshot.conflicts],
    }


def _serialize_claim(claim: CaseClaim) -> dict[str, Any]:
    return {
        "id": claim.id,
        "field_key": claim.field_key,
        "entity_key": claim.entity_key,
        "value": claim.value,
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


router = create_ds160_api_router()
