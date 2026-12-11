from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
from collections.abc import AsyncIterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from tools.corpus.aggregation import AggregationConfig, aggregate_corpus
from tools.corpus.arctic_shift import (
    DEFAULT_CACHE_ROOT,
    DEFAULT_SUBREDDITS,
    REDDIT_EPOCH,
    ArcticShiftClient,
    ArcticShiftError,
    ArcticShiftHarvester,
)
from tools.corpus.db import CorpusRepository, CorpusStats
from tools.corpus.extraction import (
    DEFAULT_CORPUS_MODEL,
    DEFAULT_EXPLICIT_CACHE_TTL_SECONDS,
    CorpusExtractionFailed,
    CorpusExtractor,
    GeminiFlashStructuredClient,
    map_bounded,
)
from tools.corpus.filtering import (
    Classification,
    _content_richness_score,
    classify_post,
    normalize_post,
)
from tools.corpus.prompts import (
    CORPUS_EXTRACTION_PROMPT_VERSION_LABEL,
    render_extraction_prompt,
    render_repair_prompt,
)
from tools.corpus.question_bank import project_question_bank_entries
from tools.corpus.schemas import CorpusExtractionEnvelope, CorpusSourcePost
from tools.corpus.utils import stable_sha256

from backend.app.database import Database
from backend.app.models import CorpusPipelineRun, CorpusPost

DEFAULT_PRICING = {
    "input_usd_per_million_tokens": 1.50,
    "cached_input_usd_per_million_tokens": 0.15,
    "output_usd_per_million_tokens": 7.50,
    "cache_storage_usd_per_million_tokens_hour": 1.00,
    "source": "https://ai.google.dev/gemini-api/docs/pricing",
    "observed_on": "2026-07-22",
    "billing_mode": "standard",
}

_TOKEN_FRAMING_MARGIN = 4_096
_MAX_REPAIR_DETAIL_LENGTH = 1_000
_MAX_REPAIR_SUBCODE_LENGTH = 160
_MAX_EXTRACTION_COST_MICROUSD = 500_000_000
_CORPUS_EXTRACTION_BUDGET_LOCK_KEY = 4_836_791_562_384_612_859


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    database_url: str
    google_api_key: str
    invocation_org_id: str
    cache_root: Path = DEFAULT_CACHE_ROOT
    subreddits: tuple[str, ...] = DEFAULT_SUBREDDITS
    harvest_start: datetime = REDDIT_EPOCH
    harvest_end: datetime | None = None
    minimum_signal_score: int = 7
    top_comment_limit: int = 24
    comment_harvest_concurrency: int = 4
    extraction_limit: int | None = None
    extraction_concurrency: int = 32
    minimum_question_archetypes: int = 75
    retry_failed: bool = False
    max_extraction_cost_microusd: int | None = 500_000_000
    target_usable_experience_posts: int | None = None
    model_id: str = DEFAULT_CORPUS_MODEL
    model_registry_version: int | None = None
    cached_content_name: str | None = None
    explicit_cache_ttl_seconds: int = DEFAULT_EXPLICIT_CACHE_TTL_SECONDS
    pricing: Mapping[str, Any] = field(default_factory=lambda: dict(DEFAULT_PRICING))
    force_comment_refresh: bool = False
    skip_harvest: bool = False
    skip_extraction: bool = False

    def __post_init__(self) -> None:
        if (
            self.max_extraction_cost_microusd is not None
            and self.max_extraction_cost_microusd > _MAX_EXTRACTION_COST_MICROUSD
        ):
            raise ValueError("max_extraction_cost_microusd cannot exceed the $500 corpus ceiling")

    def source_config(self) -> dict[str, Any]:
        return {
            "subreddits": list(self.subreddits),
            "harvest_start": self.harvest_start.isoformat(),
            "harvest_end": self.harvest_end.isoformat() if self.harvest_end else None,
            "minimum_signal_score": self.minimum_signal_score,
            "top_comment_limit": self.top_comment_limit,
            "comment_harvest_concurrency": self.comment_harvest_concurrency,
            "extraction_limit": self.extraction_limit,
            "extraction_concurrency": self.extraction_concurrency,
            "minimum_question_archetypes": self.minimum_question_archetypes,
            "retry_failed": self.retry_failed,
            "max_extraction_cost_microusd": self.max_extraction_cost_microusd,
            "target_usable_experience_posts": self.target_usable_experience_posts,
            "model_id": self.model_id,
            "model_registry_version": self.model_registry_version,
            "cached_content_name": self.cached_content_name,
            "explicit_cache_ttl_seconds": self.explicit_cache_ttl_seconds,
            "pricing": dict(self.pricing),
            "freshness_layer": (
                "available_not_implemented"
                if _reddit_credentials_present()
                else "skipped_no_credentials"
            ),
        }


@dataclass(slots=True)
class PipelineCounters:
    rescrubbed_posts: int = 0
    harvested_posts: int = 0
    filtered_posts: int = 0
    comments_harvested_for_posts: int = 0
    comment_harvest_failures: int = 0
    loaded_posts: int = 0
    extraction_candidates: int = 0
    extracted_posts: int = 0
    usable_experience_posts: int = 0
    extraction_failures: int = 0
    questions: int = 0
    heuristic_evidence: int = 0
    tips: int = 0
    outcomes: int = 0
    question_archetypes: int = 0
    heuristics: int = 0
    medium_high_heuristics: int = 0
    era_metrics: int = 0
    question_bank_rows_created: int = 0
    extraction_cost_microusd: int = 0
    unmetered_cost_reservation_microusd: int = 0


