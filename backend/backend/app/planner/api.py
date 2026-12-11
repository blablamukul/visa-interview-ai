from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.auth.dependencies import get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity
from backend.app.database import get_db
from backend.app.planner.integration import (
    InterviewPreference,
    PlannerApplicationService,
    PlannerCaseNotReadyError,
    UnknownPersonaError,
)
from backend.app.planner.provider import PlannerModelClient
from backend.app.planner.repository import SqlAlchemyPlanRepository
from backend.app.planner.wiring import install_planner_model_client


class _StrictResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonaResponse(_StrictResponse):
    id: str
    display_name: str
    temperament: str
    patience_label: str
    patience_ms: int
    provider_voices: dict[str, str]


class InterviewPreferenceResponse(_StrictResponse):
    persona_id: str
    realism_level: Literal["clean", "standard", "full_consulate"]


class InterviewPreferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    persona_id: str = Field(min_length=1, max_length=64)
    realism_level: Literal["clean", "standard", "full_consulate"]


class PersonasResponse(_StrictResponse):
    personas: list[PersonaResponse]
    preference: InterviewPreferenceResponse


class CreateInterviewPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    persona_id: str = Field(min_length=1, max_length=64)
    realism_level: Literal["clean", "standard", "full_consulate"]
    session_kind: Literal["interview"]


class InterviewPlanResponse(_StrictResponse):
    plan_id: str
    session_id: str
    status: Literal["ready", "pending"]


ServiceDependency = Callable[[], PlannerApplicationService | Awaitable[PlannerApplicationService]]
IdentityDependency = Callable[[], AuthenticatedIdentity | Awaitable[AuthenticatedIdentity]]


async def get_planner_model_client(request: Request) -> PlannerModelClient | None:
    client = getattr(request.app.state, "planner_model_client", None)
    if callable(getattr(client, "generate_structured", None)):
        return client
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return None
    return install_planner_model_client(request.app, settings)


async def get_planner_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    model_client: Annotated[PlannerModelClient | None, Depends(get_planner_model_client)],
) -> PlannerApplicationService:
    return PlannerApplicationService(
        repository=SqlAlchemyPlanRepository(session),
        model_client=model_client,
    )


def create_planner_api_router(
    *,
    service_dependency: ServiceDependency = get_planner_service,
    identity_dependency: IdentityDependency = get_authenticated_identity,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["planner"])

    @router.get("/personas", response_model=PersonasResponse)
    async def list_personas(
        service: Annotated[PlannerApplicationService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> PersonasResponse:
        setup = await service.get_persona_setup(authenticated.user)
        return PersonasResponse(
            personas=[
                PersonaResponse(
                    id=persona.id,
                    display_name=persona.display_name,
                    temperament=persona.temperament,
                    patience_label=persona.patience_label,
                    patience_ms=persona.patience_ms,
                    provider_voices=dict(persona.provider_voices),
                )
                for persona in setup.personas
            ],
            preference=InterviewPreferenceResponse(
                persona_id=setup.preference.persona_id,
                realism_level=setup.preference.realism_level,
            ),
        )

    @router.get(
        "/users/me/interview-preferences",
        response_model=InterviewPreferenceResponse,
    )
    async def get_interview_preferences(
        service: Annotated[PlannerApplicationService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> InterviewPreferenceResponse:
        preference = await service.get_preferences(authenticated.user)
        return InterviewPreferenceResponse(
            persona_id=preference.persona_id,
            realism_level=preference.realism_level,
        )

    @router.patch(
        "/users/me/interview-preferences",
        response_model=InterviewPreferenceResponse,
    )
    async def update_interview_preferences(
        payload: InterviewPreferenceRequest,
        service: Annotated[PlannerApplicationService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> InterviewPreferenceResponse:
        try:
            preference = await service.update_preferences(
                authenticated.user,
                InterviewPreference(
                    persona_id=payload.persona_id,
                    realism_level=payload.realism_level,
                ),
            )
        except UnknownPersonaError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "invalid_persona",
                    "message": str(exc),
                    "retryable": False,
                },
            ) from exc
        return InterviewPreferenceResponse(
            persona_id=preference.persona_id,
            realism_level=preference.realism_level,
        )

    @router.post(
        "/interview-plans",
        response_model=InterviewPlanResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_interview_plan(
        payload: CreateInterviewPlanRequest,
        service: Annotated[PlannerApplicationService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> InterviewPlanResponse:
        try:
            reservation = await service.create_plan(
                authenticated.user,
                persona_id=payload.persona_id,
                session_kind=payload.session_kind,
            )
        except UnknownPersonaError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "invalid_persona",
                    "message": str(exc),
                    "retryable": False,
                },
            ) from exc
        except PlannerCaseNotReadyError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "case_file_not_ready",
                    "message": str(exc),
                    "retryable": False,
                },
            ) from exc
        return InterviewPlanResponse(
            plan_id=reservation.plan_id,
            session_id=reservation.session_id,
            status=reservation.status,
        )

    @router.get(
        "/interview-plans/{plan_id}",
        response_model=InterviewPlanResponse,
    )
    async def get_interview_plan(
        plan_id: str,
        service: Annotated[PlannerApplicationService, Depends(service_dependency)],
        authenticated: Annotated[AuthenticatedIdentity, Depends(identity_dependency)],
    ) -> InterviewPlanResponse:
        reservation = await service.get_plan(authenticated.user, plan_id)
        if reservation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "plan_not_found",
                    "message": "Interview plan not found.",
                    "retryable": False,
                },
            )
        return InterviewPlanResponse(
            plan_id=reservation.plan_id,
            session_id=reservation.session_id,
            status=reservation.status,
        )

    return router


router = create_planner_api_router()

__all__ = ["create_planner_api_router", "router"]
