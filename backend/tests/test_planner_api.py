from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.auth import AuthPrincipal
from backend.app.auth.identity import AuthenticatedIdentity, IdentityRecord
from backend.app.planner.api import create_planner_api_router
from backend.app.planner.context import load_f1_question_bank
from backend.app.planner.integration import (
    InterviewPreference,
    LoadedPlanContext,
    PersonaRecord,
    PlannerApplicationService,
    PlannerModelSelection,
    PlannerPromptSelection,
    PlanReservation,
)
from backend.app.planner.persistence import PlannerPersistenceRecord
from backend.app.planner.schemas import PlannerRequest


def _identity() -> AuthenticatedIdentity:
    return AuthenticatedIdentity(
        principal=AuthPrincipal(
            uid="firebase-arjun",
            email="arjun.test@visavoice.invalid",
            email_verified=True,
            display_name="Arjun Mehta",
            phone_number=None,
        ),
        user=IdentityRecord(
            user_id="user-arjun",
            org_id="org-arjun",
            firebase_uid="firebase-arjun",
            email="arjun.test@visavoice.invalid",
            display_name="Arjun Mehta",
            role="member",
        ),
    )


def _other_identity() -> AuthenticatedIdentity:
    identity = _identity()
    return AuthenticatedIdentity(
        principal=identity.principal,
        user=IdentityRecord(
            user_id="user-other",
            org_id="org-other",
            firebase_uid=identity.user.firebase_uid,
            email=identity.user.email,
            display_name=identity.user.display_name,
            role=identity.user.role,
        ),
    )


class PreferenceRepository:
    def __init__(self) -> None:
        self.preference = InterviewPreference(persona_id="neutral", realism_level="standard")
        self.updated_for: tuple[str, str] | None = None
        self.saved_plan: PlannerPersistenceRecord | None = None
        self.model_kill_switched = False

    async def list_active_personas(self) -> tuple[PersonaRecord, ...]:
        return (
            PersonaRecord(
                id="strict",
                version=1,
                display_name="Strict",
                temperament="Terse, skeptical, and quick to interrupt.",
                prompt_fragment="Stay terse.",
                patience_ms=11_000,
                interruption_style="terse direct re-ask",
                provider_voices={"gemini-3.1-flash-live-preview": "Charon"},
            ),
            PersonaRecord(
                id="neutral",
                version=1,
                display_name="Neutral",
                temperament="Professional, efficient, and probing.",
                prompt_fragment="Stay professional.",
                patience_ms=18_000,
                interruption_style="curt professional re-ask",
                provider_voices={"gemini-3.1-flash-live-preview": "Aoede"},
            ),
        )

    async def get_preferences(self, *, org_id: str, user_id: str) -> InterviewPreference:
        assert (org_id, user_id) == ("org-arjun", "user-arjun")
        return self.preference

    async def update_preferences(
        self,
        *,
        org_id: str,
        user_id: str,
        preference: InterviewPreference,
    ) -> InterviewPreference:
        self.updated_for = (org_id, user_id)
        self.preference = preference
        return preference

    async def load_plan_context(
        self,
        *,
        org_id: str,
        user_id: str,
        persona_id: str,
        reserved_session_id: str,
        session_kind: str,
    ) -> LoadedPlanContext:
        request = PlannerRequest(
            case_file_id="case-arjun",
            case_file_version=2,
            visa_type="F1",
            persona_id=persona_id,
            persona_prompt_fragment="Stay professional and probe precisely.",
            patience_sec=18,
            interruption_style="curt professional re-ask",
            case_data={
                "admission": {
                    "university": "Middlebrook State University",
                    "program": "MS Computer Science",
                    "degree_level": "masters",
                    "ranking_tier": "regional_mid",
                },
                "academics": {"gap_years": 1},
                "finances": {
                    "first_year_cost": {"amount": 46_000, "currency": "USD"},
                    "education_loan": {"cosigner": "father"},
                    "primary_sponsor": {"relationship": "father"},
                },
                "ties": {"post_study_plan": "Return to India for health-tech work."},
                "archetypes": ["loan_funded", "gap_years", "regional_university"],
            },
            question_bank=load_f1_question_bank(),
            org_id=org_id,
            user_id=user_id,
            reserved_session_id=reserved_session_id,
            persona_version=1,
            session_kind=session_kind,
            claim_ids=("claim-loan",),
            planner_model_role="planner",
            planner_model_version=3,
            planner_model_snapshot={
                "role": "planner",
                "version": 3,
                "provider": "gemini",
                "model_id": "gemini-3.1-pro-preview",
                "params": {"response_mime_type": "application/json"},
                "fallback_chain": [{"provider": "azure", "model_id": "gpt-5.6-sol"}],
                "active": True,
                "kill_switched": self.model_kill_switched,
            },
            planner_prompt_key="planner.f1",
            planner_prompt_version=4,
            planner_prompt_snapshot={
                "prompt_key": "planner.f1",
                "version": 4,
                "template": "Build the versioned F1 plan.",
            },
        )
        return LoadedPlanContext(
            request=request,
            model=PlannerModelSelection(
                role="planner",
                version=3,
                provider="gemini",
                model_id="gemini-3.1-pro-preview",
                params={"response_mime_type": "application/json"},
                fallback_chain=({"provider": "azure", "model_id": "gpt-5.6-sol"},),
                snapshot=request.planner_model_snapshot,
                kill_switched=self.model_kill_switched,
            ),
            prompt=PlannerPromptSelection(
                prompt_key="planner.f1",
                version=4,
                template="Build the versioned F1 plan.",
                snapshot=request.planner_prompt_snapshot,
            ),
        )

    async def save_plan(self, record: PlannerPersistenceRecord) -> None:
        self.saved_plan = record

    async def get_plan_reservation(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
    ) -> PlanReservation | None:
        if self.saved_plan is None:
            return None
        if (
            self.saved_plan.plan_id != plan_id
            or self.saved_plan.org_id != org_id
            or self.saved_plan.user_id != user_id
        ):
            return None
        return PlanReservation(
            plan_id=plan_id,
            session_id=self.saved_plan.reserved_session_id or "",
            status="ready",
        )