@dataclass(frozen=True, slots=True)
class PipelineResult:
    run_id: str
    counters: Mapping[str, int]
    stats: CorpusStats
    provenance_gaps: Mapping[str, int]
    pii_leaks: int
    explicit_cache: Mapping[str, Any]


class CorpusAuditFailed(RuntimeError):
    """A completed data build failed its mandatory safety audit."""


@dataclass(frozen=True, slots=True)
class _ExtractionWorkResult:
    usable_f1_experience: bool
    unmetered_cost_reservation_microusd: int = 0


@asynccontextmanager
async def _corpus_extraction_budget_lock(database: Database) -> AsyncIterator[None]:
    """Serialize budget admission across processes without serializing calls."""

    async with database.engine.connect() as connection:
        await connection.execute(
            text("SELECT pg_advisory_lock(:lock_key)"),
            {"lock_key": _CORPUS_EXTRACTION_BUDGET_LOCK_KEY},
        )
        await connection.commit()
        try:
            yield
        finally:
            await connection.execute(
                text("SELECT pg_advisory_unlock(:lock_key)"),
                {"lock_key": _CORPUS_EXTRACTION_BUDGET_LOCK_KEY},
            )
            await connection.commit()


class CorpusPipeline:
    def __init__(self, config: PipelineConfig) -> None:
        self.config = config
        self.database = Database(config.database_url)
        self.client = ArcticShiftClient(minimum_interval_seconds=0.75)
        self.harvester = ArcticShiftHarvester(
            self.client,
            cache_root=config.cache_root,
        )
        self.model_client = GeminiFlashStructuredClient(
            google_api_key=config.google_api_key,
            model_id=config.model_id,
            registry_version=config.model_registry_version,
            pricing=config.pricing,
            cached_content_name=config.cached_content_name,
            explicit_cache_ttl_seconds=config.explicit_cache_ttl_seconds,
        )
        self.extractor = CorpusExtractor(self.model_client)
        self.counters = PipelineCounters()

    async def close(self) -> None:
        await self.model_client.close()
        await self.database.close()

    async def refresh(self) -> PipelineResult:
        await self.database.check()
        git_sha = _git_sha()
        async with self.database.session() as session:
            repository = CorpusRepository(session)
            await repository.require_invocation_org(self.config.invocation_org_id)
            run = await repository.start_pipeline_run(
                source_config=self.config.source_config(),
                git_sha=git_sha,
            )
        try:
            async with self.database.session() as session:
                repository = CorpusRepository(session)
                rescrub = await repository.rescrub_posts()
                self.counters.rescrubbed_posts = rescrub["changed"]
            print(
                f"rescrubbed_posts={self.counters.rescrubbed_posts} "
                f"scanned_posts={rescrub['scanned']}",
                flush=True,
            )
            if not self.config.skip_extraction:
                async with self.database.session() as session:
                    repository = CorpusRepository(session)
                    requeued = await repository.requeue_stale_extractions(
                        prompt_version=CORPUS_EXTRACTION_PROMPT_VERSION_LABEL,
                        model_id=self.config.model_id,
                    )
                    purged = await repository.purge_inactive_post_artifacts()
                if requeued:
                    print(
                        f"requeued={requeued} stale prompt/model extractions",
                        flush=True,
                    )
                if purged:
                    print(f"purged={purged} inactive artifact sources", flush=True)
            if not self.config.skip_harvest:
                async with self.database.session() as session:
                    existing_statuses = dict(
                        (
                            await session.execute(
                                select(CorpusPost.source_id, CorpusPost.extraction_status)
                            )
                        ).all()
                    )
                    completed_source_ids = frozenset(
                        source_id
                        for source_id, status in existing_statuses.items()
                        if status == "succeeded"
                    )
                    failed_source_ids = frozenset(
                        source_id
                        for source_id, status in existing_statuses.items()
                        if status == "failed"
                    )
                normalized = await asyncio.to_thread(
                    self._harvest_and_filter,
                    completed_source_ids,
                    failed_source_ids,
                )
                async with self.database.session() as session:
                    repository = CorpusRepository(session)
                    self.counters.loaded_posts = await repository.upsert_posts(normalized)
                    deactivated = await repository.deactivate_unselected_posts(
                        source_platform="reddit",
                        subreddits=self.config.subreddits,
                        selected_source_ids=frozenset(
                            str(record["source_id"]) for record in normalized
                        ),
                    )
                if deactivated:
                    print(f"deactivated={deactivated} no-longer-selected posts", flush=True)
            if not self.config.skip_extraction:
                await self._extract_pending(run.id)
            await self._aggregate_and_load(run.id)
            audit = await self.audit()
            self._copy_stats(audit.stats)
            _raise_for_audit_findings(audit)
            async with self.database.session() as session:
                repository = CorpusRepository(session)
                await repository.finish_pipeline_run(
                    run.id,
                    counters=asdict(self.counters),
                    cost_microusd=self.counters.extraction_cost_microusd,
                )
            return PipelineResult(
                run_id=run.id,
                counters=asdict(self.counters),
                stats=audit.stats,
                provenance_gaps=audit.provenance_gaps,
                pii_leaks=audit.pii_leaks,
                explicit_cache=self.model_client.explicit_cache_metadata,
            )
        except BaseException as exc:
            async with self.database.session() as session:
                repository = CorpusRepository(session)
                await repository.fail_pipeline_run(
                    run.id,
                    counters=asdict(self.counters),
                    cost_microusd=self.counters.extraction_cost_microusd,
                    error_detail=f"{type(exc).__name__}: corpus refresh failed",
                )
            raise

    def _harvest_and_filter(
        self,
        completed_source_ids: frozenset[str],
        failed_source_ids: frozenset[str] = frozenset(),
    ) -> list[dict[str, Any]]:
        selected: list[tuple[dict[str, Any], Classification]] = []
        for index, raw_post in enumerate(
            self.harvester.harvest_posts(
                self.config.subreddits,
                start=self.config.harvest_start,
                end=self.config.harvest_end,
            ),
            start=1,
        ):
            self.counters.harvested_posts += 1
            classification = classify_post(
                raw_post,
                minimum_signal_score=self.config.minimum_signal_score,
            )
            if classification.selected:
                selected.append((raw_post, classification))
            if index % 5_000 == 0:
                print(
                    f"harvested={index} selected={len(selected)}",
                    flush=True,
                )
        selected.sort(key=_selected_post_sort_key)
        duplicate_source_ids = _duplicate_source_ids(selected)
        self.counters.filtered_posts = len(selected)
        print(
            f"harvest complete: harvested={self.counters.harvested_posts} "
            f"filtered={self.counters.filtered_posts}",
            flush=True,
        )

        normalized: list[dict[str, Any]] = []
        comment_target_ids = _comment_target_source_ids(
            selected,
            completed_source_ids=completed_source_ids,
            failed_source_ids=failed_source_ids,
            retry_failed=self.config.retry_failed,
            duplicate_source_ids=frozenset(duplicate_source_ids),
            limit=self.config.extraction_limit,
        )
        comment_target_count = len(comment_target_ids)
        prepared_comments: dict[str, tuple[list[Mapping[str, Any]], bool]] = {}
        target_posts = [
            post
            for post, _classification in selected
            if str(post.get("id") or "").strip() in comment_target_ids
        ]

        def fetch_comments(post: Mapping[str, Any]) -> list[Mapping[str, Any]]:
            comments = self.harvester.harvest_comments_for_post(
                post,
                force=self.config.force_comment_refresh,
            )
            return _top_comments(comments, limit=self.config.top_comment_limit)

        if target_posts:
            worker_count = min(
                max(1, self.config.comment_harvest_concurrency),
                len(target_posts),
            )
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                futures = {
                    executor.submit(fetch_comments, post): str(post.get("id") or "").strip()
                    for post in target_posts
                }
                for prepared_comment_trees, future in enumerate(
                    as_completed(futures),
                    start=1,
                ):
                    source_id = futures[future]
                    try:
                        prepared_comments[source_id] = (future.result(), False)
                        self.counters.comments_harvested_for_posts += 1
                    except ArcticShiftError as exc:
                        prepared_comments[source_id] = ([], True)
                        self.counters.comment_harvest_failures += 1
                        print(
                            f"comment harvest failed for {source_id}: {type(exc).__name__}",
                            flush=True,
                        )
                    if (
                        prepared_comment_trees % 100 == 0
                        or prepared_comment_trees == comment_target_count
                    ):
                        print(
                            f"comment trees={prepared_comment_trees}/{comment_target_count}",
                            flush=True,
                        )

        for post, classification in selected:
            top_comments: list[Mapping[str, Any]] = []
            source_id = str(post.get("id") or "").strip()
            duplicate_of_source_id = duplicate_source_ids.get(source_id)
            should_prepare = source_id in comment_target_ids and duplicate_of_source_id is None
            comment_harvest_failed = False
            if should_prepare:
                top_comments, comment_harvest_failed = prepared_comments.get(
                    source_id,
                    ([], True),
                )
                # Preserve an already-successful extraction instead of
                # replacing its evidence with a transiently empty tree.
                if comment_harvest_failed and source_id in completed_source_ids:
                    should_prepare = False
            record = normalize_post(
                post,
                classification=classification,
                comments=top_comments,
            )
            if comment_harvest_failed:
                record["source_metadata"] = {
                    **record["source_metadata"],
                    "comment_harvest_status": "failed",
                }
            if duplicate_of_source_id is not None:
                record["source_metadata"] = {
                    **record["source_metadata"],
                    "duplicate_of_source_id": duplicate_of_source_id,
                    "duplicate_detection": "exact_or_high_confidence_near_duplicate.v1",
                }
            record["extraction_status"] = "pending" if should_prepare else "skipped"
            normalized.append(record)
        return normalized

    async def _extract_pending(self, pipeline_run_id: str) -> None:
        if self.config.max_extraction_cost_microusd is None:
            await self._extract_pending_impl(
                pipeline_run_id,
                historical_unmetered_cost_reservation_microusd=0,
            )
            return
        async with _corpus_extraction_budget_lock(self.database):
            historical_reservation = await self._historical_unmetered_cost_reservation_microusd(
                pipeline_run_id
            )
            await self._extract_pending_impl(
                pipeline_run_id,
                historical_unmetered_cost_reservation_microusd=historical_reservation,
            )

    async def _extract_pending_impl(
        self,
        pipeline_run_id: str,
        *,
        historical_unmetered_cost_reservation_microusd: int,
    ) -> None:
        async with self.database.session() as session:
            repository = CorpusRepository(session)
            posts = await repository.posts_for_extraction(
                limit=self.config.extraction_limit,
                include_failed=self.config.retry_failed,
            )
            lifetime_stats = (
                await repository.stats()
                if self.config.target_usable_experience_posts is not None
                or self.config.max_extraction_cost_microusd is not None
                else None
            )
            usable_experience_total = (
                lifetime_stats.usable_experience_posts
                if lifetime_stats is not None
                and self.config.target_usable_experience_posts is not None
                else 0
            )
            existing_extraction_cost_microusd = (
                lifetime_stats.extraction_cost_microusd if lifetime_stats is not None else 0
            )
        self.counters.extraction_candidates = len(posts)
        progress_lock = asyncio.Lock()

        async def extract_one(
            work_item: tuple[CorpusPost, int],
        ) -> _ExtractionWorkResult:
            post, reservation_microusd = work_item
            extraction_run = None
            attempts: Sequence[Any] = ()
            provider_started = False
            try:
                source = _source_post(post)
                input_sha256 = stable_sha256(source.model_payload())
                async with self.database.session() as session:
                    repository = CorpusRepository(session)
                    tracked_post = await session.get(CorpusPost, post.id)
                    if tracked_post is None:
                        raise LookupError(f"Corpus post {post.id!r} disappeared.")
                    extraction_run = await repository.begin_extraction(
                        pipeline_run_id=pipeline_run_id,
                        post=tracked_post,
                        provider="gemini",
                        model_id=self.config.model_id,
                        prompt_version=CORPUS_EXTRACTION_PROMPT_VERSION_LABEL,
                        input_sha256=input_sha256,
                    )
                if extraction_run is None:
                    return _ExtractionWorkResult(
                        _metadata_is_usable_f1_experience(post.source_metadata)
                    )
                provider_started = True
                result = await self.extractor.extract(source)
                attempts = result.attempts
                async with self.database.session() as session:
                    repository = CorpusRepository(session)
                    counts = await repository.persist_extraction(
                        extraction_run_id=extraction_run.id,
                        invocation_org_id=self.config.invocation_org_id,
                        result=result.extraction,
                        attempts=result.attempts,
                    )
            except CorpusExtractionFailed as exc:
                attempts = exc.attempts
                async with self.database.session() as session:
                    repository = CorpusRepository(session)
                    cost = await repository.fail_extraction(
                        extraction_run_id=extraction_run.id,
                        invocation_org_id=self.config.invocation_org_id,
                        attempts=exc.attempts,
                        error_detail=str(exc),
                    )
                async with progress_lock:
                    self.counters.extraction_failures += 1
                    self.counters.extraction_cost_microusd += cost
                    self._print_extraction_progress()
                if exc.fatal:
                    raise
                return _ExtractionWorkResult(
                    False,
                    _unmetered_cost_reservation_microusd(
                        reservation_microusd=reservation_microusd,
                        known_cost_microusd=cost,
                        attempts=attempts,
                        provider_started=provider_started,
                    ),
                )
            except Exception as exc:
                async with self.database.session() as session:
                    repository = CorpusRepository(session)
                    if extraction_run is None:
                        await repository.mark_post_failed(
                            post.id,
                            error_detail=type(exc).__name__,
                        )
                        cost = 0
                    else:
                        cost = await repository.fail_extraction(
                            extraction_run_id=extraction_run.id,
                            invocation_org_id=self.config.invocation_org_id,
                            attempts=attempts,
                            error_detail=type(exc).__name__,
                        )
                async with progress_lock:
                    self.counters.extraction_failures += 1
                    self.counters.extraction_cost_microusd += cost
                    self._print_extraction_progress()
                return _ExtractionWorkResult(
                    False,
                    _unmetered_cost_reservation_microusd(
                        reservation_microusd=reservation_microusd,
                        known_cost_microusd=cost,
                        attempts=attempts,
                        provider_started=provider_started,
                    ),
                )
            async with progress_lock:
                self.counters.extracted_posts += 1
                self.counters.questions += counts["questions"]
                self.counters.heuristic_evidence += counts["heuristics"]
                self.counters.tips += counts["tips"]
                self.counters.outcomes += counts["outcomes"]
                self.counters.extraction_cost_microusd += counts["cost_microusd"]
                self._print_extraction_progress()
            return _ExtractionWorkResult(
                _extraction_is_usable_f1_experience(result.extraction),
                _unmetered_cost_reservation_microusd(
                    reservation_microusd=reservation_microusd,
                    known_cost_microusd=counts["cost_microusd"],
                    attempts=attempts,
                    provider_started=provider_started,
                ),
            )

        concurrency = max(1, self.config.extraction_concurrency)
        offset = 0
        while offset < len(posts):
            stop_reason = _extraction_stop_reason(
                self.config,
                counters=self.counters,
                usable_experience_total=usable_experience_total,
                existing_extraction_cost_microusd=existing_extraction_cost_microusd,
                historical_unmetered_cost_reservation_microusd=(
                    historical_unmetered_cost_reservation_microusd
                ),
            )
            if stop_reason is not None:
                print(f"extraction stopped: {stop_reason}", flush=True)
                break
            batch = posts[offset : offset + concurrency]
            batch_reservations = [0] * len(batch)
            if self.config.max_extraction_cost_microusd is not None:
                remaining_budget = _remaining_extraction_budget_microusd(
                    self.config,
                    counters=self.counters,
                    existing_extraction_cost_microusd=existing_extraction_cost_microusd,
                    historical_unmetered_cost_reservation_microusd=(
                        historical_unmetered_cost_reservation_microusd
                    ),
                )
                assert remaining_budget is not None
                cache_metadata = self.model_client.explicit_cache_metadata
                observed_cached_tokens = int(cache_metadata.get("total_tokens") or 0)
                budgeted_batch: list[CorpusPost] = []
                batch_reservations = []
                reserved_microusd = 0
                for post in batch:
                    reservation = _extraction_cost_reservation_microusd(
                        _source_post(post),
                        pricing=self.config.pricing,
                        model_params=self.model_client.selection.params,
                        explicit_cache_ttl_seconds=self.config.explicit_cache_ttl_seconds,
                        observed_cached_tokens=observed_cached_tokens,
                    )
                    if reserved_microusd + reservation > remaining_budget:
                        break
                    budgeted_batch.append(post)
                    batch_reservations.append(reservation)
                    reserved_microusd += reservation
                batch = budgeted_batch
                if not batch:
                    print(
                        "extraction stopped: remaining lifetime cost budget is below "
                        "the conservative reservation for the next post",
                        flush=True,
                    )
                    break
                in_flight_reservation = self.counters.unmetered_cost_reservation_microusd + sum(
                    batch_reservations
                )
                self.counters.unmetered_cost_reservation_microusd = in_flight_reservation
                await self._persist_unmetered_cost_reservation(
                    pipeline_run_id,
                    in_flight_reservation,
                )
            batch_results = await map_bounded(
                list(zip(batch, batch_reservations, strict=True)),
                extract_one,
                concurrency=concurrency,
            )
            usable_experience_total += sum(result.usable_f1_experience for result in batch_results)
            if self.config.max_extraction_cost_microusd is not None:
                retained_reservation = (
                    self.counters.unmetered_cost_reservation_microusd
                    - sum(batch_reservations)
                    + sum(result.unmetered_cost_reservation_microusd for result in batch_results)
                )
                self.counters.unmetered_cost_reservation_microusd = max(
                    0,
                    retained_reservation,
                )
                await self._persist_unmetered_cost_reservation(
                    pipeline_run_id,
                    self.counters.unmetered_cost_reservation_microusd,
                )
            offset += len(batch)

    async def _historical_unmetered_cost_reservation_microusd(
        self,
        pipeline_run_id: str,
    ) -> int:
        async with self.database.session() as session:
            rows = (
                await session.scalars(
                    select(CorpusPipelineRun.counters).where(
                        CorpusPipelineRun.id != pipeline_run_id
                    )
                )
            ).all()
        return sum(
            _mapping_nonnegative_int(
                counters,
                "unmetered_cost_reservation_microusd",
            )
            for counters in rows
            if isinstance(counters, Mapping)
        )

    async def _persist_unmetered_cost_reservation(
        self,
        pipeline_run_id: str,
        reservation_microusd: int,
    ) -> None:
        async with self.database.session() as session:
            run = await session.get(CorpusPipelineRun, pipeline_run_id)
            if run is None:
                raise LookupError(f"Corpus pipeline run {pipeline_run_id!r} disappeared.")
            run.counters = {
                **dict(run.counters or {}),
                "unmetered_cost_reservation_microusd": max(
                    0,
                    reservation_microusd,
                ),
            }
            await session.commit()

    def _print_extraction_progress(self) -> None:
        completed = self.counters.extracted_posts + self.counters.extraction_failures
        if completed % 25 == 0 or completed == self.counters.extraction_candidates:
            print(
                f"extraction={completed}/{self.counters.extraction_candidates} "
                f"ok={self.counters.extracted_posts} failed={self.counters.extraction_failures} "
                f"cost_usd={self.counters.extraction_cost_microusd / 1_000_000:.4f}",
                flush=True,
            )

    async def _aggregate_and_load(self, pipeline_run_id: str) -> None:
        async with self.database.session() as session:
            repository = CorpusRepository(session)
            questions = await repository.extracted_questions()
            heuristics = await repository.extracted_heuristics()
            outcomes = await repository.extracted_outcomes()
            prior_question_assignments = await repository.existing_question_assignments()
            prior_heuristic_assignments = await repository.existing_heuristic_assignments()
        aggregated = aggregate_corpus(
            questions=questions,
            heuristics=heuristics,
            outcomes=outcomes,
            pipeline_run_id=pipeline_run_id,
            config=AggregationConfig(
                as_of=date.today(),
                minimum_question_archetypes=self.config.minimum_question_archetypes,
            ),
            prior_question_assignments=prior_question_assignments,
            prior_heuristic_assignments=prior_heuristic_assignments,
        )
        projections = project_question_bank_entries(aggregated["question_archetypes"])
        async with self.database.session() as session:
            repository = CorpusRepository(session)
            try:
                aggregate_counts = await repository.replace_aggregates(
                    pipeline_run_id=pipeline_run_id,
                    question_archetypes=aggregated["question_archetypes"],
                    heuristic_aggregates=aggregated["heuristic_aggregates"],
                    era_metrics=aggregated["era_metrics"],
                    question_assignments=aggregated["question_assignments"],
                    heuristic_assignments=aggregated["heuristic_assignments"],
                    commit=False,
                )
                self.counters.question_bank_rows_created = await repository.load_question_bank_v2(
                    projections,
                    commit=False,
                )
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
        self.counters.question_archetypes = aggregate_counts["question_archetypes"]
        self.counters.heuristics = aggregate_counts["heuristics"]
        self.counters.era_metrics = aggregate_counts["era_metrics"]

    async def audit(self) -> AuditResult:
        async with self.database.session() as session:
            repository = CorpusRepository(session)
            stats = await repository.stats()
            provenance_gaps = await repository.provenance_gaps()
            pii_leaks_by_table = await repository.pii_leaks_by_table()
        return AuditResult(
            stats=stats,
            provenance_gaps=provenance_gaps,
            pii_leaks=sum(pii_leaks_by_table.values()),
        )

    def _copy_stats(self, stats: CorpusStats) -> None:
        self.counters.question_archetypes = stats.question_archetypes
        self.counters.usable_experience_posts = stats.usable_experience_posts
        self.counters.heuristics = stats.heuristics
        self.counters.medium_high_heuristics = stats.medium_high_heuristics
        self.counters.questions = stats.questions
        self.counters.heuristic_evidence = stats.heuristic_evidence
        self.counters.tips = stats.tips
        self.counters.outcomes = stats.outcomes


