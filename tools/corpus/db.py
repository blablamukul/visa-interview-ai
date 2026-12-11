from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Integer, case, cast, delete, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from tools.corpus.filtering import PII_SCRUB_VERSION, normalized_content_sha256
from tools.corpus.pii import (
    contains_direct_identifier,
    is_author_field,
    redact_text,
)
from tools.corpus.utils import canonical_json, parse_date, parse_datetime, stable_id, stable_sha256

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
    Organization,
    QuestionBankEntry,
)
from backend.app.models.base import new_id, utcnow


@dataclass(frozen=True, slots=True)
class InvocationAttempt:
    operation: str
    provider: str
    model_id: str
    input_sha256: str
    output_sha256: str | None
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    cost_microusd: int
    latency_ms: int
    status: str
    params: Mapping[str, Any]
    model_registry_version: int | None = None
    prompt_key: str | None = None
    prompt_version: int | None = None
    prompt_snapshot_sha256: str | None = None
    error_code: str | None = None
    error_detail: str | None = None


@dataclass(frozen=True, slots=True)
class CorpusStats:
    posts: int
    extracted_posts: int
    usable_experience_posts: int
    questions: int
    question_archetypes: int
    heuristic_evidence: int
    heuristics: int
    medium_high_heuristics: int
    tips: int
    outcomes: int
    ai_invocations: int
    extraction_cost_microusd: int


_PII_AUDIT_FIELDS: tuple[tuple[str, type[Any], tuple[str, ...]], ...] = (
    (
        "corpus_posts",
        CorpusPost,
        ("subreddit", "title", "sanitized_text", "top_comments", "source_metadata"),
    ),
    (
        "corpus_question_archetypes",
        CorpusQuestionArchetype,
        (
            "canonical_question",
            "topic",
            "phrasing_variants",
            "position_distribution",
            "followup_distribution",
            "era_distribution",
        ),
    ),
    (
        "corpus_questions",
        CorpusQuestion,
        (
            "evidence_quote",
            "canonical_question",
            "phrasing_variants",
            "topic",
            "followup_of_ref",
            "consulate",
        ),
    ),
    (
        "corpus_heuristics",
        CorpusHeuristic,
        (
            "claim",
            "topic",
            "profile_conditions",
            "trigger_pattern",
            "source_kind_counts",
            "era_distribution",
            "kill_reason",
        ),
    ),
    (
        "corpus_heuristic_evidence",
        CorpusHeuristicEvidence,
        (
            "claim",
            "topic",
            "profile_conditions",
            "trigger_pattern",
            "evidence_quotes",
            "post_outcome",
        ),
    ),
    (
        "corpus_tips",
        CorpusTip,
        ("advice", "topic", "applies_to_profile", "quality_signals", "evidence_quotes"),
    ),
    (
        "corpus_outcomes",
        CorpusOutcome,
        (
            "evidence_quote",
            "profile_sketch",
            "consulate",
            "refusal_reason_stated",
            "duration_hint",
        ),
    ),
    (
        "corpus_era_metrics",
        CorpusEraMetric,
        ("metric_type", "era_label", "dimensions"),
    ),
)

_AGGREGATE_ASSIGNMENT_HISTORY_KEY = "aggregate_assignment_history"
_AGGREGATE_ASSIGNMENT_HISTORY_LIMIT = 256
_AGGREGATE_REPLACEMENT_LOCK_ID = int.from_bytes(b"CORPAGG1", "big")


class CorpusRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def require_invocation_org(self, org_id: str) -> None:
        if await self._db.get(Organization, org_id) is None:
            raise RuntimeError(
                f"CORPUS_INVOCATION_ORG_ID={org_id!r} does not identify an organization."
            )

    async def start_pipeline_run(
        self,
        *,
        source_config: Mapping[str, Any],
        git_sha: str | None,
        run_kind: str = "refresh",
    ) -> CorpusPipelineRun:
        row = CorpusPipelineRun(
            run_kind=run_kind,
            status="running",
            source_config=dict(source_config),
            counters={},
            git_sha=git_sha,
        )
        self._db.add(row)
        await self._commit()
        return row

    async def finish_pipeline_run(
        self,
        run_id: str,
        *,
        counters: Mapping[str, Any],
        cost_microusd: int,
    ) -> None:
        row = await self._require_pipeline_run(run_id)
        row.status = "complete"
        row.counters = dict(counters)
        row.cost_microusd = max(0, cost_microusd)
        row.error_detail = None
        row.completed_at = utcnow()
        await self._commit()

    async def fail_pipeline_run(
        self,
        run_id: str,
        *,
        counters: Mapping[str, Any],
        cost_microusd: int,
        error_detail: str,
    ) -> None:
        row = await self._require_pipeline_run(run_id)
        row.status = "failed"
        row.counters = dict(counters)
        row.cost_microusd = max(0, cost_microusd)
        row.error_detail = _safe_error(error_detail)
        row.completed_at = utcnow()
        await self._commit()

    async def upsert_posts(self, records: Iterable[Mapping[str, Any]]) -> int:
        count = 0
        for chunk in _chunks((_post_values(record) for record in records), 250):
            if not chunk:
                continue
            source_keys = [(str(item["source_platform"]), str(item["source_id"])) for item in chunk]
            existing_rows = (
                await self._db.execute(
                    select(
                        CorpusPost.id,
                        CorpusPost.source_platform,
                        CorpusPost.source_id,
                        CorpusPost.content_sha256,
                    ).where(
                        tuple_(CorpusPost.source_platform, CorpusPost.source_id).in_(source_keys)
                    )
                )
            ).all()
            existing_by_source = {
                (source_platform, source_id): (post_id, content_sha256)
                for post_id, source_platform, source_id, content_sha256 in existing_rows
            }
            stale_artifact_post_ids: set[str] = set()
            assignment_history_post_ids: set[str] = set()
            for item in chunk:
                existing = existing_by_source.get(
                    (str(item["source_platform"]), str(item["source_id"]))
                )
                if existing is None:
                    continue
                post_id, existing_content_sha256 = existing
                metadata = item.get("source_metadata")
                is_duplicate = isinstance(metadata, Mapping) and bool(
                    metadata.get("duplicate_of_source_id")
                )
                content_will_change = item.get(
                    "extraction_status"
                ) != "skipped" and existing_content_sha256 != item.get("content_sha256")
                if is_duplicate or content_will_change:
                    stale_artifact_post_ids.add(post_id)
                if content_will_change and not is_duplicate:
                    assignment_history_post_ids.add(post_id)
            for post_id in assignment_history_post_ids:
                await self._remember_post_aggregate_assignments(post_id)
            if assignment_history_post_ids:
                await self._db.flush()
            statement = pg_insert(CorpusPost).values(chunk)
            excluded = statement.excluded
            content_changed = CorpusPost.content_sha256 != excluded.content_sha256
            intentionally_skipped = excluded.extraction_status == "skipped"
            is_duplicate = excluded.source_metadata.op("?")("duplicate_of_source_id")
            promote_skipped = (CorpusPost.extraction_status == "skipped") & (
                excluded.extraction_status == "pending"
            )
            incoming_metadata = excluded.source_metadata.op("-")("model_classification").op("-")(
                _AGGREGATE_ASSIGNMENT_HISTORY_KEY
            )
            history_preserved_metadata = case(
                (
                    CorpusPost.source_metadata.op("?")(_AGGREGATE_ASSIGNMENT_HISTORY_KEY),
                    incoming_metadata.op("||")(
                        func.jsonb_build_object(
                            _AGGREGATE_ASSIGNMENT_HISTORY_KEY,
                            CorpusPost.source_metadata[_AGGREGATE_ASSIGNMENT_HISTORY_KEY],
                        )
                    ),
                ),
                else_=incoming_metadata,
            )
            preserved_metadata = case(
                (
                    CorpusPost.source_metadata.op("?")("model_classification"),
                    history_preserved_metadata.op("||")(
                        func.jsonb_build_object(
                            "model_classification",
                            CorpusPost.source_metadata["model_classification"],
                        )
                    ),
                ),
                else_=history_preserved_metadata,
            )
            statement = statement.on_conflict_do_update(
                constraint="uq_corpus_posts_source",
                set_={
                    "source_url": excluded.source_url,
                    "subreddit": excluded.subreddit,
                    "title": excluded.title,
                    "sanitized_text": excluded.sanitized_text,
                    "top_comments": case(
                        (func.jsonb_array_length(excluded.top_comments) > 0, excluded.top_comments),
                        else_=CorpusPost.top_comments,
                    ),
                    "post_type": excluded.post_type,
                    "relevance_score": excluded.relevance_score,
                    "score": excluded.score,
                    "comment_count": excluded.comment_count,
                    "source_created_at": excluded.source_created_at,
                    "harvest_date": excluded.harvest_date,
                    "last_harvested_at": excluded.last_harvested_at,
                    "content_sha256": case(
                        (intentionally_skipped, CorpusPost.content_sha256),
                        else_=excluded.content_sha256,
                    ),
                    "pii_scrub_version": excluded.pii_scrub_version,
                    "source_metadata": case(
                        (is_duplicate, incoming_metadata),
                        (intentionally_skipped | ~content_changed, preserved_metadata),
                        else_=history_preserved_metadata,
                    ),
                    "extraction_status": case(
                        (is_duplicate, "skipped"),
                        (intentionally_skipped, CorpusPost.extraction_status),
                        (promote_skipped, excluded.extraction_status),
                        (content_changed, excluded.extraction_status),
                        else_=CorpusPost.extraction_status,
                    ),
                    "extracted_at": case(
                        (is_duplicate, None),
                        (intentionally_skipped, CorpusPost.extracted_at),
                        (content_changed, None),
                        else_=CorpusPost.extracted_at,
                    ),
                },
            )
            await self._db.execute(statement)
            for post_id in stale_artifact_post_ids:
                await self._delete_post_artifacts(post_id)
            count += len(chunk)
        await self._commit()
        return count

    async def rescrub_posts(self) -> dict[str, int]:
        """Transactionally apply the current PII scrub to persisted source posts."""

        try:
            initial_leaks = await self.pii_leaks_by_table()
            downstream_leaks = {
                table_name: count
                for table_name, count in initial_leaks.items()
                if table_name != "corpus_posts" and count
            }
            if downstream_leaks:
                details = ", ".join(
                    f"{table_name}={count}"
                    for table_name, count in sorted(downstream_leaks.items())
                )
                raise RuntimeError(
                    f"Refusing corpus_posts rescrub while downstream PII leaks remain: {details}."
                )

            posts = list(
                (
                    await self._db.scalars(
                        select(CorpusPost).order_by(CorpusPost.id).with_for_update()
                    )
                ).all()
            )
            changed = 0
            for post in posts:
                title = redact_text(post.title).strip()
                sanitized_text = redact_text(post.sanitized_text).strip()
                top_comments = _sanitized_list(post.top_comments or [])
                if not all(isinstance(comment, Mapping) for comment in top_comments):
                    raise TypeError(f"Corpus post {post.id!r} has a non-object top comment.")
                source_metadata = _sanitized_mapping(post.source_metadata or {})
                content_sha256 = normalized_content_sha256(
                    title,
                    sanitized_text,
                    top_comments,
                )
                if (
                    post.title == title
                    and post.sanitized_text == sanitized_text
                    and post.top_comments == top_comments
                    and post.source_metadata == source_metadata
                    and post.content_sha256 == content_sha256
                    and post.pii_scrub_version == PII_SCRUB_VERSION
                ):
                    continue
                post.title = title
                post.sanitized_text = sanitized_text
                post.top_comments = top_comments
                post.source_metadata = source_metadata
                post.content_sha256 = content_sha256
                post.pii_scrub_version = PII_SCRUB_VERSION
                changed += 1

            await self._db.flush()
            remaining_leaks = {
                table_name: count
                for table_name, count in (await self.pii_leaks_by_table()).items()
                if count
            }
            if remaining_leaks:
                details = ", ".join(
                    f"{table_name}={count}" for table_name, count in sorted(remaining_leaks.items())
                )
                raise RuntimeError(f"Corpus PII rescrub audit failed: {details}.")
            await self._db.commit()
            return {"scanned": len(posts), "changed": changed}
        except BaseException:
            await self._db.rollback()
            raise

    async def posts_for_extraction(
        self,
        *,
        limit: int | None = None,
        include_failed: bool = False,
    ) -> list[CorpusPost]:
        # A process crash can leave a post and its idempotent extraction run in
        # ``running``. Treat it as resumable work on the next invocation.
        statuses = ["pending", "running"]
        if include_failed:
            statuses.append("failed")
        selection_rank = CorpusPost.source_metadata.op("->")("selection_rank")
        evidence_tier = func.coalesce(
            cast(selection_rank.op("->>")("evidence_tier"), Integer),
            case(
                (CorpusPost.post_type == "officer_ama", 4),
                (CorpusPost.post_type == "interview_experience", 2),
                (CorpusPost.post_type == "question_compilation", 2),
                (CorpusPost.post_type == "rejection_analysis", 2),
                (CorpusPost.post_type == "tips", 1),
                else_=0,
            ),
        )
        strong_transcript_signal = func.coalesce(
            cast(selection_rank.op("->>")("strong_transcript_signal"), Integer),
            0,
        )
        signal_score = func.coalesce(
            cast(selection_rank.op("->>")("signal_score"), Integer),
            cast(CorpusPost.relevance_score * 24, Integer),
        )
        content_richness_score = func.coalesce(
            cast(selection_rank.op("->>")("content_richness_score"), Integer),
            func.length(CorpusPost.title)
            + func.length(CorpusPost.sanitized_text)
            + (CorpusPost.comment_count * 20),
        )
        statement = (
            select(CorpusPost)
            .where(
                CorpusPost.extraction_status.in_(statuses),
                func.nullif(
                    CorpusPost.source_metadata.op("->>")("duplicate_of_source_id"),
                    "",
                ).is_(None),
            )
            .order_by(
                evidence_tier.desc(),
                strong_transcript_signal.desc(),
                signal_score.desc(),
                content_richness_score.desc(),
                CorpusPost.score.desc(),
                CorpusPost.source_created_at.desc(),
                CorpusPost.source_id.asc(),
            )
        )
        if limit is not None:
            statement = statement.limit(max(0, limit))
        return list((await self._db.scalars(statement)).all())

    async def requeue_stale_extractions(self, *, prompt_version: str, model_id: str) -> int:
        """Requeue successes lacking the active prompt and model combination."""

        current_success = (
            select(CorpusExtractionRun.id)
            .where(
                CorpusExtractionRun.post_id == CorpusPost.id,
                CorpusExtractionRun.status == "succeeded",
                CorpusExtractionRun.prompt_version == prompt_version,
                CorpusExtractionRun.model_id == model_id,
            )
            .exists()
        )
        stale_post_ids = list(
            (
                await self._db.scalars(
                    select(CorpusPost.id).where(
                        CorpusPost.extraction_status == "succeeded",
                        ~current_success,
                    )
                )
            ).all()
        )
        if not stale_post_ids:
            return 0
        for post_id in stale_post_ids:
            await self._delete_post_artifacts(post_id, preserve_aggregate_history=True)
        await self._db.execute(
            update(CorpusPost)
            .where(CorpusPost.id.in_(stale_post_ids))
            .values(extraction_status="pending", extracted_at=None)
        )
        await self._commit()
        return len(stale_post_ids)

    async def purge_inactive_post_artifacts(self) -> int:
        """Remove receipts that no longer belong to a succeeded source post."""

        stale_post_ids: set[str] = set()
        for model in (CorpusQuestion, CorpusHeuristicEvidence, CorpusTip, CorpusOutcome):
            stale_post_ids.update(
                (
                    await self._db.scalars(
                        select(model.source_post_id)
                        .join(CorpusPost, CorpusPost.id == model.source_post_id)
                        .where(CorpusPost.extraction_status != "succeeded")
                    )
                ).all()
            )
        for post_id in stale_post_ids:
            await self._delete_post_artifacts(post_id)
        if stale_post_ids:
            await self._commit()
        return len(stale_post_ids)

    async def deactivate_unselected_posts(
        self,
        *,
        source_platform: str,
        subreddits: Sequence[str],
        selected_source_ids: frozenset[str],
    ) -> int:
        """Quarantine rows that no longer pass the deterministic source filter."""

        normalized_subreddits = [value.removeprefix("r/") for value in subreddits]
        rows = (
            await self._db.execute(
                select(CorpusPost.id, CorpusPost.source_id).where(
                    CorpusPost.source_platform == source_platform,
                    CorpusPost.subreddit.in_(normalized_subreddits),
                )
            )
        ).all()
        stale_post_ids = [
            post_id for post_id, source_id in rows if source_id not in selected_source_ids
        ]
        for post_id in stale_post_ids:
            await self._delete_post_artifacts(post_id)
        if stale_post_ids:
            await self._db.execute(
                update(CorpusPost)
                .where(CorpusPost.id.in_(stale_post_ids))
                .values(
                    extraction_status="skipped",
                    extracted_at=None,
                    source_metadata=(
                        CorpusPost.source_metadata.op("-")("model_classification")
                        .op("-")("last_extraction_error")
                        .op("||")(func.jsonb_build_object("selection_active", False))
                    ),
                )
            )
            await self._commit()
        return len(stale_post_ids)

    async def begin_extraction(
        self,
        *,
        pipeline_run_id: str,
        post: CorpusPost,
        provider: str,
        model_id: str,
        prompt_version: str,
        input_sha256: str,
    ) -> CorpusExtractionRun | None:
        idempotency_key = stable_sha256(
            {
                "post_id": post.id,
                "content_sha256": post.content_sha256,
                "provider": provider,
                "model_id": model_id,
                "prompt_version": prompt_version,
                "input_sha256": input_sha256,
            }
        )
        existing = await self._db.scalar(
            select(CorpusExtractionRun).where(
                CorpusExtractionRun.idempotency_key == idempotency_key
            )
        )
        if existing is not None and existing.status == "succeeded":
            post.extraction_status = "succeeded"
            post.extracted_at = existing.completed_at or post.extracted_at or utcnow()
            await self._commit()
            return None
        await self._delete_post_artifacts(post.id, preserve_aggregate_history=True)
        if existing is None:
            existing = CorpusExtractionRun(
                pipeline_run_id=pipeline_run_id,
                post_id=post.id,
                idempotency_key=idempotency_key,
                attempt=1,
                status="running",
                provider=provider,
                model_id=model_id,
                prompt_version=prompt_version,
                input_sha256=input_sha256,
            )
            self._db.add(existing)
        else:
            existing.pipeline_run_id = pipeline_run_id
            existing.attempt += 1
            existing.status = "running"
            existing.output_sha256 = None
            existing.ai_invocation_id = None
            existing.artifact_counts = {}
            existing.error_detail = None
            existing.completed_at = None
        post.extraction_status = "running"
        post.extraction_attempts += 1
        post.extracted_at = None
        post.source_metadata = {
            key: value
            for key, value in post.source_metadata.items()
            if key not in {"model_classification", "last_extraction_error"}
        }
        await self._commit()
        return existing

    async def persist_extraction(
        self,
        *,
        extraction_run_id: str,
        invocation_org_id: str,
        result: Any,
        attempts: Sequence[InvocationAttempt | Mapping[str, Any] | Any],
    ) -> dict[str, int]:
        run = await self._require_extraction_run(extraction_run_id)
        post = await self._require_post(run.post_id)
        payload = _as_mapping(result)
        invocation_ids: list[str] = []
        total_cost = 0
        for raw_attempt in attempts:
            attempt = _invocation_attempt(raw_attempt)
            invocation_id = new_id()
            invocation_ids.append(invocation_id)
            total_cost += max(0, attempt.cost_microusd)
            self._db.add(
                AIInvocation(
                    id=invocation_id,
                    org_id=invocation_org_id,
                    user_id=None,
                    session_id=None,
                    plan_id=None,
                    case_file_id=None,
                    case_file_version=None,
                    case_document_id=None,
                    extraction_run_id=None,
                    role="extractor",
                    operation=attempt.operation,
                    provider=attempt.provider,
                    model_id=attempt.model_id,
                    model_registry_version=attempt.model_registry_version,
                    params_json={
                        **dict(attempt.params),
                        "cached_input_tokens": attempt.cached_input_tokens,
                        "corpus_post_id": post.id,
                        "corpus_extraction_run_id": run.id,
                        "corpus_pipeline_run_id": run.pipeline_run_id,
                    },
                    prompt_key=attempt.prompt_key,
                    prompt_version=attempt.prompt_version,
                    prompt_snapshot_sha256=attempt.prompt_snapshot_sha256,
                    input_sha256=attempt.input_sha256,
                    output_sha256=attempt.output_sha256,
                    input_tokens=max(0, attempt.input_tokens),
                    output_tokens=max(0, attempt.output_tokens),
                    cost_microusd=max(0, attempt.cost_microusd),
                    latency_ms=max(0, attempt.latency_ms),
                    status=attempt.status,
                    error_code=attempt.error_code,
                    error_detail=_safe_error(attempt.error_detail),
                    completed_at=utcnow(),
                )
            )

        await self._delete_post_artifacts(post.id, preserve_aggregate_history=True)
        counts = self._add_artifacts(post=post, run=run, payload=payload)
        classification = _as_mapping(payload.get("classification", {}))
        if classification:
            source_metadata = _sanitized_mapping(
                {
                    **post.source_metadata,
                    "model_classification": {
                        "primary_visa_class": str(
                            classification.get("primary_visa_class", "") or ""
                        ),
                        "usable": bool(classification.get("usable", False)),
                        "experience_bearing": bool(classification.get("experience_bearing", False)),
                        "confidence": float(classification.get("confidence", 0) or 0),
                        "rationale": redact_text(str(classification.get("rationale", ""))),
                        "evidence_quote": redact_text(
                            str(classification.get("evidence_quote", ""))
                        ),
                    },
                }
            )
            _assert_pii_safe("corpus_posts", source_metadata)
            post.source_metadata = source_metadata
        run.status = "succeeded"
        run.output_sha256 = stable_sha256(payload)
        run.ai_invocation_id = invocation_ids[-1] if invocation_ids else None
        run.artifact_counts = counts
        run.error_detail = None
        run.completed_at = utcnow()
        post.extraction_status = "succeeded"
        post.extracted_at = utcnow()
        await self._commit()
        return {**counts, "cost_microusd": total_cost}

    async def fail_extraction(
        self,
        *,
        extraction_run_id: str,
        invocation_org_id: str,
        attempts: Sequence[InvocationAttempt | Mapping[str, Any] | Any],
        error_detail: str,
    ) -> int:
        run = await self._require_extraction_run(extraction_run_id)
        post = await self._require_post(run.post_id)
        invocation_ids: list[str] = []
        cost = 0
        for raw_attempt in attempts:
            attempt = _invocation_attempt(raw_attempt)
            invocation_id = new_id()
            invocation_ids.append(invocation_id)
            cost += max(0, attempt.cost_microusd)
            self._db.add(
                AIInvocation(
                    id=invocation_id,
                    org_id=invocation_org_id,
                    role="extractor",
                    operation=attempt.operation,
                    provider=attempt.provider,
                    model_id=attempt.model_id,
                    model_registry_version=attempt.model_registry_version,
                    params_json={
                        **dict(attempt.params),
                        "cached_input_tokens": attempt.cached_input_tokens,
                        "corpus_post_id": post.id,
                        "corpus_extraction_run_id": run.id,
                        "corpus_pipeline_run_id": run.pipeline_run_id,
                    },
                    prompt_key=attempt.prompt_key,
                    prompt_version=attempt.prompt_version,
                    prompt_snapshot_sha256=attempt.prompt_snapshot_sha256,
                    input_sha256=attempt.input_sha256,
                    output_sha256=attempt.output_sha256,
                    input_tokens=max(0, attempt.input_tokens),
                    output_tokens=max(0, attempt.output_tokens),
                    cost_microusd=max(0, attempt.cost_microusd),
                    latency_ms=max(0, attempt.latency_ms),
                    status=attempt.status,
                    error_code=attempt.error_code,
                    error_detail=_safe_error(attempt.error_detail),
                    completed_at=utcnow(),
                )
            )
        run.status = "failed"
        run.ai_invocation_id = invocation_ids[-1] if invocation_ids else None
        run.error_detail = _safe_error(error_detail)
        run.completed_at = utcnow()
        post.extraction_status = "failed"
        await self._commit()
        return cost

    async def mark_post_failed(self, post_id: str, *, error_detail: str) -> None:
        post = await self._require_post(post_id)
        post.extraction_status = "failed"
        post.extraction_attempts += 1
        post.extracted_at = None
        post.source_metadata = {
            **post.source_metadata,
            "last_extraction_error": _safe_error(error_detail),
        }
        await self._commit()

    async def extracted_questions(self) -> list[dict[str, Any]]:
        rows = (
            await self._db.scalars(
                select(CorpusQuestion)
                .join(CorpusPost, CorpusPost.id == CorpusQuestion.source_post_id)
                .where(CorpusPost.extraction_status == "succeeded")
            )
        ).all()
        return [_model_dict(row) for row in rows]

    async def extracted_heuristics(self) -> list[dict[str, Any]]:
        rows = (
            await self._db.scalars(
                select(CorpusHeuristicEvidence)
                .join(CorpusPost, CorpusPost.id == CorpusHeuristicEvidence.source_post_id)
                .where(CorpusPost.extraction_status == "succeeded")
            )
        ).all()
        return [_model_dict(row) for row in rows]

    async def extracted_outcomes(self) -> list[dict[str, Any]]:
        rows = (
            await self._db.scalars(
                select(CorpusOutcome)
                .join(CorpusPost, CorpusPost.id == CorpusOutcome.source_post_id)
                .where(CorpusPost.extraction_status == "succeeded")
            )
        ).all()
        return [_model_dict(row) for row in rows]

    async def existing_question_assignments(self) -> dict[str, str]:
        rows = (
            await self._db.execute(
                select(
                    CorpusQuestion.id,
                    CorpusQuestion.source_post_id,
                    CorpusQuestion.archetype_id,
                    CorpusQuestion.evidence_quote,
                    CorpusQuestion.sequence_index,
                    CorpusPost.source_metadata,
                ).join(CorpusPost, CorpusPost.id == CorpusQuestion.source_post_id)
            )
        ).all()
        assignments: dict[str, str] = {}
        pending: dict[tuple[str, str], list[str]] = defaultdict(list)
        candidates: dict[tuple[str, str], set[str]] = defaultdict(set)
        direct_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
        for (
            question_id,
            source_post_id,
            archetype_id,
            evidence_quote,
            sequence_index,
            metadata,
        ) in rows:
            receipt_key = _question_assignment_receipt_key(evidence_quote, sequence_index)
            group_key = (str(source_post_id), receipt_key)
            history = _assignment_history_bucket(metadata, "questions")
            candidates[group_key].update(history.get(receipt_key, ()))
            if archetype_id is not None:
                resolved_id = str(archetype_id)
                assignments[str(question_id)] = resolved_id
                direct_ids[group_key].add(resolved_id)
            else:
                pending[group_key].append(str(question_id))
        for group_key in sorted(pending):
            available_ids = sorted(candidates[group_key] - direct_ids[group_key])
            for question_id, aggregate_id in zip(
                sorted(pending[group_key]),
                available_ids,
                strict=False,
            ):
                assignments[question_id] = aggregate_id
        return assignments

    async def existing_heuristic_assignments(self) -> dict[str, str]:
        rows = (
            await self._db.execute(
                select(
                    CorpusHeuristicEvidence.id,
                    CorpusHeuristicEvidence.source_post_id,
                    CorpusHeuristicEvidence.heuristic_id,
                    CorpusHeuristicEvidence.evidence_quotes,
                    CorpusHeuristicEvidence.direction,
                    CorpusPost.source_metadata,
                ).join(CorpusPost, CorpusPost.id == CorpusHeuristicEvidence.source_post_id)
            )
        ).all()
        assignments: dict[str, str] = {}
        pending: dict[tuple[str, str], list[str]] = defaultdict(list)
        candidates: dict[tuple[str, str], set[str]] = defaultdict(set)
        direct_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
        for (
            evidence_id,
            source_post_id,
            heuristic_id,
            evidence_quotes,
            direction,
            metadata,
        ) in rows:
            receipt_key = _heuristic_assignment_receipt_key(evidence_quotes, direction)
            group_key = (str(source_post_id), receipt_key)
            history = _assignment_history_bucket(metadata, "heuristics")
            candidates[group_key].update(history.get(receipt_key, ()))
            if heuristic_id is not None:
                resolved_id = str(heuristic_id)
                assignments[str(evidence_id)] = resolved_id
                direct_ids[group_key].add(resolved_id)
            else:
                pending[group_key].append(str(evidence_id))
        for group_key in sorted(pending):
            available_ids = sorted(candidates[group_key] - direct_ids[group_key])
            for evidence_id, aggregate_id in zip(
                sorted(pending[group_key]),
                available_ids,
                strict=False,
            ):
                assignments[evidence_id] = aggregate_id
        return assignments

    async def replace_aggregates(
        self,
        *,
        pipeline_run_id: str,
        question_archetypes: Sequence[Mapping[str, Any] | Any],
        heuristic_aggregates: Sequence[Mapping[str, Any] | Any],
        era_metrics: Sequence[Mapping[str, Any] | Any],
        question_assignments: Mapping[str, str],
        heuristic_assignments: Mapping[str, str],
        commit: bool = True,
    ) -> dict[str, int]:
        await self._db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": _AGGREGATE_REPLACEMENT_LOCK_ID},
        )
        try:
            return await self._replace_aggregates_locked(
                pipeline_run_id=pipeline_run_id,
                question_archetypes=question_archetypes,
                heuristic_aggregates=heuristic_aggregates,
                era_metrics=era_metrics,
                question_assignments=question_assignments,
                heuristic_assignments=heuristic_assignments,
                commit=commit,
            )
        except Exception:
            await self._db.rollback()
            raise

    async def _replace_aggregates_locked(
        self,
        *,
        pipeline_run_id: str,
        question_archetypes: Sequence[Mapping[str, Any] | Any],
        heuristic_aggregates: Sequence[Mapping[str, Any] | Any],
        era_metrics: Sequence[Mapping[str, Any] | Any],
        question_assignments: Mapping[str, str],
        heuristic_assignments: Mapping[str, str],
        commit: bool,
    ) -> dict[str, int]:
        question_items = [_as_mapping(raw) for raw in question_archetypes]
        question_id_list = [str(item["id"]) for item in question_items]
        if len(question_id_list) != len(set(question_id_list)):
            raise ValueError("Question aggregation produced duplicate archetype IDs.")
        question_ids = set(question_id_list)
        unknown_question_targets = set(question_assignments.values()) - question_ids
        if unknown_question_targets:
            raise ValueError(
                "Question assignments target aggregates outside this refresh: "
                f"{sorted(unknown_question_targets)!r}."
            )
        prior_question_assignments = await self.existing_question_assignments()
        existing_question_rows = list(
            (await self._db.scalars(select(CorpusQuestionArchetype))).all()
        )
        existing_question_by_id = {str(row.id): row for row in existing_question_rows}
        question_contributors: dict[str, set[str]] = {}
        for raw_id, aggregate_id in question_assignments.items():
            prior_id = prior_question_assignments.get(str(raw_id))
            if prior_id:
                question_contributors.setdefault(str(aggregate_id), set()).add(prior_id)
        question_curation_events = list(
            (
                await self._db.scalars(
                    select(CorpusCurationEvent)
                    .where(CorpusCurationEvent.entity_type == "question_archetype")
                    .order_by(CorpusCurationEvent.created_at, CorpusCurationEvent.id)
                )
            ).all()
        )
        question_active_overrides: dict[str, bool] = {}
        question_active_events: dict[str, CorpusCurationEvent] = {}
        for event in question_curation_events:
            after = event.after_json if isinstance(event.after_json, Mapping) else {}
            if isinstance(after.get("active"), bool):
                question_active_overrides[str(event.entity_id)] = bool(after["active"])
                question_active_events[str(event.entity_id)] = event
            elif event.action == "activated":
                question_active_overrides[str(event.entity_id)] = True
                question_active_events[str(event.entity_id)] = event
            elif event.action == "deactivated":
                question_active_overrides[str(event.entity_id)] = False
                question_active_events[str(event.entity_id)] = event
        current_question_rows: dict[str, CorpusQuestionArchetype] = {}
        for item in question_items:
            archetype_id = str(item["id"])
            row = existing_question_by_id.get(archetype_id)
            if row is None:
                row = CorpusQuestionArchetype(id=archetype_id)
                self._db.add(row)
            current_question_rows[archetype_id] = row
            values = {
                "visa_type": redact_text(str(item.get("visa_type", "F1"))),
                "version": int(item.get("version", 2)),
                "canonical_question": redact_text(str(item["canonical_question"])),
                "topic": redact_text(str(item["topic"])),
                "phrasing_variants": [
                    redact_text(str(value)) for value in item.get("phrasing_variants", [])
                ],
                "frequency_count": int(item.get("frequency_count", 0)),
                "source_post_count": int(item.get("source_post_count", 0)),
                "weighted_frequency": Decimal(str(item.get("weighted_frequency", 0))),
                "position_distribution": _sanitized_mapping(item.get("position_distribution", {})),
                "followup_distribution": _sanitized_mapping(item.get("followup_distribution", {})),
                "era_distribution": _sanitized_mapping(item.get("era_distribution", {})),
            }
            _assert_pii_safe("corpus_question_archetypes", values)
            row.visa_type = values["visa_type"]
            row.version = values["version"]
            row.canonical_question = values["canonical_question"]
            row.topic = values["topic"]
            row.phrasing_variants = values["phrasing_variants"]
            row.frequency_count = values["frequency_count"]
            row.source_post_count = values["source_post_count"]
            row.weighted_frequency = values["weighted_frequency"]
            row.position_distribution = values["position_distribution"]
            row.followup_distribution = values["followup_distribution"]
            row.era_distribution = values["era_distribution"]
            contributor_ids = set(question_contributors.get(archetype_id, set()))
            if archetype_id in existing_question_by_id:
                contributor_ids.add(archetype_id)
            inherited_manual_deactivation = any(
                question_active_overrides.get(contributor_id) is False
                for contributor_id in contributor_ids
            )
            if inherited_manual_deactivation:
                row.active = False
                if question_active_overrides.get(archetype_id) is not False:
                    source_event = max(
                        (
                            question_active_events[contributor_id]
                            for contributor_id in contributor_ids
                            if question_active_overrides.get(contributor_id) is False
                        ),
                        key=lambda event: (event.created_at, event.id),
                    )
                    self._db.add(
                        CorpusCurationEvent(
                            entity_type="question_archetype",
                            entity_id=archetype_id,
                            action="inherited_deactivation",
                            actor_user_id=source_event.actor_user_id,
                            before_json={"active": bool(item.get("active", True))},
                            after_json={
                                "active": False,
                                "inherited_from": source_event.entity_id,
                            },
                        )
                    )
                    question_active_overrides[archetype_id] = False
            elif archetype_id in question_active_overrides:
                row.active = question_active_overrides[archetype_id]
            else:
                row.active = bool(item.get("active", True))
            row.updated_at = utcnow()
        stale_question_statement = select(CorpusQuestionArchetype)
        if question_ids:
            stale_question_statement = stale_question_statement.where(
                CorpusQuestionArchetype.id.not_in(question_ids)
            )
        stale_question_rows = list((await self._db.scalars(stale_question_statement)).all())
        current_bank_entry_ids = set(question_ids)
        current_bank_entry_ids.update(
            str(row.question_bank_entry_id)
            for row in current_question_rows.values()
            if row.question_bank_entry_id
        )
        for stale_row in stale_question_rows:
            stale_row.active = False
            stale_row.updated_at = utcnow()
            stale_bank_entry_id = str(stale_row.question_bank_entry_id or stale_row.id)
            if stale_bank_entry_id not in current_bank_entry_ids:
                await self._db.execute(
                    update(QuestionBankEntry)
                    .where(QuestionBankEntry.id == stale_bank_entry_id)
                    .values(active=False)
                )

        heuristic_items = [_as_mapping(raw) for raw in heuristic_aggregates]
        heuristic_id_list = [str(item["id"]) for item in heuristic_items]
        if len(heuristic_id_list) != len(set(heuristic_id_list)):
            raise ValueError("Heuristic aggregation produced duplicate aggregate IDs.")
        heuristic_ids = set(heuristic_id_list)
        unknown_heuristic_targets = set(heuristic_assignments.values()) - heuristic_ids
        if unknown_heuristic_targets:
            raise ValueError(
                "Heuristic assignments target aggregates outside this refresh: "
                f"{sorted(unknown_heuristic_targets)!r}."
            )
        prior_heuristic_assignments = await self.existing_heuristic_assignments()
        existing_heuristic_rows = list((await self._db.scalars(select(CorpusHeuristic))).all())
        existing_heuristic_by_id = {str(row.id): row for row in existing_heuristic_rows}
        heuristic_states = {
            str(row.id): {
                "id": str(row.id),
                "manual_tier_override": row.manual_tier_override,
                "killed": bool(row.killed),
                "kill_reason": row.kill_reason,
                "curated_by_user_id": row.curated_by_user_id,
                "curated_at": row.curated_at,
            }
            for row in existing_heuristic_rows
        }
        heuristic_contributors: dict[str, set[str]] = {}
        for raw_id, aggregate_id in heuristic_assignments.items():
            prior_id = prior_heuristic_assignments.get(str(raw_id))
            if prior_id:
                heuristic_contributors.setdefault(str(aggregate_id), set()).add(prior_id)
        tier_rank = {"low": 0, "medium": 1, "high": 2}

        def curation_order(state: Mapping[str, Any]) -> tuple[str, str]:
            curated_at = state.get("curated_at")
            return (
                str(curated_at.isoformat() if curated_at is not None else ""),
                str(state.get("id") or ""),
            )

        for item in heuristic_items:
            heuristic_id = str(item["id"])
            row = existing_heuristic_by_id.get(heuristic_id)
            if row is None:
                row = CorpusHeuristic(id=heuristic_id)
                self._db.add(row)
            automated_tier = str(item.get("automated_confidence_tier", item["confidence_tier"]))
            values = {
                "claim": redact_text(str(item["claim"])),
                "direction": str(item["direction"]),
                "topic": redact_text(str(item["topic"])),
                "profile_conditions": _sanitized_mapping(item.get("profile_conditions", {})),
                "trigger_pattern": _json_object(item.get("trigger_pattern", {}), key="pattern"),
                "corroboration_count": int(item.get("corroboration_count", 0)),
                "source_post_count": int(item.get("source_post_count", 0)),
                "direction_consistency": Decimal(str(item.get("direction_consistency", 0))),
                "source_kind_counts": _sanitized_mapping(item.get("source_kind_counts", {})),
                "era_distribution": _sanitized_mapping(item.get("era_distribution", {})),
            }
            _assert_pii_safe("corpus_heuristics", values)
            row.claim = values["claim"]
            row.direction = values["direction"]
            row.topic = values["topic"]
            row.profile_conditions = values["profile_conditions"]
            row.trigger_pattern = values["trigger_pattern"]
            row.corroboration_count = values["corroboration_count"]
            row.source_post_count = values["source_post_count"]
            row.direction_consistency = values["direction_consistency"]
            row.source_kind_counts = values["source_kind_counts"]
            row.era_distribution = values["era_distribution"]
            row.automated_confidence_tier = automated_tier
            contributor_ids = set(heuristic_contributors.get(heuristic_id, set()))
            if heuristic_id in heuristic_states:
                contributor_ids.add(heuristic_id)
            contributor_states = [
                heuristic_states[contributor_id]
                for contributor_id in sorted(contributor_ids)
                if contributor_id in heuristic_states
            ]
            manual_tiers = [
                str(state["manual_tier_override"])
                for state in contributor_states
                if state["manual_tier_override"] in tier_rank
            ]
            incoming_manual_tier = item.get("manual_tier_override")
            if incoming_manual_tier in tier_rank:
                manual_tiers.append(str(incoming_manual_tier))
            row.manual_tier_override = (
                min(manual_tiers, key=tier_rank.__getitem__) if manual_tiers else None
            )
            row.killed = bool(item.get("killed", False)) or any(
                bool(state["killed"]) for state in contributor_states
            )
            manual_driver_candidates = [
                state
                for state in contributor_states
                if state["manual_tier_override"] == row.manual_tier_override
            ]
            killed_driver_candidates = [state for state in contributor_states if state["killed"]]
            killed_with_reason = [
                state for state in killed_driver_candidates if state["kill_reason"]
            ]
            state_driver: Mapping[str, Any] | None = None
            if row.killed:
                if killed_with_reason:
                    state_driver = max(killed_with_reason, key=curation_order)
                    row.kill_reason = str(state_driver["kill_reason"])
                elif killed_driver_candidates:
                    state_driver = max(killed_driver_candidates, key=curation_order)
                    row.kill_reason = _optional_text(item.get("kill_reason"))
                else:
                    row.kill_reason = _optional_text(item.get("kill_reason"))
            else:
                row.kill_reason = None
            if state_driver is None and manual_driver_candidates:
                state_driver = max(manual_driver_candidates, key=curation_order)
            if state_driver is not None:
                row.curated_by_user_id = state_driver["curated_by_user_id"]
                row.curated_at = state_driver["curated_at"]
            row.confidence_tier = row.manual_tier_override or automated_tier
            row.updated_at = utcnow()

        stale_heuristic_statement = delete(CorpusHeuristic)
        if heuristic_ids:
            stale_heuristic_statement = stale_heuristic_statement.where(
                CorpusHeuristic.id.not_in(heuristic_ids)
            )
        await self._db.execute(stale_heuristic_statement)

        await self._db.execute(delete(CorpusEraMetric))
        for raw in era_metrics:
            item = _as_mapping(raw)
            dimensions = _sanitized_mapping(item.get("dimensions", {}))
            metric_type = redact_text(str(item["metric_type"]))
            era_label = redact_text(str(item["era_label"]))
            _assert_pii_safe(
                "corpus_era_metrics",
                {
                    "metric_type": metric_type,
                    "era_label": era_label,
                    "dimensions": dimensions,
                },
            )
            dimensions_sha256 = stable_sha256(dimensions)
            self._db.add(
                CorpusEraMetric(
                    id=str(
                        item.get("id")
                        or stable_id("cem_", metric_type, era_label, dimensions_sha256)
                    ),
                    pipeline_run_id=pipeline_run_id,
                    metric_type=metric_type,
                    era_label=era_label,
                    period_start=parse_date(item["period_start"]),
                    period_end=parse_date(item["period_end"]),
                    dimensions=dimensions,
                    dimensions_sha256=dimensions_sha256,
                    sample_count=int(item.get("sample_count", 0)),
                    raw_value=Decimal(str(item.get("raw_value", 0))),
                    weighted_value=Decimal(str(item.get("weighted_value", 0))),
                )
            )

        await self._replace_raw_aggregate_assignments(
            CorpusQuestion,
            CorpusQuestion.archetype_id,
            question_assignments,
        )
        await self._replace_raw_aggregate_assignments(
            CorpusHeuristicEvidence,
            CorpusHeuristicEvidence.heuristic_id,
            heuristic_assignments,
        )
        if commit:
            await self._commit()
        else:
            await self._db.flush()
        return {
            "question_archetypes": len(question_ids),
            "heuristics": len(heuristic_ids),
            "era_metrics": len(era_metrics),
        }

    async def load_question_bank_v2(
        self,
        projections: Sequence[Mapping[str, Any] | Any],
        *,
        commit: bool = True,
    ) -> int:
        loaded = 0
        for raw in projections:
            item = _as_mapping(raw)
            entry_id = str(item["id"])
            existing_entries = list(
                (
                    await self._db.scalars(
                        select(QuestionBankEntry)
                        .where(QuestionBankEntry.id == entry_id)
                        .order_by(QuestionBankEntry.version)
                    )
                ).all()
            )
            latest = existing_entries[-1] if existing_entries else None
            archetype_id = str(item.get("corpus_archetype_id", ""))
            archetype = (
                await self._db.get(CorpusQuestionArchetype, archetype_id) if archetype_id else None
            )
            effective_active = (
                archetype.active if archetype is not None else bool(item.get("active", True))
            )
            content = {
                "visa_type": redact_text(str(item.get("visa_type", "F1"))),
                "category": redact_text(str(item["category"])),
                "question_text": redact_text(str(item["question_text"])),
                "intent": redact_text(str(item["intent"])),
                "follow_up_chains": _sanitized_list(item["follow_up_chains"]),
                "trigger_conditions": _sanitized_mapping(item.get("trigger_conditions", {})),
                "red_flag_mappings": _sanitized_mapping(item.get("red_flag_mappings", {})),
                "difficulty": item.get("difficulty", 2),
                "source_notes": _optional_text(item.get("source_notes")),
            }
            _assert_pii_safe("question_bank_entries", content)
            content_hash = stable_sha256(content)
            latest_hash = _question_bank_content_hash(latest) if latest is not None else None
            if latest is not None and latest_hash == content_hash:
                bank_entry = latest
            else:
                version = max(2, (latest.version + 1) if latest is not None else 2)
                bank_entry = QuestionBankEntry(
                    id=entry_id,
                    version=version,
                    visa_type=str(content["visa_type"]),
                    category=str(content["category"]),
                    question_text=redact_text(str(content["question_text"])),
                    intent=redact_text(str(content["intent"])),
                    follow_up_chains=list(content["follow_up_chains"]),
                    trigger_conditions=dict(content["trigger_conditions"]),
                    red_flag_mappings=dict(content["red_flag_mappings"]),
                    difficulty=int(content["difficulty"]),
                    active=effective_active,
                    source_notes=str(content["source_notes"] or ""),
                )
                self._db.add(bank_entry)
                loaded += 1
            for entry in existing_entries:
                entry.active = effective_active and entry.version == bank_entry.version
            bank_entry.active = effective_active
            if archetype is not None:
                archetype.question_bank_entry_id = bank_entry.id
                archetype.question_bank_version = bank_entry.version
        if commit:
            await self._commit()
        else:
            await self._db.flush()
        return loaded

    async def stats(self) -> CorpusStats:
        async def count(model: type[Any], *conditions: Any) -> int:
            statement = select(func.count()).select_from(model)
            if conditions:
                statement = statement.where(*conditions)
            return int(await self._db.scalar(statement) or 0)

        cost = int(
            await self._db.scalar(
                select(func.coalesce(func.sum(AIInvocation.cost_microusd), 0)).where(
                    _is_corpus_extraction_operation()
                )
            )
            or 0
        )
        extracted_metadata = (
            await self._db.scalars(
                select(CorpusPost.source_metadata).where(
                    CorpusPost.extraction_status == "succeeded"
                )
            )
        ).all()
        usable_experience_posts = sum(
            1
            for metadata in extracted_metadata
            if isinstance(metadata, Mapping)
            and isinstance(metadata.get("model_classification"), Mapping)
            and metadata["model_classification"].get("usable") is True
            and metadata["model_classification"].get("experience_bearing") is True
            and str(metadata["model_classification"].get("primary_visa_class") or "")
            .upper()
            .replace("-", "")
            == "F1"
        )
        return CorpusStats(
            posts=await count(CorpusPost),
            extracted_posts=await count(CorpusPost, CorpusPost.extraction_status == "succeeded"),
            usable_experience_posts=usable_experience_posts,
            questions=await count(CorpusQuestion),
            question_archetypes=await count(
                CorpusQuestionArchetype,
                CorpusQuestionArchetype.active.is_(True),
            ),
            heuristic_evidence=await count(CorpusHeuristicEvidence),
            heuristics=await count(CorpusHeuristic),
            medium_high_heuristics=await count(
                CorpusHeuristic,
                CorpusHeuristic.confidence_tier.in_(["medium", "high"]),
                CorpusHeuristic.killed.is_(False),
            ),
            tips=await count(CorpusTip),
            outcomes=await count(CorpusOutcome),
            ai_invocations=await count(
                AIInvocation,
                _is_corpus_extraction_operation(),
            ),
            extraction_cost_microusd=cost,
        )

    async def provenance_gaps(self) -> dict[str, int]:
        return {
            "questions": int(
                await self._db.scalar(
                    select(func.count())
                    .select_from(CorpusQuestion)
                    .where(
                        (CorpusQuestion.source_url == "")
                        | (func.length(func.trim(CorpusQuestion.evidence_quote)) == 0)
                    )
                )
                or 0
            ),
            "heuristics": int(
                await self._db.scalar(
                    select(func.count())
                    .select_from(CorpusHeuristicEvidence)
                    .where(
                        (CorpusHeuristicEvidence.source_url == "")
                        | (func.jsonb_array_length(CorpusHeuristicEvidence.evidence_quotes) == 0)
                    )
                )
                or 0
            ),
            "tips": int(
                await self._db.scalar(
                    select(func.count())
                    .select_from(CorpusTip)
                    .where(
                        (CorpusTip.source_url == "")
                        | (func.jsonb_array_length(CorpusTip.evidence_quotes) == 0)
                    )
                )
                or 0
            ),
            "outcomes": int(
                await self._db.scalar(
                    select(func.count())
                    .select_from(CorpusOutcome)
                    .where(
                        (CorpusOutcome.source_url == "")
                        | (func.length(func.trim(CorpusOutcome.evidence_quote)) == 0)
                    )
                )
                or 0
            ),
        }

    async def pii_leaks_by_table(self) -> dict[str, int]:
        """Count rows with direct identifiers in every corpus artifact table.

        Provenance URLs and database identifiers are intentionally omitted: the
        corpus must retain source permalinks, while its persisted content must
        remain author-free and scrubbed of direct identifiers.
        """

        leaks: dict[str, int] = {}
        for table_name, model, fields in _PII_AUDIT_FIELDS:
            rows = (await self._db.scalars(select(model))).all()
            leaks[table_name] = sum(
                _contains_pii({field: getattr(row, field) for field in fields}) for row in rows
            )
        return leaks

    async def _replace_raw_aggregate_assignments(
        self,
        model: type[Any],
        aggregate_column: Any,
        assignments: Mapping[str, str],
    ) -> None:
        await self._db.execute(update(model).values({aggregate_column.key: None}))
        values = (
            {"raw_id": str(raw_id), "aggregate_id": str(aggregate_id)}
            for raw_id, aggregate_id in assignments.items()
        )
        for chunk in _chunks(values, 500):
            assignments_by_id = {str(item["raw_id"]): str(item["aggregate_id"]) for item in chunk}
            await self._db.execute(
                update(model)
                .where(model.id.in_(assignments_by_id))
                .values(
                    {
                        aggregate_column.key: case(
                            assignments_by_id,
                            value=model.id,
                        )
                    }
                )
            )

    async def _remember_post_aggregate_assignments(self, post_id: str) -> None:
        post = await self._db.get(CorpusPost, post_id)
        if post is None:
            return
        question_rows = (
            await self._db.execute(
                select(
                    CorpusQuestion.evidence_quote,
                    CorpusQuestion.sequence_index,
                    CorpusQuestion.archetype_id,
                ).where(
                    CorpusQuestion.source_post_id == post_id,
                    CorpusQuestion.archetype_id.is_not(None),
                )
            )
        ).all()
        heuristic_rows = (
            await self._db.execute(
                select(
                    CorpusHeuristicEvidence.evidence_quotes,
                    CorpusHeuristicEvidence.direction,
                    CorpusHeuristicEvidence.heuristic_id,
                ).where(
                    CorpusHeuristicEvidence.source_post_id == post_id,
                    CorpusHeuristicEvidence.heuristic_id.is_not(None),
                )
            )
        ).all()
        question_ids_by_receipt: dict[str, set[str]] = defaultdict(set)
        for evidence_quote, sequence_index, archetype_id in question_rows:
            if archetype_id is not None:
                question_ids_by_receipt[
                    _question_assignment_receipt_key(evidence_quote, sequence_index)
                ].add(str(archetype_id))
        heuristic_ids_by_receipt: dict[str, set[str]] = defaultdict(set)
        for evidence_quotes, direction, heuristic_id in heuristic_rows:
            if heuristic_id is not None:
                heuristic_ids_by_receipt[
                    _heuristic_assignment_receipt_key(evidence_quotes, direction)
                ].add(str(heuristic_id))
        questions = {
            receipt_key: tuple(sorted(aggregate_ids))
            for receipt_key, aggregate_ids in question_ids_by_receipt.items()
        }
        heuristics = {
            receipt_key: tuple(sorted(aggregate_ids))
            for receipt_key, aggregate_ids in heuristic_ids_by_receipt.items()
        }
        if not questions and not heuristics:
            return
        current_history = post.source_metadata.get(_AGGREGATE_ASSIGNMENT_HISTORY_KEY, {})
        history = {
            "version": 1,
            "questions": _bounded_assignment_history(
                _assignment_history_bucket(post.source_metadata, "questions"),
                questions,
                prefix="cqa",
            ),
            "heuristics": _bounded_assignment_history(
                _assignment_history_bucket(post.source_metadata, "heuristics"),
                heuristics,
                prefix="ch",
            ),
        }
        if isinstance(current_history, Mapping) and current_history.get("version") not in {None, 1}:
            raise ValueError("Unsupported corpus aggregate assignment history version.")
        source_metadata = _sanitized_mapping(
            {
                **post.source_metadata,
                _AGGREGATE_ASSIGNMENT_HISTORY_KEY: history,
            }
        )
        _assert_pii_safe("corpus_posts", source_metadata)
        post.source_metadata = source_metadata

    async def _delete_post_artifacts(
        self,
        post_id: str,
        *,
        preserve_aggregate_history: bool = False,
    ) -> None:
        if preserve_aggregate_history:
            await self._remember_post_aggregate_assignments(post_id)
        await self._db.execute(
            delete(CorpusQuestion).where(CorpusQuestion.source_post_id == post_id)
        )
        await self._db.execute(
            delete(CorpusHeuristicEvidence).where(CorpusHeuristicEvidence.source_post_id == post_id)
        )
        await self._db.execute(delete(CorpusTip).where(CorpusTip.source_post_id == post_id))
        await self._db.execute(delete(CorpusOutcome).where(CorpusOutcome.source_post_id == post_id))

    def _add_artifacts(
        self,
        *,
        post: CorpusPost,
        run: CorpusExtractionRun,
        payload: Mapping[str, Any],
    ) -> dict[str, int]:
        post_date = post.source_created_at.date()
        questions = list(payload.get("questions") or [])
        heuristics = list(payload.get("heuristics") or [])
        tips = list(payload.get("tips") or [])
        outcome_value = payload.get("outcome")
        outcomes = [outcome_value] if outcome_value else list(payload.get("outcomes") or [])

        for sequence, raw in enumerate(questions):
            item = _as_mapping(raw)
            quote = _required_quote(item.get("evidence_quote") or item.get("supporting_quote"))
            canonical_question = redact_text(str(item["canonical_question"]).strip())
            variants = [
                redact_text(str(value).strip())
                for value in item.get("phrasing_variants", [])
                if str(value).strip()
            ]
            content_hash = stable_sha256(
                {
                    "canonical_question": canonical_question,
                    "quote": quote,
                    "sequence": item.get("sequence_index", sequence),
                }
            )
            values = {
                "id": stable_id("cq_", post.id, content_hash),
                "source_post_id": post.id,
                "extraction_run_id": run.id,
                "source_url": post.source_url,
                "evidence_quote": quote,
                "canonical_question": canonical_question,
                "phrasing_variants": variants,
                "topic": _question_topic(item),
                "typical_position": str(item.get("typical_position", "mid")),
                "sequence_index": int(item.get("sequence_index", sequence)),
                "followup_of_ref": _optional_text(
                    item.get("followup_of") or item.get("followup_of_ref")
                ),
                "consulate": _optional_text(item.get("consulate")),
                "post_date": post_date,
                "content_sha256": content_hash,
            }
            _assert_pii_safe("corpus_questions", _without_provenance(values))
            self._db.add(CorpusQuestion(**values))

        for raw in heuristics:
            item = _as_mapping(raw)
            quotes = _required_quotes(item.get("evidence_quotes"))
            claim = redact_text(str(item["claim"]).strip())
            content_hash = stable_sha256(
                {
                    "claim": claim,
                    "direction": item["direction"],
                    "quotes": quotes,
                }
            )
            values = {
                "id": stable_id("che_", post.id, content_hash),
                "source_post_id": post.id,
                "extraction_run_id": run.id,
                "source_url": post.source_url,
                "claim": claim,
                "direction": str(item["direction"]),
                "topic": redact_text(str(item.get("topic", "other"))),
                "profile_conditions": _sanitized_mapping(item.get("profile_conditions", {})),
                "trigger_pattern": _json_object(item.get("trigger_pattern", {}), key="pattern"),
                "source_kind": str(item.get("source_kind", "op_self_diagnosis")),
                "evidence_quotes": quotes,
                "post_outcome": _optional_text(item.get("post_outcome")),
                "post_date": post_date,
                "content_sha256": content_hash,
            }
            _assert_pii_safe("corpus_heuristic_evidence", _without_provenance(values))
            self._db.add(CorpusHeuristicEvidence(**values))

        for raw in tips:
            item = _as_mapping(raw)
            quotes = _required_quotes(item.get("evidence_quotes"))
            advice = redact_text(str(item["advice"]).strip())
            content_hash = stable_sha256({"advice": advice, "quotes": quotes})
            values = {
                "id": stable_id("ct_", post.id, content_hash),
                "source_post_id": post.id,
                "extraction_run_id": run.id,
                "source_url": post.source_url,
                "advice": advice,
                "topic": redact_text(str(item.get("topic", "other"))),
                "applies_to_profile": _sanitized_mapping(item.get("applies_to_profile", {})),
                "quality_signals": _sanitized_mapping(item.get("quality_signals", {})),
                "evidence_quotes": quotes,
                "post_date": post_date,
                "content_sha256": content_hash,
            }
            _assert_pii_safe("corpus_tips", _without_provenance(values))
            self._db.add(CorpusTip(**values))

        for raw in outcomes[:1]:
            item = _as_mapping(raw)
            quote = _required_quote(item.get("evidence_quote") or item.get("supporting_quote"))
            values = {
                "id": stable_id("co_", post.id),
                "source_post_id": post.id,
                "extraction_run_id": run.id,
                "source_url": post.source_url,
                "evidence_quote": quote,
                "profile_sketch": _sanitized_mapping(item.get("profile_sketch", {})),
                "consulate": _optional_text(item.get("consulate")),
                "interview_month": _optional_date(item.get("interview_month")),
                "outcome": str(item["outcome"]),
                "refusal_reason_stated": _optional_text(item.get("refusal_reason_stated")),
                "security_questions_present": bool(item.get("security_questions_present", False)),
                "duration_hint": _optional_text(item.get("duration_hint")),
                "post_date": post_date,
            }
            _assert_pii_safe("corpus_outcomes", _without_provenance(values))
            self._db.add(CorpusOutcome(**values))
        return {
            "questions": len(questions),
            "heuristics": len(heuristics),
            "tips": len(tips),
            "outcomes": min(1, len(outcomes)),
        }

    async def _require_pipeline_run(self, run_id: str) -> CorpusPipelineRun:
        row = await self._db.get(CorpusPipelineRun, run_id)
        if row is None:
            raise LookupError(f"Corpus pipeline run {run_id!r} was not found.")
        return row

    async def _require_extraction_run(self, run_id: str) -> CorpusExtractionRun:
        row = await self._db.get(CorpusExtractionRun, run_id)
        if row is None:
            raise LookupError(f"Corpus extraction run {run_id!r} was not found.")
        return row

    async def _require_post(self, post_id: str) -> CorpusPost:
        row = await self._db.get(CorpusPost, post_id)
        if row is None:
            raise LookupError(f"Corpus post {post_id!r} was not found.")
        return row

    async def _commit(self) -> None:
        try:
            await self._db.commit()
        except Exception:
            await self._db.rollback()
            raise


