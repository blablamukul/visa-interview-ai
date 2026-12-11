from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.auth import AuthPrincipal
from backend.app.auth.identity import AuthenticatedIdentity, IdentityRecord
from backend.app.case_intake.api import create_case_intake_api_router
from backend.app.case_intake.claims import conflict_exposure_fingerprint
from backend.app.case_intake.repository import SqlAlchemyCaseIntakeRepository
from backend.app.case_intake.service import CaseActor, CaseIntakeService
from backend.app.case_intake.storage import LocalDocumentStorage
from backend.app.database import Base
from backend.app.models import (
    AIInvocation,
    CaseConflictExposure,
    CaseDocument,
    CaseFieldClaim,
    CaseFile,
    CaseFileVersion,
    DocumentExtractionRun,
    InterviewSession,
    ModelRegistryEntry,
    Organization,
    Persona,
    PromptRegistryEntry,
    QuestionBankEntry,
    SessionTurn,
    User,
)
from backend.app.models import (
    InterviewPlan as InterviewPlanRow,
)
from backend.app.models.corpus import CorpusHeuristic, CorpusQuestionArchetype
from backend.app.planner.api import create_planner_api_router
from backend.app.planner.integration import (
    InterviewPreference,
    PlannerApplicationService,
    PlannerCaseNotReadyError,
)
from backend.app.planner.repository import SqlAlchemyPlanRepository
from backend.app.planner.schemas import PlannerProviderResult
from backend.app.planner.service import InterviewPlanner

_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set PLANNER_TEST_DATABASE_URL to run isolated PostgreSQL planner tests",
)