@dataclass(frozen=True, slots=True)
class AuditResult:
    stats: CorpusStats
    provenance_gaps: Mapping[str, int]
    pii_leaks: int


def _raise_for_audit_findings(audit: AuditResult) -> None:
    provenance_gap_count = sum(max(0, int(count)) for count in audit.provenance_gaps.values())
    pii_leak_count = max(0, int(audit.pii_leaks))
    if provenance_gap_count or pii_leak_count:
        raise CorpusAuditFailed(
            "corpus audit failed: "
            f"provenance gaps={provenance_gap_count}; PII leaks={pii_leak_count}"
        )


def _source_post(post: CorpusPost) -> CorpusSourcePost:
    return CorpusSourcePost.model_validate(
        {
            "id": post.id,
            "source_platform": post.source_platform,
            "source_id": post.source_id,
            "source_url": post.source_url,
            "subreddit": post.subreddit,
            "title": post.title,
            "sanitized_text": post.sanitized_text,
            "top_comments": [
                {**comment, "score": max(0, int(comment.get("score", 0) or 0))}
                for comment in post.top_comments
            ],
            "post_type": post.post_type,
            "relevance_score": float(post.relevance_score),
            "score": max(0, post.score),
            "comment_count": post.comment_count,
            "source_created_at": post.source_created_at,
            "content_sha256": post.content_sha256,
            "pii_scrub_version": post.pii_scrub_version,
            "source_metadata": post.source_metadata,
        }
    )


