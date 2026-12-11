from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from backend.app.auth.identity import IdentityRecord
from backend.app.models.base import new_id
from backend.app.planner.persistence import PlannerPersistenceRecord
from backend.app.planner.provider import ConfiguredPlannerProvider, PlannerModelClient
from backend.app.planner.schemas import PlannerRequest
from backend.app.planner.service import InterviewPlanner

RealismLevel = Literal["clean", "standard", "full_consulate"]
PlanStatus = Literal["ready", "pending"]


@dataclass(frozen=True, slots=True)
class PersonaRecord:
    id: str
    version: int
    display_name: str
    temperament: str
    prompt_fragment: str
    patience_ms: int
    interruption_style: str
    provider_voices: Mapping[str, str]

    @property
    def patience_label(self) -> str:
        if self.patience_ms < 15_000:
            return "LOW"
        if self.patience_ms <= 21_000:
            return "MEDIUM"
        return "HIGH"


@dataclass(frozen=True, slots=True)
class InterviewPreference:
    persona_id: str
    realism_level: RealismLevel


class UnknownPersonaError(ValueError):
    pass


class PlannerCaseNotReadyError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class PlannerModelSelection:
    role: str
    version: int
    provider: str
    model_id: str
    params: Mapping[str, Any]
    fallback_chain: tuple[Mapping[str, Any], ...]
    snapshot: Mapping[str, Any]
    kill_switched: bool


@dataclass(frozen=True, slots=True)
class PlannerPromptSelection:
    prompt_key: str
    version: int
    template: str
    snapshot: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class LoadedPlanContext:
    request: PlannerRequest
    model: PlannerModelSelection | None
    prompt: PlannerPromptSelection | None


class PlannerDataRepository(Protocol):
    async def list_active_personas(self) -> tuple[PersonaRecord, ...]: ...

    async def get_preferences(
        self,
        *,
        org_id: str,
        user_id: str,
    ) -> InterviewPreference: ...

    async def update_preferences(
        self,
        *,
        org_id: str,
        user_id: str,
        preference: InterviewPreference,
    ) -> InterviewPreference: ...

    async def load_plan_context(
        self,
        *,
        org_id: str,
        user_id: str,
        persona_id: str,
        reserved_session_id: str,
        session_kind: str,
    ) -> LoadedPlanContext: ...

    async def get_plan_reservation(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
    ) -> PlanReservation | None: ...

    async def save_plan(self, record: PlannerPersistenceRecord) -> None: ...


@dataclass(frozen=True, slots=True)
class PersonaSetup:
    personas: tuple[PersonaRecord, ...]
    preference: InterviewPreference


@dataclass(frozen=True, slots=True)
class PlanReservation:
    plan_id: str
    session_id: str
    status: PlanStatus = "ready"


class PlannerApplicationService:
    """Authenticated application boundary for planner setup and plan creation."""

    def __init__(
        self,
        *,
        repository: PlannerDataRepository,
        model_client: PlannerModelClient | None = None,
        id_factory: Callable[[], str] = new_id,
    ) -> None:
        self._repository = repository
        self._model_client = model_client
        self._id_factory = id_factory

    async def get_persona_setup(self, identity: IdentityRecord) -> PersonaSetup:
        personas = await self._repository.list_active_personas()
        preference = await self._repository.get_preferences(
            org_id=identity.org_id,
            user_id=identity.user_id,
        )
        return PersonaSetup(personas=personas, preference=preference)

    async def get_preferences(self, identity: IdentityRecord) -> InterviewPreference:
        return await self._repository.get_preferences(
            org_id=identity.org_id,
            user_id=identity.user_id,
        )

    async def update_preferences(
        self,
        identity: IdentityRecord,
        preference: InterviewPreference,
    ) -> InterviewPreference:
        active = {persona.id for persona in await self._repository.list_active_personas()}
        if preference.persona_id not in active:
            raise UnknownPersonaError("The selected interview persona is not active.")
        return await self._repository.update_preferences(
            org_id=identity.org_id,
            user_id=identity.user_id,
            preference=preference,
        )

    async def create_plan(
        self,
        identity: IdentityRecord,
        *,
        persona_id: str,
        session_kind: str,
    ) -> PlanReservation:
        reserved_session_id = self._id_factory()
        loaded = await self._repository.load_plan_context(
            org_id=identity.org_id,
            user_id=identity.user_id,
            persona_id=persona_id,
            reserved_session_id=reserved_session_id,
            session_kind=session_kind,
        )
        provider = None
        if (
            self._model_client is not None
            and loaded.model is not None
            and loaded.prompt is not None
            and not loaded.model.kill_switched
        ):
            provider = ConfiguredPlannerProvider(
                client=self._model_client,
                provider=loaded.model.provider,
                model_id=loaded.model.model_id,
                params=loaded.model.params,
                prompt=loaded.prompt.template,
            )
        result = await InterviewPlanner(
            provider=provider,
            repository=self._repository,
        ).plan(loaded.request)
        return PlanReservation(plan_id=result.plan.plan_id, session_id=reserved_session_id)

    async def get_plan(
        self,
        identity: IdentityRecord,
        plan_id: str,
    ) -> PlanReservation | None:
        return await self._repository.get_plan_reservation(
            org_id=identity.org_id,
            user_id=identity.user_id,
            plan_id=plan_id,
        )
