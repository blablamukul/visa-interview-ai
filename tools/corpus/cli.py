from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic.config import Config as AlembicConfig
from sqlalchemy import text
from tools.corpus.arctic_shift import DEFAULT_CACHE_ROOT, DEFAULT_SUBREDDITS, REDDIT_EPOCH
from tools.corpus.db import CorpusRepository
from tools.corpus.extraction import DEFAULT_CORPUS_MODEL
from tools.corpus.pipeline import CorpusPipeline, PipelineConfig
from tools.corpus.snapshot import (
    DEFAULT_ALEMBIC_INI_PATH,
    CorpusVerificationThresholds,
    download_gcs_snapshot,
    export_snapshot,
    import_snapshot,
    upload_gcs_snapshot,
    validate_snapshot_file,
    verify_corpus,
)

from alembic import command as alembic_command
from backend.app.config import Settings
from backend.app.database import Database

CORPUS_PARENT_REVISION = "0004_judgment_reports"
CORPUS_REVISION = "0005_corpus"
MAX_EXTRACTION_COST_USD = 500.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visavoice-corpus",
        description="Harvest, extract, aggregate, and load the M3.5 F1 interview corpus.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    refresh = subparsers.add_parser("refresh", help="Run the idempotent end-to-end refresh.")
    refresh.add_argument("--database-url")
    refresh.add_argument("--cache-root", type=Path, default=DEFAULT_CACHE_ROOT)
    refresh.add_argument("--subreddit", action="append", dest="subreddits")
    refresh.add_argument("--start", type=_parse_datetime, default=REDDIT_EPOCH)
    refresh.add_argument("--end", type=_parse_datetime)
    refresh.add_argument("--minimum-signal-score", type=int, default=7)
    refresh.add_argument("--top-comments", type=int, default=24)
    refresh.add_argument("--comment-concurrency", type=int, default=4)
    refresh.add_argument("--max-extractions", type=int)
    refresh.add_argument("--concurrency", type=int, default=32)
    refresh.add_argument("--retry-failed", action="store_true")
    refresh.add_argument(
        "--max-extraction-cost-usd",
        type=_parse_extraction_cost_usd,
        default=MAX_EXTRACTION_COST_USD,
    )
    refresh.add_argument("--target-usable-experience-posts", type=int)
    refresh.add_argument("--minimum-question-archetypes", type=int, default=75)
    refresh.add_argument(
        "--model",
        choices=(DEFAULT_CORPUS_MODEL,),
        default=DEFAULT_CORPUS_MODEL,
        help="Extraction model; fixed to the verified Gemini pricing policy.",
    )
    refresh.add_argument("--model-registry-version", type=int)
    refresh.add_argument("--cached-content-name")
    refresh.add_argument("--explicit-cache-ttl-seconds", type=int, default=86_400)
    refresh.add_argument("--invocation-org-id")
    refresh.add_argument("--force-comment-refresh", action="store_true")
    refresh.add_argument("--skip-harvest", action="store_true")
    refresh.add_argument("--skip-extraction", action="store_true")

    export_parser = subparsers.add_parser("export", help="Export a sanitized corpus snapshot.")
    export_parser.add_argument("--database-url")
    export_parser.add_argument("--output", type=Path, required=True)
    export_parser.add_argument("--gcs-uri")

    import_parser = subparsers.add_parser("import", help="Import a corpus snapshot.")
    import_parser.add_argument("--database-url")
    import_source = import_parser.add_mutually_exclusive_group(required=True)
    import_source.add_argument("--input", type=Path)
    import_source.add_argument("--gcs-uri")
    import_parser.add_argument("--no-replace", action="store_true")

    migrate_import = subparsers.add_parser(
        "migrate-import",
        help="Apply only the corpus revision and import a GCS snapshot.",
    )
    migrate_import.add_argument("--database-url")
    migrate_import.add_argument("--gcs-uri", required=True)
    migrate_import.add_argument("--revision", choices=(CORPUS_REVISION,), default=CORPUS_REVISION)

    verify = subparsers.add_parser(
        "verify",
        help="Read back the loaded corpus and enforce all production invariants.",
    )
    verify.add_argument("--database-url")
    _add_verification_threshold_arguments(verify)

    rescrub = subparsers.add_parser(
        "rescrub",
        help="Transactionally reapply the current PII scrubber to stored corpus posts.",
    )
    rescrub.add_argument("--database-url")
    return parser