@pytest.fixture
async def planner_session() -> AsyncIterator[AsyncSession]:
    schema = f"planner_test_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(_DATABASE_URL)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _DATABASE_URL,
        connect_args={"server_settings": {"search_path": schema}},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with sessions() as session:
            yield session
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def _seed_loader_contract(session: AsyncSession) -> None:
    session.add_all(
        [
            Organization(id="org-arjun", name="Arjun", slug="arjun"),
            Organization(id="org-other", name="Other", slug="other"),
        ]
    )
    await session.flush()
    session.add_all(
        [
            User(
                id="user-arjun",
                org_id="org-arjun",
                firebase_uid="firebase-arjun",
                preferences={
                    "persona_id": "neutral",
                    "realism_level": "standard",
                    "dashboard_density": "compact",
                },
            ),
            User(
                id="user-other",
                org_id="org-other",
                firebase_uid="firebase-other",
                preferences={},
            ),
        ]
    )
    await session.flush()
    session.add_all(
        [
            Persona(
                id="neutral",
                version=1,
                display_name="Neutral",
                temperament="Professional, efficient, and probing.",
                prompt_fragment="Stay professional and probe precisely.",
                patience_ms=18_000,
                want_grace_ms=3_500,
                interruption_style="curt professional re-ask",
                pace="medium",
                provider_voices={"gemini-3.1-pro": "Aoede"},
                active=True,
            ),
            ModelRegistryEntry(
                role="planner",
                version=3,
                provider="gemini",
                model_id="gemini-3.1-pro-preview",
                params={"response_mime_type": "application/json"},
                fallback_chain=[{"provider": "azure", "model_id": "gpt-5.6-sol"}],
                pricing={},
                active=True,
                kill_switched=False,
            ),
            PromptRegistryEntry(
                prompt_key="planner.f1",
                version=4,
                role="planner",
                template="Build the versioned F1 plan.",
                content_sha256=hashlib.sha256(b"Build the versioned F1 plan.").hexdigest(),
                metadata_json={"schema": "interview_plan.v1"},
                active=True,
            ),
        ]
    )
    for index, category in enumerate(
        ("finances", "sponsor", "university_choice", "academics"),
        start=1,
    ):
        session.add(
            QuestionBankEntry(
                id=f"F1-T-{index:03d}",
                version=2,
                visa_type="F1",
                category=category,
                question_text=f"Ask the {category} question.",
                intent=f"Verify {category}.",
                follow_up_chains=[
                    {"when": "vague_answer", "question": f"Clarify the {category} answer."}
                ],
                trigger_conditions={"all": [], "any": [], "archetypes": ["all_applicants"]},
                red_flag_mappings={"dimensions": ["consistency"]},
                difficulty=3,
                active=True,
                source_notes="test fixture",
            )
        )
    session.add_all(
        [
            CaseFile(
                id="case-arjun",
                org_id="org-arjun",
                user_id="user-arjun",
                visa_type="F1",
                status="ready",
                current_version=2,
                completeness=100,
                onboarding_step=5,
            ),
            CaseFile(
                id="case-other",
                org_id="org-other",
                user_id="user-other",
                visa_type="F1",
                status="ready",
                current_version=1,
                completeness=100,
                onboarding_step=5,
            ),
        ]
    )
    await session.flush()
    session.add_all(
        [
            CaseFileVersion(
                id="version-arjun-1",
                org_id="org-arjun",
                case_file_id="case-arjun",
                version=1,
                schema_version=1,
                claim_ids=[],
                resolved_data={"admission": {"university": "Old University"}},
                conflicts=[],
                archetypes=["loan_funded"],
                completeness=80,
                cause="old",
                content_sha256="1" * 64,
            ),
            CaseFileVersion(
                id="version-arjun-2",
                org_id="org-arjun",
                case_file_id="case-arjun",
                version=2,
                schema_version=1,
                claim_ids=["claim-documented", "claim-user"],
                resolved_data={
                    "admission": {
                        "university": "Middlebrook State University",
                        "program": "MS Computer Science",
                        "degree_level": "masters",
                    },
                    "finances": {"education_loan": {"cosigner": "father"}},
                },
                conflicts=[{"key": "education_loan_amount", "severity": "material"}],
                archetypes=["loan_funded", "document_gapfill_conflict"],
                completeness=100,
                cause="gap_fill",
                content_sha256="2" * 64,
            ),
            CaseFileVersion(
                id="version-other-1",
                org_id="org-other",
                case_file_id="case-other",
                version=1,
                schema_version=1,
                claim_ids=[],
                resolved_data={"admission": {"university": "Cross Tenant University"}},
                conflicts=[],
                archetypes=["all_applicants"],
                completeness=100,
                cause="seed",
                content_sha256="3" * 64,
            ),
        ]
    )
    await session.flush()
    session.add(
        CaseDocument(
            id="document-loan",
            org_id="org-arjun",
            case_file_id="case-arjun",
            original_filename="loan.pdf",
            safe_filename="loan.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="4" * 64,
            gcs_uri="gs://test/loan.pdf",
            status="done",
            metadata_json={},
        )
    )
    await session.flush()
    session.add(
        DocumentExtractionRun(
            id="extraction-loan",
            org_id="org-arjun",
            case_document_id="document-loan",
            idempotency_key="extract-loan-v1",
            status="succeeded",
            attempt=1,
            provider="gemini",
            model_id="gemini-3.5-flash",
            prompt_version="loan.v1",
            extraction_schema_version="loan.v1",
            result_json={},
            warnings_json=[],
            input_sha256="5" * 64,
        )
    )
    await session.flush()
    session.add_all(
        [
            CaseFieldClaim(
                id="claim-documented",
                org_id="org-arjun",
                case_file_id="case-arjun",
                introduced_in_version=2,
                field_key="finances.education_loan",
                entity_key="bank-of-ashwapur",
                value_json={"value": "3800000", "currency": "INR"},
                normalized_value="3800000 INR",
                display_value="3800000",
                currency="INR",
                source_kind="extracted",
                document_id="document-loan",
                extraction_run_id="extraction-loan",
                source_context="loan_sanction",
                confidence=Decimal("0.9800"),
                user_confirmed=False,
                resolves_claim_ids=[],
                fingerprint_sha256="6" * 64,
            ),
            CaseFieldClaim(
                id="claim-user",
                org_id="org-arjun",
                case_file_id="case-arjun",
                introduced_in_version=2,
                field_key="finances.education_loan",
                entity_key="bank-of-ashwapur",
                value_json={"value": "4000000", "currency": "INR"},
                normalized_value="4000000 INR",
                display_value="4000000",
                currency="INR",
                source_kind="user_entered",
                source_context="gap_fill",
                confidence=Decimal("1.0000"),
                user_confirmed=True,
                resolves_claim_ids=[],
                fingerprint_sha256="7" * 64,
            ),
            CaseConflictExposure(
                id="exposure-loan",
                org_id="org-arjun",
                user_id="user-arjun",
                case_file_id="case-arjun",
                case_file_version=2,
                field_key="finances.education_loan",
                entity_key="bank-of-ashwapur",
                claim_ids=["claim-documented", "claim-user"],
                conflict_fingerprint=conflict_exposure_fingerprint(
                    field_key="finances.education_loan",
                    entity_key="bank-of-ashwapur",
                    claim_ids=("claim-documented", "claim-user"),
                ),
            ),
        ]
    )
    await session.commit()