def _selected_post_sort_key(item: tuple[dict[str, Any], Classification]) -> tuple[Any, ...]:
    post, classification = item
    title = str(post.get("title") or "")
    body = str(post.get("selftext") or post.get("body") or "")
    return (
        -classification.evidence_tier,
        -int(classification.has_strong_transcript_signal),
        -classification.signal_score,
        -_content_richness_score(title, body),
        -int(post.get("score") or 0),
        -int(post.get("num_comments") or 0),
        -float(post.get("created_utc") or 0),
        str(post.get("id") or ""),
    )


def _comment_target_source_ids(
    selected: Sequence[tuple[Mapping[str, Any], Classification]],
    *,
    completed_source_ids: frozenset[str],
    limit: int | None,
    failed_source_ids: frozenset[str] = frozenset(),
    retry_failed: bool = False,
    duplicate_source_ids: frozenset[str] = frozenset(),
) -> frozenset[str]:
    if limit is None:
        return frozenset(
            source_id
            for post, _classification in selected
            if (source_id := str(post.get("id") or "").strip())
            and source_id not in duplicate_source_ids
        )
    remaining = max(0, limit)
    targets: list[str] = []
    for post, _classification in selected:
        source_id = str(post.get("id") or "").strip()
        if (
            not source_id
            or source_id in completed_source_ids
            or source_id in duplicate_source_ids
            or (source_id in failed_source_ids and not retry_failed)
        ):
            continue
        if remaining <= 0:
            break
        targets.append(source_id)
        remaining -= 1
    return frozenset(targets)