async def run_refresh(arguments: argparse.Namespace) -> dict[str, Any]:
    _validate_refresh_preflight(arguments)
    settings = Settings()
    database_url = (arguments.database_url or settings.database_url).strip()
    google_api_key = settings.google_api_key.strip()
    if not arguments.skip_extraction and not google_api_key:
        raise RuntimeError("GOOGLE_API_KEY is required unless --skip-extraction is used.")
    invocation_org_id = (
        arguments.invocation_org_id or os.getenv("CORPUS_INVOCATION_ORG_ID") or "m1-demo-org"
    ).strip()
    if not invocation_org_id:
        raise RuntimeError("CORPUS_INVOCATION_ORG_ID must not be empty.")
    subreddits = tuple(arguments.subreddits or DEFAULT_SUBREDDITS)
    config = PipelineConfig(
        database_url=database_url,
        google_api_key=google_api_key or "unused-when-skipping-extraction",
        invocation_org_id=invocation_org_id,
        cache_root=arguments.cache_root,
        subreddits=subreddits,
        harvest_start=arguments.start,
        harvest_end=arguments.end,
        minimum_signal_score=arguments.minimum_signal_score,
        top_comment_limit=arguments.top_comments,
        comment_harvest_concurrency=max(1, arguments.comment_concurrency),
        extraction_limit=arguments.max_extractions,
        extraction_concurrency=arguments.concurrency,
        retry_failed=arguments.retry_failed,
        max_extraction_cost_microusd=max(
            0,
            round(arguments.max_extraction_cost_usd * 1_000_000),
        ),
        target_usable_experience_posts=(
            max(0, arguments.target_usable_experience_posts)
            if arguments.target_usable_experience_posts is not None
            else None
        ),
        minimum_question_archetypes=arguments.minimum_question_archetypes,
        model_id=arguments.model,
        model_registry_version=arguments.model_registry_version,
        cached_content_name=(arguments.cached_content_name or "").strip() or None,
        explicit_cache_ttl_seconds=max(1, arguments.explicit_cache_ttl_seconds),
        force_comment_refresh=arguments.force_comment_refresh,
        skip_harvest=arguments.skip_harvest,
        skip_extraction=arguments.skip_extraction,
    )
    pipeline = CorpusPipeline(config)
    try:
        result = await pipeline.refresh()
    finally:
        await pipeline.close()
    return {
        "run_id": result.run_id,
        "counters": dict(result.counters),
        "stats": asdict(result.stats),
        "provenance_gaps": dict(result.provenance_gaps),
        "pii_leaks": result.pii_leaks,
        "explicit_cache": dict(result.explicit_cache),
    }


def _validate_refresh_preflight(arguments: argparse.Namespace) -> None:
    budget = float(arguments.max_extraction_cost_usd)
    if not math.isfinite(budget) or not 0 <= budget <= MAX_EXTRACTION_COST_USD:
        raise RuntimeError(
            f"Corpus extraction budget must be between $0 and ${MAX_EXTRACTION_COST_USD:.0f}."
        )
    if arguments.skip_extraction:
        return
    if (arguments.cached_content_name or "").strip():
        return
    if arguments.max_extractions == 1 and arguments.concurrency == 1:
        return
    raise RuntimeError(
        "Scaled corpus extraction requires --cached-content-name; without one, "
        "the explicit-cache smoke call requires exactly "
        "--max-extractions 1 --concurrency 1."
    )