def _post_values(record: Mapping[str, Any]) -> dict[str, Any]:
    source_platform = str(record.get("source_platform", "reddit"))
    source_id = str(record.get("source_id") or record.get("id") or "").strip()
    if not source_id:
        raise ValueError("Corpus posts require a source_id.")
    source_url = str(record.get("source_url") or record.get("permalink") or "").strip()
    if source_url.startswith("/"):
        source_url = f"https://www.reddit.com{source_url}"
    if not source_url:
        raise ValueError(f"Corpus post {source_id} requires a permalink URL.")
    title = redact_text(str(record.get("title", "")).strip())
    sanitized_text = redact_text(
        str(record.get("sanitized_text") or record.get("selftext") or record.get("body") or "")
    ).strip()
    top_comments = []
    for comment in record.get("top_comments", []) or []:
        item = _as_mapping(comment)
        body = redact_text(str(item.get("body", ""))).strip()
        if body:
            top_comments.append(
                {
                    "source_id": str(item.get("source_id") or item.get("id") or ""),
                    "parent_id": _optional_text(item.get("parent_id")),
                    "body": body,
                    "score": max(0, int(item.get("score", 0) or 0)),
                    "source_created_at": item.get("source_created_at") or item.get("created_utc"),
                }
            )
    content = {"title": title, "text": sanitized_text, "top_comments": top_comments}
    source_metadata = _sanitized_mapping(record.get("source_metadata", {}))
    source_metadata.pop(_AGGREGATE_ASSIGNMENT_HISTORY_KEY, None)
    values = {
        "id": str(record.get("corpus_id") or stable_id("cp_", source_platform, source_id)),
        "source_platform": source_platform,
        "source_id": source_id,
        "source_url": source_url,
        "subreddit": _optional_text(record.get("subreddit")),
        "title": title,
        "sanitized_text": sanitized_text,
        "top_comments": top_comments,
        "post_type": str(record.get("post_type", "discussion")),
        "relevance_score": Decimal(str(record.get("relevance_score", 0))),
        "score": int(record.get("score", 0) or 0),
        "comment_count": max(
            0,
            int(record.get("comment_count", record.get("num_comments", 0)) or 0),
        ),
        "source_created_at": parse_datetime(
            record.get("source_created_at", record.get("created_utc"))
        ),
        "harvest_date": parse_date(record.get("harvest_date", date.today())),
        "last_harvested_at": utcnow(),
        "content_sha256": str(record.get("content_sha256") or stable_sha256(content)),
        "pii_scrub_version": str(record.get("pii_scrub_version", PII_SCRUB_VERSION)),
        "source_metadata": source_metadata,
        "extraction_status": str(record.get("extraction_status", "pending")),
        "extraction_attempts": int(record.get("extraction_attempts", 0)),
        "extracted_at": None,
    }
    _assert_pii_safe("corpus_posts", _without_provenance(values))
    return values


