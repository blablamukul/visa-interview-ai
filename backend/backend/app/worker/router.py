from fastapi import APIRouter

router = APIRouter(prefix="/internal/tasks", tags=["worker"])


@router.get("", summary="Worker service information")
async def worker_root() -> dict[str, str]:
    return {"service": "worker", "status": "ok"}