async def test_loader_is_tenant_scoped_version_exact_and_preserves_conflicting_claims(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    repository = SqlAlchemyPlanRepository(planner_session)

    loaded = await repository.load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-arjun",
        session_kind="interview",
    )

    assert loaded.request.case_file_id == "case-arjun"
    assert loaded.request.case_file_version == 2
    assert loaded.request.case_data["admission"]["university"] == ("Middlebrook State University")
    assert loaded.request.case_data["archetypes"] == [
        "loan_funded",
        "document_gapfill_conflict",
    ]
    assert loaded.model is not None and loaded.model.version == 3
    assert loaded.prompt is not None and loaded.prompt.version == 4
    assert {entry["version"] for entry in loaded.request.question_bank} == {2}
    assert loaded.request.exposed_conflict_fingerprints == (
        conflict_exposure_fingerprint(
            field_key="finances.education_loan",
            entity_key="bank-of-ashwapur",
            claim_ids=("claim-documented", "claim-user"),
        ),
    )
    conflict = loaded.request.conflicts[0]
    assert [(claim.provenance, claim.value) for claim in conflict.claims] == [
        ("extracted:document-loan", "3800000"),
        ("user_entered", "4000000"),
    ]

    await planner_session.execute(delete(CaseConflictExposure))
    await planner_session.commit()
    unseen = await repository.load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-arjun-unseen",
        session_kind="interview",
    )
    assert unseen.request.exposed_conflict_fingerprints == ()

    with pytest.raises(PlannerCaseNotReadyError):
        await repository.load_plan_context(
            org_id="org-other",
            user_id="user-arjun",
            persona_id="neutral",
            reserved_session_id="session-cross-tenant",
            session_kind="interview",
        )


async def test_loader_derives_prior_questions_from_persisted_actual_officer_turns(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    planner_session.add(
        InterviewSession(
            id="session-prior",
            org_id="org-arjun",
            user_id="user-arjun",
            visa_type="F1",
            session_kind="interview",
            channel="browser",
            provider="test",
            case_file_id="case-arjun",
            case_file_version=2,
            persona_id="neutral",
            persona_version=1,
            status="ended",
            ended_at=datetime.now(UTC),
            metadata_json={},
        )
    )
    await planner_session.flush()
    planner_session.add(
        SessionTurn(
            id="turn-prior-answer",
            org_id="org-arjun",
            session_id="session-prior",
            sequence=2,
            role="user",
            transcript="My father is sponsoring me.",
            start_ms=1000,
            end_ms=2500,
            metadata_json={
                "actual_officer_question": "Who is paying for your education?",
                "planned_question": "Explain your funding plan.",
            },
        )
    )
    await planner_session.commit()

    loaded = await SqlAlchemyPlanRepository(planner_session).load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-next",
        session_kind="interview",
    )

    assert loaded.request.session_history[0].questions_asked == (
        "Who is paying for your education?",
    )