def test_personas_route_is_authenticated_and_returns_the_first_time_default() -> None:
    repository = PreferenceRepository()
    service = PlannerApplicationService(repository=repository)
    app = FastAPI()
    app.include_router(
        create_planner_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        response = client.get("/api/personas")

    assert response.status_code == 200
    assert response.json() == {
        "personas": [
            {
                "id": "strict",
                "display_name": "Strict",
                "temperament": "Terse, skeptical, and quick to interrupt.",
                "patience_label": "LOW",
                "patience_ms": 11_000,
                "provider_voices": {"gemini-3.1-flash-live-preview": "Charon"},
            },
            {
                "id": "neutral",
                "display_name": "Neutral",
                "temperament": "Professional, efficient, and probing.",
                "patience_label": "MEDIUM",
                "patience_ms": 18_000,
                "provider_voices": {"gemini-3.1-flash-live-preview": "Aoede"},
            },
        ],
        "preference": {"persona_id": "neutral", "realism_level": "standard"},
    }


def test_preference_routes_round_trip_only_valid_planner_preferences() -> None:
    repository = PreferenceRepository()
    service = PlannerApplicationService(repository=repository)
    app = FastAPI()
    app.include_router(
        create_planner_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        updated = client.patch(
            "/api/users/me/interview-preferences",
            json={"persona_id": "strict", "realism_level": "full_consulate"},
        )
        loaded = client.get("/api/users/me/interview-preferences")
        invalid = client.patch(
            "/api/users/me/interview-preferences",
            json={"persona_id": "strict", "realism_level": "cinematic"},
        )

    assert updated.status_code == 200
    assert updated.json() == {
        "persona_id": "strict",
        "realism_level": "full_consulate",
    }
    assert loaded.status_code == 200
    assert loaded.json() == updated.json()
    assert invalid.status_code == 422
    assert repository.updated_for == ("org-arjun", "user-arjun")


def test_plan_route_uses_the_active_model_role_and_persists_deterministic_fallback() -> None:
    repository = PreferenceRepository()
    calls: list[dict[str, object]] = []

    class TimedOutModelClient:
        async def generate_structured(self, **kwargs):
            calls.append(kwargs)
            raise TimeoutError("planner provider timed out")

    service = PlannerApplicationService(
        repository=repository,
        model_client=TimedOutModelClient(),
        id_factory=lambda: "session-arjun",
    )
    app = FastAPI()
    app.include_router(
        create_planner_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/interview-plans",
            json={
                "persona_id": "neutral",
                "realism_level": "standard",
                "session_kind": "interview",
            },
        )

    assert response.status_code == 201
    assert response.json() == {
        "plan_id": repository.saved_plan.plan_id,
        "session_id": "session-arjun",
        "status": "ready",
    }
    assert repository.saved_plan is not None
    assert repository.saved_plan.source == "rule_fallback"
    assert repository.saved_plan.provider_failure == "TimeoutError"
    assert calls[0]["provider"] == "gemini"
    assert calls[0]["model_id"] == "gemini-3.1-pro-preview"
    assert calls[0]["params"] == {"response_mime_type": "application/json"}
    assert str(calls[0]["prompt"]).endswith("Registry guidance:\nBuild the versioned F1 plan.")
    assert "coverage plan" in str(calls[0]["prompt"])
    assert "Never repeat" in str(calls[0]["prompt"])


async def test_kill_switched_planner_skips_the_model_and_still_persists_a_ready_plan() -> None:
    repository = PreferenceRepository()
    repository.model_kill_switched = True

    class MustNotRunModelClient:
        async def generate_structured(self, **kwargs):
            raise AssertionError(f"kill-switched model was invoked: {kwargs}")

    service = PlannerApplicationService(
        repository=repository,
        model_client=MustNotRunModelClient(),
        id_factory=lambda: "session-killed",
    )

    reservation = await service.create_plan(
        _identity().user,
        persona_id="neutral",
        session_kind="interview",
    )

    assert reservation.session_id == "session-killed"
    assert repository.saved_plan is not None
    assert repository.saved_plan.source == "rule_fallback"
    assert repository.saved_plan.provider_failure is None
    assert repository.saved_plan.planner_model_snapshot["kill_switched"] is True


def test_plan_lookup_route_returns_only_the_authenticated_tenants_reservation() -> None:
    repository = PreferenceRepository()
    service = PlannerApplicationService(
        repository=repository,
        id_factory=lambda: "session-lookup",
    )
    owner_app = FastAPI()
    owner_app.include_router(
        create_planner_api_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )
    with TestClient(owner_app) as client:
        created = client.post(
            "/api/interview-plans",
            json={
                "persona_id": "neutral",
                "realism_level": "standard",
                "session_kind": "interview",
            },
        )
        loaded = client.get(f"/api/interview-plans/{created.json()['plan_id']}")

    other_app = FastAPI()
    other_app.include_router(
        create_planner_api_router(
            service_dependency=lambda: service,
            identity_dependency=_other_identity,
        )
    )
    with TestClient(other_app) as client:
        cross_tenant = client.get(f"/api/interview-plans/{created.json()['plan_id']}")

    assert created.status_code == 201
    assert loaded.status_code == 200
    assert loaded.json() == created.json()
    assert cross_tenant.status_code == 404
