from fastapi import APIRouter

from backend.app.api.acme import router as acme_router
from backend.app.api.auth import router as auth_router
from backend.app.api.interview_sessions import router as interview_sessions_router
from backend.app.corpus import router as corpus_admin_router
from backend.app.judge.api import router as report_router
from backend.app.planner.api import router as planner_router

router = APIRouter(tags=["api"])
router.include_router(acme_router)
router.include_router(auth_router)
router.include_router(interview_sessions_router)
router.include_router(corpus_admin_router)
router.include_router(planner_router)
router.include_router(report_router)


@router.get("/api", summary="API service information")
async def api_root() -> dict[str, str]:
    return {"service": "api", "status": "ok"}
