from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.auth import AuthPrincipal
from backend.app.auth.admin import AdminAccessPolicy
from backend.app.auth.dependencies import get_admin_access_policy, get_authenticated_identity
from backend.app.auth.identity import AuthenticatedIdentity, IdentityRecord
from backend.app.corpus.admin_api import create_corpus_admin_router
from backend.app.corpus.repository import (
    CorpusCurationConflictError,
    CorpusEntityNotFoundError,
    SqlAlchemyCorpusAdminService,
)
from backend.app.corpus.schemas import (
    CorpusHeuristicPage,
    CorpusHeuristicResponse,
    CorpusOutcomePage,
    CorpusOutcomeResponse,
    CorpusPostPage,
    CorpusPostResponse,
    CorpusQuestionPage,
    CorpusQuestionResponse,
    CorpusSummaryResponse,
    CorpusTipPage,
    CorpusTipResponse,
    HeuristicEvidenceResponse,
    PipelineRunSummary,
    QuestionEvidenceResponse,
)
from backend.app.database import Base
from backend.app.models import (
    CorpusCurationEvent,
    CorpusHeuristic,
    CorpusQuestionArchetype,
    QuestionBankEntry,
)

NOW = datetime(2026, 7, 22, 12, 0, tzinfo=UTC)
_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()


def _identity(*, role: str = "superadmin") -> AuthenticatedIdentity:
    return AuthenticatedIdentity(
        principal=AuthPrincipal(
            uid="firebase-owner",
            email="owner@visavoice.invalid",
            email_verified=True,
            display_name="Owner",
            phone_number=None,
        ),
        user=IdentityRecord(
            user_id="admin-user",
            org_id="admin-org",
            firebase_uid="firebase-owner",
            email="owner@visavoice.invalid",
            display_name="Owner",
            role=role,
        ),
    )


def _question(*, active: bool = True) -> CorpusQuestionResponse:
    return CorpusQuestionResponse(
        id="question-1",
        visa_type="F1",
        version=2,
        canonical_question="Why this university?",
        topic="university_choice",
        phrasing_variants=["Why did you choose this university?"],
        frequency_count=41,
        source_post_count=37,
        weighted_frequency=35.25,
        position_distribution={"opener": 0.2, "mid": 0.8},
        followup_distribution={"What other universities did you apply to?": 0.4},
        era_distribution={"2024-2026": 29},
        active=active,
        question_bank_entry_id="corpus-v2-university-choice",
        question_bank_version=2,
        created_at=NOW,
        updated_at=NOW,
        evidence_count=1,
        evidence=[
            QuestionEvidenceResponse(
                id="raw-question-1",
                source_post_id="post-1",
                source_url="https://www.reddit.com/r/f1visa/comments/example",
                evidence_quote="Why did you choose this university?",
                post_date=date(2026, 6, 5),
                consulate="Delhi",
                typical_position="mid",
            )
        ],
    )


def _heuristic(
    *,
    tier: str = "medium",
    killed: bool = False,
    kill_reason: str | None = None,
) -> CorpusHeuristicResponse:
    return CorpusHeuristicResponse(
        id="heuristic-1",
        claim="Vague funding answers lower approval odds.",
        direction="lowers",
        topic="funding",
        profile_conditions={"funding_type": "loan"},
        trigger_pattern={"answer_contains": ["not sure"]},
        corroboration_count=9,
        source_post_count=8,
        direction_consistency=0.95,
        source_kind_counts={"ama_expert": 1, "commenter_diagnosis": 8},
        era_distribution={"2024-2026": 7, "2020-2023": 2},
        automated_confidence_tier="medium",
        manual_tier_override=tier,
        confidence_tier=tier,
        killed=killed,
        kill_reason=kill_reason,
        curated_by_user_id="admin-user",
        curated_at=NOW,
        created_at=NOW,
        updated_at=NOW,
        evidence_count=1,
        evidence=[
            HeuristicEvidenceResponse(
                id="evidence-1",
                source_post_id="post-1",
                source_url="https://www.reddit.com/r/f1visa/comments/example",
                source_kind="ama_expert",
                evidence_quotes=["The officer kept asking who would pay."],
                post_outcome="refused_214b",
                post_date=date(2026, 6, 5),
                direction="lowers",
                topic="funding",
                profile_conditions={"funding_type": "loan"},
                trigger_pattern={"answer_contains": ["not sure"]},
            )
        ],
    )