async def test_loader_swaps_to_corpus_security_questions_and_qualified_heuristics(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    security_rows = (
        (
            "cqa_b877a526ebd4b2079ce593e4",
            "Are you being harmed in your home country?",
            "past_harm_or_persecution",
        ),
        (
            "cqa_1362cebbd91f35393988252e",
            "Do you fear returning or experiencing harm in your home country?",
            "return_harm_or_persecution",
        ),
    )
    for entry_id, question, _kind in security_rows:
        planner_session.add(
            QuestionBankEntry(
                id=entry_id,
                version=2,
                visa_type="F1",
                category="security_screening",
                question_text=question,
                intent="Apply a current-era security screening pattern.",
                follow_up_chains=[
                    {
                        "when": "answer_is_not_a_clear_no",
                        "question": "Please answer that security question directly.",
                    }
                ],
                trigger_conditions={"all": [], "any": [], "archetypes": ["all_applicants"]},
                red_flag_mappings={},
                difficulty=1,
                active=True,
                source_notes=(
                    '{"schema_version":2,"source":"corpus_aggregate",'
                    f'"archetype_id":"{entry_id}"}}'
                ),
            )
        )
        planner_session.add(
            CorpusQuestionArchetype(
                id=entry_id,
                visa_type="F1",
                version=2,
                canonical_question=question,
                topic="security_screening",
                phrasing_variants=[],
                frequency_count=8,
                source_post_count=6,
                weighted_frequency=Decimal("7.500000"),
                position_distribution={"closer": {"count": 8}},
                followup_distribution={"targets": []},
                era_distribution={"2025_2026": {"count": 8}},
                active=True,
                question_bank_entry_id=entry_id,
                question_bank_version=2,
            )
        )
    qualified = CorpusHeuristic(
        id="heuristic-qualified",
        claim="Loan-funded masters applicants should explain repayment capacity.",
        direction="lowers",
        topic="financial_credibility",
        profile_conditions={
            "degree_levels": ["masters"],
            "funding_types": ["education_loan"],
        },
        trigger_pattern={
            "summary": "The answer avoids the education-loan repayment plan.",
            "answer_signals": ["repayment is unclear"],
            "exclusions": [],
        },
        corroboration_count=6,
        source_post_count=6,
        direction_consistency=Decimal("0.9500"),
        source_kind_counts={"officer_stated": 2, "commenter_diagnosis": 4},
        era_distribution={"2025_2026": {"count": 6}},
        automated_confidence_tier="high",
        confidence_tier="high",
        killed=False,
    )
    planner_session.add_all(
        [
            qualified,
            CorpusHeuristic(
                id="heuristic-low-inert",
                claim=qualified.claim,
                direction="lowers",
                topic=qualified.topic,
                profile_conditions=qualified.profile_conditions,
                trigger_pattern=qualified.trigger_pattern,
                corroboration_count=1,
                source_post_count=1,
                direction_consistency=Decimal("0.6000"),
                source_kind_counts={"commenter_diagnosis": 1},
                era_distribution={"2025_2026": {"count": 1}},
                automated_confidence_tier="low",
                confidence_tier="low",
                killed=False,
            ),
            CorpusHeuristic(
                id="heuristic-killed-inert",
                claim=qualified.claim,
                direction="lowers",
                topic=qualified.topic,
                profile_conditions=qualified.profile_conditions,
                trigger_pattern=qualified.trigger_pattern,
                corroboration_count=8,
                source_post_count=8,
                direction_consistency=Decimal("1.0000"),
                source_kind_counts={"officer_stated": 8},
                era_distribution={"2025_2026": {"count": 8}},
                automated_confidence_tier="high",
                confidence_tier="high",
                killed=True,
            ),
        ]
    )
    await planner_session.commit()

    loaded = await SqlAlchemyPlanRepository(planner_session).load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-corpus-swap",
        session_kind="interview",
    )
    plan = (await InterviewPlanner().plan(loaded.request)).plan
    security = next(area for area in plan.probe_areas if area.area == "security_harm")

    assert security.bank_entry_ids == tuple(row[0] for row in security_rows)
    assert all(not entry_id.startswith("stub-security") for entry_id in security.bank_entry_ids)
    assert [item.id for item in loaded.request.corpus_heuristics] == ["heuristic-qualified"]
    assert [item.id for item in plan.matched_corpus_heuristics] == ["heuristic-qualified"]
    corpus_questions = {
        item["id"]: item
        for item in loaded.request.question_bank
        if item["id"] in {row[0] for row in security_rows}
    }
    assert {
        entry_id: corpus_questions[entry_id]["corpus_metadata"]["security_kind"]
        for entry_id, _question, _kind in security_rows
    } == {entry_id: kind for entry_id, _question, kind in security_rows}
    assert all(
        corpus_questions[entry_id]["corpus_metadata"]["phrasing_variants"] == []
        for entry_id, _question, _kind in security_rows
    )


async def test_repository_persists_the_ready_plan_and_all_immutable_snapshots(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    repository = SqlAlchemyPlanRepository(planner_session)
    loaded = await repository.load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-arjun",
        session_kind="interview",
    )

    result = await InterviewPlanner(repository=repository).plan(loaded.request)

    row = await planner_session.scalar(
        select(InterviewPlanRow).where(
            InterviewPlanRow.id == result.plan.plan_id,
            InterviewPlanRow.org_id == "org-arjun",
        )
    )
    assert row is not None
    assert row.user_id == "user-arjun"
    assert row.reserved_session_id == "session-arjun"
    assert (row.case_file_id, row.case_file_version) == ("case-arjun", 2)
    assert (row.persona_id, row.persona_version) == ("neutral", 1)
    assert row.session_kind == "interview"
    assert row.status == "ready"
    assert row.plan_schema_version == 1
    assert row.time_budget_sec == 240
    assert row.plan_json == result.plan.model_dump(mode="json")
    assert row.selected_question_refs == [
        {"id": entry_id, "version": 2} for entry_id in result.plan.selected_bank_entry_ids
    ]
    assert row.selected_claim_refs == ["claim-documented", "claim-user"]
    assert (row.planner_model_role, row.planner_model_version) == ("planner", 3)
    assert row.planner_model_snapshot["model_id"] == "gemini-3.1-pro-preview"
    assert (row.planner_prompt_key, row.planner_prompt_version) == ("planner.f1", 4)
    assert (
        row.planner_prompt_snapshot["content_sha256"]
        == hashlib.sha256(b"Build the versioned F1 plan.").hexdigest()
    )
    assert len(row.input_sha256) == 64
    assert len(row.output_sha256 or "") == 64
    assert row.ready_at is not None
    owned = await repository.get_plan_reservation(
        org_id="org-arjun",
        user_id="user-arjun",
        plan_id=result.plan.plan_id,
    )
    cross_tenant = await repository.get_plan_reservation(
        org_id="org-other",
        user_id="user-other",
        plan_id=result.plan.plan_id,
    )
    assert owned is not None and owned.session_id == "session-arjun"
    assert cross_tenant is None


async def test_invalid_provider_output_persists_ready_fallback_and_failed_invocation(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    repository = SqlAlchemyPlanRepository(planner_session)
    loaded = await repository.load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-invalid-provider",
        session_kind="interview",
    )

    class InvalidProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            return PlannerProviderResult(
                output={"not": "an interview plan"},
                input_tokens=12,
                output_tokens=4,
            )

    result = await InterviewPlanner(InvalidProvider(), repository).plan(loaded.request)

    assert result.source == "rule_fallback"
    assert result.provider_failure == "ValidationError"
    reservation = await repository.get_plan_reservation(
        org_id="org-arjun",
        user_id="user-arjun",
        plan_id=result.plan.plan_id,
    )
    assert reservation is not None
    assert reservation.status == "ready"
    invocation = await planner_session.scalar(
        select(AIInvocation).where(
            AIInvocation.org_id == "org-arjun",
            AIInvocation.plan_id == result.plan.plan_id,
        )
    )
    assert invocation is not None
    assert invocation.status == "validation_failed"
    assert (invocation.input_tokens, invocation.output_tokens) == (12, 4)


async def test_plan_row_rolls_back_when_its_provider_invocation_cannot_persist(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    repository = SqlAlchemyPlanRepository(planner_session)
    loaded = await repository.load_plan_context(
        org_id="org-arjun",
        user_id="user-arjun",
        persona_id="neutral",
        reserved_session_id="session-atomic-provider",
        session_kind="interview",
    )
    fallback = (await InterviewPlanner().plan(loaded.request)).plan

    class ValidProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = fallback.model_dump(mode="json")
            payload.pop("traps")
            return payload

    class InvalidInvocationRepository:
        async def save_plan(self, record):
            assert record.invocation is not None
            invalid_invocation = replace(
                record.invocation,
                input_tokens=-1,
            )
            await repository.save_plan(replace(record, invocation=invalid_invocation))

    with pytest.raises(IntegrityError):
        await InterviewPlanner(ValidProvider(), InvalidInvocationRepository()).plan(loaded.request)

    plan_row = await planner_session.scalar(
        select(InterviewPlanRow).where(
            InterviewPlanRow.id == fallback.plan_id,
            InterviewPlanRow.org_id == "org-arjun",
        )
    )
    invocation = await planner_session.scalar(
        select(AIInvocation).where(
            AIInvocation.org_id == "org-arjun",
            AIInvocation.plan_id == fallback.plan_id,
        )
    )
    assert plan_row is None
    assert invocation is None


async def test_preference_update_is_tenant_scoped_and_preserves_unrelated_keys(
    planner_session: AsyncSession,
) -> None:
    await _seed_loader_contract(planner_session)
    repository = SqlAlchemyPlanRepository(planner_session)

    updated = await repository.update_preferences(
        org_id="org-arjun",
        user_id="user-arjun",
        preference=InterviewPreference(persona_id="neutral", realism_level="full_consulate"),
    )
    user = await planner_session.scalar(select(User).where(User.id == "user-arjun"))

    assert updated.realism_level == "full_consulate"
    assert user is not None
    assert user.preferences == {
        "persona_id": "neutral",
        "realism_level": "full_consulate",
        "dashboard_density": "compact",
    }
    with pytest.raises(LookupError):
        await repository.update_preferences(
            org_id="org-other",
            user_id="user-arjun",
            preference=InterviewPreference(persona_id="neutral", realism_level="clean"),
        )


async def test_fresh_authenticated_intake_finalizes_before_planner_can_create_a_plan(
    planner_session: AsyncSession,
    tmp_path,
) -> None:
    await _seed_loader_contract(planner_session)
    planner_session.add(Organization(id="org-fresh", name="Fresh", slug="fresh"))
    await planner_session.flush()
    planner_session.add(
        User(
            id="user-fresh",
            org_id="org-fresh",
            firebase_uid="firebase-fresh",
            email="fresh.test@visavoice.invalid",
            display_name="Fresh Applicant",
            preferences={"persona_id": "neutral", "realism_level": "standard"},
        )
    )
    await planner_session.commit()

    class UnusedExtractor:
        async def extract(self, document, *, document_type=None):
            raise AssertionError("the finalization flow must not invoke extraction")

    class UnusedDispatcher:
        async def enqueue(self, extraction_run_id: str) -> None:
            raise AssertionError("the finalization flow must not enqueue extraction")

    actor = CaseActor(org_id="org-fresh", user_id="user-fresh")
    identity = AuthenticatedIdentity(
        principal=AuthPrincipal(
            uid="firebase-fresh",
            email="fresh.test@visavoice.invalid",
            email_verified=True,
            display_name="Fresh Applicant",
            phone_number=None,
        ),
        user=IdentityRecord(
            user_id="user-fresh",
            org_id="org-fresh",
            firebase_uid="firebase-fresh",
            email="fresh.test@visavoice.invalid",
            display_name="Fresh Applicant",
            role="member",
        ),
    )
    intake_service = CaseIntakeService(
        repository=SqlAlchemyCaseIntakeRepository(planner_session),
        storage=LocalDocumentStorage(tmp_path),
        extractor=UnusedExtractor(),
        task_dispatcher=UnusedDispatcher(),
    )
    planner_service = PlannerApplicationService(
        repository=SqlAlchemyPlanRepository(planner_session),
        id_factory=lambda: "session-fresh",
    )
    app = FastAPI()
    app.include_router(
        create_case_intake_api_router(
            service_dependency=lambda: intake_service,
            actor_dependency=lambda: actor,
        )
    )
    app.include_router(
        create_planner_api_router(
            service_dependency=lambda: planner_service,
            identity_dependency=lambda: identity,
        )
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        fresh = await client.get("/api/case-files/current/review")
        blocked_plan = await client.post(
            "/api/interview-plans",
            json={
                "persona_id": "neutral",
                "realism_level": "standard",
                "session_kind": "interview",
            },
        )
        updated = await client.patch(
            "/api/case-files/current",
            json={
                "base_version": 0,
                "intake_step": 5,
                "updates": [
                    {
                        "field_key": "admission.university",
                        "value": "Middlebrook State University",
                        "source_context": "gap_fill",
                    },
                    {
                        "field_key": "admission.program_major",
                        "value": "MS Computer Science",
                        "source_context": "gap_fill",
                    },
                    {
                        "field_key": "finances.first_year_cost",
                        "value": "46000",
                        "currency": "USD",
                        "source_context": "gap_fill",
                    },
                    {
                        "field_key": "ties.post_study_plan",
                        "value": "Return to India for a health-tech engineering role.",
                        "source_context": "gap_fill",
                    },
                ],
            },
        )
        finalized = await client.post(
            "/api/case-files/current/finalize",
            json={"base_version": 1},
        )
        planned = await client.post(
            "/api/interview-plans",
            json={
                "persona_id": "neutral",
                "realism_level": "standard",
                "session_kind": "interview",
            },
        )

    assert fresh.status_code == 200
    assert fresh.json()["case_file"]["status"] == "draft"
    assert blocked_plan.status_code == 409
    assert blocked_plan.json()["detail"]["code"] == "case_file_not_ready"
    assert updated.status_code == 200
    assert updated.json()["status"] == "draft"
    assert finalized.status_code == 200
    assert finalized.json()["status"] == "ready"
    assert planned.status_code == 201, planned.text
    assert planned.json() == {
        "plan_id": planned.json()["plan_id"],
        "session_id": "session-fresh",
        "status": "ready",
    }

    case_row = await planner_session.scalar(
        select(CaseFile).where(
            CaseFile.org_id == "org-fresh",
            CaseFile.user_id == "user-fresh",
        )
    )
    plan_row = await planner_session.scalar(
        select(InterviewPlanRow).where(
            InterviewPlanRow.id == planned.json()["plan_id"],
            InterviewPlanRow.org_id == "org-fresh",
        )
    )
    assert case_row is not None and case_row.status == "ready"
    assert case_row.current_version == 1
    assert plan_row is not None
    assert (plan_row.case_file_id, plan_row.case_file_version) == (case_row.id, 1)