def _duplicate_source_ids(
    selected: Sequence[tuple[Mapping[str, Any], Classification]],
) -> dict[str, str]:
    """Map exact and conservative near-duplicates to the best-ranked source."""

    exact_index: dict[str, str] = {}
    signature_index: dict[str, list[str]] = {}
    canonical_text: dict[str, str] = {}
    canonical_token_count: dict[str, int] = {}
    canonical_rank: dict[str, int] = {}
    duplicates: dict[str, str] = {}

    for post, _classification in selected:
        source_id = str(post.get("id") or "").strip()
        if not source_id:
            continue
        normalized = _canonical_duplicate_text(post)
        if not normalized:
            continue
        exact_key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        if canonical_source_id := exact_index.get(exact_key):
            duplicates[source_id] = canonical_source_id
            continue

        tokens = normalized.split()
        near_source_id = None
        signatures = _near_duplicate_signatures(tokens)
        candidate_ids = {
            candidate_id
            for signature in signatures
            for candidate_id in signature_index.get(signature, ())
        }
        for candidate_id in sorted(candidate_ids, key=canonical_rank.__getitem__):
            candidate_count = canonical_token_count[candidate_id]
            if min(len(tokens), candidate_count) / max(len(tokens), candidate_count) < 0.9:
                continue
            if (
                SequenceMatcher(
                    None,
                    normalized,
                    canonical_text[candidate_id],
                    autojunk=False,
                ).ratio()
                >= 0.94
            ):
                near_source_id = candidate_id
                break
        if near_source_id is not None:
            duplicates[source_id] = near_source_id
            continue

        exact_index[exact_key] = source_id
        canonical_text[source_id] = normalized
        canonical_token_count[source_id] = len(tokens)
        canonical_rank[source_id] = len(canonical_rank)
        for signature in signatures:
            signature_index.setdefault(signature, []).append(source_id)
    return duplicates