async def run_export(arguments: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    database = Database((arguments.database_url or settings.database_url).strip())
    try:
        await database.check()
        async with database.session() as session:
            counts = await export_snapshot(session, arguments.output)
    finally:
        await database.close()
    if arguments.gcs_uri:
        upload_gcs_snapshot(arguments.output, arguments.gcs_uri)
    return {
        "output": str(arguments.output),
        "gcs_uri": arguments.gcs_uri,
        "counts": counts,
    }


async def run_import(arguments: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    database_url = (arguments.database_url or settings.database_url).strip()
    input_path = arguments.input
    if arguments.gcs_uri:
        input_path = download_gcs_snapshot(
            arguments.gcs_uri,
            Path("/tmp/visavoice-corpus-snapshot.json.gz"),
        )
    if input_path is None:
        raise RuntimeError("A snapshot input is required.")
    database = Database(database_url)
    try:
        await database.check()
        async with database.session() as session:
            try:
                counts = await import_snapshot(
                    session,
                    input_path,
                    replace_existing=not arguments.no_replace,
                )
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
    finally:
        await database.close()
    return {"input": str(input_path), "counts": counts}


async def run_migrate_import(arguments: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    database_url = (arguments.database_url or settings.database_url).strip()
    snapshot_path = download_gcs_snapshot(
        arguments.gcs_uri,
        Path("/tmp/visavoice-corpus-snapshot.json.gz"),
    )
    snapshot_counts = validate_snapshot_file(snapshot_path)
    before_revisions = await _database_revisions(database_url)
    if arguments.revision != CORPUS_REVISION:
        raise RuntimeError(f"migrate-import may only apply {CORPUS_REVISION}.")
    verification_arguments = argparse.Namespace(
        database_url=database_url,
        minimum_usable_experience_posts=1_000,
        minimum_question_archetypes=75,
        minimum_medium_high_heuristics=20,
        minimum_current_security_archetypes=2,
        expected_revision=CORPUS_REVISION,
    )
    verification_thresholds = CorpusVerificationThresholds(
        minimum_usable_experience_posts=1_000,
        minimum_question_archetypes=75,
        minimum_medium_high_heuristics=20,
        minimum_current_security_archetypes=2,
        expected_revision=CORPUS_REVISION,
    )
    migration_action = "apply_corpus_revision"
    resume_guard: dict[str, Any] | None = None
    if before_revisions == [CORPUS_PARENT_REVISION]:
        os.environ["DATABASE_URL"] = database_url
        config = AlembicConfig(str(DEFAULT_ALEMBIC_INI_PATH))
        await asyncio.to_thread(alembic_command.upgrade, config, CORPUS_REVISION)
        migrated_revisions = await _database_revisions(database_url)
        if migrated_revisions != [CORPUS_REVISION]:
            raise RuntimeError(
                f"migrate-import expected the database at exactly {CORPUS_REVISION}; "
                f"found {migrated_revisions or ['<none>']}."
            )
    elif before_revisions == [CORPUS_REVISION]:
        preexisting_verification = await run_verify(verification_arguments)
        if preexisting_verification.get("passed") is True:
            raise RuntimeError(
                "migrate-import refuses to overwrite an already verified complete "
                f"corpus at {CORPUS_REVISION}."
            )
        if preexisting_verification.get("passed") is not False:
            raise RuntimeError(
                "migrate-import recovery requires an explicit failed corpus verification."
            )
        migration_action = "resume_incomplete_import"
        resume_guard = {
            "verification_passed": False,
            "verified_at": preexisting_verification.get("verified_at"),
            "failures": list(preexisting_verification.get("failures") or []),
        }
    else:
        raise RuntimeError(
            "migrate-import requires either an initial database at exactly "
            f"{CORPUS_PARENT_REVISION} or a recoverable incomplete import at exactly "
            f"{CORPUS_REVISION}; found {before_revisions or ['<none>']}."
        )
    database = Database(database_url)
    try:
        await database.check()
        async with database.session() as session:
            try:
                counts = await import_snapshot(
                    session,
                    snapshot_path,
                    replace_existing=True,
                )
                verification = await verify_corpus(
                    session,
                    thresholds=verification_thresholds,
                    enforce_read_only=False,
                )
                if verification.get("passed") is True:
                    await session.commit()
                else:
                    await session.rollback()
            except BaseException:
                await session.rollback()
                raise
    finally:
        await database.close()
    after_revisions = await _database_revisions(database_url)
    if after_revisions != [CORPUS_REVISION]:
        raise RuntimeError(
            f"migrate-import expected the database at exactly {CORPUS_REVISION}; "
            f"found {after_revisions or ['<none>']}."
        )
    return {
        "passed": bool(verification["passed"]),
        "revision": CORPUS_REVISION,
        "revision_before": before_revisions,
        "revision_after": after_revisions,
        "migration_action": migration_action,
        "resume_guard": resume_guard,
        "snapshot_declared_counts": snapshot_counts,
        "input": str(snapshot_path),
        "counts": counts,
        "verification": verification,
    }


async def run_verify(arguments: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    database_url = (arguments.database_url or settings.database_url).strip()
    thresholds = CorpusVerificationThresholds(
        minimum_usable_experience_posts=arguments.minimum_usable_experience_posts,
        minimum_question_archetypes=arguments.minimum_question_archetypes,
        minimum_medium_high_heuristics=arguments.minimum_medium_high_heuristics,
        minimum_current_security_archetypes=arguments.minimum_current_security_archetypes,
        expected_revision=arguments.expected_revision,
    )
    database = Database(database_url)
    try:
        await database.check()
        async with database.session() as session:
            return await verify_corpus(session, thresholds=thresholds)
    finally:
        await database.close()


async def run_rescrub(arguments: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    database_url = (arguments.database_url or settings.database_url).strip()
    database = Database(database_url)
    try:
        await database.check()
        async with database.session() as session:
            return await CorpusRepository(session).rescrub_posts()
    finally:
        await database.close()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    runners = {
        "refresh": run_refresh,
        "export": run_export,
        "import": run_import,
        "migrate-import": run_migrate_import,
        "verify": run_verify,
        "rescrub": run_rescrub,
    }
    result = asyncio.run(runners[arguments.command](arguments))
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get("passed", True) else 1


def _add_verification_threshold_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--minimum-usable-experience-posts", type=int, default=1_000)
    parser.add_argument("--minimum-question-archetypes", type=int, default=75)
    parser.add_argument("--minimum-medium-high-heuristics", type=int, default=20)
    parser.add_argument("--minimum-current-security-archetypes", type=int, default=2)
    parser.add_argument("--expected-revision", default=CORPUS_REVISION)


async def _database_revisions(database_url: str) -> list[str]:
    database = Database(database_url)
    try:
        await database.check()
        async with database.session() as session:
            revisions = (
                await session.scalars(
                    text("SELECT version_num FROM alembic_version ORDER BY version_num")
                )
            ).all()
            return [str(revision) for revision in revisions]
    finally:
        await database.close()


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_extraction_cost_usd(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("extraction cost must be a number") from error
    if not math.isfinite(parsed) or not 0 <= parsed <= MAX_EXTRACTION_COST_USD:
        raise argparse.ArgumentTypeError(
            f"extraction cost must be between 0 and {MAX_EXTRACTION_COST_USD:.0f} USD"
        )
    return parsed