def _post(
    *,
    top_comments: list[dict[str, object]] | None = None,
    source_metadata: dict[str, object] | None = None,
) -> CorpusPostResponse:
    return CorpusPostResponse(
        id="post-1",
        source_platform="reddit",
        source_id="abc123",
        source_url="https://www.reddit.com/r/f1visa/comments/example",
        subreddit="f1visa",
        title="F1 interview experience",
        sanitized_text="The officer asked about funding.",
        top_comments=top_comments or [{"body": "Keep answers specific."}],
        post_type="interview_experience",
        relevance_score=0.95,
        score=12,
        comment_count=4,
        source_created_at=NOW,
        harvest_date=date(2026, 7, 21),
        last_harvested_at=NOW,
        pii_scrub_version="regex-v1",
        source_metadata=source_metadata or {"matched_signals": ["dialogue_transcript"]},
        extraction_status="succeeded",
        extraction_attempts=1,
        extracted_at=NOW,
    )


class FakeCorpusAdminService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.missing_entity: str | None = None
        self.conflict_action: str | None = None

    async def get_summary(self) -> CorpusSummaryResponse:
        self.calls.append(("summary", {}))
        return CorpusSummaryResponse(
            post_count=1200,
            extracted_post_count=1100,
            raw_question_count=3500,
            question_count=96,
            active_question_count=91,
            heuristic_count=42,
            active_heuristic_count=39,
            medium_high_heuristic_count=27,
            killed_heuristic_count=3,
            tip_count=280,
            outcome_count=870,
            latest_pipeline_run=PipelineRunSummary(
                id="run-1",
                run_kind="refresh",
                status="complete",
                counters={"posts": 1200},
                cost_microusd=120_000,
                started_at=NOW,
                completed_at=NOW,
            ),
        )

    async def list_posts(self, **kwargs) -> CorpusPostPage:
        self.calls.append(("posts", kwargs))
        return CorpusPostPage(
            items=[_post()],
            total=1,
            page=kwargs["page"],
            page_size=kwargs["page_size"],
        )

    async def list_questions(self, **kwargs) -> CorpusQuestionPage:
        self.calls.append(("questions", kwargs))
        return CorpusQuestionPage(
            items=[_question()],
            total=1,
            page=kwargs["page"],
            page_size=kwargs["page_size"],
        )

    async def set_question_active(
        self,
        question_id: str,
        *,
        active: bool,
        actor_user_id: str,
    ) -> CorpusQuestionResponse:
        self.calls.append(
            (
                "question_active",
                {
                    "question_id": question_id,
                    "active": active,
                    "actor_user_id": actor_user_id,
                },
            )
        )
        if self.missing_entity == "question":
            raise CorpusEntityNotFoundError("question", question_id)
        if self.conflict_action == "question_active":
            raise CorpusCurationConflictError("Question is already inactive.")
        return _question(active=active)

    async def list_heuristics(self, **kwargs) -> CorpusHeuristicPage:
        self.calls.append(("heuristics", kwargs))
        return CorpusHeuristicPage(
            items=[_heuristic()],
            total=1,
            page=kwargs["page"],
            page_size=kwargs["page_size"],
        )

    async def set_heuristic_tier(
        self,
        heuristic_id: str,
        *,
        confidence_tier: str,
        actor_user_id: str,
    ) -> CorpusHeuristicResponse:
        self.calls.append(
            (
                "heuristic_tier",
                {
                    "heuristic_id": heuristic_id,
                    "confidence_tier": confidence_tier,
                    "actor_user_id": actor_user_id,
                },
            )
        )
        if self.missing_entity == "heuristic":
            raise CorpusEntityNotFoundError("heuristic", heuristic_id)
        if self.conflict_action == "heuristic_tier":
            raise CorpusCurationConflictError("Heuristic already has the high manual tier.")
        return _heuristic(tier=confidence_tier)

    async def set_heuristic_killed(
        self,
        heuristic_id: str,
        *,
        killed: bool,
        reason: str,
        actor_user_id: str,
    ) -> CorpusHeuristicResponse:
        self.calls.append(
            (
                "heuristic_killed",
                {
                    "heuristic_id": heuristic_id,
                    "killed": killed,
                    "reason": reason,
                    "actor_user_id": actor_user_id,
                },
            )
        )
        if self.conflict_action == "heuristic_killed":
            raise CorpusCurationConflictError("Heuristic is already killed.")
        return _heuristic(
            killed=killed,
            kill_reason=reason if killed else None,
        )

    async def list_tips(self, **kwargs) -> CorpusTipPage:
        self.calls.append(("tips", kwargs))
        return CorpusTipPage(
            items=[
                CorpusTipResponse(
                    id="tip-1",
                    source_post_id="post-1",
                    source_url="https://www.reddit.com/r/f1visa/comments/example",
                    advice="Answer funding questions with exact figures.",
                    topic="funding",
                    applies_to_profile={"funding_type": "loan"},
                    quality_signals={"score": 12},
                    evidence_quotes=["Know the exact sanctioned amount."],
                    post_date=date(2026, 6, 5),
                    created_at=NOW,
                )
            ],
            total=1,
            page=kwargs["page"],
            page_size=kwargs["page_size"],
        )

    async def list_outcomes(self, **kwargs) -> CorpusOutcomePage:
        self.calls.append(("outcomes", kwargs))
        return CorpusOutcomePage(
            items=[
                CorpusOutcomeResponse(
                    id="outcome-1",
                    source_post_id="post-1",
                    source_url="https://www.reddit.com/r/f1visa/comments/example",
                    evidence_quote="The officer said my visa was approved.",
                    profile_sketch={"degree_level": "masters"},
                    consulate="Delhi",
                    interview_month=date(2026, 6, 1),
                    outcome="approved",
                    refusal_reason_stated=None,
                    security_questions_present=True,
                    duration_hint="2 minutes",
                    post_date=date(2026, 6, 5),
                    created_at=NOW,
                )
            ],
            total=1,
            page=kwargs["page"],
            page_size=kwargs["page_size"],
        )