def _canonical_duplicate_text(post: Mapping[str, Any]) -> str:
    title = str(post.get("title") or "")
    body = str(post.get("selftext") or post.get("body") or "")
    text = re.sub(r"https?://\S+", " ", f"{title}\n{body}".casefold())
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _near_duplicate_signatures(tokens: Sequence[str]) -> tuple[str, ...]:
    if len(tokens) < 30:
        return ()
    shingles = {" ".join(tokens[index : index + 5]) for index in range(max(1, len(tokens) - 4))}
    hashed = sorted(
        hashlib.blake2b(value.encode(), digest_size=8).hexdigest() for value in shingles
    )
    return tuple(hashed[:12])


def _extraction_is_usable_f1_experience(extraction: Any) -> bool:
    payload = extraction if isinstance(extraction, Mapping) else extraction.model_dump(mode="json")
    classification = payload.get("classification")
    return _classification_is_usable_f1_experience(classification)


def _metadata_is_usable_f1_experience(metadata: Mapping[str, Any]) -> bool:
    return _classification_is_usable_f1_experience(metadata.get("model_classification"))


def _classification_is_usable_f1_experience(value: Any) -> bool:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if not isinstance(value, Mapping):
        return False
    primary_visa_class = str(value.get("primary_visa_class") or "").upper().replace("-", "")
    return (
        value.get("usable") is True
        and value.get("experience_bearing") is True
        and primary_visa_class == "F1"
    )


