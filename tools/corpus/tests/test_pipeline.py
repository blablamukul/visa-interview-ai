from __future__ import annotations

import asyncio
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tools.corpus.db import CorpusStats
from tools.corpus.extraction import CorpusExtractionFailed, ExtractionAttempt
from tools.corpus.filtering import Classification
from tools.corpus.pipeline import (
    AuditResult,
    CorpusAuditFailed,
    CorpusPipeline,
    PipelineConfig,
    PipelineCounters,
    _classification_is_usable_f1_experience,
    _comment_target_source_ids,
    _duplicate_source_ids,
    _extraction_cost_reservation_microusd,
    _extraction_stop_reason,
    _remaining_extraction_budget_microusd,
    _selected_post_sort_key,
    _unmetered_cost_reservation_microusd,
)


def _classification() -> Classification:
    return Classification(
        post_type="interview_experience",
        relevance_score=1.0,
        signal_score=24,
        selected=True,
        matched_signals=("dialogue_transcript",),
    )


@asynccontextmanager
async def _no_budget_lock(database: object) -> object:
    del database
    yield


class CorpusPipelineBatchingTests(unittest.TestCase):
    def test_bounded_refresh_advances_past_completed_posts(self) -> None:
        selected = [({"id": source_id}, _classification()) for source_id in ("a", "b", "c", "d")]

        targets = _comment_target_source_ids(
            selected,
            completed_source_ids=frozenset({"a", "b"}),
            limit=2,
        )

        self.assertEqual(targets, frozenset({"c", "d"}))

    def test_unbounded_refresh_targets_every_post_for_delta_detection(self) -> None:
        selected = [({"id": source_id}, _classification()) for source_id in ("a", "b", "c")]

        targets = _comment_target_source_ids(
            selected,
            completed_source_ids=frozenset({"b"}),
            limit=None,
        )

        self.assertEqual(targets, frozenset({"a", "b", "c"}))

    def test_bounded_refresh_skips_failed_and_duplicate_posts_by_default(self) -> None:
        selected = [
            ({"id": source_id}, _classification()) for source_id in ("a", "b", "c", "d", "e")
        ]

        targets = _comment_target_source_ids(
            selected,
            completed_source_ids=frozenset({"a"}),
            failed_source_ids=frozenset({"b"}),
            duplicate_source_ids=frozenset({"d"}),
            limit=2,
        )
        retry_targets = _comment_target_source_ids(
            selected,
            completed_source_ids=frozenset({"a"}),
            failed_source_ids=frozenset({"b"}),
            duplicate_source_ids=frozenset({"d"}),
            retry_failed=True,
            limit=2,
        )

        self.assertEqual(targets, frozenset({"c", "e"}))
        self.assertEqual(retry_targets, frozenset({"b", "c"}))

    def test_selection_ranks_transcript_evidence_before_recency(self) -> None:
        transcript = Classification(
            post_type="interview_experience",
            relevance_score=0.7,
            signal_score=17,
            selected=True,
            matched_signals=("dialogue_transcript",),
        )
        weak = Classification(
            post_type="interview_experience",
            relevance_score=0.9,
            signal_score=22,
            selected=True,
            matched_signals=("experience_label",),
        )
        selected = [
            (
                {
                    "id": "new-weak",
                    "title": "F1 experience",
                    "selftext": "Approved.",
                    "created_utc": 2_000,
                    "score": 100,
                },
                weak,
            ),
            (
                {
                    "id": "old-transcript",
                    "title": "F1 experience",
                    "selftext": "VO: Why this university?\nMe: It fits my research.",
                    "created_utc": 1_000,
                    "score": 1,
                },
                transcript,
            ),
        ]

        selected.sort(key=_selected_post_sort_key)

        self.assertEqual([post["id"] for post, _ in selected], ["old-transcript", "new-weak"])

    def test_exact_and_high_confidence_near_duplicates_map_to_best_ranked_source(self) -> None:
        body = " ".join(f"word{index}" for index in range(70))
        near_body = body.replace("word35", "changed35")
        selected = [
            ({"id": "best", "title": "F1 transcript", "selftext": body}, _classification()),
            ({"id": "exact", "title": "F1 transcript", "selftext": body}, _classification()),
            (
                {"id": "near", "title": "F1 transcript", "selftext": near_body},
                _classification(),
            ),
            (
                {
                    "id": "different",
                    "title": "F1 transcript",
                    "selftext": " ".join(f"other{index}" for index in range(70)),
                },
                _classification(),
            ),
        ]

        duplicates = _duplicate_source_ids(selected)

        self.assertEqual(duplicates, {"exact": "best", "near": "best"})

    def test_cost_and_usable_targets_stop_new_batches(self) -> None:
        config = PipelineConfig(
            database_url="postgresql://unused", google_api_key="x", invocation_org_id="o"
        )
        counters = PipelineCounters(extraction_cost_microusd=500_000_000)

        self.assertIn(
            "cost budget",
            _extraction_stop_reason(
                config,
                counters=PipelineCounters(),
                usable_experience_total=0,
                existing_extraction_cost_microusd=counters.extraction_cost_microusd,
            )
            or "",
        )
        self.assertIn(
            "target reached",
            _extraction_stop_reason(
                replace(
                    config,
                    max_extraction_cost_microusd=None,
                    target_usable_experience_posts=1_000,
                ),
                counters=PipelineCounters(),
                usable_experience_total=1_000,
            )
            or "",
        )

    def test_pipeline_config_rejects_budget_above_owner_ceiling(self) -> None:
        with self.assertRaisesRegex(ValueError, "cannot exceed"):
            PipelineConfig(
                database_url="postgresql://unused",
                google_api_key="x",
                invocation_org_id="o",
                max_extraction_cost_microusd=500_000_001,
            )

        exact_ceiling = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="x",
            invocation_org_id="o",
            max_extraction_cost_microusd=500_000_000,
        )
        self.assertEqual(exact_ceiling.max_extraction_cost_microusd, 500_000_000)

    def test_remaining_budget_includes_historical_and_current_unmetered_cost(self) -> None:
        config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="x",
            invocation_org_id="o",
            max_extraction_cost_microusd=500_000_000,
        )
        counters = PipelineCounters(
            extraction_cost_microusd=10,
            unmetered_cost_reservation_microusd=20,
        )

        remaining = _remaining_extraction_budget_microusd(
            config,
            counters=counters,
            existing_extraction_cost_microusd=499_999_900,
            historical_unmetered_cost_reservation_microusd=30,
        )

        self.assertEqual(remaining, 40)

    def test_cost_reservation_covers_repair_output_and_cache_storage(self) -> None:
        source = SimpleNamespace(
            model_payload=lambda: {
                "source_post_id": "post-1",
                "post_text": "A short interview transcript.",
            }
        )
        pricing = {
            "input_usd_per_million_tokens": 1.5,
            "cached_input_usd_per_million_tokens": 0.15,
            "output_usd_per_million_tokens": 7.5,
            "cache_storage_usd_per_million_tokens_hour": 1.0,
        }

        reservation = _extraction_cost_reservation_microusd(
            source,
            pricing=pricing,
            model_params={"max_output_tokens": 12_000},
            explicit_cache_ttl_seconds=86_400,
            observed_cached_tokens=3_119,
        )

        two_full_outputs = 2 * 12_000 * 7.5
        one_day_cache_storage = 3_119 * 24 * 1.0
        self.assertGreater(reservation, two_full_outputs + one_day_cache_storage)

    def test_mixed_attempt_usage_retains_unknown_reservation(self) -> None:
        metered_extract = SimpleNamespace(
            input_tokens=1_000,
            cached_input_tokens=900,
            output_tokens=100,
        )
        unmetered_repair = SimpleNamespace(
            input_tokens=0,
            cached_input_tokens=0,
            output_tokens=0,
        )

        retained = _unmetered_cost_reservation_microusd(
            reservation_microusd=100,
            known_cost_microusd=40,
            attempts=(metered_extract, unmetered_repair),
            provider_started=True,
        )

        self.assertEqual(retained, 60)

    def test_usable_experience_requires_primary_f1_classification(self) -> None:
        base = {"usable": True, "experience_bearing": True}

        self.assertTrue(
            _classification_is_usable_f1_experience({**base, "primary_visa_class": "F1"})
        )
        self.assertFalse(
            _classification_is_usable_f1_experience({**base, "primary_visa_class": "H1B"})
        )
        self.assertFalse(_classification_is_usable_f1_experience(base))

    def test_lifetime_stats_do_not_overwrite_current_run_cost(self) -> None:
        pipeline = object.__new__(CorpusPipeline)
        pipeline.counters = PipelineCounters(extraction_cost_microusd=123)
        stats = CorpusStats(
            posts=10,
            extracted_posts=8,
            usable_experience_posts=6,
            questions=20,
            question_archetypes=12,
            heuristic_evidence=7,
            heuristics=4,
            medium_high_heuristics=2,
            tips=9,
            outcomes=6,
            ai_invocations=8,
            extraction_cost_microusd=999,
        )

        pipeline._copy_stats(stats)

        self.assertEqual(pipeline.counters.extraction_cost_microusd, 123)


class CorpusPipelineExtractionFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_budget_reservation_prevents_concurrent_batch_overshoot(self) -> None:
        posts = [SimpleNamespace(id=f"post-{index}", source_metadata={}) for index in range(3)]
        posts_by_id = {post.id: post for post in posts}
        extracted_source_ids: list[str] = []

        class FakeSession:
            async def get(self, model: object, post_id: str) -> object:
                del model
                return posts_by_id[post_id]

        class FakeSessionContext:
            async def __aenter__(self) -> FakeSession:
                return FakeSession()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeDatabase:
            def session(self) -> FakeSessionContext:
                return FakeSessionContext()

        class FakeRepository:
            def __init__(self, session: object) -> None:
                del session

            async def posts_for_extraction(self, **kwargs: object) -> list[object]:
                del kwargs
                return posts

            async def stats(self) -> CorpusStats:
                return CorpusStats(
                    posts=3,
                    extracted_posts=0,
                    usable_experience_posts=0,
                    questions=0,
                    question_archetypes=0,
                    heuristic_evidence=0,
                    heuristics=0,
                    medium_high_heuristics=0,
                    tips=0,
                    outcomes=0,
                    ai_invocations=0,
                    extraction_cost_microusd=0,
                )

            async def begin_extraction(self, **kwargs: object) -> object:
                post = kwargs["post"]
                return SimpleNamespace(id=f"run-{post.id}")

            async def persist_extraction(self, **kwargs: object) -> dict[str, int]:
                del kwargs
                return {
                    "questions": 0,
                    "heuristics": 0,
                    "tips": 0,
                    "outcomes": 0,
                    "cost_microusd": 90,
                }

        class FakeExtractor:
            async def extract(self, source: object) -> object:
                extracted_source_ids.append(source.id)
                await asyncio.sleep(0)
                return SimpleNamespace(
                    extraction={
                        "classification": {
                            "usable": False,
                            "experience_bearing": False,
                            "primary_visa_class": "other",
                        }
                    },
                    attempts=(),
                )

        pipeline = object.__new__(CorpusPipeline)
        pipeline.config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="unused",
            invocation_org_id="corpus-org",
            extraction_concurrency=3,
            max_extraction_cost_microusd=250,
        )
        pipeline.database = FakeDatabase()
        pipeline.extractor = FakeExtractor()
        pipeline.model_client = SimpleNamespace(
            explicit_cache_metadata={"name": "cachedContents/existing"},
            selection=SimpleNamespace(params={"max_output_tokens": 12_000}),
        )
        pipeline.counters = PipelineCounters()
        pipeline._historical_unmetered_cost_reservation_microusd = AsyncMock(return_value=0)
        pipeline._persist_unmetered_cost_reservation = AsyncMock()

        def source_post(post: object) -> object:
            return SimpleNamespace(
                id=post.id,
                model_payload=lambda: {"source_post_id": post.id},
            )

        with (
            patch("tools.corpus.pipeline.CorpusRepository", FakeRepository),
            patch("tools.corpus.pipeline._source_post", side_effect=source_post),
            patch(
                "tools.corpus.pipeline._extraction_cost_reservation_microusd",
                return_value=100,
            ),
            patch(
                "tools.corpus.pipeline._corpus_extraction_budget_lock",
                _no_budget_lock,
            ),
        ):
            await pipeline._extract_pending("pipeline-run-1")

        self.assertEqual(extracted_source_ids, ["post-0", "post-1"])
        self.assertEqual(pipeline.counters.extracted_posts, 2)
        self.assertEqual(pipeline.counters.extraction_cost_microusd, 180)
        self.assertEqual(pipeline.counters.unmetered_cost_reservation_microusd, 20)
        self.assertLessEqual(
            pipeline.counters.extraction_cost_microusd,
            pipeline.config.max_extraction_cost_microusd,
        )

    async def test_zero_usage_failures_retain_budget_across_batches(self) -> None:
        posts = [SimpleNamespace(id=f"post-{index}", source_metadata={}) for index in range(3)]
        posts_by_id = {post.id: post for post in posts}
        extracted_source_ids: list[str] = []
        zero_usage_attempt = ExtractionAttempt(
            source_post_id="post",
            attempt_number=1,
            operation="extract",
            status="failed",
            provider="gemini",
            model_id="gemini-3.6-flash",
            model_registry_version=None,
            params_json={},
            prompt_key="corpus.extract",
            prompt_version=3,
            prompt_snapshot_sha256="a" * 64,
            schema_version="corpus-extraction.v2",
            input_sha256="b" * 64,
            output_sha256=None,
            input_tokens=0,
            cached_input_tokens=0,
            output_tokens=0,
            cost_microusd=0,
            latency_ms=1,
            error_code="ProviderError",
            error_detail="ProviderError: corpus provider call failed",
        )
        failure = CorpusExtractionFailed((zero_usage_attempt,))

        class FakeSession:
            async def get(self, model: object, post_id: str) -> object:
                del model
                return posts_by_id[post_id]

        class FakeSessionContext:
            async def __aenter__(self) -> FakeSession:
                return FakeSession()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeDatabase:
            def session(self) -> FakeSessionContext:
                return FakeSessionContext()

        class FakeRepository:
            def __init__(self, session: object) -> None:
                del session

            async def posts_for_extraction(self, **kwargs: object) -> list[object]:
                del kwargs
                return posts

            async def stats(self) -> CorpusStats:
                return CorpusStats(
                    posts=3,
                    extracted_posts=0,
                    usable_experience_posts=0,
                    questions=0,
                    question_archetypes=0,
                    heuristic_evidence=0,
                    heuristics=0,
                    medium_high_heuristics=0,
                    tips=0,
                    outcomes=0,
                    ai_invocations=0,
                    extraction_cost_microusd=0,
                )

            async def begin_extraction(self, **kwargs: object) -> object:
                post = kwargs["post"]
                return SimpleNamespace(id=f"run-{post.id}")

            async def fail_extraction(self, **kwargs: object) -> int:
                del kwargs
                return 0

        class FailingExtractor:
            async def extract(self, source: object) -> None:
                extracted_source_ids.append(source.id)
                raise failure

        pipeline = object.__new__(CorpusPipeline)
        pipeline.config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="unused",
            invocation_org_id="corpus-org",
            extraction_concurrency=2,
            max_extraction_cost_microusd=250,
        )
        pipeline.database = FakeDatabase()
        pipeline.extractor = FailingExtractor()
        pipeline.model_client = SimpleNamespace(
            explicit_cache_metadata={"name": "cachedContents/existing"},
            selection=SimpleNamespace(params={"max_output_tokens": 12_000}),
        )
        pipeline.counters = PipelineCounters()
        pipeline._historical_unmetered_cost_reservation_microusd = AsyncMock(return_value=0)
        pipeline._persist_unmetered_cost_reservation = AsyncMock()

        def source_post(post: object) -> object:
            return SimpleNamespace(
                id=post.id,
                model_payload=lambda: {"source_post_id": post.id},
            )

        with (
            patch("tools.corpus.pipeline.CorpusRepository", FakeRepository),
            patch("tools.corpus.pipeline._source_post", side_effect=source_post),
            patch(
                "tools.corpus.pipeline._extraction_cost_reservation_microusd",
                return_value=100,
            ),
            patch(
                "tools.corpus.pipeline._corpus_extraction_budget_lock",
                _no_budget_lock,
            ),
        ):
            await pipeline._extract_pending("pipeline-run-1")

        self.assertEqual(extracted_source_ids, ["post-0", "post-1"])
        self.assertEqual(pipeline.counters.extraction_failures, 2)
        self.assertEqual(pipeline.counters.extraction_cost_microusd, 0)
        self.assertEqual(pipeline.counters.unmetered_cost_reservation_microusd, 200)
        self.assertEqual(
            pipeline._persist_unmetered_cost_reservation.await_args_list[-1].args,
            ("pipeline-run-1", 200),
        )

    async def test_budgeted_runs_are_globally_serialized_by_advisory_lock(self) -> None:
        advisory_lock = asyncio.Lock()
        first_body_entered = asyncio.Event()
        release_first_body = asyncio.Event()
        active_bodies = 0
        maximum_active_bodies = 0

        class FakeConnection:
            async def execute(self, statement: object, params: object) -> None:
                del params
                sql = str(statement)
                if "pg_advisory_unlock" in sql:
                    advisory_lock.release()
                elif "pg_advisory_lock" in sql:
                    await advisory_lock.acquire()

            async def commit(self) -> None:
                return None

        class FakeConnectionContext:
            async def __aenter__(self) -> FakeConnection:
                return FakeConnection()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeEngine:
            def connect(self) -> FakeConnectionContext:
                return FakeConnectionContext()

        database = SimpleNamespace(engine=FakeEngine())

        def make_pipeline() -> CorpusPipeline:
            pipeline = object.__new__(CorpusPipeline)
            pipeline.config = PipelineConfig(
                database_url="postgresql://unused",
                google_api_key="unused",
                invocation_org_id="corpus-org",
                max_extraction_cost_microusd=500_000_000,
            )
            pipeline.database = database
            pipeline._historical_unmetered_cost_reservation_microusd = AsyncMock(return_value=0)

            async def extraction_body(
                pipeline_run_id: str,
                *,
                historical_unmetered_cost_reservation_microusd: int,
            ) -> None:
                nonlocal active_bodies, maximum_active_bodies
                del pipeline_run_id, historical_unmetered_cost_reservation_microusd
                active_bodies += 1
                maximum_active_bodies = max(maximum_active_bodies, active_bodies)
                first_body_entered.set()
                await release_first_body.wait()
                active_bodies -= 1

            pipeline._extract_pending_impl = extraction_body
            return pipeline

        first = make_pipeline()
        second = make_pipeline()
        first_task = asyncio.create_task(first._extract_pending("run-1"))
        await asyncio.wait_for(first_body_entered.wait(), timeout=1)
        second_task = asyncio.create_task(second._extract_pending("run-2"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        self.assertFalse(second_task.done())
        self.assertEqual(maximum_active_bodies, 1)
        release_first_body.set()
        await asyncio.gather(first_task, second_task)

        self.assertEqual(maximum_active_bodies, 1)

    async def test_unmetered_reservation_is_persisted_and_loaded_across_runs(self) -> None:
        current_run = SimpleNamespace(counters={"existing": 1})
        commits = 0

        class FakeScalarRows:
            def all(self) -> list[object]:
                return [
                    {"unmetered_cost_reservation_microusd": 100},
                    {"unmetered_cost_reservation_microusd": "25"},
                    {"unmetered_cost_reservation_microusd": -5},
                    {},
                ]

        class FakeSession:
            async def get(self, model: object, run_id: str) -> object:
                del model
                self.assert_run_id = run_id
                return current_run

            async def scalars(self, statement: object) -> FakeScalarRows:
                del statement
                return FakeScalarRows()

            async def commit(self) -> None:
                nonlocal commits
                commits += 1

        class FakeSessionContext:
            async def __aenter__(self) -> FakeSession:
                return FakeSession()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeDatabase:
            def session(self) -> FakeSessionContext:
                return FakeSessionContext()

        pipeline = object.__new__(CorpusPipeline)
        pipeline.database = FakeDatabase()

        await pipeline._persist_unmetered_cost_reservation("run-current", 75)
        historical = await pipeline._historical_unmetered_cost_reservation_microusd("run-current")

        self.assertEqual(
            current_run.counters,
            {
                "existing": 1,
                "unmetered_cost_reservation_microusd": 75,
            },
        )
        self.assertEqual(commits, 1)
        self.assertEqual(historical, 125)

    async def test_fatal_extraction_is_persisted_and_then_propagated(self) -> None:
        post = SimpleNamespace(id="post-1", source_metadata={})
        attempt = ExtractionAttempt(
            source_post_id=post.id,
            attempt_number=1,
            operation="extract",
            status="failed",
            provider="gemini",
            model_id="gemini-3.6-flash",
            model_registry_version=7,
            params_json={
                "explicit_cache": {
                    "name": "cachedContents/corpus-v3",
                    "event": "created",
                    "cached_content_token_count": 0,
                }
            },
            prompt_key="corpus.extract",
            prompt_version=3,
            prompt_snapshot_sha256="a" * 64,
            schema_version="corpus-extraction.v2",
            input_sha256="b" * 64,
            output_sha256="c" * 64,
            input_tokens=2_100,
            cached_input_tokens=0,
            output_tokens=25,
            cost_microusd=5_338,
            latency_ms=20,
            error_code="CorpusExplicitCacheError",
            error_detail="CorpusExplicitCacheError: corpus provider call failed",
        )
        failure = CorpusExtractionFailed((attempt,), fatal=True)
        persisted: dict[str, dict[str, object]] = {}

        class FakeSession:
            async def get(self, model: object, post_id: str) -> object:
                del model
                assert post_id == post.id
                return post

        class FakeSessionContext:
            async def __aenter__(self) -> FakeSession:
                return FakeSession()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeDatabase:
            def session(self) -> FakeSessionContext:
                return FakeSessionContext()

        class FakeRepository:
            def __init__(self, session: object) -> None:
                del session

            async def posts_for_extraction(self, **kwargs: object) -> list[object]:
                del kwargs
                return [post]

            async def begin_extraction(self, **kwargs: object) -> object:
                persisted["begin"] = kwargs
                return SimpleNamespace(id="extraction-run-1")

            async def fail_extraction(self, **kwargs: object) -> int:
                persisted["failure"] = kwargs
                return attempt.cost_microusd

        class FatalExtractor:
            async def extract(self, source: object) -> None:
                del source
                raise failure

        pipeline = object.__new__(CorpusPipeline)
        pipeline.config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="unused",
            invocation_org_id="corpus-org",
            extraction_concurrency=1,
            max_extraction_cost_microusd=None,
        )
        pipeline.database = FakeDatabase()
        pipeline.extractor = FatalExtractor()
        pipeline.counters = PipelineCounters()
        source = SimpleNamespace(model_payload=lambda: {"id": post.id})

        with (
            patch("tools.corpus.pipeline.CorpusRepository", FakeRepository),
            patch("tools.corpus.pipeline._source_post", return_value=source),
        ):
            with self.assertRaises(CorpusExtractionFailed) as captured:
                await pipeline._extract_pending("pipeline-run-1")

        self.assertIs(captured.exception, failure)
        failure_call = persisted["failure"]
        self.assertEqual(failure_call["extraction_run_id"], "extraction-run-1")
        self.assertEqual(failure_call["invocation_org_id"], "corpus-org")
        self.assertEqual(failure_call["attempts"], (attempt,))
        self.assertEqual(pipeline.counters.extraction_failures, 1)
        self.assertEqual(pipeline.counters.extraction_cost_microusd, 5_338)

    async def test_batch_failure_cancels_and_awaits_unfinished_siblings(self) -> None:
        fatal_post = SimpleNamespace(id="fatal-post", source_metadata={})
        sibling_post = SimpleNamespace(id="sibling-post", source_metadata={})
        posts = {post.id: post for post in (fatal_post, sibling_post)}
        failure = CorpusExtractionFailed((), fatal=True)
        sibling_waiting = asyncio.Event()
        sibling_cleanup_started = asyncio.Event()
        sibling_cleanup_release = asyncio.Event()
        sibling_cleanup_finished = asyncio.Event()
        never_finished = asyncio.Event()
        failed_runs: list[str] = []

        class FakeSession:
            async def get(self, model: object, post_id: str) -> object:
                del model
                return posts[post_id]

        class FakeSessionContext:
            async def __aenter__(self) -> FakeSession:
                return FakeSession()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeDatabase:
            def session(self) -> FakeSessionContext:
                return FakeSessionContext()

        class FakeRepository:
            def __init__(self, session: object) -> None:
                del session

            async def posts_for_extraction(self, **kwargs: object) -> list[object]:
                del kwargs
                return [fatal_post, sibling_post]

            async def begin_extraction(self, **kwargs: object) -> object:
                post = kwargs["post"]
                return SimpleNamespace(id=f"run-{post.id}")

            async def fail_extraction(self, **kwargs: object) -> int:
                failed_runs.append(str(kwargs["extraction_run_id"]))
                return 0

        class CoordinatedExtractor:
            async def extract(self, source: object) -> None:
                if source.id == sibling_post.id:
                    sibling_waiting.set()
                    try:
                        await never_finished.wait()
                    except asyncio.CancelledError:
                        sibling_cleanup_started.set()
                        await sibling_cleanup_release.wait()
                        sibling_cleanup_finished.set()
                        raise
                await sibling_waiting.wait()
                raise failure

        pipeline = object.__new__(CorpusPipeline)
        pipeline.config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="unused",
            invocation_org_id="corpus-org",
            extraction_concurrency=2,
            max_extraction_cost_microusd=None,
        )
        pipeline.database = FakeDatabase()
        pipeline.extractor = CoordinatedExtractor()
        pipeline.counters = PipelineCounters()

        def source_post(post: object) -> object:
            return SimpleNamespace(
                id=post.id,
                model_payload=lambda: {"id": post.id},
            )

        with (
            patch("tools.corpus.pipeline.CorpusRepository", FakeRepository),
            patch("tools.corpus.pipeline._source_post", side_effect=source_post),
        ):
            extraction = asyncio.create_task(pipeline._extract_pending("pipeline-run-1"))
            try:
                await asyncio.wait_for(sibling_cleanup_started.wait(), timeout=1)
                self.assertFalse(extraction.done())
                sibling_cleanup_release.set()
                with self.assertRaises(CorpusExtractionFailed) as captured:
                    await asyncio.wait_for(extraction, timeout=1)
            finally:
                sibling_cleanup_release.set()
                if not extraction.done():
                    extraction.cancel()
                await asyncio.gather(extraction, return_exceptions=True)

        self.assertIs(captured.exception, failure)
        self.assertTrue(sibling_cleanup_finished.is_set())
        self.assertEqual(failed_runs, ["run-fatal-post"])


class CorpusPipelineAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_fails_before_completion_on_provenance_findings(self) -> None:
        await self._assert_refresh_rejects_audit(
            AuditResult(
                stats=self._empty_stats(),
                provenance_gaps={"corpus_questions.evidence_quote": 2},
                pii_leaks=0,
            ),
            expected_message="provenance gaps=2",
        )

    async def test_refresh_fails_before_completion_on_pii_findings(self) -> None:
        await self._assert_refresh_rejects_audit(
            AuditResult(
                stats=self._empty_stats(),
                provenance_gaps={},
                pii_leaks=1,
            ),
            expected_message="PII leaks=1",
        )

    async def _assert_refresh_rejects_audit(
        self,
        audit: AuditResult,
        *,
        expected_message: str,
    ) -> None:
        calls: list[str] = []

        class FakeSessionContext:
            async def __aenter__(self) -> object:
                return object()

            async def __aexit__(self, *args: object) -> None:
                del args

        class FakeDatabase:
            async def check(self) -> None:
                return None

            def session(self) -> FakeSessionContext:
                return FakeSessionContext()

        class FakeRepository:
            def __init__(self, session: object) -> None:
                del session

            async def require_invocation_org(self, org_id: str) -> None:
                self.org_id = org_id

            async def start_pipeline_run(self, **kwargs: object) -> object:
                del kwargs
                calls.append("start")
                return SimpleNamespace(id="pipeline-run-1")

            async def rescrub_posts(self) -> dict[str, int]:
                calls.append("rescrub")
                return {"scanned": 5, "changed": 3}

            async def finish_pipeline_run(self, *args: object, **kwargs: object) -> None:
                del args, kwargs
                calls.append("finish")

            async def fail_pipeline_run(self, *args: object, **kwargs: object) -> None:
                del args, kwargs
                calls.append("fail")

        pipeline = object.__new__(CorpusPipeline)
        pipeline.config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="unused",
            invocation_org_id="corpus-org",
            skip_harvest=True,
            skip_extraction=True,
        )
        pipeline.database = FakeDatabase()
        pipeline.model_client = SimpleNamespace(explicit_cache_metadata={})
        pipeline.counters = PipelineCounters()

        async def no_aggregation(run_id: str) -> None:
            self.assertEqual(run_id, "pipeline-run-1")
            calls.append("aggregate")

        async def audited() -> AuditResult:
            return audit

        pipeline._aggregate_and_load = no_aggregation
        pipeline.audit = audited

        with (
            patch("tools.corpus.pipeline.CorpusRepository", FakeRepository),
            patch("tools.corpus.pipeline._git_sha", return_value="a" * 40),
        ):
            with self.assertRaisesRegex(CorpusAuditFailed, expected_message):
                await pipeline.refresh()

        self.assertEqual(calls, ["start", "rescrub", "aggregate", "fail"])
        self.assertEqual(pipeline.counters.rescrubbed_posts, 3)

    @staticmethod
    def _empty_stats() -> CorpusStats:
        return CorpusStats(
            posts=0,
            extracted_posts=0,
            usable_experience_posts=0,
            questions=0,
            question_archetypes=0,
            heuristic_evidence=0,
            heuristics=0,
            medium_high_heuristics=0,
            tips=0,
            outcomes=0,
            ai_invocations=0,
            extraction_cost_microusd=0,
        )


if __name__ == "__main__":
    unittest.main()