def _invocation_attempt(value: InvocationAttempt | Mapping[str, Any] | Any) -> InvocationAttempt:
    if isinstance(value, InvocationAttempt):
        return value
    invocation_values = getattr(value, "as_ai_invocation_values", None)
    if callable(invocation_values):
        item = {**_as_mapping(value), **invocation_values()}
    else:
        item = _as_mapping(value)
    operation = str(item.get("operation", "corpus_extract"))
    if not operation.startswith("corpus_"):
        operation = f"corpus_{operation}"
    params = dict(item.get("params", item.get("params_json", {})) or {})
    for field in ("attempt_number", "schema_version"):
        if item.get(field) is not None:
            params[field] = item[field]
    return InvocationAttempt(
        operation=operation,
        provider=str(item.get("provider", "gemini")),
        model_id=str(item.get("model_id", "unknown")),
        input_sha256=str(item.get("input_sha256") or stable_sha256(item.get("input", {}))),
        output_sha256=_optional_text(item.get("output_sha256")),
        input_tokens=int(item.get("input_tokens", 0) or 0),
        cached_input_tokens=int(item.get("cached_input_tokens", 0) or 0),
        output_tokens=int(item.get("output_tokens", 0) or 0),
        cost_microusd=int(item.get("cost_microusd", 0) or 0),
        latency_ms=int(item.get("latency_ms", 0) or 0),
        status=str(item.get("status", "succeeded")),
        params=params,
        model_registry_version=_optional_int(item.get("model_registry_version")),
        prompt_key=_optional_text(item.get("prompt_key")),
        prompt_version=_optional_int(item.get("prompt_version")),
        prompt_snapshot_sha256=_optional_text(item.get("prompt_snapshot_sha256")),
        error_code=_optional_text(item.get("error_code")),
        error_detail=_optional_text(item.get("error_detail")),
    )


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"Expected a mapping-like corpus value, got {type(value).__name__}.")


