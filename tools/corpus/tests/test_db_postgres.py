from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from tools.corpus.aggregation import (
    AggregationConfig,
    aggregate_corpus,
    aggregate_heuristics,
    aggregate_questions,
)
from tools.corpus.db import _AGGREGATE_REPLACEMENT_LOCK_ID, CorpusRepository
from tools.corpus.filtering import PII_SCRUB_VERSION, normalized_content_sha256

from backend.app.database import Base
from backend.app.models import (
    AIInvocation,
    CorpusCurationEvent,
    CorpusEraMetric,
    CorpusExtractionRun,
    CorpusHeuristic,
    CorpusHeuristicEvidence,
    CorpusOutcome,
    CorpusPipelineRun,
    CorpusPost,
    CorpusQuestion,
    CorpusQuestionArchetype,
    CorpusTip,
    ModelRegistryEntry,
    Organization,
    PromptRegistryEntry,
    QuestionBankEntry,
)

_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set PLANNER_TEST_DATABASE_URL to run isolated PostgreSQL corpus tests",
)


@pytest_asyncio.fixture
async def corpus_session() -> AsyncIterator[AsyncSession]:
    schema = f"corpus_test_{uuid.uuid4().hex}"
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


def _question_aggregate(archetype_id: str, *, active: bool) -> dict[str, object]:
    if archetype_id == "cqa-activated":
        canonical_question = "Why this program?"
        topic = "program_choice"
    else:
        canonical_question = "Why this university?"
        topic = "university_choice"
    return {
        "id": archetype_id,
        "visa_type": "F1",
        "version": 2,
        "canonical_question": canonical_question,
        "topic": topic,
        "phrasing_variants": [canonical_question],
        "frequency_count": 12,
        "source_post_count": 10,
        "weighted_frequency": 9.5,
        "position_distribution": {},
        "followup_distribution": {},
        "era_distribution": {},
        "active": active,
    }


def _question_projection(
    archetype_id: str,
    *,
    question_text: str,
    active: bool,
) -> dict[str, object]:
    return {
        "id": archetype_id,
        "corpus_archetype_id": archetype_id,
        "visa_type": "F1",
        "category": "university_choice",
        "question_text": question_text,
        "intent": "Assess the applicant's choice.",
        "follow_up_chains": [{"when": "answer_is_vague", "question": "Why not another option?"}],
        "trigger_conditions": {"all": [], "any": [], "archetypes": ["all_applicants"]},
        "red_flag_mappings": {},
        "difficulty": 2,
        "active": active,
        "source_notes": '{"schema_version":2}',
    }


def _heuristic_aggregate(
    heuristic_id: str, *, confidence_tier: str = "medium"
) -> dict[str, object]:
    return {
        "id": heuristic_id,
        "claim": "A vague funding answer lowers approval odds.",
        "direction": "lowers",
        "topic": "funding",
        "profile_conditions": {"funding_type": "loan"},
        "trigger_pattern": {"pattern": "vague funding source"},
        "corroboration_count": 2,
        "source_post_count": 2,
        "direction_consistency": 1,
        "source_kind_counts": {"commenter_diagnosis": 2},
        "era_distribution": {},
        "automated_confidence_tier": confidence_tier,
        "confidence_tier": confidence_tier,
        "manual_tier_override": None,
        "killed": False,
    }


def _post_record(post: CorpusPost, *, content_sha256: str | None = None) -> dict[str, object]:
    return {
        "source_platform": post.source_platform,
        "source_id": post.source_id,
        "source_url": post.source_url,
        "subreddit": post.subreddit,
        "title": post.title,
        "sanitized_text": post.sanitized_text,
        "top_comments": post.top_comments,
        "post_type": post.post_type,
        "relevance_score": post.relevance_score,
        "score": post.score,
        "comment_count": post.comment_count,
        "source_created_at": post.source_created_at,
        "harvest_date": date(2026, 7, 22),
        "content_sha256": content_sha256 or post.content_sha256,
        "pii_scrub_version": post.pii_scrub_version,
        "source_metadata": {"filter_classification": {"post_type": post.post_type}},
        "extraction_status": "pending",
    }


def _receipt_result(
    *,
    question: str,
    claim: str,
    question_quote: str = "VO: Why did you choose this university?",
    heuristic_quote: str = "The officer focused on my vague funding answer.",
) -> dict[str, object]:
    return {
        "questions": [
            {
                "canonical_question": question,
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "evidence_quote": question_quote,
            }
        ],
        "heuristics": [
            {
                "claim": claim,
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": {"funding_type": "loan"},
                "trigger_pattern": {"pattern": "vague funding source"},
                "source_kind": "commenter_diagnosis",
                "evidence_quotes": [heuristic_quote],
            }
        ],
        "tips": [],
        "outcomes": [],
    }


def _colliding_receipt_result(label: str) -> dict[str, object]:
    question_quote = "VO: Explain your choice."
    heuristic_quote = "The officer challenged the explanation."
    return {
        "questions": [
            {
                "canonical_question": f"Why this university {label}?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "evidence_quote": question_quote,
            },
            {
                "canonical_question": f"Why this program {label}?",
                "phrasing_variants": [],
                "topic": "program_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "evidence_quote": question_quote,
            },
        ],
        "heuristics": [
            {
                "claim": f"A vague funding explanation {label} lowers approval odds.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": {"funding_type": "loan"},
                "trigger_pattern": {"pattern": "vague funding source"},
                "source_kind": "commenter_diagnosis",
                "evidence_quotes": [heuristic_quote],
            },
            {
                "claim": f"A vague interview explanation {label} lowers approval odds.",
                "direction": "lowers",
                "topic": "presentation",
                "profile_conditions": {},
                "trigger_pattern": {"pattern": "vague interview explanation"},
                "source_kind": "commenter_diagnosis",
                "evidence_quotes": [heuristic_quote],
            },
        ],
        "tips": [],
        "outcomes": [],
    }


async def _seed_assignment_history_case(
    corpus_session: AsyncSession,
    *,
    suffix: str,
) -> tuple[CorpusRepository, CorpusPipelineRun, CorpusPost, str, str]:
    pipeline = CorpusPipelineRun(id=f"run-history-{suffix}", status="running")
    post = CorpusPost(
        id=f"cp-history-{suffix}",
        source_platform="reddit",
        source_id=f"history-{suffix}",
        source_url=f"https://www.reddit.com/r/f1visa/comments/history-{suffix}/example/",
        subreddit="f1visa",
        title="F1 interview experience",
        sanitized_text="The officer asked about university choice and funding.",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=5,
        comment_count=0,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        harvest_date=date(2026, 7, 21),
        content_sha256="a" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={},
        extraction_status="pending",
    )
    corpus_session.add_all([pipeline, post])
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-old",
        prompt_version="prompt-old",
        input_sha256="1" * 64,
    )
    assert run is not None
    await repository.persist_extraction(
        extraction_run_id=run.id,
        invocation_org_id="unused",
        result=_receipt_result(
            question="Why did you choose this university?",
            claim="A vague funding answer lowers approval odds.",
        ),
        attempts=[],
    )
    questions = await repository.extracted_questions()
    heuristics = await repository.extracted_heuristics()
    aggregated = aggregate_corpus(
        questions=questions,
        heuristics=heuristics,
        outcomes=[],
        pipeline_run_id=pipeline.id,
        config=AggregationConfig(minimum_question_archetypes=0),
    )
    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=aggregated["question_archetypes"],
        heuristic_aggregates=aggregated["heuristic_aggregates"],
        era_metrics=aggregated["era_metrics"],
        question_assignments=aggregated["question_assignments"],
        heuristic_assignments=aggregated["heuristic_assignments"],
    )
    return (
        repository,
        pipeline,
        post,
        str(aggregated["question_archetypes"][0]["id"]),
        str(aggregated["heuristic_aggregates"][0]["id"]),
    )


