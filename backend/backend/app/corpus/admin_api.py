from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.dependencies import require_superadmin
from backend.app.auth.identity import AuthenticatedIdentity
from backend.app.database import get_db

from .repository import (
    CorpusAdminService,
    CorpusCurationConflictError,
    CorpusEntityNotFoundError,
    ServiceDependency,
    SqlAlchemyCorpusAdminService,
)
from .schemas import (
    ConfidenceTier,
    CorpusHeuristicPage,
    CorpusHeuristicResponse,
    CorpusOutcome,
    CorpusOutcomePage,
    CorpusPostPage,
    CorpusQuestionPage,
    CorpusQuestionResponse,
    CorpusSummaryResponse,
    CorpusTipPage,
    ExtractionStatus,
    HeuristicDirection,
    HeuristicKillRequest,
    HeuristicTierUpdateRequest,
    PostType,
    QuestionActivationRequest,
)

IdentityDependency = Callable[[], AuthenticatedIdentity | Awaitable[AuthenticatedIdentity]]


async def get_corpus_admin_service(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> CorpusAdminService:
    return SqlAlchemyCorpusAdminService(session)


def create_corpus_admin_router(
    *,
    service_dependency: ServiceDependency = get_corpus_admin_service,
    identity_dependency: IdentityDependency = require_superadmin,
) -> APIRouter:
    router = APIRouter(prefix="/api/admin/corpus", tags=["admin-corpus"])

    @router.get("/summary", response_model=CorpusSummaryResponse)
    async def get_summary(
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        _authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> CorpusSummaryResponse:
        return await service.get_summary()

    @router.get("/posts", response_model=CorpusPostPage)
    async def list_posts(
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        _authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
        q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        post_type: PostType | None = None,
        subreddit: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        extraction_status: ExtractionStatus | None = None,
        source_platform: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
        created_from: date | None = None,
        created_to: date | None = None,
    ) -> CorpusPostPage:
        return await service.list_posts(
            page=page,
            page_size=page_size,
            q=q,
            post_type=post_type,
            subreddit=subreddit,
            extraction_status=extraction_status,
            source_platform=source_platform,
            created_from=created_from,
            created_to=created_to,
        )

    @router.get("/questions", response_model=CorpusQuestionPage)
    async def list_questions(
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        _authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
        q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        topic: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
        active: bool | None = None,
        evidence_limit: Annotated[int, Query(ge=1, le=25)] = 5,
    ) -> CorpusQuestionPage:
        return await service.list_questions(
            page=page,
            page_size=page_size,
            q=q,
            topic=topic,
            active=active,
            evidence_limit=evidence_limit,
        )

    @router.patch("/questions/{question_id}", response_model=CorpusQuestionResponse)
    async def set_question_active(
        payload: QuestionActivationRequest,
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        question_id: Annotated[str, Path(min_length=1, max_length=64)],
    ) -> CorpusQuestionResponse:
        try:
            return await service.set_question_active(
                question_id,
                active=payload.active,
                actor_user_id=authenticated.user.user_id,
            )
        except CorpusEntityNotFoundError as exc:
            raise _not_found(exc) from exc
        except CorpusCurationConflictError as exc:
            raise _curation_conflict(exc) from exc

    @router.get("/heuristics", response_model=CorpusHeuristicPage)
    async def list_heuristics(
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        _authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
        q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        topic: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
        confidence_tier: ConfidenceTier | None = None,
        direction: HeuristicDirection | None = None,
        killed: bool | None = None,
        evidence_limit: Annotated[int, Query(ge=1, le=25)] = 5,
    ) -> CorpusHeuristicPage:
        return await service.list_heuristics(
            page=page,
            page_size=page_size,
            q=q,
            topic=topic,
            confidence_tier=confidence_tier,
            direction=direction,
            killed=killed,
            evidence_limit=evidence_limit,
        )

    @router.patch("/heuristics/{heuristic_id}", response_model=CorpusHeuristicResponse)
    async def set_heuristic_tier(
        payload: HeuristicTierUpdateRequest,
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        heuristic_id: Annotated[str, Path(min_length=1, max_length=64)],
    ) -> CorpusHeuristicResponse:
        try:
            return await service.set_heuristic_tier(
                heuristic_id,
                confidence_tier=payload.confidence_tier,
                actor_user_id=authenticated.user.user_id,
            )
        except CorpusEntityNotFoundError as exc:
            raise _not_found(exc) from exc
        except CorpusCurationConflictError as exc:
            raise _curation_conflict(exc) from exc

    @router.post(
        "/heuristics/{heuristic_id}/kill",
        response_model=CorpusHeuristicResponse,
    )
    async def set_heuristic_killed(
        payload: HeuristicKillRequest,
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        heuristic_id: Annotated[str, Path(min_length=1, max_length=64)],
    ) -> CorpusHeuristicResponse:
        try:
            return await service.set_heuristic_killed(
                heuristic_id,
                killed=payload.killed,
                reason=payload.reason,
                actor_user_id=authenticated.user.user_id,
            )
        except CorpusEntityNotFoundError as exc:
            raise _not_found(exc) from exc
        except CorpusCurationConflictError as exc:
            raise _curation_conflict(exc) from exc

    @router.get("/tips", response_model=CorpusTipPage)
    async def list_tips(
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        _authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
        q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        topic: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
        post_from: date | None = None,
        post_to: date | None = None,
    ) -> CorpusTipPage:
        return await service.list_tips(
            page=page,
            page_size=page_size,
            q=q,
            topic=topic,
            post_from=post_from,
            post_to=post_to,
        )

    @router.get("/outcomes", response_model=CorpusOutcomePage)
    async def list_outcomes(
        service: Annotated[CorpusAdminService, Depends(service_dependency)],
        _authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
        outcome: CorpusOutcome | None = None,
        consulate: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        security_questions_present: bool | None = None,
        interview_from: date | None = None,
        interview_to: date | None = None,
    ) -> CorpusOutcomePage:
        return await service.list_outcomes(
            page=page,
            page_size=page_size,
            outcome=outcome,
            consulate=consulate,
            security_questions_present=security_questions_present,
            interview_from=interview_from,
            interview_to=interview_to,
        )

    return router


def _not_found(error: CorpusEntityNotFoundError) -> HTTPException:
    label = "question archetype" if error.entity_type == "question" else "heuristic"
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": f"corpus_{error.entity_type}_not_found",
            "message": f"Corpus {label} not found.",
            "retryable": False,
        },
    )


def _curation_conflict(error: CorpusCurationConflictError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "corpus_curation_conflict",
            "message": str(error),
            "retryable": False,
        },
    )


router = create_corpus_admin_router()

__all__ = ["create_corpus_admin_router", "get_corpus_admin_service", "router"]