def _model_dict(row: Any) -> dict[str, Any]:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def _question_bank_content_hash(row: QuestionBankEntry | None) -> str | None:
    if row is None:
        return None
    return stable_sha256(
        {
            "visa_type": row.visa_type,
            "category": row.category,
            "question_text": row.question_text,
            "intent": row.intent,
            "follow_up_chains": row.follow_up_chains,
            "trigger_conditions": row.trigger_conditions,
            "red_flag_mappings": row.red_flag_mappings,
            "difficulty": row.difficulty,
            "source_notes": row.source_notes,
        }
    )


def _question_assignment_receipt_key(evidence_quote: Any, sequence_index: Any) -> str:
    return stable_sha256(
        {
            "evidence_quote": " ".join(redact_text(str(evidence_quote or "")).split()),
            "sequence_index": int(sequence_index or 0),
        }
    )


def _heuristic_assignment_receipt_key(evidence_quotes: Any, direction: Any) -> str:
    quotes = sorted(
        {
            normalized
            for value in (evidence_quotes or [])
            if (normalized := " ".join(redact_text(str(value)).split()))
        }
    )
    return stable_sha256(
        {
            "direction": str(direction or "").casefold().strip(),
            "evidence_quotes": quotes,
        }
    )


def _assignment_history_bucket(metadata: Any, bucket: str) -> dict[str, tuple[str, ...]]:
    if not isinstance(metadata, Mapping):
        return {}
    history = metadata.get(_AGGREGATE_ASSIGNMENT_HISTORY_KEY)
    if not isinstance(history, Mapping):
        return {}
    values = history.get(bucket)
    if not isinstance(values, Mapping):
        return {}
    prefix = "cqa" if bucket == "questions" else "ch"
    result: dict[str, tuple[str, ...]] = {}
    for receipt_key, raw_ids in values.items():
        if isinstance(raw_ids, str):
            aggregate_ids = (raw_ids,)
        elif isinstance(raw_ids, Sequence) and not isinstance(raw_ids, (bytes, bytearray)):
            aggregate_ids = tuple(str(value) for value in raw_ids)
        else:
            continue
        valid_ids = tuple(sorted({value for value in aggregate_ids if value.startswith(prefix)}))
        if str(receipt_key).strip() and valid_ids:
            result[str(receipt_key)] = valid_ids
    return result


