from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.app.case_intake.task_auth import TaskIdentity
from backend.app.judge.repository import JudgeRunInProgressError
from backend.app.judge.service import JudgeProcessingDelayed, JudgeProcessor


class JudgeTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str = Field(min_length=1, max_length=32)
    session_id: str = Field(min_length=1, max_length=32)
    org_id: str = Field(min_length=1, max_length=32)
    user_id: str = Field(min_length=1, max_length=32)


ProcessorDependency = Callable[[], JudgeProcessor | Awaitable[JudgeProcessor]]
TaskIdentityDependency = Callable[[], TaskIdentity | Awaitable[TaskIdentity]]


async def _processor_not_configured() -> Any:
    raise HTTPException(status_code=503, detail="Judge worker is not configured")


async def _task_auth_not_configured() -> Any:
    raise HTTPException(status_code=503, detail="Cloud Tasks authentication is not configured")


def create_judge_worker_router(
    *,
    processor_dependency: ProcessorDependency = _processor_not_configured,
    task_identity_dependency: TaskIdentityDependency = _task_auth_not_configured,
) -> APIRouter:
    router = APIRouter(prefix="/internal/tasks", tags=["judge-worker"])

    @router.post("/interview-judge")
    async def process_interview_judge(
        payload: JudgeTaskRequest,
        _task_identity: Annotated[TaskIdentity, Depends(task_identity_dependency)],
        processor: Annotated[JudgeProcessor, Depends(processor_dependency)],
    ) -> dict[str, Any]:
        try:
            report = await processor.process(
                report_id=payload.report_id,
                session_id=payload.session_id,
                org_id=payload.org_id,
                user_id=payload.user_id,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Queued report not found") from exc
        except JudgeRunInProgressError as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "judge_in_progress", "retryable": True},
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
        except JudgeProcessingDelayed as exc:
            return {
                "report_id": exc.report_id,
                "session_id": payload.session_id,
                "status": "delayed",
                "error_code": exc.code,
            }
        return {
            "report_id": report.id,
            "session_id": report.session_id,
            "status": report.status,
        }

    return router


router = create_judge_worker_router()
