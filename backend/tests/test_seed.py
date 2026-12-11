from __future__ import annotations

import json

from backend.app.models import Organization, User
from backend.app.realtime.router import M1_DEMO_ORG_ID, M1_DEMO_USER_ID
from backend.scripts import seed as seed_module
from backend.scripts.seed import (
    M1_DEMO_EMAIL,
    M1_DEMO_FIREBASE_UID,
    M2SeedPostState,
    SeedReport,
    upsert_m1_identity,
)


class InMemorySeedSession:
    def __init__(self) -> None:
        self.organizations: dict[str, Organization] = {}
        self.users: dict[str, User] = {}
        self.flushes = 0
        self.commits = 0

    async def get(self, entity: type[object], ident: str) -> object | None:
        if entity is Organization:
            return self.organizations.get(ident)
        if entity is User:
            return self.users.get(ident)
        raise AssertionError(f"Unexpected seed entity: {entity}")

    def add(self, instance: object) -> None:
        if isinstance(instance, Organization):
            self.organizations[instance.id] = instance
            return
        if isinstance(instance, User):
            self.users[instance.id] = instance
            return
        raise AssertionError(f"Unexpected seed instance: {instance}")

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        self.commits += 1


async def test_m1_identity_seed_is_idempotent() -> None:
    session = InMemorySeedSession()

    first = await upsert_m1_identity(session)
    second = await upsert_m1_identity(session)

    assert first.organization_created is True
    assert first.user_created is True
    assert second.organization_created is False
    assert second.user_created is False
    assert len(session.organizations) == 1
    assert len(session.users) == 1
    assert session.commits == 2


async def test_m1_identity_seed_repairs_authoritative_fields_and_preserves_extensions() -> None:
    session = InMemorySeedSession()
    session.organizations[M1_DEMO_ORG_ID] = Organization(
        id=M1_DEMO_ORG_ID,
        name="Old name",
        slug="old-slug",
        settings={"m2_extension": True},
    )
    session.users[M1_DEMO_USER_ID] = User(
        id=M1_DEMO_USER_ID,
        org_id=M1_DEMO_ORG_ID,
        firebase_uid="old-uid",
        quotas={"interviews_per_day": 3},
    )

    result = await upsert_m1_identity(session)

    organization = session.organizations[M1_DEMO_ORG_ID]
    user = session.users[M1_DEMO_USER_ID]
    assert result.organization_created is False
    assert result.user_created is False
    assert organization.slug == "m1-demo"
    assert organization.settings["m2_extension"] is True
    assert organization.settings["seed_profile"] == "m1"
    assert user.firebase_uid == M1_DEMO_FIREBASE_UID
    assert user.email == M1_DEMO_EMAIL
    assert user.quotas == {"interviews_per_day": 3}


def test_seed_cli_emits_safe_fixture_scoped_post_state(monkeypatch, capsys) -> None:
    post_state = M2SeedPostState(
        fixture_users=5,
        fixture_superadmins=1,
        ready_profile_cases_v2=3,
        fixture_documents=15,
        succeeded_current_extraction_runs=15,
        verified_current_extraction_attempts=15,
        active_questions=120,
        active_personas=3,
        active_model_registry_entries=5,
        active_prompt_registry_entries=5,
        unresolved_arjun_loan_conflicts=1,
        ds160_fixture_forms=2,
        clean_priya_ds160_conflicts=0,
        mismatched_rohit_ds160_conflicts=1,
        fresh_fixture_cases=0,
        fresh_fixture_documents=0,
        fresh_fixture_plans=0,
        fresh_fixture_sessions=0,
        converged=True,
    )
    report = SeedReport(
        environment="deployed",
        organization_created=False,
        user_created=False,
        organization_rows=6,
        user_rows=6,
        m2_created={},
        m2_extractions_processed=0,
        m2_extractions_deferred=0,
        m2_post_state=post_state,
    )

    async def fake_seed_database(settings: object, *, environment: str) -> SeedReport:
        del settings
        assert environment == "deployed"
        return report

    monkeypatch.setattr(seed_module, "seed_database", fake_seed_database)

    assert seed_module.main(["--environment", "deployed"]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "ok"
    assert payload["m2_created"] == {}
    assert payload["m2_post_state"] == {
        "fixture_users": 5,
        "fixture_superadmins": 1,
        "ready_profile_cases_v2": 3,
        "fixture_documents": 15,
        "succeeded_current_extraction_runs": 15,
        "verified_current_extraction_attempts": 15,
        "active_questions": 120,
        "active_personas": 3,
        "active_model_registry_entries": 5,
        "active_prompt_registry_entries": 5,
        "unresolved_arjun_loan_conflicts": 1,
        "ds160_fixture_forms": 2,
        "clean_priya_ds160_conflicts": 0,
        "mismatched_rohit_ds160_conflicts": 1,
        "fresh_fixture_cases": 0,
        "fresh_fixture_documents": 0,
        "fresh_fixture_plans": 0,
        "fresh_fixture_sessions": 0,
        "converged": True,
    }
    assert all(type(value) in {int, bool} for value in payload["m2_post_state"].values())


def test_judge_prompt_requires_server_triggered_corpus_grounding() -> None:
    prompt = next(item for item in seed_module._prompt_defaults() if item.prompt_key == "judge.f1")

    assert prompt.version == 7
    assert "matched_answer_turn_ids" in prompt.template
    assert "Cite only the corpus_heuristics supplied" in prompt.template
    assert "exactly once" in prompt.template
    assert "whose refs include one of that heuristic's matched_answer_turn_ids" in prompt.template