def _bounded_assignment_history(
    existing: Mapping[str, Sequence[str]],
    current: Mapping[str, Sequence[str]],
    *,
    prefix: str,
) -> dict[str, str | list[str]]:
    result: dict[str, str | list[str]] = {}
    for values in (current, existing):
        for receipt_key in sorted(values):
            aggregate_ids = sorted(
                {
                    str(aggregate_id)
                    for aggregate_id in values[receipt_key]
                    if str(aggregate_id).startswith(prefix)
                }
            )
            if (
                receipt_key in result
                or not aggregate_ids
                or len(result) >= _AGGREGATE_ASSIGNMENT_HISTORY_LIMIT
            ):
                continue
            result[str(receipt_key)] = (
                aggregate_ids[0] if len(aggregate_ids) == 1 else aggregate_ids
            )
    return result


def _required_quote(value: Any) -> str:
    quote = redact_text(str(value or "")).strip()
    if not quote:
        raise ValueError("Every corpus artifact requires a supporting evidence quote.")
    return quote


def _required_quotes(value: Any) -> list[str]:
    quotes = [redact_text(str(item)).strip() for item in (value or [])]
    quotes = [quote for quote in quotes if quote]
    if not quotes:
        raise ValueError("Every corpus artifact requires at least one supporting evidence quote.")
    return quotes


