from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.app.case_intake.service import CaseIntakeService, ExtractionRunInProgressError
from backend.app.case_intake.task_auth import TaskIdentity

ServiceDependency = Callable[[Request], CaseIntakeService | Awaitable[CaseIntakeService]]
TaskIdentityDependency = Callable[[Request], TaskIdentity | Awaitable[TaskIdentity]]


class ExtractionTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extraction_run_id: str = Field(min_length=1, max_length=128)


async def _service_from_state(request: Request) -> CaseIntakeService:
    service = getattr(request.app.state, "case_intake_service", None)
    if not isinstance(service, CaseIntakeService):
        raise HTTPException(status_code=503, detail="Case intake is not configured")
    return service


async def _task_auth_not_configured(request: Request) -> TaskIdentity:
    del request
    raise HTTPException(status_code=503, detail="Cloud Tasks authentication is not configured")


def create_case_intake_worker_router(
    *,
    service_dependency: ServiceDependency = _service_from_state,
    task_identity_dependency: TaskIdentityDependency = _task_auth_not_configured,
) -> APIRouter:
    router = APIRouter(prefix="/internal/tasks", tags=["case-intake-worker"])

    @router.post("/case-document-extraction")
    async def process_case_document_extraction(
        payload: ExtractionTaskRequest,
        _task_identity: Annotated[TaskIdentity, Depends(task_identity_dependency)],
        service: Annotated[CaseIntakeService, Depends(service_dependency)],
    ) -> dict[str, Any]:
        try:
            run = await service.process_extraction(payload.extraction_run_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Extraction run not found") from exc
        except ExtractionRunInProgressError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "extraction_run_in_progress",
                    "extraction_run_id": exc.run_id,
                    "retryable": True,
                },
            ) from exc
        return {
            "extraction_run_id": run.id,
            "document_id": run.document_id,
            "status": run.status,
            "attempt_count": run.attempt_count,
            "error_code": run.error_code,
        }

    return router


router = create_case_intake_worker_router()