def _extraction_cost_reservation_microusd(
    source: CorpusSourcePost,
    *,
    pricing: Mapping[str, Any],
    model_params: Mapping[str, Any],
    explicit_cache_ttl_seconds: int,
    observed_cached_tokens: int = 0,
) -> int:
    """Return a conservative upper cost bound for extract plus repair.

    JSON byte lengths bound tokenizer byte-fallback tokens. The reservation also
    includes both configured output caps and a cache-creation storage charge, so
    a concurrency-sized batch can be admitted without crossing the run ceiling.
    """

    max_output_tokens = model_params.get("max_output_tokens")
    if (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
        or max_output_tokens <= 0
    ):
        raise ValueError("budgeted corpus extraction requires a positive integer max_output_tokens")
    if explicit_cache_ttl_seconds <= 0:
        raise ValueError("explicit cache TTL must be positive")

    input_rate = _reservation_pricing_rate(pricing, "input", required=True)
    cached_input_rate = _reservation_pricing_rate(
        pricing,
        "cached_input",
        default=input_rate,
    )
    output_rate = _reservation_pricing_rate(pricing, "output", required=True)
    cache_storage_rate = _reservation_pricing_rate(
        pricing,
        "cache_storage",
        default=Decimal("0"),
    )

    source_payload = source.model_payload()
    repair_detail = "x" * _MAX_REPAIR_DETAIL_LENGTH
    repair_subcode = "x" * _MAX_REPAIR_SUBCODE_LENGTH
    repair_payload = {
        **source_payload,
        "validation_retry": {
            "attempt": 1,
            "failure": repair_detail,
            "subcode": repair_subcode,
            "instruction": render_repair_prompt(
                repair_detail,
                validation_subcode=repair_subcode,
            ),
        },
    }
    first_request_tokens = _json_byte_length(source_payload) + _TOKEN_FRAMING_MARGIN
    repair_request_tokens = _json_byte_length(repair_payload) + _TOKEN_FRAMING_MARGIN
    cached_tokens = max(
        max(0, observed_cached_tokens),
        _cached_content_token_upper_bound(),
    )
    token_cost = (
        Decimal(first_request_tokens + repair_request_tokens) * input_rate
        + Decimal(cached_tokens * 2) * cached_input_rate
        + Decimal(max_output_tokens * 2) * output_rate
    )
    storage_hours = Decimal(explicit_cache_ttl_seconds + 3_600) / Decimal(3_600)
    cache_storage_cost = Decimal(cached_tokens) * storage_hours * cache_storage_rate
    return max(
        1,
        int((token_cost + cache_storage_cost).quantize(Decimal("1"), rounding=ROUND_CEILING)),
    )