def _json_object(value: Any, *, key: str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return _sanitized_mapping(value)
    if value is None:
        return {}
    return {key: redact_text(str(value))}


def _question_topic(item: Mapping[str, Any]) -> str:
    security_kind = str(item.get("security_question_kind") or "").strip()
    if bool(item.get("is_security_question")) or security_kind:
        return f"security_screening/{security_kind or 'other_security_screening'}"
    return redact_text(str(item.get("topic", "other")))


def _sanitized_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"Expected corpus JSON object, got {type(value).__name__}.")
    sanitized = _sanitize_artifact_json(value)
    if not isinstance(sanitized, Mapping):  # pragma: no cover - sanitizer preserves shape
        raise TypeError("Corpus JSON sanitization did not preserve object shape.")
    return dict(sanitized)


def _sanitized_list(value: Any) -> list[Any]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f"Expected corpus JSON list, got {type(value).__name__}.")
    sanitized = _sanitize_artifact_json(value)
    if not isinstance(sanitized, Sequence) or isinstance(sanitized, (str, bytes, bytearray)):
        raise TypeError("Corpus JSON sanitization did not preserve list shape.")
    return list(sanitized)


def _sanitize_artifact_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_artifact_json(item)
            for key, item in value.items()
            if not is_author_field(str(key)) or _is_safe_author_semantic(str(key))
        }
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, tuple):
        return tuple(_sanitize_artifact_json(item) for item in value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [_sanitize_artifact_json(item) for item in value]
    return value


def _is_safe_author_semantic(key: str) -> bool:
    normalized = key.casefold().replace("-", "_").replace(" ", "_")
    return normalized == "author_credibility_markers"


def _without_provenance(values: Mapping[str, Any]) -> dict[str, Any]:
    non_content_fields = {
        "id",
        "source_id",
        "source_post_id",
        "source_url",
        "extraction_run_id",
        "content_sha256",
        "dimensions_sha256",
        "pipeline_run_id",
    }
    return {key: value for key, value in values.items() if key not in non_content_fields}


def _contains_pii(value: Any) -> bool:
    if isinstance(value, Mapping):
        # Top-level keys are trusted schema column names. Several legitimate
        # columns begin with ``profile_``; only nested source payloads should be
        # interpreted as author metadata.
        author_fields_present = any(_has_forbidden_author_fields(item) for item in value.values())
    else:
        author_fields_present = _has_forbidden_author_fields(value)
    return author_fields_present or contains_direct_identifier(canonical_json(value))


def _has_forbidden_author_fields(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            (is_author_field(str(key)) and not _is_safe_author_semantic(str(key)))
            or _has_forbidden_author_fields(item)
            for key, item in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(_has_forbidden_author_fields(item) for item in value)
    return False


def _assert_pii_safe(table_name: str, value: Any) -> None:
    if _contains_pii(value):
        raise ValueError(f"Direct identifier remained in {table_name} persistence payload.")


def _is_corpus_extraction_operation() -> Any:
    return AIInvocation.operation.like("corpus_extract%") | AIInvocation.operation.like(
        "corpus_repair%"
    )


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text_value = redact_text(str(value)).strip()
    return text_value or None


def _optional_int(value: Any) -> int | None:
    if value in {None, ""}:
        return None
    return int(value)


def _optional_date(value: Any) -> date | None:
    if value in {None, ""}:
        return None
    return parse_date(value)


def _safe_error(value: str | None) -> str | None:
    if value is None:
        return None
    return redact_text(value).replace("GOOGLE_API_KEY", "[secret]")[:2000]


def _chunks(values: Iterable[dict[str, Any]], size: int) -> Iterable[list[dict[str, Any]]]:
    chunk: list[dict[str, Any]] = []
    for value in values:
        chunk.append(value)
        if len(chunk) >= size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk
