from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from google.cloud import storage
from sqlalchemy import delete, func, inspect, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from tools.corpus.pii import REDACTION, contains_direct_identifier
from tools.corpus.schemas import detect_security_question_kinds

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
    QuestionBankEntry,
)

SNAPSHOT_SCHEMA_VERSION = "corpus-snapshot.v2"
LEGACY_SNAPSHOT_SCHEMA_VERSION = "corpus-snapshot.v1"
SNAPSHOT_IMPORT_BATCH_SIZE = 500
DEFAULT_ALEMBIC_INI_PATH = Path(__file__).resolve().parents[2] / "backend" / "alembic.ini"


@dataclass(frozen=True, slots=True)
class CorpusVerificationThresholds:
    """Mandatory production-readback thresholds from the M3.5 corpus PRD."""

    minimum_usable_experience_posts: int = 1_000
    minimum_question_archetypes: int = 75
    minimum_medium_high_heuristics: int = 20
    minimum_current_security_archetypes: int = 2
    expected_revision: str = "0005_corpus"

    def __post_init__(self) -> None:
        for field_name, value in asdict(self).items():
            if field_name == "expected_revision":
                if not str(value).strip():
                    raise ValueError("expected_revision must not be empty")
            elif int(value) < 0:
                raise ValueError(f"{field_name} must be nonnegative")


_REDDIT_IDENTITY_KEYS = {
    "account_name",
    "author",
    "author_fullname",
    "author_id",
    "display_name",
    "profile_url",
    "reddit_username",
    "user_name",
    "username",
}
_CORPUS_EXTRACTION_OPERATION_PREFIXES = ("corpus_extract", "corpus_repair")
_TERMINAL_SELECTED_EXTRACTION_STATUSES = frozenset({"succeeded", "failed"})
_GEMINI_36_FLASH_MODEL = "gemini-3.6-flash"
_GEMINI_36_FLASH_PRICING = {
    "input_usd_per_million_tokens": Decimal("1.50"),
    "cached_input_usd_per_million_tokens": Decimal("0.15"),
    "output_usd_per_million_tokens": Decimal("7.50"),
    "cache_storage_usd_per_million_tokens_hour": Decimal("1.00"),
}

_CORPUS_MODELS = (
    CorpusPipelineRun,
    CorpusPost,
    CorpusExtractionRun,
    CorpusQuestionArchetype,
    CorpusQuestion,
    CorpusHeuristic,
    CorpusHeuristicEvidence,
    CorpusTip,
    CorpusOutcome,
    CorpusEraMetric,
    CorpusCurationEvent,
)

_IMPORT_ORDER = (
    CorpusPipelineRun,
    CorpusPost,
    AIInvocation,
    QuestionBankEntry,
    CorpusExtractionRun,
    CorpusHeuristic,
    CorpusQuestionArchetype,
    CorpusCurationEvent,
    CorpusHeuristicEvidence,
    CorpusQuestion,
    CorpusTip,
    CorpusOutcome,
    CorpusEraMetric,
)

_DELETE_ORDER = (
    CorpusTip,
    CorpusQuestion,
    CorpusOutcome,
    CorpusHeuristicEvidence,
    CorpusEraMetric,
    CorpusExtractionRun,
    CorpusQuestionArchetype,
    CorpusHeuristic,
    CorpusCurationEvent,
    CorpusPost,
    CorpusPipelineRun,
)


async def verify_corpus(
    session: AsyncSession,
    *,
    thresholds: CorpusVerificationThresholds | None = None,
    alembic_ini_path: Path = DEFAULT_ALEMBIC_INI_PATH,
    enforce_read_only: bool = True,
) -> dict[str, Any]:
    """Read back and validate a loaded corpus.

    Standalone verification enforces a read-only transaction. ``migrate-import``
    disables that operational check only while validating its uncommitted import
    in the same write transaction, so failed invariants can still be rolled back.
    """

    policy = thresholds or CorpusVerificationThresholds()
    if enforce_read_only:
        # This must be the first statement in the session transaction. PostgreSQL
        # will reject any accidental INSERT/UPDATE/DELETE added to this verifier.
        await session.execute(text("SET TRANSACTION READ ONLY"))
    identity = (
        (
            await session.execute(
                text(
                    "SELECT current_database() AS database_name, "
                    "current_user AS database_user, "
                    "current_setting('transaction_read_only') AS transaction_read_only"
                )
            )
        )
        .mappings()
        .one()
    )
    connection = await session.connection()
    table_names = set(
        await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_table_names()
        )
    )
    expected_tables = {
        *(model.__tablename__ for model in _CORPUS_MODELS),
        AIInvocation.__tablename__,
        QuestionBankEntry.__tablename__,
        "alembic_version",
    }

    state: dict[str, Any] = {
        "counts": Counter(),
        "pipeline_complete_runs": 0,
        "unmetered_cost_reservation_microusd": 0,
        "latest_pipeline_run": None,
        "latest_complete_pipeline_run": None,
        "complete_pipeline_runs": {},
        "post_source_urls": {},
        "extraction_statuses": Counter(),
        "selected_nonduplicate_posts": 0,
        "selected_terminal_posts": 0,
        "selected_nonterminal_statuses": Counter(),
        "duplicate_posts_exempted": 0,
        "deactivated_posts_exempted": 0,
        "usable_experience_posts": 0,
        "succeeded_post_ids": set(),
        "extraction_run_statuses": Counter(),
        "latest_succeeded_extraction_run_by_post": {},
        "succeeded_run_invocation_ids": set(),
        "succeeded_runs_without_invocation": 0,
        "archetype_ids": set(),
        "active_archetype_ids": set(),
        "archetype_active_by_id": {},
        "archetype_link_by_id": {},
        "linked_bank_keys": set(),
        "question_archetypes_missing_era": 0,
        "complete_question_archetype_ids": set(),
        "observed_followup_archetype_ids": set(),
        "current_security_archetype_ids": set(),
        "security_kinds_by_archetype": {},
        "current_security_questions_by_post": defaultdict(list),
        "question_assignments": set(),
        "questions_without_archetype": 0,
        "heuristic_ids": set(),
        "behavior_heuristic_ids": set(),
        "heuristic_tiers": Counter(),
        "qualified_medium_high_heuristics": 0,
        "heuristics_missing_era": 0,
        "heuristic_assignments": set(),
        "heuristic_evidence_without_aggregate": 0,
        "current_security_outcomes": 0,
        "era_metric_counts": defaultdict(Counter),
        "era_metric_samples": defaultdict(Counter),
        "provenance_gaps": Counter(),
        "pii_tables": {},
    }

    for model in _CORPUS_MODELS:
        table_name = model.__tablename__
        state["counts"][table_name] = 0
        if table_name not in table_names:
            continue
        await _scan_verification_rows(session, select(model), model, state)

    bank_rows: dict[tuple[str, int], QuestionBankEntry] = {}
    linked_ids = {entry_id for entry_id, _ in state["linked_bank_keys"]}
    if QuestionBankEntry.__tablename__ in table_names and linked_ids:
        statement = select(QuestionBankEntry).where(QuestionBankEntry.id.in_(sorted(linked_ids)))
        result = await session.stream_scalars(statement.execution_options(yield_per=500))
        try:
            async for row in result:
                key = (row.id, row.version)
                bank_rows[key] = row
                _record_pii_audit(state["pii_tables"], QuestionBankEntry.__tablename__, row)
        finally:
            await result.close()

    backing_run_by_post: dict[str, Mapping[str, Any]] = {
        post_id: state["latest_succeeded_extraction_run_by_post"][post_id]
        for post_id in sorted(state["succeeded_post_ids"])
        if post_id in state["latest_succeeded_extraction_run_by_post"]
    }
    succeeded_posts_without_backing_run_ids = sorted(
        state["succeeded_post_ids"] - backing_run_by_post.keys()
    )
    backing_extraction_run_ids = {str(run["id"]) for run in backing_run_by_post.values()}
    backing_declared_invocation_ids = {
        str(run["ai_invocation_id"])
        for run in backing_run_by_post.values()
        if str(run.get("ai_invocation_id") or "").strip()
    }
    backing_runs_without_declared_invocation_ids = sorted(
        str(run["id"])
        for run in backing_run_by_post.values()
        if not str(run.get("ai_invocation_id") or "").strip()
    )

    accepted_complete_run: Mapping[str, Any] | None = None
    accepted_pipeline_run_id: str | None = None
    accepted_configured_cache_name = ""
    corpus_invocation_ids: set[str] = set()
    invocation_statuses: Counter[str] = Counter()
    extraction_cost_microusd = 0
    input_tokens = 0
    cached_input_tokens = 0
    output_tokens = 0
    explicit_cache_events: Counter[str] = Counter()
    explicit_cache_names: set[str] = set()
    corpus_cache_creation_names: set[str] = set()
    explicit_cache_zero_token_calls = 0
    gemini_36_without_explicit_cache = 0
    gemini_36_invocation_count = 0
    accepted_run_invocation_count = 0
    accepted_run_wrong_model_invocation_ids: set[str] = set()
    accepted_run_pricing_mismatch_ids: set[str] = set()
    accepted_run_cost_mismatch_ids: set[str] = set()
    accepted_run_expected_cost_microusd = 0
    accepted_run_actual_cost_microusd = 0
    accepted_run_non_reuse_invocation_ids: set[str] = set()
    accepted_run_cache_name_mismatch_ids: set[str] = set()
    accepted_run_creation_invocation_ids: set[str] = set()
    backing_invocation_count = 0
    backing_invocation_counts_by_run: Counter[str] = Counter()
    backing_wrong_model_invocation_ids: set[str] = set()
    backing_pricing_mismatch_ids: set[str] = set()
    backing_cost_mismatch_ids: set[str] = set()
    backing_expected_cost_microusd = 0
    backing_actual_cost_microusd = 0
    backing_missing_explicit_cache_invocation_ids: set[str] = set()
    backing_nonpositive_cached_token_invocation_ids: set[str] = set()
    backing_cache_names: set[str] = set()
    backing_missing_prior_cache_creation_invocation_ids: set[str] = set()
    backing_prior_creation_wrong_model_invocation_ids: set[str] = set()
    backing_prior_creation_pricing_mismatch_invocation_ids: set[str] = set()
    backing_prior_creation_cost_mismatch_invocation_ids: set[str] = set()
    backing_prior_creation_cache_telemetry_invocation_ids: set[str] = set()
    cache_creation_records: dict[str, list[dict[str, Any]]] = defaultdict(list)
    invocation_records: list[dict[str, Any]] = []
    if AIInvocation.__tablename__ in table_names:
        statement = select(AIInvocation).where(_corpus_ai_invocation_filter())
        result = await session.stream_scalars(statement.execution_options(yield_per=500))
        try:
            async for row in result:
                corpus_invocation_ids.add(row.id)
                invocation_statuses[row.status] += 1
                extraction_cost_microusd += int(row.cost_microusd or 0)
                input_tokens += int(row.input_tokens or 0)
                output_tokens += int(row.output_tokens or 0)
                params = row.params_json if isinstance(row.params_json, Mapping) else {}
                invocation_cached_tokens = _integer(params.get("cached_input_tokens"))
                cached_input_tokens += invocation_cached_tokens
                invocation_pipeline_run_id = str(params.get("corpus_pipeline_run_id") or "").strip()
                invocation_extraction_run_id = str(
                    params.get("corpus_extraction_run_id") or ""
                ).strip()
                cache_value = params.get("explicit_cache")
                cache = cache_value if isinstance(cache_value, Mapping) else {}
                record = {
                    "row": row,
                    "params": params,
                    "pipeline_run_id": invocation_pipeline_run_id,
                    "extraction_run_id": invocation_extraction_run_id,
                    "cached_tokens": invocation_cached_tokens,
                    "cache": cache,
                    "observed_at": _invocation_observed_at(row),
                }
                invocation_records.append(record)
                if cache:
                    cache_event = str(cache.get("event") or "unknown")
                    cache_name = str(cache.get("name") or "").strip()
                    if cache_event == "created" and cache_name:
                        corpus_cache_creation_names.add(cache_name)
                        cache_creation_records[cache_name].append(
                            {
                                **record,
                                "invocation_id": row.id,
                                "model_matches": row.model_id == _GEMINI_36_FLASH_MODEL,
                                "cost_audit": _gemini_36_invocation_cost_audit(row, params),
                            }
                        )
                _record_pii_audit(state["pii_tables"], AIInvocation.__tablename__, row)
        finally:
            await result.close()

    invocation_pipeline_run_ids = {
        str(record["pipeline_run_id"])
        for record in invocation_records
        if str(record["pipeline_run_id"])
    }
    extraction_bearing_complete_runs = [
        run
        for run_id, run in state["complete_pipeline_runs"].items()
        if run_id in invocation_pipeline_run_ids
    ]
    if extraction_bearing_complete_runs:
        accepted_complete_run = max(
            extraction_bearing_complete_runs,
            key=lambda run: (str(run["started_at"]), str(run["id"])),
        )
        accepted_pipeline_run_id = str(accepted_complete_run["id"])
        accepted_configured_cache_name = str(
            _mapping(accepted_complete_run.get("source_config")).get("cached_content_name") or ""
        ).strip()

    for record in invocation_records:
        row = record["row"]
        params = record["params"]
        pipeline_run_id = str(record["pipeline_run_id"])
        extraction_run_id = str(record["extraction_run_id"])
        invocation_cached_tokens = int(record["cached_tokens"])
        cache = _mapping(record["cache"])
        cache_event = str(cache.get("event") or "").strip()
        cache_name = str(cache.get("name") or "").strip()
        cache_metadata_complete = bool(cache_name) and cache_event in {
            "created",
            "reused",
        }
        positive_cache_telemetry = (
            invocation_cached_tokens > 0 and _integer(cache.get("cached_content_token_count")) > 0
        )

        if accepted_pipeline_run_id is not None and pipeline_run_id == accepted_pipeline_run_id:
            accepted_run_invocation_count += 1
            if row.model_id != _GEMINI_36_FLASH_MODEL:
                accepted_run_wrong_model_invocation_ids.add(row.id)
            else:
                gemini_36_invocation_count += 1
            cost_audit = _gemini_36_invocation_cost_audit(row, params)
            accepted_run_expected_cost_microusd += int(cost_audit["expected_cost_microusd"])
            accepted_run_actual_cost_microusd += int(cost_audit["actual_cost_microusd"])
            if not bool(cost_audit["pricing_matches"]):
                accepted_run_pricing_mismatch_ids.add(row.id)
            if not bool(cost_audit["cost_matches"]) or not bool(
                cost_audit["storage_telemetry_matches"]
            ):
                accepted_run_cost_mismatch_ids.add(row.id)
            explicit_cache_events[cache_event or "missing"] += 1
            if cache_name:
                explicit_cache_names.add(cache_name)
            if not cache_metadata_complete:
                gemini_36_without_explicit_cache += 1
            if not positive_cache_telemetry:
                explicit_cache_zero_token_calls += 1
            if cache_event != "reused":
                accepted_run_non_reuse_invocation_ids.add(row.id)
            if cache_event == "created":
                accepted_run_creation_invocation_ids.add(row.id)
            if accepted_configured_cache_name and cache_name != accepted_configured_cache_name:
                accepted_run_cache_name_mismatch_ids.add(row.id)

        if extraction_run_id not in backing_extraction_run_ids:
            continue
        backing_invocation_count += 1
        backing_invocation_counts_by_run[extraction_run_id] += 1
        if row.model_id != _GEMINI_36_FLASH_MODEL:
            backing_wrong_model_invocation_ids.add(row.id)
        cost_audit = _gemini_36_invocation_cost_audit(row, params)
        backing_expected_cost_microusd += int(cost_audit["expected_cost_microusd"])
        backing_actual_cost_microusd += int(cost_audit["actual_cost_microusd"])
        if not bool(cost_audit["pricing_matches"]):
            backing_pricing_mismatch_ids.add(row.id)
        if not bool(cost_audit["cost_matches"]) or not bool(
            cost_audit["storage_telemetry_matches"]
        ):
            backing_cost_mismatch_ids.add(row.id)
        if cache_name:
            backing_cache_names.add(cache_name)
        if not cache_metadata_complete:
            backing_missing_explicit_cache_invocation_ids.add(row.id)
        if not positive_cache_telemetry:
            backing_nonpositive_cached_token_invocation_ids.add(row.id)
        prior_creation = (
            {
                **record,
                "invocation_id": row.id,
                "model_matches": row.model_id == _GEMINI_36_FLASH_MODEL,
                "cost_audit": cost_audit,
            }
            if cache_event == "created" and cache_name
            else _latest_cache_creation_before(
                cache_creation_records.get(cache_name, []),
                before=str(record["observed_at"]),
            )
        )
        if prior_creation is None:
            backing_missing_prior_cache_creation_invocation_ids.add(row.id)
            continue
        creation_audit = _mapping(prior_creation.get("cost_audit"))
        if not bool(prior_creation.get("model_matches")):
            backing_prior_creation_wrong_model_invocation_ids.add(row.id)
        if not bool(creation_audit.get("pricing_matches")):
            backing_prior_creation_pricing_mismatch_invocation_ids.add(row.id)
        if not bool(creation_audit.get("cost_matches")) or not bool(
            creation_audit.get("storage_telemetry_matches")
        ):
            backing_prior_creation_cost_mismatch_invocation_ids.add(row.id)
        prior_cache = _mapping(prior_creation.get("cache"))
        if (
            int(prior_creation.get("cached_tokens") or 0) <= 0
            or _integer(prior_cache.get("cached_content_token_count")) <= 0
        ):
            backing_prior_creation_cache_telemetry_invocation_ids.add(row.id)

    backing_runs_without_invocations = sorted(
        backing_extraction_run_ids - backing_invocation_counts_by_run.keys()
    )
    missing_invocation_targets = len(backing_declared_invocation_ids - corpus_invocation_ids)

    accepted_prior_cache_creation: Mapping[str, Any] | None = None
    if accepted_complete_run is not None and accepted_configured_cache_name:
        accepted_prior_cache_creation = _latest_cache_creation_before(
            cache_creation_records.get(accepted_configured_cache_name, []),
            before=str(accepted_complete_run["started_at"]),
        )
    matching_cache_creation_names = (
        {accepted_configured_cache_name} if accepted_prior_cache_creation is not None else set()
    )
    matching_cache_creation_wrong_model_names = (
        {accepted_configured_cache_name}
        if accepted_prior_cache_creation is not None
        and not bool(accepted_prior_cache_creation.get("model_matches"))
        else set()
    )
    accepted_prior_creation_audit = _mapping(
        accepted_prior_cache_creation.get("cost_audit")
        if accepted_prior_cache_creation is not None
        else None
    )
    matching_cache_creation_pricing_mismatch_names = (
        {accepted_configured_cache_name}
        if accepted_prior_cache_creation is not None
        and not bool(accepted_prior_creation_audit.get("pricing_matches"))
        else set()
    )
    matching_cache_creation_cost_mismatch_names = (
        {accepted_configured_cache_name}
        if accepted_prior_cache_creation is not None
        and (
            not bool(accepted_prior_creation_audit.get("cost_matches"))
            or not bool(accepted_prior_creation_audit.get("storage_telemetry_matches"))
        )
        else set()
    )
    accepted_prior_creation_cache_telemetry_valid = bool(
        accepted_prior_cache_creation is not None
        and int(accepted_prior_cache_creation.get("cached_tokens") or 0) > 0
        and _integer(
            _mapping(accepted_prior_cache_creation.get("cache")).get("cached_content_token_count")
        )
        > 0
    )

    current_revisions: list[str] = []
    if "alembic_version" in table_names:
        current_revisions = list(
            (
                await session.scalars(
                    text("SELECT version_num FROM alembic_version ORDER BY version_num")
                )
            ).all()
        )
    revision_in_history, revision_errors = _revision_history_contains(
        current_revisions,
        expected_revision=policy.expected_revision,
        alembic_ini_path=alembic_ini_path,
    )

    link_evidence = _evaluate_question_bank_links(state, bank_rows)
    valid_linked_archetype_ids = link_evidence["valid_archetype_ids"]
    complete_linked_archetype_ids = link_evidence["complete_archetype_ids"]
    active_linked_archetype_ids = link_evidence["active_archetype_ids"]
    link_integrity_gaps = link_evidence["integrity_gaps"]
    linked_version_distribution = link_evidence["version_distribution"]
    current_security_linked_ids = {
        archetype_id
        for archetype_id in state["current_security_archetype_ids"]
        if archetype_id in active_linked_archetype_ids
    }
    security_kind_counts: Counter[str] = Counter()
    for archetype_id in current_security_linked_ids:
        kinds = state["security_kinds_by_archetype"].get(archetype_id) or {"unclassified"}
        security_kind_counts.update(kinds)

    current_two_security_posts: dict[str, dict[str, Any]] = {}
    for post_id, questions in state["current_security_questions_by_post"].items():
        distinct_question_ids = {str(question["id"]) for question in questions}
        kinds = {
            str(kind)
            for question in questions
            for kind in question.get("kinds", {"unclassified"})
            if kind != "unclassified"
        }
        if len(distinct_question_ids) >= 2 and len(kinds) >= 2:
            current_two_security_posts[post_id] = {
                "question_count": len(distinct_question_ids),
                "kinds": sorted(kinds),
            }

    active_archetypes_without_questions = len(
        state["active_archetype_ids"] - state["question_assignments"]
    )
    behavior_heuristics_without_evidence = len(
        state["behavior_heuristic_ids"] - state["heuristic_assignments"]
    )
    pii_total_leaks = sum(int(summary["leak_rows"]) for summary in state["pii_tables"].values())
    provenance_total_gaps = sum(state["provenance_gaps"].values())
    assignment_gaps = (
        state["questions_without_archetype"]
        + active_archetypes_without_questions
        + state["heuristic_evidence_without_aggregate"]
        + behavior_heuristics_without_evidence
    )
    aggregate_era_gaps = state["question_archetypes_missing_era"] + state["heuristics_missing_era"]

    report: dict[str, Any] = {
        "verified_at": datetime.now().astimezone().isoformat(),
        "thresholds": asdict(policy),
        "database": {
            "name": str(identity["database_name"]),
            "user": str(identity["database_user"]),
            "verification_mode": "read_only" if enforce_read_only else "atomic_import",
            "transaction_read_only": str(identity["transaction_read_only"]).casefold()
            in {"on", "true", "1"},
            "present_required_tables": sorted(expected_tables & table_names),
            "missing_required_tables": sorted(expected_tables - table_names),
        },
        "migration": {
            "current_revisions": current_revisions,
            "expected_corpus_revision": policy.expected_revision,
            "expected_revision_in_history": revision_in_history,
            "resolution_errors": revision_errors,
        },
        "counts": {
            **dict(sorted(state["counts"].items())),
            "extracted_posts": int(state["extraction_statuses"]["succeeded"]),
            "usable_experience_posts": int(state["usable_experience_posts"]),
            "linked_question_bank_v2_entries": len(valid_linked_archetype_ids),
            "complete_linked_question_bank_v2_entries": len(complete_linked_archetype_ids),
            "active_linked_question_bank_v2_entries": len(active_linked_archetype_ids),
            "qualified_medium_high_heuristics": int(state["qualified_medium_high_heuristics"]),
            "corpus_ai_invocations": len(corpus_invocation_ids),
        },
        "pipeline": {
            "complete_runs": int(state["pipeline_complete_runs"]),
            "latest_run": state["latest_pipeline_run"],
            "latest_complete_run": state["latest_complete_pipeline_run"],
            "accepted_complete_run": accepted_complete_run,
            "backing_extraction_runs_by_post": dict(sorted(backing_run_by_post.items())),
            "succeeded_posts_without_backing_run_ids": succeeded_posts_without_backing_run_ids,
            "post_extraction_statuses": dict(sorted(state["extraction_statuses"].items())),
            "extraction_run_statuses": dict(sorted(state["extraction_run_statuses"].items())),
            "selected_post_extraction_coverage": {
                "selected_nonduplicate_posts": int(state["selected_nonduplicate_posts"]),
                "terminal_posts": int(state["selected_terminal_posts"]),
                "nonterminal_posts": sum(state["selected_nonterminal_statuses"].values()),
                "nonterminal_by_status": dict(
                    sorted(state["selected_nonterminal_statuses"].items())
                ),
                "duplicate_posts_exempted": int(state["duplicate_posts_exempted"]),
                "deactivated_posts_exempted": int(state["deactivated_posts_exempted"]),
            },
        },
        "provenance": {
            "gaps_by_reason": dict(sorted(state["provenance_gaps"].items())),
            "total_gaps": provenance_total_gaps,
            "questions_without_archetype": int(state["questions_without_archetype"]),
            "active_archetypes_without_questions": active_archetypes_without_questions,
            "heuristic_evidence_without_aggregate": int(
                state["heuristic_evidence_without_aggregate"]
            ),
            "behavior_heuristics_without_evidence": behavior_heuristics_without_evidence,
            "total_assignment_gaps": assignment_gaps,
        },
        "pii_audit": {
            "tables": dict(sorted(state["pii_tables"].items())),
            "rows_scanned": sum(
                int(summary["rows_scanned"]) for summary in state["pii_tables"].values()
            ),
            "total_leak_rows": pii_total_leaks,
        },
        "question_bank_v2": {
            "linked_entries": len(valid_linked_archetype_ids),
            "complete_linked_entries": len(complete_linked_archetype_ids),
            "active_linked_entries": len(active_linked_archetype_ids),
            "link_integrity_gaps": dict(sorted(link_integrity_gaps.items())),
            "total_link_integrity_gaps": sum(link_integrity_gaps.values()),
            "linked_version_distribution": {
                str(version): count
                for version, count in sorted(linked_version_distribution.items())
            },
            "observed_followup_archetypes": len(
                state["observed_followup_archetype_ids"] & valid_linked_archetype_ids
            ),
            "current_security_archetypes": len(current_security_linked_ids),
            "current_security_kinds": dict(sorted(security_kind_counts.items())),
            "current_two_security_question_posts": len(current_two_security_posts),
            "current_two_security_question_kinds": sorted(
                {
                    kind
                    for evidence in current_two_security_posts.values()
                    for kind in evidence["kinds"]
                }
            ),
            "current_security_outcomes": int(state["current_security_outcomes"]),
            "archetypes_missing_era_distribution": int(state["question_archetypes_missing_era"]),
        },
        "heuristics": {
            "tiers": dict(sorted(state["heuristic_tiers"].items())),
            "qualified_medium_high": int(state["qualified_medium_high_heuristics"]),
            "behavior_driving": len(state["behavior_heuristic_ids"]),
            "missing_era_distribution": int(state["heuristics_missing_era"]),
        },
        "era_metrics": {
            "counts": {
                metric_type: dict(sorted(labels.items()))
                for metric_type, labels in sorted(state["era_metric_counts"].items())
            },
            "sample_counts": {
                metric_type: dict(sorted(labels.items()))
                for metric_type, labels in sorted(state["era_metric_samples"].items())
            },
            "aggregate_era_gaps": aggregate_era_gaps,
        },
        "ai_invocations": {
            "count": len(corpus_invocation_ids),
            "statuses": dict(sorted(invocation_statuses.items())),
            "accepted_pipeline_run_id": accepted_pipeline_run_id,
            "accepted_configured_cache_name": accepted_configured_cache_name or None,
            "accepted_run_invocation_count": accepted_run_invocation_count,
            "accepted_run_wrong_model_invocation_ids": sorted(
                accepted_run_wrong_model_invocation_ids
            ),
            "accepted_run_pricing_mismatch_ids": sorted(accepted_run_pricing_mismatch_ids),
            "accepted_run_cost_mismatch_ids": sorted(accepted_run_cost_mismatch_ids),
            "accepted_run_expected_cost_microusd": accepted_run_expected_cost_microusd,
            "accepted_run_actual_cost_microusd": accepted_run_actual_cost_microusd,
            "accepted_run_non_reuse_invocation_ids": sorted(accepted_run_non_reuse_invocation_ids),
            "accepted_run_creation_invocation_ids": sorted(accepted_run_creation_invocation_ids),
            "accepted_run_cache_name_mismatch_ids": sorted(accepted_run_cache_name_mismatch_ids),
            "accepted_prior_cache_creation_invocation_id": (
                str(accepted_prior_cache_creation.get("invocation_id"))
                if accepted_prior_cache_creation is not None
                else None
            ),
            "accepted_prior_creation_cache_telemetry_valid": (
                accepted_prior_creation_cache_telemetry_valid
            ),
            "backing_succeeded_post_count": len(state["succeeded_post_ids"]),
            "backing_extraction_run_count": len(backing_extraction_run_ids),
            "backing_runs_without_invocations": backing_runs_without_invocations,
            "backing_invocation_count": backing_invocation_count,
            "backing_wrong_model_invocation_ids": sorted(backing_wrong_model_invocation_ids),
            "backing_pricing_mismatch_ids": sorted(backing_pricing_mismatch_ids),
            "backing_cost_mismatch_ids": sorted(backing_cost_mismatch_ids),
            "backing_expected_cost_microusd": backing_expected_cost_microusd,
            "backing_actual_cost_microusd": backing_actual_cost_microusd,
            "backing_missing_explicit_cache_invocation_ids": sorted(
                backing_missing_explicit_cache_invocation_ids
            ),
            "backing_nonpositive_cached_token_invocation_ids": sorted(
                backing_nonpositive_cached_token_invocation_ids
            ),
            "backing_cache_names": sorted(backing_cache_names),
            "backing_missing_prior_cache_creation_invocation_ids": sorted(
                backing_missing_prior_cache_creation_invocation_ids
            ),
            "backing_prior_creation_wrong_model_invocation_ids": sorted(
                backing_prior_creation_wrong_model_invocation_ids
            ),
            "backing_prior_creation_pricing_mismatch_invocation_ids": sorted(
                backing_prior_creation_pricing_mismatch_invocation_ids
            ),
            "backing_prior_creation_cost_mismatch_invocation_ids": sorted(
                backing_prior_creation_cost_mismatch_invocation_ids
            ),
            "backing_prior_creation_cache_telemetry_invocation_ids": sorted(
                backing_prior_creation_cache_telemetry_invocation_ids
            ),
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "output_tokens": output_tokens,
            "cost_microusd": extraction_cost_microusd,
            "cost_usd": round(extraction_cost_microusd / 1_000_000, 6),
            "unmetered_cost_reservation_microusd": int(
                state["unmetered_cost_reservation_microusd"]
            ),
            "budgeted_cost_microusd": extraction_cost_microusd
            + int(state["unmetered_cost_reservation_microusd"]),
            "succeeded_runs_without_invocation": len(backing_runs_without_declared_invocation_ids),
            "succeeded_run_ids_without_invocation": backing_runs_without_declared_invocation_ids,
            "missing_link_targets": missing_invocation_targets,
            "explicit_cache_events": dict(sorted(explicit_cache_events.items())),
            "explicit_cache_names": sorted(explicit_cache_names),
            "corpus_cache_creation_names": sorted(corpus_cache_creation_names),
            "matching_cache_creation_names": sorted(matching_cache_creation_names),
            "matching_cache_creation_wrong_model_names": sorted(
                matching_cache_creation_wrong_model_names
            ),
            "matching_cache_creation_pricing_mismatch_names": sorted(
                matching_cache_creation_pricing_mismatch_names
            ),
            "matching_cache_creation_cost_mismatch_names": sorted(
                matching_cache_creation_cost_mismatch_names
            ),
            "explicit_cache_zero_token_calls": explicit_cache_zero_token_calls,
            "gemini_36_without_explicit_cache": gemini_36_without_explicit_cache,
            "gemini_36_invocation_count": gemini_36_invocation_count,
        },
    }
    report["checks"] = build_verification_checks(
        report,
        policy,
        require_read_only=enforce_read_only,
    )
    report["failures"] = [check["name"] for check in report["checks"] if not bool(check["passed"])]
    report["passed"] = not report["failures"]
    return report


def build_verification_checks(
    report: Mapping[str, Any],
    thresholds: CorpusVerificationThresholds,
    *,
    require_read_only: bool = True,
) -> list[dict[str, Any]]:
    """Build deterministic mandatory checks from a collected verification report."""

    database = _mapping(report.get("database"))
    migration = _mapping(report.get("migration"))
    counts = _mapping(report.get("counts"))
    pipeline = _mapping(report.get("pipeline"))
    post_extraction_statuses = _mapping(pipeline.get("post_extraction_statuses"))
    extraction_run_statuses = _mapping(pipeline.get("extraction_run_statuses"))
    provenance = _mapping(report.get("provenance"))
    pii_audit = _mapping(report.get("pii_audit"))
    question_bank = _mapping(report.get("question_bank_v2"))
    heuristics = _mapping(report.get("heuristics"))
    era_metrics = _mapping(report.get("era_metrics"))
    ai_invocations = _mapping(report.get("ai_invocations"))
    era_counts = _mapping(era_metrics.get("counts"))
    outcome_eras = _mapping(era_counts.get("outcome_rate"))
    question_eras = _mapping(era_counts.get("question_frequency"))

    checks: list[dict[str, Any]] = []

    def add(name: str, *, actual: Any, expected: Any, passed: bool) -> None:
        checks.append(
            {
                "name": name,
                "passed": bool(passed),
                "actual": actual,
                "expected": expected,
            }
        )

    add(
        "read_only_transaction",
        actual=database.get("transaction_read_only"),
        expected=True if require_read_only else "not required during atomic import",
        passed=(database.get("transaction_read_only") is True if require_read_only else True),
    )
    missing_tables = list(database.get("missing_required_tables") or [])
    add(
        "required_tables_present",
        actual=missing_tables,
        expected=[],
        passed=not missing_tables,
    )
    add(
        "corpus_migration_in_history",
        actual=migration.get("current_revisions") or [],
        expected=thresholds.expected_revision,
        passed=migration.get("expected_revision_in_history") is True,
    )
    complete_runs = _integer(pipeline.get("complete_runs"))
    add(
        "completed_pipeline_run",
        actual=complete_runs,
        expected=">= 1",
        passed=complete_runs >= 1,
    )
    usable_posts = _integer(counts.get("usable_experience_posts"))
    add(
        "usable_experience_posts",
        actual=usable_posts,
        expected=f">= {thresholds.minimum_usable_experience_posts}",
        passed=usable_posts >= thresholds.minimum_usable_experience_posts,
    )
    coverage_value = pipeline.get("selected_post_extraction_coverage")
    coverage_reported = isinstance(coverage_value, Mapping)
    coverage = coverage_value if coverage_reported else {}
    selected_nonduplicate_posts = _integer(coverage.get("selected_nonduplicate_posts"))
    selected_terminal_posts = _integer(coverage.get("terminal_posts"))
    selected_nonterminal_posts = _integer(coverage.get("nonterminal_posts"))
    selected_nonterminal_by_status = dict(
        sorted(_mapping(coverage.get("nonterminal_by_status")).items())
    )
    add(
        "selected_posts_have_terminal_extraction_state",
        actual={
            "selected_nonduplicate_posts": selected_nonduplicate_posts,
            "terminal_posts": selected_terminal_posts,
            "nonterminal_posts": selected_nonterminal_posts,
            "nonterminal_by_status": selected_nonterminal_by_status,
        },
        expected={
            "terminal_posts": selected_nonduplicate_posts,
            "nonterminal_posts": 0,
            "nonterminal_by_status": {},
        },
        passed=(
            coverage_reported
            and selected_nonterminal_posts == 0
            and selected_terminal_posts == selected_nonduplicate_posts
        ),
    )
    running_rows = {
        "posts": _integer(post_extraction_statuses.get("running")),
        "extraction_runs": _integer(extraction_run_statuses.get("running")),
    }
    add(
        "no_stranded_running_extractions",
        actual=running_rows,
        expected={"posts": 0, "extraction_runs": 0},
        passed=not any(running_rows.values()),
    )
    linked_questions = _integer(question_bank.get("complete_linked_entries"))
    add(
        "question_bank_v2_archetypes",
        actual=linked_questions,
        expected=f">= {thresholds.minimum_question_archetypes}",
        passed=linked_questions >= thresholds.minimum_question_archetypes,
    )
    link_integrity_gaps = _integer(question_bank.get("total_link_integrity_gaps"))
    add(
        "question_bank_current_links",
        actual=link_integrity_gaps,
        expected=0,
        passed=link_integrity_gaps == 0,
    )
    observed_followups = _integer(question_bank.get("observed_followup_archetypes"))
    add(
        "observed_followup_statistics",
        actual=observed_followups,
        expected=">= 1",
        passed=observed_followups >= 1,
    )
    security_archetypes = _integer(question_bank.get("current_security_archetypes"))
    add(
        "current_security_question_archetypes",
        actual=security_archetypes,
        expected=f">= {thresholds.minimum_current_security_archetypes}",
        passed=security_archetypes >= thresholds.minimum_current_security_archetypes,
    )
    security_kinds = list(question_bank.get("current_two_security_question_kinds") or [])
    add(
        "distinct_current_security_kinds",
        actual=security_kinds,
        expected=">= 2 distinct kinds",
        passed=len(set(str(kind) for kind in security_kinds)) >= 2,
    )
    two_security_posts = _integer(question_bank.get("current_two_security_question_posts"))
    add(
        "current_same_post_two_security_pattern",
        actual=two_security_posts,
        expected=">= 1",
        passed=two_security_posts >= 1,
    )
    current_security_outcomes = _integer(question_bank.get("current_security_outcomes"))
    add(
        "current_security_outcome_evidence",
        actual=current_security_outcomes,
        expected=">= 1",
        passed=current_security_outcomes >= 1,
    )
    qualified_heuristics = _integer(heuristics.get("qualified_medium_high"))
    add(
        "qualified_medium_high_heuristics",
        actual=qualified_heuristics,
        expected=f">= {thresholds.minimum_medium_high_heuristics}",
        passed=qualified_heuristics >= thresholds.minimum_medium_high_heuristics,
    )
    tips = _integer(counts.get(CorpusTip.__tablename__))
    add("tips_populated", actual=tips, expected=">= 1", passed=tips >= 1)
    outcomes = _integer(counts.get(CorpusOutcome.__tablename__))
    add("outcomes_populated", actual=outcomes, expected=">= 1", passed=outcomes >= 1)
    provenance_gaps = _integer(provenance.get("total_gaps"))
    add(
        "artifact_provenance_complete",
        actual=provenance_gaps,
        expected=0,
        passed=provenance_gaps == 0,
    )
    assignment_gaps = _integer(provenance.get("total_assignment_gaps"))
    add(
        "aggregate_assignments_complete",
        actual=assignment_gaps,
        expected=0,
        passed=assignment_gaps == 0,
    )
    pii_leaks = _integer(pii_audit.get("total_leak_rows"))
    add("table_wide_pii_audit", actual=pii_leaks, expected=0, passed=pii_leaks == 0)
    outcome_current = _integer(outcome_eras.get("current_2y"))
    add(
        "current_era_outcome_metrics",
        actual=outcome_current,
        expected=">= 1",
        passed=outcome_current >= 1,
    )
    question_current = _integer(question_eras.get("current_2y"))
    add(
        "current_era_question_metrics",
        actual=question_current,
        expected=">= 1",
        passed=question_current >= 1,
    )
    aggregate_era_gaps = _integer(era_metrics.get("aggregate_era_gaps"))
    add(
        "aggregate_era_distributions_complete",
        actual=aggregate_era_gaps,
        expected=0,
        passed=aggregate_era_gaps == 0,
    )
    invocation_count = _integer(ai_invocations.get("count"))
    add(
        "extraction_ai_invocations_logged",
        actual=invocation_count,
        expected=">= 1",
        passed=invocation_count >= 1,
    )
    missing_backing_run_post_ids = list(
        pipeline.get("succeeded_posts_without_backing_run_ids") or []
    )
    backing_succeeded_posts = _integer(ai_invocations.get("backing_succeeded_post_count"))
    backing_run_count = _integer(ai_invocations.get("backing_extraction_run_count"))
    add(
        "succeeded_posts_have_backing_runs",
        actual={
            "succeeded_posts": backing_succeeded_posts,
            "backing_runs": backing_run_count,
            "missing_post_ids": missing_backing_run_post_ids,
        },
        expected={
            "backing_runs": backing_succeeded_posts,
            "missing_post_ids": [],
        },
        passed=(backing_run_count == backing_succeeded_posts and not missing_backing_run_post_ids),
    )
    backing_runs_without_invocations = list(
        ai_invocations.get("backing_runs_without_invocations") or []
    )
    backing_invocation_count = _integer(ai_invocations.get("backing_invocation_count"))
    add(
        "backing_runs_have_invocations",
        actual={
            "backing_runs": backing_run_count,
            "backing_invocations": backing_invocation_count,
            "run_ids_without_invocations": backing_runs_without_invocations,
        },
        expected={"run_ids_without_invocations": []},
        passed=(
            not backing_runs_without_invocations
            and (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
        ),
    )
    backing_wrong_model_ids = list(ai_invocations.get("backing_wrong_model_invocation_ids") or [])
    add(
        "backing_invocations_use_exact_gemini_36_flash",
        actual=backing_wrong_model_ids,
        expected=[],
        passed=(
            (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
            and not backing_wrong_model_ids
        ),
    )
    backing_pricing_mismatch_ids = list(ai_invocations.get("backing_pricing_mismatch_ids") or [])
    add(
        "backing_invocations_use_exact_pricing",
        actual=backing_pricing_mismatch_ids,
        expected=[],
        passed=(
            (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
            and not backing_pricing_mismatch_ids
        ),
    )
    backing_cost_mismatch_ids = list(ai_invocations.get("backing_cost_mismatch_ids") or [])
    add(
        "backing_invocation_costs_recompute",
        actual={
            "mismatch_ids": backing_cost_mismatch_ids,
            "expected_cost_microusd": _integer(
                ai_invocations.get("backing_expected_cost_microusd")
            ),
            "actual_cost_microusd": _integer(ai_invocations.get("backing_actual_cost_microusd")),
        },
        expected={"mismatch_ids": []},
        passed=(
            (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
            and not backing_cost_mismatch_ids
        ),
    )
    backing_missing_cache_ids = list(
        ai_invocations.get("backing_missing_explicit_cache_invocation_ids") or []
    )
    add(
        "backing_invocations_log_explicit_cache",
        actual=backing_missing_cache_ids,
        expected=[],
        passed=(
            (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
            and not backing_missing_cache_ids
        ),
    )
    backing_nonpositive_cache_ids = list(
        ai_invocations.get("backing_nonpositive_cached_token_invocation_ids") or []
    )
    add(
        "backing_invocations_have_positive_cached_tokens",
        actual=backing_nonpositive_cache_ids,
        expected=[],
        passed=(
            (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
            and not backing_nonpositive_cache_ids
        ),
    )
    missing_backing_creation_ids = list(
        ai_invocations.get("backing_missing_prior_cache_creation_invocation_ids") or []
    )
    add(
        "backing_cache_names_have_creation_evidence",
        actual=missing_backing_creation_ids,
        expected=[],
        passed=(
            (backing_run_count == 0 or backing_invocation_count >= backing_run_count)
            and not missing_backing_creation_ids
        ),
    )
    backing_creation_wrong_model_ids = list(
        ai_invocations.get("backing_prior_creation_wrong_model_invocation_ids") or []
    )
    add(
        "backing_cache_creations_use_exact_gemini_36_flash",
        actual=backing_creation_wrong_model_ids,
        expected=[],
        passed=not backing_creation_wrong_model_ids,
    )
    backing_creation_pricing_ids = list(
        ai_invocations.get("backing_prior_creation_pricing_mismatch_invocation_ids") or []
    )
    add(
        "backing_cache_creations_use_exact_pricing",
        actual=backing_creation_pricing_ids,
        expected=[],
        passed=not backing_creation_pricing_ids,
    )
    backing_creation_cost_ids = list(
        ai_invocations.get("backing_prior_creation_cost_mismatch_invocation_ids") or []
    )
    add(
        "backing_cache_creation_costs_recompute",
        actual=backing_creation_cost_ids,
        expected=[],
        passed=not backing_creation_cost_ids,
    )
    backing_creation_cache_ids = list(
        ai_invocations.get("backing_prior_creation_cache_telemetry_invocation_ids") or []
    )
    add(
        "backing_cache_creations_have_positive_cached_tokens",
        actual=backing_creation_cache_ids,
        expected=[],
        passed=not backing_creation_cache_ids,
    )
    cache_events = ai_invocations.get("explicit_cache_events")
    cache_events = cache_events if isinstance(cache_events, Mapping) else {}
    gemini_36_calls = _integer(ai_invocations.get("gemini_36_invocation_count"))
    accepted_pipeline_run_id = str(ai_invocations.get("accepted_pipeline_run_id") or "").strip()
    accepted_run_invocations = _integer(ai_invocations.get("accepted_run_invocation_count"))
    wrong_model_invocation_ids = list(
        ai_invocations.get("accepted_run_wrong_model_invocation_ids") or []
    )
    add(
        "accepted_run_uses_exact_gemini_36_flash",
        actual={
            "pipeline_run_id": accepted_pipeline_run_id or None,
            "accepted_run_invocations": accepted_run_invocations,
            "gemini_3_6_flash_invocations": gemini_36_calls,
            "wrong_model_invocation_ids": wrong_model_invocation_ids,
        },
        expected={
            "pipeline_run_id": "a completed corpus pipeline run",
            "gemini_3_6_flash_invocations": "all accepted-run invocations",
            "wrong_model_invocation_ids": [],
        },
        passed=(
            bool(accepted_pipeline_run_id)
            and accepted_run_invocations >= 1
            and gemini_36_calls == accepted_run_invocations
            and not wrong_model_invocation_ids
        ),
    )
    accepted_pricing_mismatch_ids = list(
        ai_invocations.get("accepted_run_pricing_mismatch_ids") or []
    )
    add(
        "accepted_run_uses_exact_gemini_36_pricing",
        actual=accepted_pricing_mismatch_ids,
        expected=[],
        passed=gemini_36_calls >= 1 and not accepted_pricing_mismatch_ids,
    )
    accepted_cost_mismatch_ids = list(ai_invocations.get("accepted_run_cost_mismatch_ids") or [])
    add(
        "accepted_run_invocation_costs_recompute",
        actual={
            "mismatch_ids": accepted_cost_mismatch_ids,
            "expected_cost_microusd": _integer(
                ai_invocations.get("accepted_run_expected_cost_microusd")
            ),
            "actual_cost_microusd": _integer(
                ai_invocations.get("accepted_run_actual_cost_microusd")
            ),
        },
        expected={"mismatch_ids": []},
        passed=gemini_36_calls >= 1 and not accepted_cost_mismatch_ids,
    )
    cache_reuse_count = _integer(cache_events.get("reused"))
    accepted_cache_names = {
        str(name)
        for name in (ai_invocations.get("explicit_cache_names") or [])
        if str(name).strip()
    }
    backing_cache_names = {
        str(name) for name in (ai_invocations.get("backing_cache_names") or []) if str(name).strip()
    }
    configured_cache_name = str(ai_invocations.get("accepted_configured_cache_name") or "").strip()
    add(
        "accepted_run_declares_cache_name",
        actual=configured_cache_name or None,
        expected="a nonempty source_config.cached_content_name",
        passed=bool(configured_cache_name),
    )
    accepted_cache_name_mismatch_ids = list(
        ai_invocations.get("accepted_run_cache_name_mismatch_ids") or []
    )
    expected_cache_names = {configured_cache_name} if configured_cache_name else set()
    add(
        "accepted_and_backing_cache_names_match_config",
        actual={
            "configured_cache_name": configured_cache_name or None,
            "accepted_cache_names": sorted(accepted_cache_names),
            "backing_cache_names": sorted(backing_cache_names),
            "accepted_mismatch_ids": accepted_cache_name_mismatch_ids,
        },
        expected={
            "accepted_cache_names": sorted(expected_cache_names),
            "backing_cache_names": sorted(expected_cache_names),
            "accepted_mismatch_ids": [],
        },
        passed=(
            bool(configured_cache_name)
            and accepted_cache_names == expected_cache_names
            and backing_cache_names == expected_cache_names
            and not accepted_cache_name_mismatch_ids
        ),
    )
    non_reuse_invocation_ids = list(
        ai_invocations.get("accepted_run_non_reuse_invocation_ids") or []
    )
    accepted_creation_invocation_ids = list(
        ai_invocations.get("accepted_run_creation_invocation_ids") or []
    )
    accepted_run_reuses_only = (
        accepted_run_invocations >= 1
        and cache_reuse_count == accepted_run_invocations
        and not non_reuse_invocation_ids
        and not accepted_creation_invocation_ids
    )
    add(
        "accepted_run_reuses_configured_cache",
        actual={
            "accepted_run_invocations": accepted_run_invocations,
            "reuse_events": cache_reuse_count,
            "non_reuse_invocation_ids": non_reuse_invocation_ids,
            "creation_invocation_ids": accepted_creation_invocation_ids,
        },
        expected={
            "reuse_events": accepted_run_invocations,
            "non_reuse_invocation_ids": [],
            "creation_invocation_ids": [],
        },
        passed=accepted_run_reuses_only,
    )
    matching_cache_creation_names = list(ai_invocations.get("matching_cache_creation_names") or [])
    matching_cache_creation_name_set = {
        str(name) for name in matching_cache_creation_names if str(name).strip()
    }
    prior_creation_invocation_id = str(
        ai_invocations.get("accepted_prior_cache_creation_invocation_id") or ""
    ).strip()
    prior_creation_cache_telemetry_valid = (
        ai_invocations.get("accepted_prior_creation_cache_telemetry_valid") is True
    )
    add(
        "explicit_cache_creation_logged",
        actual={
            "configured_cache_name": configured_cache_name or None,
            "matching_creation_names": sorted(matching_cache_creation_name_set),
            "prior_creation_invocation_id": prior_creation_invocation_id or None,
            "positive_cached_tokens": prior_creation_cache_telemetry_valid,
        },
        expected="a valid same-name cache creation before the accepted scaled run",
        passed=(
            bool(configured_cache_name)
            and matching_cache_creation_name_set == expected_cache_names
            and bool(prior_creation_invocation_id)
            and prior_creation_cache_telemetry_valid
        ),
    )
    creation_wrong_model_names = list(
        ai_invocations.get("matching_cache_creation_wrong_model_names") or []
    )
    add(
        "matching_cache_creation_uses_exact_gemini_36_flash",
        actual=creation_wrong_model_names,
        expected=[],
        passed=bool(prior_creation_invocation_id) and not creation_wrong_model_names,
    )
    creation_pricing_mismatch_names = list(
        ai_invocations.get("matching_cache_creation_pricing_mismatch_names") or []
    )
    add(
        "matching_cache_creation_uses_exact_pricing",
        actual=creation_pricing_mismatch_names,
        expected=[],
        passed=bool(prior_creation_invocation_id) and not creation_pricing_mismatch_names,
    )
    creation_cost_mismatch_names = list(
        ai_invocations.get("matching_cache_creation_cost_mismatch_names") or []
    )
    add(
        "matching_cache_storage_charge_recomputes",
        actual=creation_cost_mismatch_names,
        expected=[],
        passed=bool(prior_creation_invocation_id) and not creation_cost_mismatch_names,
    )
    add(
        "explicit_cache_reuse_logged",
        actual={
            "reuse_events": cache_reuse_count,
            "accepted_run_invocations": accepted_run_invocations,
        },
        expected={"reuse_events": accepted_run_invocations},
        passed=accepted_run_reuses_only,
    )
    zero_cache_calls = _integer(ai_invocations.get("explicit_cache_zero_token_calls"))
    add(
        "explicit_cache_calls_have_cached_tokens",
        actual=zero_cache_calls,
        expected=0,
        passed=gemini_36_calls >= 1 and zero_cache_calls == 0,
    )
    missing_cache_metadata = _integer(ai_invocations.get("gemini_36_without_explicit_cache"))
    add(
        "gemini_36_calls_log_explicit_cache",
        actual=missing_cache_metadata,
        expected=0,
        passed=gemini_36_calls >= 1 and missing_cache_metadata == 0,
    )
    extraction_cost_microusd = _integer(ai_invocations.get("cost_microusd"))
    unmetered_reservation_microusd = _integer(
        ai_invocations.get("unmetered_cost_reservation_microusd")
    )
    budgeted_cost_microusd = extraction_cost_microusd + unmetered_reservation_microusd
    add(
        "extraction_cost_at_or_below_500_usd",
        actual={
            "metered_cost_microusd": extraction_cost_microusd,
            "unmetered_cost_reservation_microusd": unmetered_reservation_microusd,
            "budgeted_cost_microusd": budgeted_cost_microusd,
        },
        expected="<= 500000000 microusd",
        passed=budgeted_cost_microusd <= 500_000_000,
    )
    unlinked_runs = _integer(ai_invocations.get("succeeded_runs_without_invocation"))
    add(
        "succeeded_extractions_link_invocations",
        actual=unlinked_runs,
        expected=0,
        passed=unlinked_runs == 0,
    )
    missing_targets = _integer(ai_invocations.get("missing_link_targets"))
    add(
        "extraction_invocation_links_resolve",
        actual=missing_targets,
        expected=0,
        passed=missing_targets == 0,
    )
    return checks


async def _scan_verification_rows(
    session: AsyncSession,
    statement: Any,
    model: type[Any],
    state: dict[str, Any],
) -> None:
    result = await session.stream_scalars(statement.execution_options(yield_per=500))
    try:
        async for row in result:
            state["counts"][model.__tablename__] += 1
            _record_pii_audit(state["pii_tables"], model.__tablename__, row)
            _record_verification_metrics(state, row)
    finally:
        await result.close()


def _record_verification_metrics(state: dict[str, Any], row: Any) -> None:
    if isinstance(row, CorpusPipelineRun):
        state["unmetered_cost_reservation_microusd"] += max(
            0,
            _integer(_mapping(row.counters).get("unmetered_cost_reservation_microusd")),
        )
        if row.status == "complete":
            state["pipeline_complete_runs"] += 1
            complete_run = {
                "id": row.id,
                "status": row.status,
                "source_config": row.source_config,
                "started_at": row.started_at.isoformat(),
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
                "cost_microusd": int(row.cost_microusd or 0),
                "counters": row.counters,
            }
            state["complete_pipeline_runs"][row.id] = complete_run
            latest_complete = state["latest_complete_pipeline_run"]
            if (
                latest_complete is None
                or row.started_at.isoformat() > latest_complete["started_at"]
            ):
                state["latest_complete_pipeline_run"] = complete_run
        latest = state["latest_pipeline_run"]
        if latest is None or row.started_at.isoformat() > latest["started_at"]:
            state["latest_pipeline_run"] = {
                "id": row.id,
                "status": row.status,
                "source_config": row.source_config,
                "started_at": row.started_at.isoformat(),
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
                "cost_microusd": int(row.cost_microusd or 0),
                "counters": row.counters,
            }
        return

    if isinstance(row, CorpusPost):
        state["post_source_urls"][row.id] = row.source_url
        state["extraction_statuses"][row.extraction_status] += 1
        if row.extraction_status == "succeeded":
            state["succeeded_post_ids"].add(row.id)
        _record_selected_post_extraction_coverage(state, row)
        if not _valid_source_url(row.source_url):
            state["provenance_gaps"]["posts.invalid_source_url"] += 1
        classification = _mapping(row.source_metadata).get("model_classification")
        if (
            row.extraction_status == "succeeded"
            and isinstance(classification, Mapping)
            and classification.get("usable") is True
            and classification.get("experience_bearing") is True
            and str(classification.get("primary_visa_class") or "").upper().replace("-", "") == "F1"
        ):
            state["usable_experience_posts"] += 1
            if not str(classification.get("evidence_quote") or "").strip():
                state["provenance_gaps"]["posts.classification_evidence_quote"] += 1
        return

    if isinstance(row, CorpusExtractionRun):
        state["extraction_run_statuses"][row.status] += 1
        if row.status == "succeeded":
            if row.ai_invocation_id:
                state["succeeded_run_invocation_ids"].add(row.ai_invocation_id)
            else:
                state["succeeded_runs_without_invocation"] += 1
            completed_at = row.completed_at or row.created_at
            run_summary = {
                "id": row.id,
                "post_id": row.post_id,
                "pipeline_run_id": row.pipeline_run_id,
                "ai_invocation_id": row.ai_invocation_id,
                "created_at": row.created_at.isoformat(),
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
            }
            latest_by_post = state["latest_succeeded_extraction_run_by_post"]
            current = latest_by_post.get(row.post_id)
            order_key = (completed_at.isoformat(), str(row.id))
            current_key = (
                (
                    str(current.get("completed_at") or current["created_at"]),
                    str(current["id"]),
                )
                if current is not None
                else None
            )
            if current_key is None or order_key > current_key:
                latest_by_post[row.post_id] = run_summary
        return

    if isinstance(row, CorpusQuestionArchetype):
        state["archetype_ids"].add(row.id)
        state["archetype_active_by_id"][row.id] = bool(row.active)
        if row.active:
            state["active_archetype_ids"].add(row.id)
            if not _distribution_has_data(row.era_distribution):
                state["question_archetypes_missing_era"] += 1
            if _question_archetype_complete(row):
                state["complete_question_archetype_ids"].add(row.id)
            if _followup_statistics_have_observations(row.followup_distribution):
                state["observed_followup_archetype_ids"].add(row.id)
        if row.question_bank_entry_id is not None and row.question_bank_version is not None:
            link_key = (row.question_bank_entry_id, row.question_bank_version)
            state["linked_bank_keys"].add(link_key)
            state["archetype_link_by_id"][row.id] = link_key
        security_kinds = _security_kinds(row)
        if row.active and _is_security_archetype(row, security_kinds):
            state["security_kinds_by_archetype"][row.id] = security_kinds
            if _distribution_label_has_data(row.era_distribution, "current_2y"):
                state["current_security_archetype_ids"].add(row.id)
        return

    if isinstance(row, CorpusQuestion):
        if row.archetype_id:
            state["question_assignments"].add(row.archetype_id)
        else:
            state["questions_without_archetype"] += 1
        _record_artifact_provenance(
            state,
            table_name=CorpusQuestion.__tablename__,
            post_id=row.source_post_id,
            source_url=row.source_url,
            quotes=[row.evidence_quote],
        )
        if _is_current_date(row.post_date):
            kinds = {
                kind
                for value in [
                    row.canonical_question,
                    *list(row.phrasing_variants or []),
                ]
                for kind in detect_security_question_kinds(str(value))
            }
            if kinds or "security" in row.topic.casefold():
                state["current_security_questions_by_post"][row.source_post_id].append(
                    {
                        "id": row.id,
                        "kinds": kinds or {"unclassified"},
                        "sequence_index": row.sequence_index,
                    }
                )
        return

    if isinstance(row, CorpusHeuristic):
        state["heuristic_ids"].add(row.id)
        state["heuristic_tiers"][row.confidence_tier] += 1
        if not row.killed:
            if not _distribution_has_data(row.era_distribution):
                state["heuristics_missing_era"] += 1
            if row.confidence_tier in {"medium", "high"}:
                state["behavior_heuristic_ids"].add(row.id)
                if _structured_profile_conditions(
                    row.profile_conditions
                ) and _structured_trigger_pattern(row.trigger_pattern):
                    state["qualified_medium_high_heuristics"] += 1
        return

    if isinstance(row, CorpusHeuristicEvidence):
        if row.heuristic_id:
            state["heuristic_assignments"].add(row.heuristic_id)
        else:
            state["heuristic_evidence_without_aggregate"] += 1
        _record_artifact_provenance(
            state,
            table_name=CorpusHeuristicEvidence.__tablename__,
            post_id=row.source_post_id,
            source_url=row.source_url,
            quotes=row.evidence_quotes,
        )
        return

    if isinstance(row, CorpusTip):
        _record_artifact_provenance(
            state,
            table_name=CorpusTip.__tablename__,
            post_id=row.source_post_id,
            source_url=row.source_url,
            quotes=row.evidence_quotes,
        )
        return

    if isinstance(row, CorpusOutcome):
        _record_artifact_provenance(
            state,
            table_name=CorpusOutcome.__tablename__,
            post_id=row.source_post_id,
            source_url=row.source_url,
            quotes=[row.evidence_quote],
        )
        if row.security_questions_present and _is_current_date(
            row.interview_month or row.post_date
        ):
            state["current_security_outcomes"] += 1
        return

    if isinstance(row, CorpusEraMetric):
        state["era_metric_counts"][row.metric_type][row.era_label] += 1
        state["era_metric_samples"][row.metric_type][row.era_label] += int(row.sample_count or 0)


def _record_selected_post_extraction_coverage(
    state: dict[str, Any],
    row: CorpusPost,
) -> None:
    """Account for extraction completeness without treating quarantined rows as work."""

    metadata = _mapping(row.source_metadata)
    if str(metadata.get("duplicate_of_source_id") or "").strip():
        state["duplicate_posts_exempted"] += 1
        return

    if metadata.get("selection_active") is False:
        state["deactivated_posts_exempted"] += 1
        return

    filter_classification = _mapping(metadata.get("filter_classification"))
    filter_selected = filter_classification.get("selected")
    explicitly_not_selected = filter_selected is False
    quarantined_after_prior_extraction = (
        row.extraction_status == "skipped"
        and "model_classification" not in metadata
        and int(row.extraction_attempts or 0) > 0
    )
    if explicitly_not_selected or quarantined_after_prior_extraction:
        state["deactivated_posts_exempted"] += 1
        return
    if filter_selected is not True:
        return

    state["selected_nonduplicate_posts"] += 1
    if row.extraction_status in _TERMINAL_SELECTED_EXTRACTION_STATUSES:
        state["selected_terminal_posts"] += 1
    else:
        state["selected_nonterminal_statuses"][row.extraction_status] += 1


def _record_artifact_provenance(
    state: dict[str, Any],
    *,
    table_name: str,
    post_id: str,
    source_url: str,
    quotes: Sequence[str] | None,
) -> None:
    if not _valid_source_url(source_url):
        state["provenance_gaps"][f"{table_name}.invalid_source_url"] += 1
    expected_source_url = state["post_source_urls"].get(post_id)
    if expected_source_url is None or source_url != expected_source_url:
        state["provenance_gaps"][f"{table_name}.source_url_mismatch"] += 1
    if not quotes or not all(str(quote or "").strip() for quote in quotes):
        state["provenance_gaps"][f"{table_name}.evidence_quote"] += 1


def _record_pii_audit(tables: dict[str, Any], table_name: str, row: Any) -> None:
    summary = tables.setdefault(
        table_name,
        {
            "rows_scanned": 0,
            "leak_rows": 0,
            "leak_fields": {},
            "sample_rows": [],
        },
    )
    summary["rows_scanned"] += 1
    leak_paths: set[str] = set()
    for column_name, value in _row_dict(row).items():
        leak_paths.update(_pii_leak_paths(value, path=column_name))
    if not leak_paths:
        return
    summary["leak_rows"] += 1
    field_counts = Counter(summary["leak_fields"])
    field_counts.update(leak_paths)
    summary["leak_fields"] = dict(sorted(field_counts.items()))
    if len(summary["sample_rows"]) < 20:
        summary["sample_rows"].append(
            {
                "row_id": _row_identifier(row),
                "fields": sorted(leak_paths),
            }
        )


def _pii_leak_paths(value: Any, *, path: str) -> set[str]:
    if isinstance(value, str):
        if value == REDACTION:
            return set()
        parsed = urlsplit(value) if value.startswith(("http://", "https://")) else None
        if contains_direct_identifier(value) or (
            parsed is not None and (parsed.username is not None or parsed.password is not None)
        ):
            return {path}
        return set()
    if isinstance(value, Mapping):
        leaks: set[str] = set()
        for key, item in value.items():
            normalized_key = _normalize_key(str(key))
            item_path = f"{path}.{key}"
            if normalized_key in _REDDIT_IDENTITY_KEYS and _contains_unredacted_value(item):
                leaks.add(item_path)
            leaks.update(_pii_leak_paths(item, path=item_path))
        return leaks
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        leaks: set[str] = set()
        for index, item in enumerate(value):
            leaks.update(_pii_leak_paths(item, path=f"{path}[{index}]"))
        return leaks
    return set()


def _contains_unredacted_value(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().casefold() not in {
            REDACTION,
            "deleted",
            "none",
            "null",
            "removed",
        }
    if isinstance(value, Mapping | Sequence):
        return bool(value)
    return True


def _normalize_key(value: str) -> str:
    snake_case = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
    return snake_case.casefold().replace("-", "_").replace(" ", "_")


def _row_identifier(row: Any) -> str:
    values = [str(getattr(row, column.name)) for column in row.__table__.primary_key.columns]
    return ":".join(values)


def _valid_source_url(value: str) -> bool:
    parsed = urlsplit(str(value or ""))
    return bool(
        parsed.scheme in {"http", "https"}
        and parsed.netloc
        and parsed.username is None
        and parsed.password is None
    )


def _distribution_has_data(value: Any) -> bool:
    if not isinstance(value, Mapping) or not value:
        return False
    return any(
        isinstance(statistics, Mapping)
        and (
            _positive_number(statistics.get("count"))
            or _positive_number(statistics.get("weighted_count"))
        )
        for statistics in value.values()
    )


def _distribution_label_has_data(value: Any, label: str) -> bool:
    if not isinstance(value, Mapping):
        return False
    statistics = value.get(label)
    return bool(
        isinstance(statistics, Mapping)
        and (
            _positive_number(statistics.get("count"))
            or _positive_number(statistics.get("weighted_count"))
        )
    )


def _security_kinds(archetype: CorpusQuestionArchetype) -> set[str]:
    values = [archetype.canonical_question, *list(archetype.phrasing_variants or [])]
    return {kind for value in values for kind in detect_security_question_kinds(str(value))}


def _is_security_archetype(
    archetype: CorpusQuestionArchetype,
    security_kinds: set[str],
) -> bool:
    return "security" in archetype.topic.casefold() or bool(security_kinds)


def _structured_profile_conditions(value: Any) -> bool:
    if not isinstance(value, Mapping) or not value:
        return False
    expected_keys = {
        "academic_gap",
        "career_change",
        "degree_levels",
        "funding_types",
        "home_countries",
        "prior_refusal",
        "program_fields",
        "work_experience_bands",
    }
    return bool(expected_keys & set(value))


def _structured_trigger_pattern(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    return bool(
        str(value.get("summary") or "").strip()
        and isinstance(value.get("answer_signals"), Sequence)
        and not isinstance(value.get("answer_signals"), (str, bytes, bytearray))
        and any(str(signal).strip() for signal in value["answer_signals"])
    )


def _question_archetype_complete(row: CorpusQuestionArchetype) -> bool:
    return bool(
        row.phrasing_variants
        and row.frequency_count > 0
        and row.source_post_count > 0
        and _positive_number(row.weighted_frequency)
        and _distribution_has_data(row.position_distribution)
        and _followup_statistics_structured(row.followup_distribution)
        and _distribution_has_data(row.era_distribution)
    )


def _followup_statistics_structured(value: Any) -> bool:
    return bool(
        isinstance(value, Mapping)
        and {"total_count", "weighted_count", "targets"}.issubset(value)
        and isinstance(value.get("targets"), Sequence)
        and not isinstance(value.get("targets"), (str, bytes, bytearray))
        and _nonnegative_number(value.get("total_count"))
        and _nonnegative_number(value.get("weighted_count"))
    )


def _followup_statistics_have_observations(value: Any) -> bool:
    return bool(
        _followup_statistics_structured(value)
        and _positive_number(value.get("total_count"))
        and value.get("targets")
    )


def _is_corpus_question_bank_row(
    row: QuestionBankEntry,
    *,
    archetype_id: str,
) -> bool:
    try:
        source_notes = json.loads(str(row.source_notes or ""))
    except (TypeError, ValueError):
        return False
    return bool(
        isinstance(source_notes, Mapping)
        and _integer(source_notes.get("schema_version")) >= 2
        and source_notes.get("source") == "corpus_aggregate"
        and source_notes.get("archetype_id") == archetype_id
    )


def _evaluate_question_bank_links(
    state: Mapping[str, Any],
    bank_rows: Mapping[tuple[str, int], QuestionBankEntry],
) -> dict[str, Any]:
    bank_versions_by_id: dict[str, list[QuestionBankEntry]] = defaultdict(list)
    for row in bank_rows.values():
        bank_versions_by_id[row.id].append(row)
    valid_archetype_ids: set[str] = set()
    integrity_gaps: Counter[str] = Counter()
    version_distribution: Counter[int] = Counter()
    for archetype_id in state["archetype_ids"]:
        key = state["archetype_link_by_id"].get(archetype_id)
        if key is None:
            integrity_gaps["missing_link"] += 1
            continue
        version_distribution[key[1]] += 1
        linked_row = bank_rows.get(key)
        if linked_row is None:
            integrity_gaps["missing_linked_row"] += 1
            continue
        if key[1] < 2:
            integrity_gaps["linked_version_below_2"] += 1
            continue
        if not _is_corpus_question_bank_row(linked_row, archetype_id=archetype_id):
            integrity_gaps["invalid_corpus_schema"] += 1
            continue
        versions = bank_versions_by_id.get(key[0], [])
        latest_version = max((row.version for row in versions), default=0)
        if key[1] != latest_version:
            integrity_gaps["link_not_latest_version"] += 1
            continue
        active_versions = sorted(row.version for row in versions if row.active)
        expected_active = bool(state["archetype_active_by_id"].get(archetype_id))
        expected_active_versions = [key[1]] if expected_active else []
        if active_versions != expected_active_versions:
            integrity_gaps["active_version_mismatch"] += 1
            continue
        valid_archetype_ids.add(archetype_id)
    return {
        "valid_archetype_ids": valid_archetype_ids,
        "complete_archetype_ids": valid_archetype_ids
        & set(state["complete_question_archetype_ids"]),
        "active_archetype_ids": valid_archetype_ids & set(state["active_archetype_ids"]),
        "integrity_gaps": integrity_gaps,
        "version_distribution": version_distribution,
    }


def _positive_number(value: Any) -> bool:
    try:
        return Decimal(str(value or 0)) > 0
    except (ArithmeticError, ValueError):
        return False


def _nonnegative_number(value: Any) -> bool:
    try:
        return Decimal(str(value or 0)) >= 0
    except (ArithmeticError, ValueError):
        return False


def _is_current_date(value: date) -> bool:
    today = date.today()
    return value >= date(today.year - 2, 1, 1)


def _revision_history_contains(
    current_revisions: Sequence[str],
    *,
    expected_revision: str,
    alembic_ini_path: Path,
) -> tuple[bool, list[str]]:
    if not current_revisions:
        return False, ["database has no Alembic revision"]
    config = AlembicConfig(str(alembic_ini_path))
    scripts = ScriptDirectory.from_config(config)
    errors: list[str] = []
    for current_revision in current_revisions:
        if current_revision == expected_revision:
            return True, errors
        try:
            history = scripts.iterate_revisions(current_revision, "base")
            if any(revision.revision == expected_revision for revision in history):
                return True, errors
        except Exception as error:  # pragma: no cover - defensive evidence path
            errors.append(f"{current_revision}: {type(error).__name__}: {error}")
    return False, errors


def _corpus_extraction_operation_filter() -> Any:
    return or_(
        *(
            AIInvocation.operation.like(f"{prefix}%")
            for prefix in _CORPUS_EXTRACTION_OPERATION_PREFIXES
        )
    )


def _corpus_ai_invocation_filter() -> Any:
    """Include every params-linked corpus attempt even if its operation is mislabelled."""

    return or_(
        _corpus_extraction_operation_filter(),
        AIInvocation.params_json["corpus_extraction_run_id"].as_string().is_not(None),
    )


def _corpus_snapshot_ai_invocation_filter() -> Any:
    return or_(
        AIInvocation.operation.like("corpus_%"),
        AIInvocation.params_json["corpus_extraction_run_id"].as_string().is_not(None),
    )


def _is_corpus_extraction_operation(value: str) -> bool:
    return str(value).startswith(_CORPUS_EXTRACTION_OPERATION_PREFIXES)


def _is_corpus_ai_invocation_row(row: Mapping[str, Any]) -> bool:
    params = _mapping(row.get("params_json"))
    return str(row.get("operation") or "").startswith("corpus_") or bool(
        str(params.get("corpus_extraction_run_id") or "").strip()
    )


def _invocation_observed_at(row: AIInvocation) -> str:
    observed_at = row.created_at or row.completed_at
    return observed_at.isoformat() if observed_at is not None else ""


def _latest_cache_creation_before(
    records: Sequence[Mapping[str, Any]],
    *,
    before: str,
) -> Mapping[str, Any] | None:
    if not before:
        return None
    prior = [
        record
        for record in records
        if str(record.get("observed_at") or "") and str(record["observed_at"]) < before
    ]
    if not prior:
        return None
    return max(
        prior,
        key=lambda record: (
            str(record.get("observed_at") or ""),
            str(record.get("invocation_id") or ""),
        ),
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _integer(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _gemini_36_invocation_cost_audit(
    row: AIInvocation,
    params: Mapping[str, Any],
) -> dict[str, Any]:
    pricing = _mapping(params.get("pricing"))
    pricing_matches = all(
        _decimal_or_none(pricing.get(key)) == expected
        for key, expected in _GEMINI_36_FLASH_PRICING.items()
    )
    input_tokens = max(0, int(row.input_tokens or 0))
    cached_tokens = min(
        input_tokens,
        max(0, _integer(params.get("cached_input_tokens"))),
    )
    output_tokens = max(0, int(row.output_tokens or 0))
    token_cost = int(
        (
            Decimal(input_tokens - cached_tokens)
            * _GEMINI_36_FLASH_PRICING["input_usd_per_million_tokens"]
            + Decimal(cached_tokens)
            * _GEMINI_36_FLASH_PRICING["cached_input_usd_per_million_tokens"]
            + Decimal(output_tokens) * _GEMINI_36_FLASH_PRICING["output_usd_per_million_tokens"]
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    cache = _mapping(params.get("explicit_cache"))
    cache_event = str(cache.get("event") or "")
    declared_storage_cost = max(0, _integer(cache.get("storage_cost_microusd")))
    expected_storage_cost = 0
    storage_telemetry_matches = declared_storage_cost == 0
    if cache_event == "created":
        total_tokens = max(0, _integer(cache.get("total_tokens")))
        ttl_seconds = max(0, _integer(cache.get("ttl_seconds")))
        expected_storage_cost = int(
            (
                Decimal(total_tokens)
                * (Decimal(ttl_seconds) / Decimal(3_600))
                * _GEMINI_36_FLASH_PRICING["cache_storage_usd_per_million_tokens_hour"]
            ).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        )
        storage_telemetry_matches = (
            total_tokens > 0
            and ttl_seconds > 0
            and declared_storage_cost > 0
            and declared_storage_cost == expected_storage_cost
        )
    expected_cost = token_cost + expected_storage_cost
    return {
        "pricing_matches": pricing_matches,
        "cost_matches": int(row.cost_microusd or 0) == expected_cost,
        "storage_telemetry_matches": storage_telemetry_matches,
        "expected_cost_microusd": expected_cost,
        "actual_cost_microusd": int(row.cost_microusd or 0),
    }


def _decimal_or_none(value: Any) -> Decimal | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed.is_finite() else None


async def export_snapshot(session: AsyncSession, output_path: Path) -> dict[str, int]:
    # PostgreSQL applies one snapshot to every table read only at REPEATABLE READ.
    # Keep this as the first statement so a concurrent refresh cannot produce an
    # internally inconsistent export assembled from multiple committed states.
    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    tables: dict[str, list[dict[str, Any]]] = {}
    counts: dict[str, int] = {}
    for model in _CORPUS_MODELS:
        rows = (await session.scalars(select(model))).all()
        table_rows = [_row_dict(row) for row in rows]
        tables[model.__tablename__] = table_rows
        counts[model.__tablename__] = len(table_rows)

    invocation_rows = (
        await session.scalars(select(AIInvocation).where(_corpus_snapshot_ai_invocation_filter()))
    ).all()
    tables[AIInvocation.__tablename__] = [_row_dict(row) for row in invocation_rows]
    counts[AIInvocation.__tablename__] = len(invocation_rows)

    bank_ids = set(
        (
            await session.scalars(
                select(CorpusQuestionArchetype.question_bank_entry_id).where(
                    CorpusQuestionArchetype.question_bank_entry_id.is_not(None)
                )
            )
        ).all()
    )
    bank_rows = (
        (
            await session.scalars(
                select(QuestionBankEntry).where(QuestionBankEntry.id.in_(sorted(bank_ids)))
            )
        ).all()
        if bank_ids
        else []
    )
    tables[QuestionBankEntry.__tablename__] = [_row_dict(row) for row in bank_rows]
    counts[QuestionBankEntry.__tablename__] = len(bank_rows)

    document: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "created_at": datetime.now().astimezone().isoformat(),
        "counts": counts,
        "tables": _encode(tables),
    }
    document["content_sha256"] = _snapshot_checksum(document)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.tmp")
    with gzip.open(temporary, "wt", encoding="utf-8") as output:
        json.dump(document, output, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        output.write("\n")
    temporary.replace(output_path)
    return counts


async def import_snapshot(
    session: AsyncSession,
    input_path: Path,
    *,
    replace_existing: bool = True,
) -> dict[str, int]:
    """Load one validated snapshot into the caller-owned transaction."""

    tables, counts = _load_snapshot(input_path)

    if replace_existing:
        for model in _DELETE_ORDER:
            await session.execute(delete(model))
        await session.execute(
            delete(QuestionBankEntry).where(
                QuestionBankEntry.source_notes.contains("corpus_aggregate")
            )
        )
        await session.execute(delete(AIInvocation).where(_corpus_snapshot_ai_invocation_filter()))

    for model in _IMPORT_ORDER:
        rows = tables[model.__tablename__]
        if not rows:
            continue
        table = model.__table__
        primary_keys = [column.name for column in table.primary_key.columns]
        for batch in _batches(rows, SNAPSHOT_IMPORT_BATCH_SIZE):
            statement = pg_insert(table).values(batch)
            updates = {
                column.name: getattr(statement.excluded, column.name)
                for column in table.columns
                if column.name not in primary_keys
            }
            statement = statement.on_conflict_do_update(
                index_elements=primary_keys,
                set_=updates,
            )
            await session.execute(statement)
    readback_counts = await _snapshot_readback_counts(
        session,
        tables,
        replace_existing=replace_existing,
    )
    if readback_counts != counts:
        mismatches = {
            table_name: {"expected": counts[table_name], "actual": actual}
            for table_name, actual in readback_counts.items()
            if actual != counts[table_name]
        }
        raise RuntimeError(f"Corpus snapshot post-import readback failed: {mismatches}")
    return counts


def validate_snapshot_file(input_path: Path) -> dict[str, int]:
    """Validate a snapshot before a production migration/import job mutates the database."""

    _, counts = _load_snapshot(input_path)
    return counts


def _load_snapshot(
    input_path: Path,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    with gzip.open(input_path, "rt", encoding="utf-8") as source:
        document = json.load(source)
    schema_version = document.get("schema_version")
    if schema_version not in {SNAPSHOT_SCHEMA_VERSION, LEGACY_SNAPSHOT_SCHEMA_VERSION}:
        raise ValueError("Unsupported corpus snapshot schema version.")
    if schema_version == SNAPSHOT_SCHEMA_VERSION:
        expected_checksum = str(document.get("content_sha256") or "")
        if len(expected_checksum) != 64 or expected_checksum != _snapshot_checksum(document):
            raise ValueError("Corpus snapshot checksum does not match its contents.")
    raw_tables = _decode(document.get("tables", {}))
    if not isinstance(raw_tables, Mapping):
        raise ValueError("Corpus snapshot tables must be an object.")

    model_by_table = {model.__tablename__: model for model in _IMPORT_ORDER}
    expected_table_names = set(model_by_table)
    if set(raw_tables) != expected_table_names:
        missing = sorted(expected_table_names - set(raw_tables))
        unexpected = sorted(set(raw_tables) - expected_table_names)
        raise ValueError(
            f"Corpus snapshot table set is invalid; missing={missing}, unexpected={unexpected}."
        )
    tables: dict[str, list[dict[str, Any]]] = {}
    for table_name, raw_rows in raw_tables.items():
        if table_name not in model_by_table or not isinstance(raw_rows, list):
            raise ValueError(f"Unexpected corpus snapshot table: {table_name!r}")
        tables[table_name] = [dict(row) for row in raw_rows]
    declared_counts = document.get("counts")
    if not isinstance(declared_counts, Mapping) or set(declared_counts) != expected_table_names:
        raise ValueError("Corpus snapshot counts must declare every imported table exactly once.")
    for table_name, rows in tables.items():
        declared_count = declared_counts.get(table_name)
        if isinstance(declared_count, bool) or not isinstance(declared_count, int):
            raise ValueError(f"Corpus snapshot count for {table_name!r} must be an integer.")
        if declared_count != len(rows):
            raise ValueError(
                f"Corpus snapshot count mismatch for {table_name!r}: "
                f"declared {declared_count}, found {len(rows)}."
            )
        model = model_by_table[table_name]
        primary_key_names = [column.name for column in model.__table__.primary_key.columns]
        primary_keys = [tuple(row.get(name) for name in primary_key_names) for row in rows]
        if any(any(value is None for value in key) for key in primary_keys):
            raise ValueError(f"Corpus snapshot is missing a primary key in {table_name!r}.")
        if len(set(primary_keys)) != len(primary_keys):
            raise ValueError(f"Corpus snapshot contains duplicate keys in {table_name!r}.")
    if any(not _is_corpus_ai_invocation_row(row) for row in tables[AIInvocation.__tablename__]):
        raise ValueError("Corpus snapshot contains a non-corpus ai_invocations row.")
    if any(
        "corpus_aggregate" not in str(row.get("source_notes") or "")
        for row in tables[QuestionBankEntry.__tablename__]
    ):
        raise ValueError("Corpus snapshot contains a non-corpus question-bank row.")
    counts = {table_name: len(rows) for table_name, rows in tables.items()}
    return tables, counts


async def _snapshot_readback_counts(
    session: AsyncSession,
    tables: Mapping[str, list[dict[str, Any]]],
    *,
    replace_existing: bool,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for model in _IMPORT_ORDER:
        table_name = model.__tablename__
        rows = tables[table_name]
        if replace_existing and model is AIInvocation:
            statement = (
                select(func.count())
                .select_from(AIInvocation)
                .where(_corpus_snapshot_ai_invocation_filter())
            )
            counts[table_name] = int(await session.scalar(statement) or 0)
        elif replace_existing and model is QuestionBankEntry:
            statement = (
                select(func.count())
                .select_from(QuestionBankEntry)
                .where(QuestionBankEntry.source_notes.contains("corpus_aggregate"))
            )
            counts[table_name] = int(await session.scalar(statement) or 0)
        elif replace_existing:
            statement = select(func.count()).select_from(model)
            counts[table_name] = int(await session.scalar(statement) or 0)
        else:
            counts[table_name] = await _count_imported_primary_keys(session, model, rows)
    return counts


async def _count_imported_primary_keys(
    session: AsyncSession,
    model: type[Any],
    rows: Sequence[Mapping[str, Any]],
) -> int:
    if not rows:
        return 0
    primary_key_columns = list(model.__table__.primary_key.columns)
    count = 0
    for batch in _batches(rows, SNAPSHOT_IMPORT_BATCH_SIZE):
        if len(primary_key_columns) == 1:
            column = primary_key_columns[0]
            values = [row[column.name] for row in batch]
            condition = column.in_(values)
        else:
            values = [tuple(row[column.name] for column in primary_key_columns) for row in batch]
            condition = tuple_(*primary_key_columns).in_(values)
        statement = select(func.count()).select_from(model).where(condition)
        count += int(await session.scalar(statement) or 0)
    return count


def _snapshot_checksum(document: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in document.items() if key != "content_sha256"}
    material = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _batches(values: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    if size <= 0:
        raise ValueError("snapshot import batch size must be positive")
    for index in range(0, len(values), size):
        yield values[index : index + size]


def download_gcs_snapshot(gcs_uri: str, destination: Path) -> Path:
    bucket_name, object_name = _split_gcs_uri(gcs_uri)
    destination.parent.mkdir(parents=True, exist_ok=True)
    storage.Client().bucket(bucket_name).blob(object_name).download_to_filename(destination)
    return destination


def upload_gcs_snapshot(source: Path, gcs_uri: str) -> None:
    bucket_name, object_name = _split_gcs_uri(gcs_uri)
    storage.Client().bucket(bucket_name).blob(object_name).upload_from_filename(source)


def _row_dict(row: Any) -> dict[str, Any]:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, Decimal):
        return {"$decimal": str(value)}
    if isinstance(value, Mapping):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes, bytearray)):
        return [_encode(item) for item in value]
    return value


def _decode(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if isinstance(value, Mapping):
        if set(value) == {"$datetime"}:
            return datetime.fromisoformat(str(value["$datetime"]))
        if set(value) == {"$date"}:
            return date.fromisoformat(str(value["$date"]))
        if set(value) == {"$decimal"}:
            return Decimal(str(value["$decimal"]))
        return {str(key): _decode(item) for key, item in value.items()}
    return value


def _split_gcs_uri(gcs_uri: str) -> tuple[str, str]:
    if not gcs_uri.startswith("gs://"):
        raise ValueError("Snapshot URI must use gs://.")
    bucket_name, separator, object_name = gcs_uri[5:].partition("/")
    if not separator or not bucket_name or not object_name:
        raise ValueError("Snapshot URI must include a bucket and object path.")
    return bucket_name, object_name