def _json_byte_length(value: Mapping[str, Any]) -> int:
    serialized = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return len(serialized.encode("utf-8"))


@lru_cache(maxsize=1)
def _cached_content_token_upper_bound() -> int:
    schema_reference = (
        "Static structured-output schema reference. The dynamic source post is "
        "supplied separately for every request.\n"
        + json.dumps(
            CorpusExtractionEnvelope.model_json_schema(),
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    cached_bytes = len((render_extraction_prompt() + schema_reference).encode("utf-8"))
    return cached_bytes + _TOKEN_FRAMING_MARGIN


def _reservation_pricing_rate(
    pricing: Mapping[str, Any],
    direction: str,
    *,
    default: Decimal | None = None,
    required: bool = False,
) -> Decimal:
    candidates = (
        f"{direction}_per_million",
        f"{direction}_usd_per_million_tokens",
        f"{direction}_usd_per_million_tokens_hour",
        f"{direction}_usd_per_1m_tokens",
        f"{direction}_per_million_usd",
    )
    for key in candidates:
        value = pricing.get(key)
        if value is None:
            continue
        try:
            rate = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"invalid {direction} pricing rate") from exc
        if not rate.is_finite() or rate < 0:
            raise ValueError(f"invalid {direction} pricing rate")
        return rate
    if required:
        raise ValueError(f"missing {direction} pricing rate")
    return default if default is not None else Decimal("0")


def _unmetered_cost_reservation_microusd(
    *,
    reservation_microusd: int,
    known_cost_microusd: int,
    attempts: Sequence[Any],
    provider_started: bool,
) -> int:
    if reservation_microusd <= 0 or not provider_started:
        return 0
    if known_cost_microusd > 0 and _attempts_have_positive_usage(attempts):
        return 0
    return max(0, reservation_microusd - max(0, known_cost_microusd))


def _attempts_have_positive_usage(attempts: Sequence[Any]) -> bool:
    usage_fields = ("input_tokens", "cached_input_tokens", "output_tokens")
    return bool(attempts) and all(
        any(max(0, int(getattr(attempt, field, 0) or 0)) > 0 for field in usage_fields)
        for attempt in attempts
    )


def _mapping_nonnegative_int(value: Mapping[str, Any], key: str) -> int:
    candidate = value.get(key, 0)
    if isinstance(candidate, bool):
        return 0
    try:
        return max(0, int(candidate))
    except (TypeError, ValueError):
        return 0


def _remaining_extraction_budget_microusd(
    config: PipelineConfig,
    *,
    counters: PipelineCounters,
    existing_extraction_cost_microusd: int,
    historical_unmetered_cost_reservation_microusd: int = 0,
) -> int | None:
    if config.max_extraction_cost_microusd is None:
        return None
    committed = (
        max(0, existing_extraction_cost_microusd)
        + max(0, counters.extraction_cost_microusd)
        + max(0, counters.unmetered_cost_reservation_microusd)
        + max(0, historical_unmetered_cost_reservation_microusd)
    )
    return max(0, max(0, config.max_extraction_cost_microusd) - committed)


def _extraction_stop_reason(
    config: PipelineConfig,
    *,
    counters: PipelineCounters,
    usable_experience_total: int,
    existing_extraction_cost_microusd: int = 0,
    historical_unmetered_cost_reservation_microusd: int = 0,
) -> str | None:
    remaining_budget = _remaining_extraction_budget_microusd(
        config,
        counters=counters,
        existing_extraction_cost_microusd=existing_extraction_cost_microusd,
        historical_unmetered_cost_reservation_microusd=(
            historical_unmetered_cost_reservation_microusd
        ),
    )
    if remaining_budget == 0:
        return f"lifetime cost budget reached ({config.max_extraction_cost_microusd} microusd)"
    if config.target_usable_experience_posts is not None and usable_experience_total >= max(
        0, config.target_usable_experience_posts
    ):
        return (
            f"usable F1 experience target reached ({config.target_usable_experience_posts} posts)"
        )
    return None


def _top_comments(comments: Sequence[Mapping[str, Any]], *, limit: int) -> list[Mapping[str, Any]]:
    useful = [
        comment
        for comment in comments
        if str(comment.get("body") or "").strip().casefold() not in {"", "[deleted]", "[removed]"}
    ]
    useful.sort(
        key=lambda item: (
            -int(item.get("score") or 0),
            int(float(item.get("created_utc") or 0)),
            str(item.get("id") or ""),
        )
    )
    return useful[: max(0, limit)]


def _git_sha() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _reddit_credentials_present() -> bool:
    key_groups = (
        ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET"),
        ("REDDIT_USERNAME", "REDDIT_PASSWORD"),
    )
    return all(os.getenv(key, "").strip() for key in key_groups[0]) and all(
        os.getenv(key, "").strip() for key in key_groups[1]
    )