@pytest.mark.asyncio
async def test_refresh_preserves_question_curation_and_bank_activation(
    corpus_session: AsyncSession,
) -> None:
    corpus_session.add_all(
        [
            CorpusPipelineRun(id="run-1", status="running"),
            CorpusQuestionArchetype(
                id="cqa-test",
                canonical_question="Why this university?",
                topic="university_choice",
                active=False,
            ),
            CorpusQuestionArchetype(
                id="cqa-activated",
                canonical_question="Why this program?",
                topic="program_choice",
                active=True,
            ),
            CorpusQuestionArchetype(
                id="cqa-stale-curated",
                canonical_question="What changed since your refusal?",
                topic="prior_refusal",
                active=True,
            ),
            CorpusQuestionArchetype(
                id="cqa-stale-auto",
                canonical_question="What is your GRE score?",
                topic="academics",
                active=True,
            ),
            CorpusCurationEvent(
                entity_type="question_archetype",
                entity_id="cqa-test",
                action="deactivated",
                actor_user_id="admin-1",
                before_json={"active": True},
                after_json={"active": False},
            ),
            CorpusCurationEvent(
                entity_type="question_archetype",
                entity_id="cqa-activated",
                action="activated",
                actor_user_id="admin-1",
                before_json={"active": False},
                after_json={"active": True},
            ),
            CorpusCurationEvent(
                entity_type="question_archetype",
                entity_id="cqa-stale-curated",
                action="activated",
                actor_user_id="admin-1",
                before_json={"active": False},
                after_json={"active": True},
            ),
        ]
    )
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    assert (
        await repository.load_question_bank_v2(
            [
                _question_projection(
                    "cqa-stale-curated",
                    question_text="What changed since your refusal?",
                    active=True,
                ),
                _question_projection(
                    "cqa-stale-auto",
                    question_text="What is your GRE score?",
                    active=True,
                ),
            ]
        )
        == 2
    )
    aggregate = aggregate_questions(
        [
            {
                "id": "question-existing",
                "source_post_id": "post-existing",
                "canonical_question": "Why did you choose this university?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-06-01",
            },
            {
                "id": "question-new",
                "source_post_id": "post-new",
                "canonical_question": "Why did you choose this university program?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-07-01",
            },
        ],
        config=AggregationConfig(minimum_question_archetypes=0),
        prior_assignments={"question-existing": "cqa-test"},
    )[0]
    assert aggregate["id"] == "cqa-test"
    activated_aggregate = _question_aggregate("cqa-activated", active=False)
    await repository.replace_aggregates(
        pipeline_run_id="run-1",
        question_archetypes=[aggregate, activated_aggregate],
        heuristic_aggregates=[],
        era_metrics=[],
        question_assignments={},
        heuristic_assignments={},
    )
    archetype = await corpus_session.get(CorpusQuestionArchetype, "cqa-test")
    assert archetype is not None
    assert archetype.active is False
    manually_activated = await corpus_session.get(CorpusQuestionArchetype, "cqa-activated")
    assert manually_activated is not None
    assert manually_activated.active is True
    stale_curated = await corpus_session.get(CorpusQuestionArchetype, "cqa-stale-curated")
    assert stale_curated is not None
    assert stale_curated.active is False
    stale_auto = await corpus_session.get(CorpusQuestionArchetype, "cqa-stale-auto")
    assert stale_auto is not None
    assert stale_auto.active is False
    stale_curated_entry = await corpus_session.get(QuestionBankEntry, ("cqa-stale-curated", 2))
    stale_auto_entry = await corpus_session.get(QuestionBankEntry, ("cqa-stale-auto", 2))
    assert stale_curated_entry is not None
    assert stale_curated_entry.active is False
    assert stale_auto_entry is not None
    assert stale_auto_entry.active is False

    projection = _question_projection(
        "cqa-test",
        question_text="Why this university?",
        active=True,
    )
    assert await repository.load_question_bank_v2([projection]) == 1
    entries = list(
        (
            await corpus_session.scalars(
                select(QuestionBankEntry)
                .where(QuestionBankEntry.id == "cqa-test")
                .order_by(QuestionBankEntry.version)
            )
        ).all()
    )
    assert len(entries) == 1
    assert entries[0].active is False

    activated_projection = _question_projection(
        "cqa-activated",
        question_text="Why this program?",
        active=False,
    )
    assert await repository.load_question_bank_v2([activated_projection]) == 1
    activated_entry = await corpus_session.get(QuestionBankEntry, ("cqa-activated", 2))
    assert activated_entry is not None
    assert activated_entry.active is True

    assert await repository.load_question_bank_v2([activated_projection]) == 0

    projection["source_notes"] = '{"schema_version":2,"refresh":2}'
    assert await repository.load_question_bank_v2([projection]) == 1
    entries = list(
        (
            await corpus_session.scalars(
                select(QuestionBankEntry)
                .where(QuestionBankEntry.id == "cqa-test")
                .order_by(QuestionBankEntry.version)
            )
        ).all()
    )
    assert [entry.active for entry in entries] == [False, False]

    await repository.replace_aggregates(
        pipeline_run_id="run-1",
        question_archetypes=[
            _question_aggregate("cqa-stale-curated", active=True),
            _question_aggregate("cqa-stale-auto", active=True),
        ],
        heuristic_aggregates=[],
        era_metrics=[],
        question_assignments={},
        heuristic_assignments={},
    )
    await corpus_session.refresh(stale_curated)
    await corpus_session.refresh(stale_auto)
    assert stale_curated.active is True
    assert stale_auto.active is True


@pytest.mark.asyncio
async def test_aggregate_and_question_bank_load_can_roll_back_as_one_transaction(
    corpus_session: AsyncSession,
) -> None:
    corpus_session.add(CorpusPipelineRun(id="run-atomic-load", status="running"))
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)

    await repository.replace_aggregates(
        pipeline_run_id="run-atomic-load",
        question_archetypes=[_question_aggregate("cqa-atomic", active=True)],
        heuristic_aggregates=[],
        era_metrics=[],
        question_assignments={},
        heuristic_assignments={},
        commit=False,
    )
    with pytest.raises(KeyError):
        await repository.load_question_bank_v2(
            [{"id": "cqa-atomic", "corpus_archetype_id": "cqa-atomic"}],
            commit=False,
        )
    await corpus_session.rollback()

    archetype_count = await corpus_session.scalar(
        select(func.count())
        .select_from(CorpusQuestionArchetype)
        .where(CorpusQuestionArchetype.id == "cqa-atomic")
    )
    bank_count = await corpus_session.scalar(
        select(func.count())
        .select_from(QuestionBankEntry)
        .where(QuestionBankEntry.id == "cqa-atomic")
    )
    assert archetype_count == 0
    assert bank_count == 0


@pytest.mark.asyncio
async def test_refresh_preserves_heuristic_manual_tier_and_kill_state_idempotently(
    corpus_session: AsyncSession,
) -> None:
    curated_at = datetime(2026, 7, 20, tzinfo=UTC)
    corpus_session.add_all(
        [
            CorpusPipelineRun(id="run-heuristic", status="running"),
            CorpusHeuristic(
                id="ch-curated",
                claim="A vague funding answer lowers approval odds.",
                direction="lowers",
                topic="funding",
                profile_conditions={"funding_type": "loan"},
                trigger_pattern={"pattern": "vague funding source"},
                corroboration_count=2,
                source_post_count=2,
                direction_consistency=Decimal("1"),
                source_kind_counts={"commenter_diagnosis": 2},
                era_distribution={},
                automated_confidence_tier="medium",
                manual_tier_override="high",
                confidence_tier="high",
                killed=True,
                kill_reason="Owner found contrary officer evidence.",
                curated_by_user_id="admin-1",
                curated_at=curated_at,
            ),
            CorpusHeuristic(
                id="ch-stale-auto",
                claim="An obsolete aggregate must not keep driving behavior.",
                direction="lowers",
                topic="other",
                profile_conditions={},
                trigger_pattern={"pattern": "obsolete"},
                corroboration_count=3,
                source_post_count=3,
                direction_consistency=Decimal("1"),
                source_kind_counts={"commenter_diagnosis": 3},
                era_distribution={},
                automated_confidence_tier="medium",
                manual_tier_override=None,
                confidence_tier="medium",
                killed=False,
            ),
            CorpusCurationEvent(
                entity_type="heuristic",
                entity_id="ch-curated",
                action="tier_changed",
                actor_user_id="admin-1",
                before_json={"manual_tier_override": None},
                after_json={"manual_tier_override": "high"},
            ),
            CorpusCurationEvent(
                entity_type="heuristic",
                entity_id="ch-curated",
                action="killed",
                actor_user_id="admin-1",
                before_json={"killed": False},
                after_json={"killed": True},
            ),
        ]
    )
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    aggregate = aggregate_heuristics(
        [
            {
                "id": "heuristic-existing",
                "source_post_id": "post-existing",
                "claim": "A vague funding answer lowers approval odds.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": {"funding_type": "loan"},
                "trigger_pattern": {"pattern": "vague funding source"},
                "source_kind": "commenter_diagnosis",
                "post_date": "2026-06-01",
            },
            {
                "id": "heuristic-new",
                "source_post_id": "post-new",
                "claim": "Unclear funding answers reduce approval chances.",
                "direction": "lowers",
                "topic": "funding_source",
                "profile_conditions": {"funding_type": "loan"},
                "trigger_pattern": {"pattern": "vague funding source"},
                "source_kind": "officer_stated",
                "post_date": "2026-07-01",
            },
        ],
        prior_assignments={"heuristic-existing": "ch-curated"},
    )[0]
    assert aggregate["id"] == "ch-curated"

    for _ in range(2):
        counts = await repository.replace_aggregates(
            pipeline_run_id="run-heuristic",
            question_archetypes=[],
            heuristic_aggregates=[aggregate],
            era_metrics=[],
            question_assignments={},
            heuristic_assignments={},
        )
        assert counts == {"question_archetypes": 0, "heuristics": 1, "era_metrics": 0}

    heuristic = await corpus_session.get(CorpusHeuristic, "ch-curated")
    assert heuristic is not None
    assert heuristic.automated_confidence_tier == "medium"
    assert heuristic.manual_tier_override == "high"
    assert heuristic.confidence_tier == "high"
    assert heuristic.killed is True
    assert heuristic.kill_reason == "Owner found contrary officer evidence."
    assert heuristic.curated_by_user_id == "admin-1"
    assert heuristic.curated_at == curated_at
    assert await corpus_session.get(CorpusHeuristic, "ch-stale-auto") is None
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusHeuristic)) == 1
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusCurationEvent)) == 2


@pytest.mark.asyncio
async def test_merge_and_split_transfer_conservative_curation_to_every_successor(
    corpus_session: AsyncSession,
) -> None:
    pipeline = CorpusPipelineRun(id="run-topology", status="running")
    post = CorpusPost(
        id="cp-topology",
        source_platform="reddit",
        source_id="topology",
        source_url="https://www.reddit.com/r/f1visa/comments/topology/example/",
        subreddit="f1visa",
        title="F1 interview topology case",
        sanitized_text="The officer asked two questions and discussed two funding answers.",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=5,
        comment_count=0,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        content_sha256="z" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={},
        extraction_status="pending",
    )
    corpus_session.add_all([pipeline, post])
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-test",
        prompt_version="prompt-test",
        input_sha256="4" * 64,
    )
    assert run is not None
    result = _receipt_result(
        question="Why did you choose this university?",
        claim="A vague funding answer lowers approval odds.",
    )
    assert isinstance(result["questions"], list)
    result["questions"].append(
        {
            "canonical_question": "Why did you select this program?",
            "phrasing_variants": [],
            "topic": "program_choice",
            "typical_position": "mid",
            "sequence_index": 1,
            "evidence_quote": "VO: Why did you select this program?",
        }
    )
    assert isinstance(result["heuristics"], list)
    result["heuristics"].append(
        {
            "claim": "An unexplained sponsor lowers approval odds.",
            "direction": "lowers",
            "topic": "funding",
            "profile_conditions": {"funding_type": "sponsor"},
            "trigger_pattern": {"pattern": "unexplained sponsor"},
            "source_kind": "commenter_diagnosis",
            "evidence_quotes": ["The officer challenged my unexplained sponsor."],
        }
    )
    await repository.persist_extraction(
        extraction_run_id=run.id,
        invocation_org_id="unused",
        result=result,
        attempts=[],
    )
    questions = list(
        (
            await corpus_session.scalars(
                select(CorpusQuestion).order_by(CorpusQuestion.sequence_index)
            )
        ).all()
    )
    evidence = list(
        (
            await corpus_session.scalars(
                select(CorpusHeuristicEvidence).order_by(CorpusHeuristicEvidence.id)
            )
        ).all()
    )
    assert len(questions) == 2
    assert len(evidence) == 2
    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=[
            _question_aggregate("cqa-left", active=True),
            _question_aggregate("cqa-right", active=True),
        ],
        heuristic_aggregates=[
            _heuristic_aggregate("ch-left"),
            _heuristic_aggregate("ch-right"),
        ],
        era_metrics=[],
        question_assignments={questions[0].id: "cqa-left", questions[1].id: "cqa-right"},
        heuristic_assignments={evidence[0].id: "ch-left", evidence[1].id: "ch-right"},
    )
    assert (
        await repository.load_question_bank_v2(
            [
                _question_projection(
                    "cqa-left",
                    question_text="Why this university?",
                    active=True,
                ),
                _question_projection(
                    "cqa-right",
                    question_text="Why this program?",
                    active=True,
                ),
            ]
        )
        == 2
    )

    left_question = await corpus_session.get(CorpusQuestionArchetype, "cqa-left")
    left_entry = await corpus_session.get(QuestionBankEntry, ("cqa-left", 2))
    left_heuristic = await corpus_session.get(CorpusHeuristic, "ch-left")
    right_heuristic = await corpus_session.get(CorpusHeuristic, "ch-right")
    assert left_question is not None
    assert left_entry is not None
    assert left_heuristic is not None
    assert right_heuristic is not None
    left_question.active = False
    left_entry.active = False
    left_heuristic.manual_tier_override = "high"
    left_heuristic.confidence_tier = "high"
    left_heuristic.curated_by_user_id = "admin-high"
    left_heuristic.curated_at = datetime(2026, 7, 22, tzinfo=UTC)
    right_heuristic.manual_tier_override = "low"
    right_heuristic.confidence_tier = "low"
    right_heuristic.killed = True
    right_heuristic.kill_reason = "Contradicted by officer evidence."
    right_heuristic.curated_by_user_id = "admin-low"
    right_heuristic.curated_at = datetime(2026, 7, 20, tzinfo=UTC)
    corpus_session.add_all(
        [
            CorpusCurationEvent(
                entity_type="question_archetype",
                entity_id="cqa-left",
                action="deactivated",
                actor_user_id="admin-question",
                before_json={"active": True},
                after_json={"active": False},
            ),
            CorpusCurationEvent(
                entity_type="heuristic",
                entity_id="ch-left",
                action="tier_changed",
                actor_user_id="admin-high",
                before_json={"manual_tier_override": None},
                after_json={"manual_tier_override": "high"},
            ),
            CorpusCurationEvent(
                entity_type="heuristic",
                entity_id="ch-right",
                action="killed",
                actor_user_id="admin-low",
                before_json={"killed": False},
                after_json={"killed": True, "manual_tier_override": "low"},
            ),
        ]
    )
    await corpus_session.commit()

    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=[_question_aggregate("cqa-left", active=True)],
        heuristic_aggregates=[_heuristic_aggregate("ch-left")],
        era_metrics=[],
        question_assignments={question.id: "cqa-left" for question in questions},
        heuristic_assignments={row.id: "ch-left" for row in evidence},
    )
    merged_question = await corpus_session.get(CorpusQuestionArchetype, "cqa-left")
    stale_question = await corpus_session.get(CorpusQuestionArchetype, "cqa-right")
    stale_entry = await corpus_session.get(QuestionBankEntry, ("cqa-right", 2))
    merged_heuristic = await corpus_session.get(CorpusHeuristic, "ch-left")
    assert merged_question is not None and merged_question.active is False
    assert stale_question is not None and stale_question.active is False
    assert stale_entry is not None and stale_entry.active is False
    assert await corpus_session.get(CorpusHeuristic, "ch-right") is None
    assert merged_heuristic is not None
    assert merged_heuristic.manual_tier_override == "low"
    assert merged_heuristic.confidence_tier == "low"
    assert merged_heuristic.killed is True
    assert merged_heuristic.kill_reason == "Contradicted by officer evidence."
    assert merged_heuristic.curated_by_user_id == "admin-low"

    for _ in range(2):
        await repository.replace_aggregates(
            pipeline_run_id=pipeline.id,
            question_archetypes=[
                _question_aggregate("cqa-left", active=True),
                _question_aggregate("cqa-descendant", active=True),
            ],
            heuristic_aggregates=[
                _heuristic_aggregate("ch-left"),
                _heuristic_aggregate("ch-descendant"),
            ],
            era_metrics=[],
            question_assignments={
                questions[0].id: "cqa-left",
                questions[1].id: "cqa-descendant",
            },
            heuristic_assignments={
                evidence[0].id: "ch-left",
                evidence[1].id: "ch-descendant",
            },
        )

    descendant_question = await corpus_session.get(CorpusQuestionArchetype, "cqa-descendant")
    descendant_heuristic = await corpus_session.get(CorpusHeuristic, "ch-descendant")
    assert descendant_question is not None and descendant_question.active is False
    assert descendant_heuristic is not None
    assert descendant_heuristic.manual_tier_override == "low"
    assert descendant_heuristic.confidence_tier == "low"
    assert descendant_heuristic.killed is True
    assert descendant_heuristic.kill_reason == "Contradicted by officer evidence."
    assert descendant_heuristic.curated_by_user_id == "admin-low"


@pytest.mark.asyncio
async def test_skipped_refresh_preserves_completed_post_comments_and_hash(
    corpus_session: AsyncSession,
) -> None:
    existing = CorpusPost(
        id="cp-existing",
        source_platform="reddit",
        source_id="post-1",
        source_url="https://www.reddit.com/r/f1visa/comments/post-1/example/",
        subreddit="f1visa",
        title="Interview experience",
        sanitized_text="The original text.",
        top_comments=[
            {
                "source_id": "comment-1",
                "parent_id": "t3_post-1",
                "body": "Useful diagnosis.",
                "score": 4,
                "source_created_at": "2026-07-20T00:00:00+00:00",
            }
        ],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=5,
        comment_count=1,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        harvest_date=date(2026, 7, 21),
        content_sha256="a" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={},
        extraction_status="succeeded",
        extraction_attempts=1,
    )
    corpus_session.add(existing)
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    await repository.upsert_posts(
        [
            {
                "source_platform": "reddit",
                "source_id": "post-1",
                "source_url": existing.source_url,
                "subreddit": "f1visa",
                "title": "Interview experience",
                "sanitized_text": "The original text.",
                "top_comments": [],
                "post_type": "interview_experience",
                "relevance_score": 0.9,
                "score": 5,
                "comment_count": 1,
                "source_created_at": datetime(2026, 7, 20, tzinfo=UTC),
                "harvest_date": date(2026, 7, 22),
                "content_sha256": "b" * 64,
                "pii_scrub_version": "regex-v1",
                "source_metadata": {},
                "extraction_status": "skipped",
            }
        ]
    )
    await corpus_session.refresh(existing)
    assert existing.extraction_status == "succeeded"
    assert existing.content_sha256 == "a" * 64
    assert len(existing.top_comments) == 1

    queued = CorpusPost(
        id="cp-queued",
        source_platform="reddit",
        source_id="post-queued",
        source_url="https://www.reddit.com/r/f1visa/comments/post-queued/example/",
        subreddit="f1visa",
        title="Interview with no comments",
        sanitized_text="The officer asked about my program.",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=1,
        comment_count=0,
        source_created_at=datetime(2026, 7, 19, tzinfo=UTC),
        harvest_date=date(2026, 7, 21),
        content_sha256="c" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={},
        extraction_status="skipped",
        extraction_attempts=0,
    )
    corpus_session.add(queued)
    await corpus_session.commit()
    await repository.upsert_posts(
        [
            {
                "source_platform": "reddit",
                "source_id": "post-queued",
                "source_url": queued.source_url,
                "subreddit": "f1visa",
                "title": queued.title,
                "sanitized_text": queued.sanitized_text,
                "top_comments": [],
                "post_type": "interview_experience",
                "relevance_score": 0.9,
                "score": 1,
                "comment_count": 0,
                "source_created_at": queued.source_created_at,
                "harvest_date": date(2026, 7, 22),
                "content_sha256": "c" * 64,
                "pii_scrub_version": "regex-v1",
                "source_metadata": {},
                "extraction_status": "pending",
            }
        ]
    )
    await corpus_session.refresh(queued)
    assert queued.extraction_status == "pending"


@pytest.mark.asyncio
async def test_upsert_preserves_model_classification_until_content_changes(
    corpus_session: AsyncSession,
) -> None:
    existing = CorpusPost(
        id="cp-metadata",
        source_platform="reddit",
        source_id="metadata-post",
        source_url="https://www.reddit.com/r/f1visa/comments/metadata-post/example/",
        subreddit="f1visa",
        title="F1 interview experience",
        sanitized_text="VO: Why this university?",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=5,
        comment_count=0,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        harvest_date=date(2026, 7, 21),
        content_sha256="a" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={
            "filter_classification": {"post_type": "interview_experience"},
            "model_classification": {
                "primary_visa_class": "F1",
                "usable": True,
                "experience_bearing": True,
            },
        },
        extraction_status="succeeded",
        extraction_attempts=1,
    )
    corpus_session.add(existing)
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    base_record = {
        "source_platform": "reddit",
        "source_id": existing.source_id,
        "source_url": existing.source_url,
        "subreddit": "f1visa",
        "title": existing.title,
        "sanitized_text": existing.sanitized_text,
        "top_comments": [],
        "post_type": "question_compilation",
        "relevance_score": 0.8,
        "score": 6,
        "comment_count": 0,
        "source_created_at": existing.source_created_at,
        "harvest_date": date(2026, 7, 22),
        "content_sha256": "a" * 64,
        "pii_scrub_version": "regex-v1",
        "source_metadata": {
            "filter_classification": {"post_type": "question_compilation"},
        },
        "extraction_status": "pending",
    }

    await repository.upsert_posts([base_record])
    await corpus_session.refresh(existing)
    assert existing.post_type == "question_compilation"
    assert existing.extraction_status == "succeeded"
    assert existing.source_metadata["model_classification"]["primary_visa_class"] == "F1"
    assert existing.source_metadata["filter_classification"]["post_type"] == "question_compilation"

    await repository.upsert_posts(
        [{**base_record, "sanitized_text": "Changed source evidence.", "content_sha256": "b" * 64}]
    )
    await corpus_session.refresh(existing)
    assert existing.extraction_status == "pending"
    assert "model_classification" not in existing.source_metadata


@pytest.mark.asyncio
async def test_deactivate_unselected_posts_quarantines_old_filter_rows(
    corpus_session: AsyncSession,
) -> None:
    def post(source_id: str) -> CorpusPost:
        return CorpusPost(
            id=f"cp-{source_id}",
            source_platform="reddit",
            source_id=source_id,
            source_url=f"https://www.reddit.com/r/f1visa/comments/{source_id}/example/",
            subreddit="f1visa",
            title="Visa interview experience",
            sanitized_text="The officer asked about the applicant's plans.",
            top_comments=[],
            post_type="interview_experience",
            relevance_score=Decimal("0.9"),
            score=1,
            comment_count=0,
            source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
            content_sha256=(source_id[0] * 64),
            pii_scrub_version="regex-v1",
            source_metadata={
                "model_classification": {
                    "primary_visa_class": "F1",
                    "usable": True,
                    "experience_bearing": True,
                }
            },
            extraction_status="succeeded",
        )

    selected = post("selected")
    stale = post("stale")
    corpus_session.add_all([selected, stale])
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)

    changed = await repository.deactivate_unselected_posts(
        source_platform="reddit",
        subreddits=("f1visa",),
        selected_source_ids=frozenset({"selected"}),
    )

    await corpus_session.refresh(selected)
    await corpus_session.refresh(stale)
    assert changed == 1
    assert selected.extraction_status == "succeeded"
    assert stale.extraction_status == "skipped"
    assert "model_classification" not in stale.source_metadata
    assert stale.source_metadata["selection_active"] is False


@pytest.mark.asyncio
async def test_extraction_selection_resumes_running_and_never_selects_duplicates_or_failed(
    corpus_session: AsyncSession,
) -> None:
    def post(
        source_id: str,
        *,
        status: str,
        tier: int,
        created_at: datetime,
        duplicate_of: str | None = None,
    ) -> CorpusPost:
        metadata = {
            "selection_rank": {
                "evidence_tier": tier,
                "strong_transcript_signal": int(tier >= 3),
                "signal_score": tier * 5,
                "content_richness_score": tier * 100,
            }
        }
        if duplicate_of:
            metadata["duplicate_of_source_id"] = duplicate_of
        return CorpusPost(
            id=f"cp-{source_id}",
            source_platform="reddit",
            source_id=source_id,
            source_url=f"https://www.reddit.com/r/f1visa/comments/{source_id}/example/",
            subreddit="f1visa",
            title="F1 interview",
            sanitized_text="VO: Why this university?",
            top_comments=[],
            post_type="interview_experience",
            relevance_score=Decimal("0.8"),
            score=1,
            comment_count=0,
            source_created_at=created_at,
            content_sha256=(source_id[0] * 64),
            pii_scrub_version="regex-v1",
            source_metadata=metadata,
            extraction_status=status,
        )

    corpus_session.add_all(
        [
            post(
                "transcript",
                status="pending",
                tier=3,
                created_at=datetime(2020, 1, 1, tzinfo=UTC),
            ),
            post(
                "recent",
                status="pending",
                tier=2,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            post(
                "failed",
                status="failed",
                tier=4,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            post(
                "duplicate",
                status="pending",
                tier=4,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
                duplicate_of="transcript",
            ),
        ]
    )
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)

    default_rows = await repository.posts_for_extraction()
    retry_rows = await repository.posts_for_extraction(include_failed=True)

    assert [row.source_id for row in default_rows] == ["transcript", "recent"]
    assert [row.source_id for row in retry_rows] == ["failed", "transcript", "recent"]


@pytest.mark.asyncio
async def test_begin_extraction_deletes_stale_artifacts_and_recovers_succeeded_run(
    corpus_session: AsyncSession,
) -> None:
    pipeline = CorpusPipelineRun(id="run-resume", status="running")
    post = CorpusPost(
        id="cp-resume",
        source_platform="reddit",
        source_id="resume",
        source_url="https://www.reddit.com/r/f1visa/comments/resume/example/",
        subreddit="f1visa",
        title="F1 interview",
        sanitized_text="VO: Why this university?",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=1,
        comment_count=0,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        content_sha256="r" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={"model_classification": {"primary_visa_class": "F1"}},
        extraction_status="pending",
    )
    corpus_session.add_all([pipeline, post])
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-test",
        prompt_version="test-v1",
        input_sha256="1" * 64,
    )
    assert run is not None
    corpus_session.add(
        CorpusTip(
            id="ct-stale",
            source_post_id=post.id,
            extraction_run_id=run.id,
            source_url=post.source_url,
            advice="Answer directly.",
            topic="preparation",
            applies_to_profile={},
            quality_signals={},
            evidence_quotes=["Answer directly."],
            post_date=post.source_created_at.date(),
            content_sha256="t" * 64,
        )
    )
    await corpus_session.commit()

    resumed = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-test",
        prompt_version="test-v1",
        input_sha256="1" * 64,
    )
    assert resumed is not None
    assert resumed.id == run.id
    assert resumed.attempt == 2
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusTip)) == 0
    assert "model_classification" not in post.source_metadata

    resumed.status = "succeeded"
    resumed.completed_at = datetime.now(UTC)
    post.extraction_status = "running"
    await corpus_session.commit()
    assert (
        await repository.begin_extraction(
            pipeline_run_id=pipeline.id,
            post=post,
            provider="gemini",
            model_id="gemini-test",
            prompt_version="test-v1",
            input_sha256="1" * 64,
        )
        is None
    )
    assert post.extraction_status == "succeeded"
    corpus_session.add(
        CorpusTip(
            id="ct-stale-version",
            source_post_id=post.id,
            extraction_run_id=resumed.id,
            source_url=post.source_url,
            advice="Use the old prompt output.",
            topic="preparation",
            applies_to_profile={},
            quality_signals={},
            evidence_quotes=["Use the old prompt output."],
            post_date=post.source_created_at.date(),
            content_sha256="v" * 64,
        )
    )
    await corpus_session.commit()
    assert (
        await repository.requeue_stale_extractions(
            prompt_version="test-v2",
            model_id="gemini-test",
        )
        == 1
    )
    await corpus_session.refresh(post)
    assert post.extraction_status == "pending"
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusTip)) == 0
    invalidated = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-test",
        prompt_version="test-v2",
        input_sha256="1" * 64,
    )
    assert invalidated is not None
    assert invalidated.id != resumed.id
    corpus_session.add(
        CorpusTip(
            id="ct-inactive",
            source_post_id=post.id,
            extraction_run_id=invalidated.id,
            source_url=post.source_url,
            advice="This running extraction must not retain artifacts.",
            topic="preparation",
            applies_to_profile={},
            quality_signals={},
            evidence_quotes=["This running extraction must not retain artifacts."],
            post_date=post.source_created_at.date(),
            content_sha256="i" * 64,
        )
    )
    await corpus_session.commit()
    assert await repository.purge_inactive_post_artifacts() == 1
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusTip)) == 0


@pytest.mark.asyncio
async def test_prompt_requeue_restores_assignments_from_receipt_history(
    corpus_session: AsyncSession,
) -> None:
    repository, pipeline, post, question_id, heuristic_id = await _seed_assignment_history_case(
        corpus_session, suffix="prompt"
    )

    assert (
        await repository.requeue_stale_extractions(
            prompt_version="prompt-new",
            model_id="gemini-new",
        )
        == 1
    )
    await corpus_session.refresh(post)
    history = post.source_metadata["aggregate_assignment_history"]
    assert len(history["questions"]) == 1
    assert len(history["heuristics"]) == 1

    assert await repository.upsert_posts([_post_record(post)]) == 1
    await corpus_session.refresh(post)
    assert post.source_metadata["aggregate_assignment_history"] == history
    assert post.source_metadata["filter_classification"]["post_type"] == post.post_type

    run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-new",
        prompt_version="prompt-new",
        input_sha256="2" * 64,
    )
    assert run is not None
    await repository.persist_extraction(
        extraction_run_id=run.id,
        invocation_org_id="unused",
        result=_receipt_result(
            question="What made you select this university?",
            claim="Unclear funding explanations reduce approval chances.",
        ),
        attempts=[],
    )
    question = await corpus_session.scalar(select(CorpusQuestion))
    evidence = await corpus_session.scalar(select(CorpusHeuristicEvidence))
    assert question is not None
    assert evidence is not None
    assert question.archetype_id is None
    assert evidence.heuristic_id is None

    prior_questions = await repository.existing_question_assignments()
    prior_heuristics = await repository.existing_heuristic_assignments()
    assert prior_questions == {question.id: question_id}
    assert prior_heuristics == {evidence.id: heuristic_id}
    aggregated = aggregate_corpus(
        questions=await repository.extracted_questions(),
        heuristics=await repository.extracted_heuristics(),
        outcomes=[],
        pipeline_run_id=pipeline.id,
        config=AggregationConfig(minimum_question_archetypes=0),
        prior_question_assignments=prior_questions,
        prior_heuristic_assignments=prior_heuristics,
    )
    assert aggregated["question_archetypes"][0]["id"] == question_id
    assert aggregated["heuristic_aggregates"][0]["id"] == heuristic_id
    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=aggregated["question_archetypes"],
        heuristic_aggregates=aggregated["heuristic_aggregates"],
        era_metrics=aggregated["era_metrics"],
        question_assignments=aggregated["question_assignments"],
        heuristic_assignments=aggregated["heuristic_assignments"],
    )
    await corpus_session.refresh(question)
    await corpus_session.refresh(evidence)
    assert question.archetype_id == question_id
    assert evidence.heuristic_id == heuristic_id


@pytest.mark.asyncio
async def test_content_change_preserves_db_owned_receipt_history(
    corpus_session: AsyncSession,
) -> None:
    repository, pipeline, post, question_id, heuristic_id = await _seed_assignment_history_case(
        corpus_session, suffix="content"
    )
    changed_record = _post_record(post, content_sha256="b" * 64)
    changed_record["sanitized_text"] = "The refreshed source has changed content."
    changed_record["source_metadata"] = {
        "filter_classification": {"post_type": post.post_type},
        "aggregate_assignment_history": {
            "version": 1,
            "questions": {"forged": "cqa-forged"},
            "heuristics": {"forged": "ch-forged"},
        },
    }

    assert await repository.upsert_posts([changed_record]) == 1
    await corpus_session.refresh(post)
    assert post.extraction_status == "pending"
    assert post.content_sha256 == "b" * 64
    history = post.source_metadata["aggregate_assignment_history"]
    assert "forged" not in history["questions"]
    assert "forged" not in history["heuristics"]
    assert len(history["questions"]) == 1
    assert len(history["heuristics"]) == 1
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusQuestion)) == 0
    assert (
        await corpus_session.scalar(select(func.count()).select_from(CorpusHeuristicEvidence)) == 0
    )

    run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-old",
        prompt_version="prompt-old",
        input_sha256="3" * 64,
    )
    assert run is not None
    await repository.persist_extraction(
        extraction_run_id=run.id,
        invocation_org_id="unused",
        result=_receipt_result(
            question="What led you to choose this university?",
            claim="A poorly explained funding source lowers approval odds.",
        ),
        attempts=[],
    )
    question = await corpus_session.scalar(select(CorpusQuestion))
    evidence = await corpus_session.scalar(select(CorpusHeuristicEvidence))
    assert question is not None
    assert evidence is not None
    assert question.archetype_id is None
    assert evidence.heuristic_id is None
    prior_questions = await repository.existing_question_assignments()
    prior_heuristics = await repository.existing_heuristic_assignments()
    assert prior_questions == {question.id: question_id}
    assert prior_heuristics == {evidence.id: heuristic_id}
    aggregated = aggregate_corpus(
        questions=await repository.extracted_questions(),
        heuristics=await repository.extracted_heuristics(),
        outcomes=[],
        pipeline_run_id=pipeline.id,
        config=AggregationConfig(minimum_question_archetypes=0),
        prior_question_assignments=prior_questions,
        prior_heuristic_assignments=prior_heuristics,
    )
    assert aggregated["question_archetypes"][0]["id"] == question_id
    assert aggregated["heuristic_aggregates"][0]["id"] == heuristic_id
    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=aggregated["question_archetypes"],
        heuristic_aggregates=aggregated["heuristic_aggregates"],
        era_metrics=aggregated["era_metrics"],
        question_assignments=aggregated["question_assignments"],
        heuristic_assignments=aggregated["heuristic_assignments"],
    )
    await corpus_session.refresh(question)
    await corpus_session.refresh(evidence)
    assert question.archetype_id == question_id
    assert evidence.heuristic_id == heuristic_id


@pytest.mark.asyncio
async def test_colliding_receipt_keys_preserve_all_prior_ids_deterministically(
    corpus_session: AsyncSession,
) -> None:
    pipeline = CorpusPipelineRun(id="run-history-collision", status="running")
    post = CorpusPost(
        id="cp-history-collision",
        source_platform="reddit",
        source_id="history-collision",
        source_url="https://www.reddit.com/r/f1visa/comments/history-collision/example/",
        subreddit="f1visa",
        title="F1 interview with repeated receipts",
        sanitized_text="The same quoted passage supports two extracted artifacts.",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=5,
        comment_count=0,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        content_sha256="c" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={},
        extraction_status="pending",
    )
    corpus_session.add_all([pipeline, post])
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    initial_run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-old",
        prompt_version="prompt-old",
        input_sha256="6" * 64,
    )
    assert initial_run is not None
    await repository.persist_extraction(
        extraction_run_id=initial_run.id,
        invocation_org_id="unused",
        result=_colliding_receipt_result("old"),
        attempts=[],
    )
    questions = list((await corpus_session.scalars(select(CorpusQuestion))).all())
    heuristics = list((await corpus_session.scalars(select(CorpusHeuristicEvidence))).all())
    question_by_topic = {row.topic: row for row in questions}
    heuristic_by_topic = {row.topic: row for row in heuristics}
    question_ids = {
        "university_choice": "cqa-collision-university",
        "program_choice": "cqa-collision-program",
    }
    heuristic_ids = {
        "funding": "ch-collision-funding",
        "presentation": "ch-collision-presentation",
    }
    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=[
            {
                **_question_aggregate(question_ids[topic], active=True),
                "topic": topic,
                "canonical_question": question_by_topic[topic].canonical_question,
            }
            for topic in sorted(question_ids)
        ],
        heuristic_aggregates=[
            {
                **_heuristic_aggregate(heuristic_ids[topic]),
                "topic": topic,
                "claim": heuristic_by_topic[topic].claim,
            }
            for topic in sorted(heuristic_ids)
        ],
        era_metrics=[],
        question_assignments={
            question_by_topic[topic].id: aggregate_id
            for topic, aggregate_id in question_ids.items()
        },
        heuristic_assignments={
            heuristic_by_topic[topic].id: aggregate_id
            for topic, aggregate_id in heuristic_ids.items()
        },
    )

    assert (
        await repository.requeue_stale_extractions(
            prompt_version="prompt-new",
            model_id="gemini-new",
        )
        == 1
    )
    await corpus_session.refresh(post)
    history = post.source_metadata["aggregate_assignment_history"]
    assert sorted(next(iter(history["questions"].values()))) == sorted(question_ids.values())
    assert sorted(next(iter(history["heuristics"].values()))) == sorted(heuristic_ids.values())

    refreshed_run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-new",
        prompt_version="prompt-new",
        input_sha256="7" * 64,
    )
    assert refreshed_run is not None
    await repository.persist_extraction(
        extraction_run_id=refreshed_run.id,
        invocation_org_id="unused",
        result=_colliding_receipt_result("new"),
        attempts=[],
    )
    prior_questions = await repository.existing_question_assignments()
    prior_heuristics = await repository.existing_heuristic_assignments()
    assert sorted(prior_questions.values()) == sorted(question_ids.values())
    assert sorted(prior_heuristics.values()) == sorted(heuristic_ids.values())
    assert prior_questions == await repository.existing_question_assignments()
    assert prior_heuristics == await repository.existing_heuristic_assignments()

    aggregated = aggregate_corpus(
        questions=await repository.extracted_questions(),
        heuristics=await repository.extracted_heuristics(),
        outcomes=[],
        pipeline_run_id=pipeline.id,
        config=AggregationConfig(minimum_question_archetypes=0),
        prior_question_assignments=prior_questions,
        prior_heuristic_assignments=prior_heuristics,
    )
    assert sorted(item["id"] for item in aggregated["question_archetypes"]) == sorted(
        question_ids.values()
    )
    assert sorted(item["id"] for item in aggregated["heuristic_aggregates"]) == sorted(
        heuristic_ids.values()
    )
    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=aggregated["question_archetypes"],
        heuristic_aggregates=aggregated["heuristic_aggregates"],
        era_metrics=aggregated["era_metrics"],
        question_assignments=aggregated["question_assignments"],
        heuristic_assignments=aggregated["heuristic_assignments"],
    )
    refreshed_questions = list((await corpus_session.scalars(select(CorpusQuestion))).all())
    refreshed_heuristics = list(
        (await corpus_session.scalars(select(CorpusHeuristicEvidence))).all()
    )
    assert sorted(row.archetype_id for row in refreshed_questions) == sorted(question_ids.values())
    assert sorted(row.heuristic_id for row in refreshed_heuristics) == sorted(
        heuristic_ids.values()
    )


@pytest.mark.asyncio
async def test_assignment_receipt_history_is_bounded_and_keeps_current_assignments(
    corpus_session: AsyncSession,
) -> None:
    repository, _, post, question_id, heuristic_id = await _seed_assignment_history_case(
        corpus_session,
        suffix="bounded",
    )
    post.source_metadata = {
        "aggregate_assignment_history": {
            "version": 1,
            "questions": {
                f"old-question-{index:03d}": f"cqa-old-{index:03d}" for index in range(256)
            },
            "heuristics": {
                f"old-heuristic-{index:03d}": f"ch-old-{index:03d}" for index in range(256)
            },
        }
    }
    await corpus_session.commit()

    assert (
        await repository.requeue_stale_extractions(
            prompt_version="prompt-new",
            model_id="gemini-new",
        )
        == 1
    )
    await corpus_session.refresh(post)
    history = post.source_metadata["aggregate_assignment_history"]
    assert len(history["questions"]) == 256
    assert len(history["heuristics"]) == 256
    assert question_id in history["questions"].values()
    assert heuristic_id in history["heuristics"].values()


@pytest.mark.asyncio
async def test_replace_aggregates_clears_omitted_raw_assignments(
    corpus_session: AsyncSession,
) -> None:
    repository, pipeline, _, question_id, heuristic_id = await _seed_assignment_history_case(
        corpus_session,
        suffix="clear",
    )
    question = await corpus_session.scalar(select(CorpusQuestion))
    evidence = await corpus_session.scalar(select(CorpusHeuristicEvidence))
    assert question is not None and question.archetype_id == question_id
    assert evidence is not None and evidence.heuristic_id == heuristic_id

    await repository.replace_aggregates(
        pipeline_run_id=pipeline.id,
        question_archetypes=[_question_aggregate(question_id, active=True)],
        heuristic_aggregates=[_heuristic_aggregate(heuristic_id)],
        era_metrics=[],
        question_assignments={},
        heuristic_assignments={},
    )
    await corpus_session.refresh(question)
    await corpus_session.refresh(evidence)
    assert question.archetype_id is None
    assert evidence.heuristic_id is None


@pytest.mark.asyncio
async def test_replace_aggregates_waits_for_the_global_transaction_lock(
    corpus_session: AsyncSession,
) -> None:
    blocker_engine = create_async_engine(_DATABASE_URL)
    try:
        async with blocker_engine.connect() as blocker:
            transaction = await blocker.begin()
            await blocker.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": _AGGREGATE_REPLACEMENT_LOCK_ID},
            )
            repository = CorpusRepository(corpus_session)
            replacement = asyncio.create_task(
                repository.replace_aggregates(
                    pipeline_run_id="unused",
                    question_archetypes=[],
                    heuristic_aggregates=[],
                    era_metrics=[],
                    question_assignments={},
                    heuristic_assignments={},
                )
            )
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(replacement), timeout=0.05)
            await transaction.commit()
            assert await asyncio.wait_for(replacement, timeout=2) == {
                "question_archetypes": 0,
                "heuristics": 0,
                "era_metrics": 0,
            }
    finally:
        await blocker_engine.dispose()


@pytest.mark.asyncio
async def test_persistence_scrubs_and_audits_pii_across_every_artifact_table(
    corpus_session: AsyncSession,
) -> None:
    corpus_session.add_all(
        [
            Organization(id="corpus-org", name="Corpus", slug="corpus"),
            CorpusPipelineRun(id="run-pii", status="running"),
            ModelRegistryEntry(
                role="extractor",
                version=7,
                provider="gemini",
                model_id="gemini-test",
                params={},
                fallback_chain=[],
                pricing={},
            ),
            PromptRegistryEntry(
                prompt_key="corpus.extract",
                version=2,
                role="extractor",
                template="Corpus extraction prompt v2",
                content_sha256="5" * 64,
                metadata_json={"schema_version": "corpus-extraction.v2"},
            ),
        ]
    )
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    source_url = "https://www.reddit.com/user/public_source/comments/abc123/interview/"
    post_record = {
        "source_platform": "reddit",
        "source_id": "abc123",
        "source_url": source_url,
        "subreddit": "f1visa",
        "title": "Interview notes from u/example_user",
        "sanitized_text": "Contact applicant@example.com for the transcript.",
        "top_comments": [
            {
                "id": "comment-1",
                "author": "example_user",
                "body": "Message @example_user for details.",
                "score": 4,
                "created_utc": "2026-07-20T00:00:00+00:00",
            }
        ],
        "post_type": "interview_experience",
        "relevance_score": 0.95,
        "score": 8,
        "comment_count": 1,
        "source_created_at": datetime(2026, 7, 20, tzinfo=UTC),
        "harvest_date": date(2026, 7, 22),
        "pii_scrub_version": "regex-v1",
        "source_metadata": {
            "author": "example_user",
            "contact": "applicant@example.com",
        },
    }
    assert await repository.upsert_posts([post_record]) == 1
    post = await corpus_session.scalar(select(CorpusPost).where(CorpusPost.source_id == "abc123"))
    assert post is not None
    extraction_run = await repository.begin_extraction(
        pipeline_run_id="run-pii",
        post=post,
        provider="gemini",
        model_id="gemini-test",
        prompt_version="test-v1",
        input_sha256="1" * 64,
    )
    assert extraction_run is not None
    result = {
        "classification": {
            "primary_visa_class": "F1",
            "post_type": "tips",
            "usable": True,
            "experience_bearing": True,
            "confidence": 0.99,
            "rationale": "Confirmed by applicant@example.com.",
            "evidence_quote": "u/example_user described the interview.",
        },
        "questions": [
            {
                "canonical_question": "Why did applicant@example.com choose this university?",
                "phrasing_variants": ["Why this school, @example_user?"],
                "topic": "university_choice",
                "typical_position": "opener",
                "sequence_index": 0,
                "is_security_question": True,
                "security_question_kind": "harm_or_threat",
                "evidence_quote": "VO asked u/example_user why this university.",
            }
        ],
        "heuristics": [
            {
                "claim": "Contact applicant@example.com before giving vague funding answers.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": {
                    "author": "example_user",
                    "funding_type": "loan",
                },
                "trigger_pattern": {"pattern": "Answer mentions @example_user"},
                "source_kind": "commenter_diagnosis",
                "evidence_quotes": ["u/example_user gave a vague answer."],
                "post_outcome": "refused_214b",
            }
        ],
        "tips": [
            {
                "advice": "Email applicant@example.com before the interview.",
                "topic": "preparation",
                "applies_to_profile": {"username": "example_user", "visa_type": "F1"},
                "quality_signals": {
                    "author": "example_user",
                    "author_credibility_markers": ["self-identified former officer"],
                    "score": 4,
                },
                "evidence_quotes": ["Ask @example_user for a mock interview."],
            }
        ],
        "outcome": {
            "profile_sketch": {"author": "example_user", "degree_level": "masters"},
            "consulate": "Mumbai",
            "interview_month": "2026-07-01",
            "outcome": "refused_214b",
            "refusal_reason_stated": "Email applicant@example.com for the reason.",
            "security_questions_present": True,
            "duration_hint": "Shared by @example_user",
            "evidence_quote": "u/example_user said the visa was refused.",
        },
    }
    counts = await repository.persist_extraction(
        extraction_run_id=extraction_run.id,
        invocation_org_id="corpus-org",
        result=result,
        attempts=[
            {
                "operation": "extract",
                "provider": "gemini",
                "model_id": "gemini-test",
                "input_sha256": "1" * 64,
                "output_sha256": "2" * 64,
                "input_tokens": 100,
                "output_tokens": 50,
                "cost_microusd": 10,
                "latency_ms": 5,
                "status": "succeeded",
                "params": {},
                "model_registry_version": 7,
                "prompt_key": "corpus.extract",
                "prompt_version": 2,
                "prompt_snapshot_sha256": "5" * 64,
                "attempt_number": 1,
                "schema_version": "corpus-extraction.v2",
            },
            {
                "operation": "repair",
                "provider": "gemini",
                "model_id": "gemini-test",
                "input_sha256": "3" * 64,
                "output_sha256": "4" * 64,
                "input_tokens": 20,
                "output_tokens": 10,
                "cost_microusd": 20,
                "latency_ms": 2,
                "status": "succeeded",
                "params": {},
            },
        ],
    )
    assert counts == {
        "questions": 1,
        "heuristics": 1,
        "tips": 1,
        "outcomes": 1,
        "cost_microusd": 30,
    }
    invocations = list(
        (await corpus_session.scalars(select(AIInvocation).order_by(AIInvocation.created_at))).all()
    )
    assert invocations[0].model_registry_version == 7
    assert invocations[0].prompt_key == "corpus.extract"
    assert invocations[0].prompt_version == 2
    assert invocations[0].prompt_snapshot_sha256 == "5" * 64
    assert invocations[0].params_json["attempt_number"] == 1
    assert invocations[0].params_json["schema_version"] == "corpus-extraction.v2"
    assert post.post_type == "interview_experience"
    question = await corpus_session.scalar(select(CorpusQuestion))
    heuristic_evidence = await corpus_session.scalar(select(CorpusHeuristicEvidence))
    await repository.replace_aggregates(
        pipeline_run_id="run-pii",
        question_archetypes=[
            {
                **_question_aggregate("cqa-pii", active=True),
                "canonical_question": "Why did applicant@example.com choose this university?",
                "position_distribution": {"author": "example_user", "opener": 1},
            }
        ],
        heuristic_aggregates=[
            {
                "id": "ch-pii",
                "claim": "Contact applicant@example.com before giving vague funding answers.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": {"author": "example_user", "funding_type": "loan"},
                "trigger_pattern": {"pattern": "Answer mentions @example_user"},
                "corroboration_count": 2,
                "source_post_count": 2,
                "direction_consistency": 1,
                "source_kind_counts": {"commenter_diagnosis": 2},
                "era_distribution": {"2025-2026": 2},
                "confidence_tier": "medium",
            }
        ],
        era_metrics=[
            {
                "id": "cem-pii",
                "metric_type": "question_frequency",
                "era_label": "2025-2026",
                "period_start": "2025-01-01",
                "period_end": "2026-12-31",
                "dimensions": {"author": "example_user", "contact": "applicant@example.com"},
                "sample_count": 1,
                "raw_value": 1,
                "weighted_value": 1,
            }
        ],
        question_assignments={question.id: "cqa-pii"} if question is not None else {},
        heuristic_assignments=(
            {heuristic_evidence.id: "ch-pii"} if heuristic_evidence is not None else {}
        ),
    )

    assert await repository.pii_leaks_by_table() == {
        "corpus_posts": 0,
        "corpus_question_archetypes": 0,
        "corpus_questions": 0,
        "corpus_heuristics": 0,
        "corpus_heuristic_evidence": 0,
        "corpus_tips": 0,
        "corpus_outcomes": 0,
        "corpus_era_metrics": 0,
    }
    assert post.source_url == source_url
    assert "author" not in post.source_metadata
    assert question is not None
    assert question.topic == "security_screening/harm_or_threat"
    tip = await corpus_session.scalar(select(CorpusTip))
    assert tip is not None
    assert tip.quality_signals["author_credibility_markers"] == ["self-identified former officer"]
    assert (
        await repository.begin_extraction(
            pipeline_run_id="run-pii",
            post=post,
            provider="gemini",
            model_id="gemini-test",
            prompt_version="test-v1",
            input_sha256="1" * 64,
        )
        is None
    )
    assert await repository.upsert_posts([post_record]) == 1
    assert await corpus_session.scalar(select(func.count()).select_from(CorpusPost)) == 1
    await corpus_session.refresh(post)
    assert post.extraction_status == "succeeded"
    stats = await repository.stats()
    assert stats.ai_invocations == 2
    assert stats.extraction_cost_microusd == 30
    assert stats.usable_experience_posts == 1

    archetype = await corpus_session.get(CorpusQuestionArchetype, "cqa-pii")
    heuristic = await corpus_session.get(CorpusHeuristic, "ch-pii")
    outcome = await corpus_session.scalar(select(CorpusOutcome))
    era_metric = await corpus_session.get(CorpusEraMetric, "cem-pii")
    assert all(
        row is not None
        for row in (
            archetype,
            question,
            heuristic,
            heuristic_evidence,
            tip,
            outcome,
            era_metric,
        )
    )
    post.title = "applicant@example.com"
    archetype.canonical_question = "applicant@example.com"
    question.evidence_quote = "applicant@example.com"
    heuristic.kill_reason = "applicant@example.com"
    heuristic_evidence.claim = "applicant@example.com"
    tip.advice = "applicant@example.com"
    outcome.evidence_quote = "applicant@example.com"
    era_metric.dimensions = {"contact": "applicant@example.com"}
    await corpus_session.commit()

    assert await repository.pii_leaks_by_table() == {
        "corpus_posts": 1,
        "corpus_question_archetypes": 1,
        "corpus_questions": 1,
        "corpus_heuristics": 1,
        "corpus_heuristic_evidence": 1,
        "corpus_tips": 1,
        "corpus_outcomes": 1,
        "corpus_era_metrics": 1,
    }


@pytest.mark.asyncio
async def test_rescrub_posts_updates_only_post_content_and_is_idempotent(
    corpus_session: AsyncSession,
) -> None:
    repository, _, post, question_archetype_id, _ = await _seed_assignment_history_case(
        corpus_session,
        suffix="rescrub",
    )
    await repository._remember_post_aggregate_assignments(post.id)
    await corpus_session.commit()
    await corpus_session.refresh(post)
    assignment_history = deepcopy(post.source_metadata["aggregate_assignment_history"])
    post.title = "My name is Aditi Rao; email applicant@example.com"
    post.sanitized_text = "Call +91 98765 43210 before the interview."
    post.top_comments = [
        {
            "source_id": "comment-rescrub",
            "author": "private_user",
            "body": "DM @private_user for details.",
            "score": 4,
            "source_created_at": "2026-07-20T00:00:00+00:00",
        }
    ]
    post.source_metadata = {
        **post.source_metadata,
        "author": "private_user",
        "contact": "applicant@example.com",
    }
    post.content_sha256 = "f" * 64
    post.pii_scrub_version = "regex-v1"
    corpus_session.add(
        CorpusCurationEvent(
            id="curation-rescrub",
            entity_type="question_archetype",
            entity_id=question_archetype_id,
            action="deactivated",
            actor_user_id="admin-rescrub",
            before_json={"active": True},
            after_json={"active": False},
        )
    )
    await corpus_session.commit()
    post_state_before = {
        "extraction_status": post.extraction_status,
        "extraction_attempts": post.extraction_attempts,
        "extracted_at": post.extracted_at,
        "source_created_at": post.source_created_at,
        "harvest_date": post.harvest_date,
        "last_harvested_at": post.last_harvested_at,
    }
    artifact_ids_before = {
        "runs": tuple(await corpus_session.scalars(select(CorpusExtractionRun.id))),
        "questions": tuple(await corpus_session.scalars(select(CorpusQuestion.id))),
        "heuristics": tuple(await corpus_session.scalars(select(CorpusHeuristicEvidence.id))),
        "curation": tuple(await corpus_session.scalars(select(CorpusCurationEvent.id))),
    }

    assert await repository.rescrub_posts() == {"scanned": 1, "changed": 1}

    await corpus_session.refresh(post)
    assert post.id == "cp-history-rescrub"
    assert post.extraction_status == "succeeded"
    assert post.title == "My name is [redacted]; email [redacted]"
    assert post.sanitized_text == "Call [redacted] before the interview."
    assert post.top_comments == [
        {
            "source_id": "comment-rescrub",
            "body": "DM [redacted] for details.",
            "score": 4,
            "source_created_at": "2026-07-20T00:00:00+00:00",
        }
    ]
    assert post.source_metadata["aggregate_assignment_history"] == assignment_history
    assert "author" not in post.source_metadata
    assert post.source_metadata["contact"] == "[redacted]"
    assert post.pii_scrub_version == PII_SCRUB_VERSION
    assert post.content_sha256 == normalized_content_sha256(
        post.title,
        post.sanitized_text,
        post.top_comments,
    )
    assert {
        "extraction_status": post.extraction_status,
        "extraction_attempts": post.extraction_attempts,
        "extracted_at": post.extracted_at,
        "source_created_at": post.source_created_at,
        "harvest_date": post.harvest_date,
        "last_harvested_at": post.last_harvested_at,
    } == post_state_before
    assert {
        "runs": tuple(await corpus_session.scalars(select(CorpusExtractionRun.id))),
        "questions": tuple(await corpus_session.scalars(select(CorpusQuestion.id))),
        "heuristics": tuple(await corpus_session.scalars(select(CorpusHeuristicEvidence.id))),
        "curation": tuple(await corpus_session.scalars(select(CorpusCurationEvent.id))),
    } == artifact_ids_before

    assert await repository.rescrub_posts() == {"scanned": 1, "changed": 0}


@pytest.mark.asyncio
async def test_rescrub_posts_refuses_downstream_pii_and_rolls_back_post_changes(
    corpus_session: AsyncSession,
) -> None:
    pipeline = CorpusPipelineRun(id="run-rescrub-refused", status="running")
    post = CorpusPost(
        id="cp-rescrub-refused",
        source_platform="reddit",
        source_id="rescrub-refused",
        source_url="https://www.reddit.com/r/f1visa/comments/rescrub-refused/example/",
        subreddit="f1visa",
        title="Contact applicant@example.com",
        sanitized_text="F1 interview experience",
        top_comments=[],
        post_type="interview_experience",
        relevance_score=Decimal("0.9"),
        score=5,
        comment_count=0,
        source_created_at=datetime(2026, 7, 20, tzinfo=UTC),
        content_sha256="c" * 64,
        pii_scrub_version="regex-v1",
        source_metadata={},
        extraction_status="pending",
    )
    corpus_session.add_all([pipeline, post])
    await corpus_session.commit()
    repository = CorpusRepository(corpus_session)
    extraction_run = await repository.begin_extraction(
        pipeline_run_id=pipeline.id,
        post=post,
        provider="gemini",
        model_id="gemini-test",
        prompt_version="test-v1",
        input_sha256="2" * 64,
    )
    assert extraction_run is not None
    question = CorpusQuestion(
        id="cq-rescrub-refused",
        source_post_id=post.id,
        extraction_run_id=extraction_run.id,
        source_url=post.source_url,
        evidence_quote="Email applicant@example.com for context.",
        canonical_question="Why this university?",
        phrasing_variants=[],
        topic="university_choice",
        typical_position="mid",
        sequence_index=0,
        post_date=post.source_created_at.date(),
        content_sha256="d" * 64,
    )
    corpus_session.add(question)
    await corpus_session.commit()
    question_id = question.id

    with pytest.raises(RuntimeError, match="corpus_questions=1"):
        await repository.rescrub_posts()
    await corpus_session.refresh(post)

    assert post.title == "Contact applicant@example.com"
    assert post.content_sha256 == "c" * 64
    assert post.pii_scrub_version == "regex-v1"
    assert await corpus_session.get(CorpusQuestion, question_id) is not None