def _app(service: FakeCorpusAdminService) -> FastAPI:
    app = FastAPI()
    app.include_router(
        create_corpus_admin_router(
            service_dependency=lambda: service,
            identity_dependency=_identity,
        )
    )
    return app


def test_all_read_routes_are_paginated_filtered_and_provenance_complete() -> None:
    service = FakeCorpusAdminService()
    app = _app(service)

    with TestClient(app) as client:
        summary = client.get("/api/admin/corpus/summary")
        posts = client.get(
            "/api/admin/corpus/posts",
            params={
                "page": 2,
                "page_size": 10,
                "q": "funding",
                "post_type": "interview_experience",
                "subreddit": "f1visa",
                "extraction_status": "succeeded",
                "source_platform": "reddit",
                "created_from": "2026-01-01",
                "created_to": "2026-07-22",
            },
        )
        questions = client.get(
            "/api/admin/corpus/questions",
            params={"topic": "university_choice", "active": "true"},
        )
        heuristics = client.get(
            "/api/admin/corpus/heuristics",
            params={
                "confidence_tier": "medium",
                "direction": "lowers",
                "killed": "false",
                "evidence_limit": 7,
            },
        )
        tips = client.get(
            "/api/admin/corpus/tips",
            params={"q": "exact", "topic": "funding"},
        )
        outcomes = client.get(
            "/api/admin/corpus/outcomes",
            params={
                "outcome": "approved",
                "consulate": "Delhi",
                "security_questions_present": "true",
            },
        )

    assert summary.status_code == 200
    assert summary.json()["medium_high_heuristic_count"] == 27
    assert posts.status_code == 200
    assert posts.json()["items"][0]["source_url"].startswith("https://www.reddit.com/")
    assert questions.status_code == 200
    assert questions.json()["items"][0]["evidence"][0]["source_url"].startswith(
        "https://www.reddit.com/"
    )
    assert heuristics.status_code == 200
    assert heuristics.json()["items"][0]["evidence"][0]["source_kind"] == "ama_expert"
    assert tips.status_code == 200
    assert tips.json()["items"][0]["evidence_quotes"]
    assert outcomes.status_code == 200
    assert outcomes.json()["items"][0]["evidence_quote"]

    calls = dict(service.calls)
    assert calls["posts"] == {
        "page": 2,
        "page_size": 10,
        "q": "funding",
        "post_type": "interview_experience",
        "subreddit": "f1visa",
        "extraction_status": "succeeded",
        "source_platform": "reddit",
        "created_from": date(2026, 1, 1),
        "created_to": date(2026, 7, 22),
    }
    assert calls["questions"]["active"] is True
    assert calls["heuristics"]["evidence_limit"] == 7
    assert calls["outcomes"]["security_questions_present"] is True


def test_curation_routes_pass_the_superadmin_actor_and_support_revive() -> None:
    service = FakeCorpusAdminService()
    app = _app(service)

    with TestClient(app) as client:
        tier = client.patch(
            "/api/admin/corpus/heuristics/heuristic-1",
            json={"confidence_tier": "high"},
        )
        killed = client.post(
            "/api/admin/corpus/heuristics/heuristic-1/kill",
            json={"killed": True, "reason": "Contradicted by expert evidence."},
        )
        revived = client.post(
            "/api/admin/corpus/heuristics/heuristic-1/kill",
            json={"killed": False, "reason": "New officer evidence resolved the concern."},
        )
        question = client.patch(
            "/api/admin/corpus/questions/question-1",
            json={"active": False},
        )

    assert tier.status_code == 200
    assert tier.json()["confidence_tier"] == "high"
    assert killed.status_code == 200
    assert killed.json()["killed"] is True
    assert revived.status_code == 200
    assert revived.json()["killed"] is False
    assert question.status_code == 200
    assert question.json()["active"] is False
    assert service.calls == [
        (
            "heuristic_tier",
            {
                "heuristic_id": "heuristic-1",
                "confidence_tier": "high",
                "actor_user_id": "admin-user",
            },
        ),
        (
            "heuristic_killed",
            {
                "heuristic_id": "heuristic-1",
                "killed": True,
                "reason": "Contradicted by expert evidence.",
                "actor_user_id": "admin-user",
            },
        ),
        (
            "heuristic_killed",
            {
                "heuristic_id": "heuristic-1",
                "killed": False,
                "reason": "New officer evidence resolved the concern.",
                "actor_user_id": "admin-user",
            },
        ),
        (
            "question_active",
            {
                "question_id": "question-1",
                "active": False,
                "actor_user_id": "admin-user",
            },
        ),
    ]


def test_default_dependency_denies_an_allowlisted_non_superadmin() -> None:
    service = FakeCorpusAdminService()
    app = FastAPI()
    app.include_router(create_corpus_admin_router(service_dependency=lambda: service))
    app.dependency_overrides[get_authenticated_identity] = lambda: _identity(role="member")
    app.dependency_overrides[get_admin_access_policy] = lambda: AdminAccessPolicy.from_csv(
        "owner@visavoice.invalid"
    )

    with TestClient(app) as client:
        response = client.get("/api/admin/corpus/summary")

    assert response.status_code == 403
    assert response.json() == {"detail": "Superadmin access is required."}
    assert service.calls == []


def test_mutation_schemas_are_strict_and_require_a_real_kill_reason() -> None:
    service = FakeCorpusAdminService()
    app = _app(service)

    with TestClient(app) as client:
        invalid_tier = client.patch(
            "/api/admin/corpus/heuristics/heuristic-1",
            json={"confidence_tier": "urgent"},
        )
        short_reason = client.post(
            "/api/admin/corpus/heuristics/heuristic-1/kill",
            json={"killed": True, "reason": "no"},
        )
        extra_question_field = client.patch(
            "/api/admin/corpus/questions/question-1",
            json={"active": False, "reason": "not part of this contract"},
        )

    assert invalid_tier.status_code == 422
    assert short_reason.status_code == 422
    assert extra_question_field.status_code == 422
    assert service.calls == []


def test_post_schema_rejects_nested_reddit_identity_metadata() -> None:
    with pytest.raises(ValidationError, match="identity metadata"):
        _post(top_comments=[{"author_fullname": "t2_private", "body": "Unsafe."}])
    with pytest.raises(ValidationError, match="identity metadata"):
        _post(source_metadata={"harvest": {"username": "private"}})


def test_known_curation_errors_return_safe_structured_details() -> None:
    missing = FakeCorpusAdminService()
    missing.missing_entity = "heuristic"
    conflict = FakeCorpusAdminService()
    conflict.conflict_action = "question_active"

    with TestClient(_app(missing)) as client:
        not_found = client.patch(
            "/api/admin/corpus/heuristics/missing",
            json={"confidence_tier": "high"},
        )
    with TestClient(_app(conflict)) as client:
        no_change = client.patch(
            "/api/admin/corpus/questions/question-1",
            json={"active": False},
        )

    assert not_found.status_code == 404
    assert not_found.json() == {
        "detail": {
            "code": "corpus_heuristic_not_found",
            "message": "Corpus heuristic not found.",
            "retryable": False,
        }
    }
    assert no_change.status_code == 409
    assert no_change.json() == {
        "detail": {
            "code": "corpus_curation_conflict",
            "message": "Question is already inactive.",
            "retryable": False,
        }
    }


@pytest.fixture
async def corpus_admin_session() -> AsyncIterator[AsyncSession]:
    if not _DATABASE_URL:
        pytest.skip("set PLANNER_TEST_DATABASE_URL to run isolated corpus admin tests")
    schema = f"corpus_admin_test_{uuid.uuid4().hex}"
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


async def test_question_curation_syncs_the_linked_runtime_bank_and_audits_atomically(
    corpus_admin_session: AsyncSession,
) -> None:
    corpus_admin_session.add_all(
        [
            QuestionBankEntry(
                id="bank-question-1",
                version=version,
                visa_type="F1",
                category="funding",
                question_text="Who is funding your studies?",
                intent="Verify the funding source.",
                follow_up_chains={},
                trigger_conditions={},
                red_flag_mappings={},
                difficulty=3,
                active=True,
                source_notes=f"Corpus v{version} test fixture.",
            )
            for version in (1, 2)
        ]
    )
    await corpus_admin_session.flush()
    corpus_admin_session.add(
        CorpusQuestionArchetype(
            id="question-1",
            canonical_question="Who is funding your studies?",
            topic="funding",
            question_bank_entry_id="bank-question-1",
            question_bank_version=2,
            active=True,
        )
    )
    await corpus_admin_session.commit()

    response = await SqlAlchemyCorpusAdminService(corpus_admin_session).set_question_active(
        "question-1",
        active=False,
        actor_user_id="admin-user",
    )

    archetype = await corpus_admin_session.scalar(
        select(CorpusQuestionArchetype).where(CorpusQuestionArchetype.id == "question-1")
    )
    bank_entries = (
        await corpus_admin_session.scalars(
            select(QuestionBankEntry).where(
                QuestionBankEntry.id == "bank-question-1",
            )
        )
    ).all()
    event = await corpus_admin_session.scalar(
        select(CorpusCurationEvent).where(
            CorpusCurationEvent.entity_type == "question_archetype",
            CorpusCurationEvent.entity_id == "question-1",
        )
    )

    assert response.active is False
    assert response.evidence_count == 0
    assert archetype is not None and archetype.active is False
    assert len(bank_entries) == 2
    assert all(entry.active is False for entry in bank_entries)
    assert event is not None
    assert event.action == "deactivated"
    assert event.before_json["question_bank_active"] is True
    assert event.after_json["question_bank_active"] is False
    assert event.before_json["question_bank_versions"] == {"1": True, "2": True}
    assert event.after_json["question_bank_versions"] == {"1": False, "2": False}

    activated = await SqlAlchemyCorpusAdminService(corpus_admin_session).set_question_active(
        "question-1",
        active=True,
        actor_user_id="admin-user",
    )
    reactivated_entries = (
        await corpus_admin_session.scalars(
            select(QuestionBankEntry)
            .where(QuestionBankEntry.id == "bank-question-1")
            .order_by(QuestionBankEntry.version)
        )
    ).all()
    activated_event = await corpus_admin_session.scalar(
        select(CorpusCurationEvent).where(
            CorpusCurationEvent.entity_type == "question_archetype",
            CorpusCurationEvent.entity_id == "question-1",
            CorpusCurationEvent.action == "activated",
        )
    )

    assert activated.active is True
    assert [(entry.version, entry.active) for entry in reactivated_entries] == [
        (1, False),
        (2, True),
    ]
    assert activated_event is not None
    assert activated_event.after_json["question_bank_versions"] == {
        "1": False,
        "2": True,
    }


async def test_heuristic_curation_persists_tier_kill_and_revive_audit_rows(
    corpus_admin_session: AsyncSession,
) -> None:
    corpus_admin_session.add(
        CorpusHeuristic(
            id="heuristic-1",
            claim="Vague funding answers lower approval odds.",
            direction="lowers",
            topic="funding",
            profile_conditions={"funding_type": "loan"},
            trigger_pattern={"answer_contains": ["not sure"]},
            corroboration_count=4,
            source_post_count=4,
            direction_consistency=Decimal("1.0000"),
            source_kind_counts={"ama_expert": 1, "commenter_diagnosis": 3},
            era_distribution={"2024-2026": 4},
            automated_confidence_tier="medium",
            confidence_tier="medium",
        )
    )
    await corpus_admin_session.commit()
    service = SqlAlchemyCorpusAdminService(corpus_admin_session)

    await service.set_heuristic_tier(
        "heuristic-1",
        confidence_tier="high",
        actor_user_id="admin-user",
    )
    await service.set_heuristic_killed(
        "heuristic-1",
        killed=True,
        reason="Contradicted by stronger evidence.",
        actor_user_id="admin-user",
    )
    revived = await service.set_heuristic_killed(
        "heuristic-1",
        killed=False,
        reason="New officer evidence resolved the contradiction.",
        actor_user_id="admin-user",
    )

    events = (
        await corpus_admin_session.scalars(
            select(CorpusCurationEvent).where(
                CorpusCurationEvent.entity_type == "heuristic",
                CorpusCurationEvent.entity_id == "heuristic-1",
            )
        )
    ).all()
    by_action = {event.action: event for event in events}
    assert revived.confidence_tier == "high"
    assert revived.killed is False
    assert revived.kill_reason is None
    assert set(by_action) == {"tier_changed", "killed", "revived"}
    assert by_action["tier_changed"].after_json["manual_tier_override"] == "high"
    assert by_action["killed"].after_json["curation_reason"] == (
        "Contradicted by stronger evidence."
    )
    assert by_action["revived"].after_json["curation_reason"] == (
        "New officer evidence resolved the contradiction."
    )

    with pytest.raises(CorpusCurationConflictError, match="already active"):
        await service.set_heuristic_killed(
            "heuristic-1",
            killed=False,
            reason="Duplicate revive must not create another event.",
            actor_user_id="admin-user",
        )
    event_count = await corpus_admin_session.scalar(
        select(func.count(CorpusCurationEvent.id)).where(
            CorpusCurationEvent.entity_type == "heuristic",
            CorpusCurationEvent.entity_id == "heuristic-1",
        )
    )
    assert event_count == 3
