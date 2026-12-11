from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from argparse import Namespace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy.dialects import postgresql
from tools.corpus.cli import build_parser, run_migrate_import
from tools.corpus.extraction import DEFAULT_CORPUS_MODEL
from tools.corpus.pipeline import DEFAULT_PRICING, PipelineConfig
from tools.corpus.snapshot import (
    _CORPUS_MODELS,
    _IMPORT_ORDER,
    LEGACY_SNAPSHOT_SCHEMA_VERSION,
    SNAPSHOT_IMPORT_BATCH_SIZE,
    SNAPSHOT_SCHEMA_VERSION,
    CorpusVerificationThresholds,
    _batches,
    _corpus_ai_invocation_filter,
    _evaluate_question_bank_links,
    _gemini_36_invocation_cost_audit,
    _is_corpus_ai_invocation_row,
    _is_corpus_extraction_operation,
    _pii_leak_paths,
    _revision_history_contains,
    _snapshot_checksum,
    build_verification_checks,
    validate_snapshot_file,
    verify_corpus,
)

from backend.app.models import (
    AIInvocation,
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


class _AsyncRows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def __aiter__(self):  # type: ignore[no-untyped-def]
        async def iterate():  # type: ignore[no-untyped-def]
            for row in self._rows:
                yield row

        return iterate()

    async def close(self) -> None:
        return None


class _ScalarRows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)


class _IdentityResult:
    def mappings(self) -> _IdentityResult:
        return self

    def one(self) -> dict[str, str]:
        return {
            "database_name": "corpus_test",
            "database_user": "corpus_reader",
            "transaction_read_only": "on",
        }


class _FakeConnection:
    def __init__(self, table_names: set[str]) -> None:
        self.table_names = table_names

    async def run_sync(self, function):  # type: ignore[no-untyped-def]
        del function
        return sorted(self.table_names)


class _FakeVerificationSession:
    def __init__(self, rows_by_model: dict[type[Any], list[Any]], table_names: set[str]) -> None:
        self.rows_by_model = rows_by_model
        self.fake_connection = _FakeConnection(table_names)
        self.executed_sql: list[str] = []

    async def execute(self, statement):  # type: ignore[no-untyped-def]
        self.executed_sql.append(str(statement))
        return _IdentityResult()

    async def connection(self) -> _FakeConnection:
        return self.fake_connection

    async def stream_scalars(self, statement):  # type: ignore[no-untyped-def]
        entity = statement.column_descriptions[0].get("entity")
        return _AsyncRows(self.rows_by_model.get(entity, []))

    async def scalars(self, statement):  # type: ignore[no-untyped-def]
        del statement
        return _ScalarRows(["0005_corpus"])


def _passing_report() -> dict[str, object]:
    return {
        "database": {
            "transaction_read_only": True,
            "missing_required_tables": [],
        },
        "migration": {
            "current_revisions": ["0006_m35_runtime_truth"],
            "expected_revision_in_history": True,
        },
        "counts": {
            "usable_experience_posts": 1_000,
            "corpus_tips": 1,
            "corpus_outcomes": 1,
        },
        "pipeline": {
            "complete_runs": 1,
            "accepted_complete_run": {
                "id": "pipeline-complete",
                "source_config": {"cached_content_name": "cachedContents/corpus-shared"},
            },
            "succeeded_posts_without_backing_run_ids": [],
            "post_extraction_statuses": {
                "running": 0,
                "skipped": 6_000,
                "succeeded": 1_000,
            },
            "extraction_run_statuses": {"running": 0, "succeeded": 1_000},
            "selected_post_extraction_coverage": {
                "selected_nonduplicate_posts": 1_000,
                "terminal_posts": 1_000,
                "nonterminal_posts": 0,
                "nonterminal_by_status": {},
                "duplicate_posts_exempted": 5_000,
                "deactivated_posts_exempted": 1_000,
            },
        },
        "provenance": {"total_gaps": 0, "total_assignment_gaps": 0},
        "pii_audit": {"total_leak_rows": 0},
        "question_bank_v2": {
            "linked_entries": 75,
            "complete_linked_entries": 75,
            "total_link_integrity_gaps": 0,
            "observed_followup_archetypes": 12,
            "current_security_archetypes": 2,
            "current_two_security_question_posts": 3,
            "current_two_security_question_kinds": [
                "harm_or_threat",
                "weapons_or_explosives",
            ],
            "current_security_outcomes": 1,
        },
        "heuristics": {"qualified_medium_high": 20},
        "era_metrics": {
            "counts": {
                "outcome_rate": {"current_2y": 1},
                "question_frequency": {"current_2y": 75},
            },
            "aggregate_era_gaps": 0,
        },
        "ai_invocations": {
            "count": 1_000,
            "cost_microusd": 1_000_000,
            "succeeded_runs_without_invocation": 0,
            "missing_link_targets": 0,
            "accepted_pipeline_run_id": "pipeline-complete",
            "accepted_configured_cache_name": "cachedContents/corpus-shared",
            "accepted_run_invocation_count": 1_000,
            "accepted_run_wrong_model_invocation_ids": [],
            "accepted_run_pricing_mismatch_ids": [],
            "accepted_run_cost_mismatch_ids": [],
            "accepted_run_expected_cost_microusd": 1_000_000,
            "accepted_run_actual_cost_microusd": 1_000_000,
            "accepted_run_non_reuse_invocation_ids": [],
            "accepted_run_creation_invocation_ids": [],
            "accepted_run_cache_name_mismatch_ids": [],
            "accepted_prior_cache_creation_invocation_id": "smoke-cache-created",
            "accepted_prior_creation_cache_telemetry_valid": True,
            "backing_succeeded_post_count": 1_000,
            "backing_extraction_run_count": 1_000,
            "backing_runs_without_invocations": [],
            "backing_invocation_count": 1_000,
            "backing_wrong_model_invocation_ids": [],
            "backing_pricing_mismatch_ids": [],
            "backing_cost_mismatch_ids": [],
            "backing_expected_cost_microusd": 1_000_000,
            "backing_actual_cost_microusd": 1_000_000,
            "backing_missing_explicit_cache_invocation_ids": [],
            "backing_nonpositive_cached_token_invocation_ids": [],
            "backing_cache_names": ["cachedContents/corpus-shared"],
            "backing_missing_prior_cache_creation_invocation_ids": [],
            "backing_prior_creation_wrong_model_invocation_ids": [],
            "backing_prior_creation_pricing_mismatch_invocation_ids": [],
            "backing_prior_creation_cost_mismatch_invocation_ids": [],
            "backing_prior_creation_cache_telemetry_invocation_ids": [],
            "gemini_36_invocation_count": 1_000,
            "explicit_cache_events": {"reused": 1_000},
            "explicit_cache_names": ["cachedContents/corpus-shared"],
            "corpus_cache_creation_names": ["cachedContents/corpus-shared"],
            "matching_cache_creation_names": ["cachedContents/corpus-shared"],
            "matching_cache_creation_wrong_model_names": [],
            "matching_cache_creation_pricing_mismatch_names": [],
            "matching_cache_creation_cost_mismatch_names": [],
            "explicit_cache_zero_token_calls": 0,
            "gemini_36_without_explicit_cache": 0,
        },
    }


class CorpusVerifyCliTests(unittest.TestCase):
    def test_verify_parser_uses_prd_thresholds_and_accepts_overrides(self) -> None:
        parser = build_parser()
        refresh_defaults = parser.parse_args(["refresh"])
        self.assertEqual(refresh_defaults.model, "gemini-3.6-flash")
        self.assertEqual(refresh_defaults.concurrency, 32)
        self.assertEqual(refresh_defaults.comment_concurrency, 4)
        self.assertEqual(refresh_defaults.max_extraction_cost_usd, 500.0)
        self.assertIsNone(refresh_defaults.target_usable_experience_posts)
        with self.assertRaises(SystemExit):
            parser.parse_args(["refresh", "--max-extraction-cost-usd", "500.01"])
        with self.assertRaises(SystemExit):
            parser.parse_args(["refresh", "--max-extraction-cost-usd", "nan"])

        defaults = parser.parse_args(["verify"])
        self.assertEqual(defaults.minimum_usable_experience_posts, 1_000)
        self.assertEqual(defaults.minimum_question_archetypes, 75)
        self.assertEqual(defaults.minimum_medium_high_heuristics, 20)
        self.assertEqual(defaults.minimum_current_security_archetypes, 2)
        self.assertEqual(defaults.expected_revision, "0005_corpus")

        overridden = parser.parse_args(
            [
                "verify",
                "--minimum-usable-experience-posts",
                "10",
                "--minimum-question-archetypes",
                "5",
                "--minimum-medium-high-heuristics",
                "3",
                "--minimum-current-security-archetypes",
                "1",
            ]
        )
        self.assertEqual(overridden.minimum_usable_experience_posts, 10)
        self.assertEqual(overridden.minimum_question_archetypes, 5)
        self.assertEqual(overridden.minimum_medium_high_heuristics, 3)
        self.assertEqual(overridden.minimum_current_security_archetypes, 1)

    def test_refresh_defaults_pin_the_verified_model_and_exact_pricing(self) -> None:
        self.assertEqual(DEFAULT_CORPUS_MODEL, "gemini-3.6-flash")
        self.assertEqual(
            {
                key: DEFAULT_PRICING[key]
                for key in (
                    "input_usd_per_million_tokens",
                    "cached_input_usd_per_million_tokens",
                    "output_usd_per_million_tokens",
                    "cache_storage_usd_per_million_tokens_hour",
                )
            },
            {
                "input_usd_per_million_tokens": 1.50,
                "cached_input_usd_per_million_tokens": 0.15,
                "output_usd_per_million_tokens": 7.50,
                "cache_storage_usd_per_million_tokens_hour": 1.00,
            },
        )
        config = PipelineConfig(
            database_url="postgresql://unused",
            google_api_key="unused",
            invocation_org_id="corpus-org",
        )
        self.assertEqual(config.model_id, DEFAULT_CORPUS_MODEL)
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["refresh", "--model", "gemini-3.5-flash"])

    def test_gemini_cost_audit_splits_cached_input_and_adds_storage(self) -> None:
        invocation = AIInvocation(
            id="pricing-audit",
            org_id="org-test",
            role="extractor",
            operation="corpus_extract",
            provider="google",
            model_id="gemini-3.6-flash",
            params_json={},
            input_sha256="a" * 64,
            output_sha256="b" * 64,
            input_tokens=1_000,
            output_tokens=25,
            cost_microusd=2_473,
            latency_ms=1,
            status="succeeded",
        )
        params = {
            "cached_input_tokens": 900,
            "pricing": {
                "input_usd_per_million_tokens": 1.5,
                "cached_input_usd_per_million_tokens": 0.15,
                "output_usd_per_million_tokens": 7.5,
                "cache_storage_usd_per_million_tokens_hour": 1.0,
            },
            "explicit_cache": {
                "event": "created",
                "total_tokens": 2_000,
                "ttl_seconds": 3_600,
                "storage_cost_microusd": 2_000,
            },
        }

        audit = _gemini_36_invocation_cost_audit(invocation, params)

        self.assertTrue(audit["pricing_matches"])
        self.assertTrue(audit["cost_matches"])
        self.assertTrue(audit["storage_telemetry_matches"])
        self.assertEqual(audit["expected_cost_microusd"], 2_473)

        stale_pricing = {
            **params,
            "pricing": {**params["pricing"], "output_usd_per_million_tokens": 9.0},
        }
        self.assertFalse(
            _gemini_36_invocation_cost_audit(invocation, stale_pricing)["pricing_matches"]
        )
        bad_storage = {
            **params,
            "explicit_cache": {
                **params["explicit_cache"],
                "storage_cost_microusd": 1,
            },
        }
        self.assertFalse(
            _gemini_36_invocation_cost_audit(invocation, bad_storage)["storage_telemetry_matches"]
        )

    def test_checks_require_terminal_selected_posts_and_reject_stranded_running_posts(
        self,
    ) -> None:
        thresholds = CorpusVerificationThresholds()
        report = _passing_report()
        checks = build_verification_checks(report, thresholds)
        self.assertTrue(all(check["passed"] for check in checks))

        report["pipeline"]["post_extraction_statuses"]["running"] = 4  # type: ignore[index]
        checks = build_verification_checks(report, thresholds)
        by_name = {str(check["name"]): check for check in checks}
        self.assertFalse(by_name["no_stranded_running_extractions"]["passed"])
        self.assertEqual(
            by_name["no_stranded_running_extractions"]["actual"],
            {"posts": 4, "extraction_runs": 0},
        )

        report = _passing_report()
        coverage = report["pipeline"]["selected_post_extraction_coverage"]  # type: ignore[index]
        coverage["terminal_posts"] = 999  # type: ignore[index]
        coverage["nonterminal_posts"] = 1  # type: ignore[index]
        coverage["nonterminal_by_status"] = {"skipped": 1}  # type: ignore[index]
        checks = build_verification_checks(report, thresholds)
        by_name = {str(check["name"]): check for check in checks}
        selected_check = by_name["selected_posts_have_terminal_extraction_state"]
        self.assertFalse(selected_check["passed"])
        self.assertEqual(selected_check["actual"]["nonterminal_by_status"], {"skipped": 1})

    def test_atomic_import_verification_waives_only_the_read_only_mode_check(self) -> None:
        report = _passing_report()
        report["database"]["transaction_read_only"] = False  # type: ignore[index]

        checks = build_verification_checks(
            report,
            CorpusVerificationThresholds(),
            require_read_only=False,
        )
        by_name = {str(check["name"]): check for check in checks}

        self.assertTrue(by_name["read_only_transaction"]["passed"])
        self.assertEqual(
            by_name["read_only_transaction"]["expected"],
            "not required during atomic import",
        )
        self.assertTrue(all(check["passed"] for check in checks))

    def test_verifier_accepts_the_exact_500_usd_ceiling(self) -> None:
        report = _passing_report()
        report["ai_invocations"]["cost_microusd"] = 500_000_000  # type: ignore[index]

        checks = build_verification_checks(report, CorpusVerificationThresholds())
        by_name = {str(check["name"]): check for check in checks}

        self.assertTrue(by_name["extraction_cost_at_or_below_500_usd"]["passed"])
        self.assertEqual(
            by_name["extraction_cost_at_or_below_500_usd"]["expected"],
            "<= 500000000 microusd",
        )

        report["ai_invocations"]["cost_microusd"] = 499_999_950  # type: ignore[index]
        report["ai_invocations"]["unmetered_cost_reservation_microusd"] = 100  # type: ignore[index]
        checks = build_verification_checks(report, CorpusVerificationThresholds())
        by_name = {str(check["name"]): check for check in checks}
        budget_check = by_name["extraction_cost_at_or_below_500_usd"]
        self.assertFalse(budget_check["passed"])
        self.assertEqual(budget_check["actual"]["budgeted_cost_microusd"], 500_000_050)

    def test_pii_audit_scans_nested_values_without_flagging_credibility_schema(
        self,
    ) -> None:
        leaks = _pii_leak_paths(
            {
                "author_credibility_markers": ["claimed former officer"],
                "nested": {
                    "username": "real_person",
                    "quote": "email me at x@example.com",
                },
            },
            path="quality_signals",
        )
        self.assertEqual(
            leaks,
            {
                "quality_signals.nested.username",
                "quality_signals.nested.quote",
            },
        )

    def test_revision_ancestry_recognizes_corpus_revision_below_main_head(self) -> None:
        found, errors = _revision_history_contains(
            ["0006_m35_runtime_truth"],
            expected_revision="0005_corpus",
            alembic_ini_path=Path(__file__).resolve().parents[3] / "backend" / "alembic.ini",
        )
        self.assertTrue(found)
        self.assertEqual(errors, [])

    def test_extract_and_repair_operations_both_count_as_extraction_costs(self) -> None:
        self.assertTrue(_is_corpus_extraction_operation("corpus_extract"))
        self.assertTrue(_is_corpus_extraction_operation("corpus_extract_retry"))
        self.assertTrue(_is_corpus_extraction_operation("corpus_repair"))
        self.assertTrue(_is_corpus_extraction_operation("corpus_repair_validation"))
        self.assertFalse(_is_corpus_extraction_operation("corpus_refresh"))

        compiled = str(
            _corpus_ai_invocation_filter().compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        self.assertIn("corpus_extraction_run_id", compiled)
        self.assertTrue(
            _is_corpus_ai_invocation_row(
                {
                    "operation": "mislabelled_extractor_attempt",
                    "params_json": {"corpus_extraction_run_id": "run-1"},
                }
            )
        )
        self.assertFalse(_is_corpus_ai_invocation_row({"operation": "judge", "params_json": {}}))

    def test_gemini_36_verifier_requires_positive_explicit_cache_telemetry(
        self,
    ) -> None:
        report = _passing_report()
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertTrue(checks["accepted_run_uses_exact_gemini_36_flash"]["passed"])
        self.assertTrue(checks["accepted_run_uses_exact_gemini_36_pricing"]["passed"])
        self.assertTrue(checks["accepted_run_invocation_costs_recompute"]["passed"])
        self.assertTrue(checks["explicit_cache_creation_logged"]["passed"])
        self.assertTrue(checks["matching_cache_creation_uses_exact_pricing"]["passed"])
        self.assertTrue(checks["matching_cache_storage_charge_recomputes"]["passed"])
        self.assertTrue(checks["explicit_cache_reuse_logged"]["passed"])
        self.assertTrue(checks["explicit_cache_calls_have_cached_tokens"]["passed"])
        self.assertTrue(checks["gemini_36_calls_log_explicit_cache"]["passed"])

        report["ai_invocations"]["gemini_36_invocation_count"] = 0  # type: ignore[index]
        report["ai_invocations"]["explicit_cache_events"] = {}  # type: ignore[index]
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertFalse(checks["accepted_run_uses_exact_gemini_36_flash"]["passed"])
        self.assertTrue(checks["explicit_cache_creation_logged"]["passed"])
        self.assertFalse(checks["accepted_run_reuses_configured_cache"]["passed"])
        self.assertFalse(checks["explicit_cache_reuse_logged"]["passed"])
        self.assertFalse(checks["explicit_cache_calls_have_cached_tokens"]["passed"])
        self.assertFalse(checks["gemini_36_calls_log_explicit_cache"]["passed"])

    def test_verifier_rejects_mixed_models_stale_pricing_and_cost_mismatches(
        self,
    ) -> None:
        report = _passing_report()
        telemetry = report["ai_invocations"]  # type: ignore[index]
        telemetry["gemini_36_invocation_count"] = 999  # type: ignore[index]
        telemetry["accepted_run_wrong_model_invocation_ids"] = ["legacy-call"]  # type: ignore[index]
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertFalse(checks["accepted_run_uses_exact_gemini_36_flash"]["passed"])

        report = _passing_report()
        telemetry = report["ai_invocations"]  # type: ignore[index]
        telemetry["accepted_run_pricing_mismatch_ids"] = ["stale-pricing"]  # type: ignore[index]
        telemetry["accepted_run_cost_mismatch_ids"] = ["bad-cost"]  # type: ignore[index]
        telemetry["matching_cache_creation_pricing_mismatch_names"] = [  # type: ignore[index]
            "cachedContents/corpus-shared"
        ]
        telemetry["matching_cache_creation_cost_mismatch_names"] = [  # type: ignore[index]
            "cachedContents/corpus-shared"
        ]
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertFalse(checks["accepted_run_uses_exact_gemini_36_pricing"]["passed"])
        self.assertFalse(checks["accepted_run_invocation_costs_recompute"]["passed"])
        self.assertFalse(checks["matching_cache_creation_uses_exact_pricing"]["passed"])
        self.assertFalse(checks["matching_cache_storage_charge_recomputes"]["passed"])

        report = _passing_report()
        report["ai_invocations"]["explicit_cache_zero_token_calls"] = 1  # type: ignore[index]
        report["ai_invocations"]["gemini_36_without_explicit_cache"] = 1  # type: ignore[index]
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertFalse(checks["explicit_cache_calls_have_cached_tokens"]["passed"])
        self.assertFalse(checks["gemini_36_calls_log_explicit_cache"]["passed"])

    def test_smoke_before_scale_requires_declared_name_and_reuse_only(self) -> None:
        report = _passing_report()
        telemetry = report["ai_invocations"]  # type: ignore[index]
        telemetry["accepted_configured_cache_name"] = None  # type: ignore[index]
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertFalse(checks["accepted_run_declares_cache_name"]["passed"])
        self.assertFalse(checks["accepted_and_backing_cache_names_match_config"]["passed"])

        report = _passing_report()
        telemetry = report["ai_invocations"]  # type: ignore[index]
        telemetry["explicit_cache_events"] = {"created": 1, "reused": 999}  # type: ignore[index]
        telemetry["accepted_run_non_reuse_invocation_ids"] = [  # type: ignore[index]
            "scaled-cache-create"
        ]
        telemetry["accepted_run_creation_invocation_ids"] = [  # type: ignore[index]
            "scaled-cache-create"
        ]
        checks = {
            str(check["name"]): check
            for check in build_verification_checks(
                report,
                CorpusVerificationThresholds(),
            )
        }
        self.assertFalse(checks["accepted_run_reuses_configured_cache"]["passed"])
        self.assertFalse(checks["explicit_cache_reuse_logged"]["passed"])

    def test_question_bank_schema_v2_allows_current_content_version_3(self) -> None:
        source_notes = json.dumps(
            {
                "schema_version": 2,
                "source": "corpus_aggregate",
                "archetype_id": "cqa-test",
            }
        )
        version_2 = QuestionBankEntry(
            id="cqa-test",
            version=2,
            active=False,
            source_notes=source_notes,
        )
        version_3 = QuestionBankEntry(
            id="cqa-test",
            version=3,
            active=True,
            source_notes=source_notes,
        )
        state = {
            "archetype_ids": {"cqa-test"},
            "archetype_link_by_id": {"cqa-test": ("cqa-test", 3)},
            "archetype_active_by_id": {"cqa-test": True},
            "complete_question_archetype_ids": {"cqa-test"},
            "active_archetype_ids": {"cqa-test"},
        }
        evidence = _evaluate_question_bank_links(
            state,
            {("cqa-test", 2): version_2, ("cqa-test", 3): version_3},
        )
        self.assertEqual(evidence["valid_archetype_ids"], {"cqa-test"})
        self.assertEqual(evidence["complete_archetype_ids"], {"cqa-test"})
        self.assertEqual(evidence["integrity_gaps"], {})


class CorpusVerifyReadbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_usable_experience_threshold_counts_only_persisted_f1_rows(
        self,
    ) -> None:
        now = datetime.now(UTC)
        today = date.today()

        def post(*, post_id: str, primary_visa_class: str) -> CorpusPost:
            return CorpusPost(
                id=post_id,
                source_platform="reddit",
                source_id=post_id,
                source_url=f"https://www.reddit.com/r/visas/comments/{post_id}/interview/",
                subreddit="visas",
                title=f"{primary_visa_class} interview experience",
                sanitized_text="The interview concluded with an approval.",
                top_comments=[],
                post_type="interview_experience",
                relevance_score=Decimal("1"),
                score=10,
                comment_count=0,
                source_created_at=now,
                harvest_date=today,
                last_harvested_at=now,
                content_sha256=("a" if primary_visa_class == "F1" else "b") * 64,
                pii_scrub_version="v1",
                source_metadata={
                    "filter_classification": {"selected": True},
                    "model_classification": {
                        "primary_visa_class": primary_visa_class,
                        "usable": True,
                        "experience_bearing": True,
                        "evidence_quote": "The visa was approved after the interview.",
                    },
                },
                extraction_status="succeeded",
                extraction_attempts=1,
                extracted_at=now,
            )

        rows_by_model: dict[type[Any], list[Any]] = {
            CorpusPost: [
                post(post_id="post-f1", primary_visa_class="F1"),
                post(post_id="post-h1b", primary_visa_class="H1B"),
            ]
        }
        session = _FakeVerificationSession(
            rows_by_model,
            {CorpusPost.__tablename__},
        )
        report = await verify_corpus(
            session,  # type: ignore[arg-type]
            thresholds=CorpusVerificationThresholds(
                minimum_usable_experience_posts=2,
                minimum_question_archetypes=0,
                minimum_medium_high_heuristics=0,
                minimum_current_security_archetypes=0,
            ),
        )

        self.assertEqual(report["counts"]["usable_experience_posts"], 1)
        usable_check = next(
            check for check in report["checks"] if check["name"] == "usable_experience_posts"
        )
        self.assertEqual(usable_check["actual"], 1)
        self.assertFalse(usable_check["passed"])

    async def test_selected_post_coverage_exempts_duplicates_and_deactivated_rows(
        self,
    ) -> None:
        now = datetime.now(UTC)
        today = date.today()

        def post(
            post_id: str,
            *,
            status: str,
            selected: bool,
            attempts: int = 0,
            duplicate_of: str | None = None,
            selection_active: bool | None = None,
        ) -> CorpusPost:
            metadata: dict[str, object] = {
                "filter_classification": {"selected": selected},
            }
            if duplicate_of is not None:
                metadata["duplicate_of_source_id"] = duplicate_of
            if selection_active is not None:
                metadata["selection_active"] = selection_active
            return CorpusPost(
                id=post_id,
                source_platform="reddit",
                source_id=post_id,
                source_url=f"https://www.reddit.com/r/f1visa/comments/{post_id}/interview/",
                subreddit="f1visa",
                title="F1 interview evidence",
                sanitized_text="The post contains interview evidence.",
                top_comments=[],
                post_type="interview_experience",
                relevance_score=Decimal("1"),
                score=1,
                comment_count=0,
                source_created_at=now,
                harvest_date=today,
                last_harvested_at=now,
                content_sha256=f"{len(post_id):064x}",
                pii_scrub_version="v1",
                source_metadata=metadata,
                extraction_status=status,
                extraction_attempts=attempts,
            )

        rows_by_model: dict[type[Any], list[Any]] = {
            CorpusPost: [
                post("selected-succeeded", status="succeeded", selected=True, attempts=1),
                post("selected-failed", status="failed", selected=True, attempts=1),
                post("selected-skipped", status="skipped", selected=True),
                post(
                    "duplicate-pending",
                    status="pending",
                    selected=True,
                    duplicate_of="selected-succeeded",
                ),
                post("filter-deactivated", status="pending", selected=False),
                post(
                    "rerun-deactivated",
                    status="pending",
                    selected=True,
                    selection_active=False,
                ),
                post("quarantined", status="skipped", selected=True, attempts=1),
            ]
        }
        session = _FakeVerificationSession(rows_by_model, {CorpusPost.__tablename__})

        report = await verify_corpus(
            session,  # type: ignore[arg-type]
            thresholds=CorpusVerificationThresholds(
                minimum_usable_experience_posts=0,
                minimum_question_archetypes=0,
                minimum_medium_high_heuristics=0,
                minimum_current_security_archetypes=0,
            ),
        )

        coverage = report["pipeline"]["selected_post_extraction_coverage"]
        self.assertEqual(coverage["selected_nonduplicate_posts"], 3)
        self.assertEqual(coverage["terminal_posts"], 2)
        self.assertEqual(coverage["nonterminal_by_status"], {"skipped": 1})
        self.assertEqual(coverage["duplicate_posts_exempted"], 1)
        self.assertEqual(coverage["deactivated_posts_exempted"], 3)
        coverage_check = next(
            check
            for check in report["checks"]
            if check["name"] == "selected_posts_have_terminal_extraction_state"
        )
        self.assertFalse(coverage_check["passed"])

    async def test_cache_evidence_from_an_unaccepted_run_cannot_satisfy_checks(
        self,
    ) -> None:
        now = datetime.now(UTC)
        pipeline_run = CorpusPipelineRun(
            id="accepted-pipeline",
            status="complete",
            source_config={"cached_content_name": "cachedContents/accepted-cache"},
            counters={},
            cost_microusd=0,
            started_at=now,
            completed_at=now,
        )
        reaggregation_run = CorpusPipelineRun(
            id="pipeline-reaggregation-only",
            run_kind="refresh",
            status="complete",
            source_config={"skip_harvest": True, "skip_extraction": True},
            counters={"extracted_posts": 0},
            cost_microusd=0,
            started_at=now + timedelta(minutes=1),
            completed_at=now + timedelta(minutes=1),
        )

        def invocation(
            invocation_id: str,
            *,
            pipeline_run_id: str,
            cache_event: str | None,
            cache_name: str,
        ) -> AIInvocation:
            params: dict[str, object] = {
                "corpus_pipeline_run_id": pipeline_run_id,
                "cached_input_tokens": 100 if cache_event else 0,
                "pricing": {
                    "input_usd_per_million_tokens": 1.5,
                    "cached_input_usd_per_million_tokens": 0.15,
                    "output_usd_per_million_tokens": 7.5,
                    "cache_storage_usd_per_million_tokens_hour": 1.0,
                },
            }
            if cache_event is not None:
                params["explicit_cache"] = {
                    "name": cache_name,
                    "event": cache_event,
                    "cached_content_token_count": 100,
                }
            return AIInvocation(
                id=invocation_id,
                org_id="org-test",
                role="extractor",
                operation="corpus_extract",
                provider="google",
                model_id="gemini-3.6-flash",
                params_json=params,
                input_sha256=invocation_id[0] * 64,
                output_sha256=invocation_id[-1] * 64,
                input_tokens=100,
                output_tokens=10,
                cost_microusd=90,
                latency_ms=1,
                status="succeeded",
                created_at=now,
                completed_at=now,
            )

        rows_by_model: dict[type[Any], list[Any]] = {
            CorpusPipelineRun: [pipeline_run, reaggregation_run],
            AIInvocation: [
                invocation(
                    "accepted-cache-reused",
                    pipeline_run_id=pipeline_run.id,
                    cache_event="reused",
                    cache_name="cachedContents/accepted-cache",
                ),
                invocation(
                    "other-cache-created",
                    pipeline_run_id="other-pipeline",
                    cache_event="created",
                    cache_name="cachedContents/unrelated-cache",
                ),
                invocation(
                    "other-cache-reused",
                    pipeline_run_id="other-pipeline",
                    cache_event="reused",
                    cache_name="cachedContents/unrelated-cache",
                ),
            ],
        }
        session = _FakeVerificationSession(
            rows_by_model,
            {CorpusPipelineRun.__tablename__, AIInvocation.__tablename__},
        )

        report = await verify_corpus(
            session,  # type: ignore[arg-type]
            thresholds=CorpusVerificationThresholds(
                minimum_usable_experience_posts=0,
                minimum_question_archetypes=0,
                minimum_medium_high_heuristics=0,
                minimum_current_security_archetypes=0,
            ),
        )

        telemetry = report["ai_invocations"]
        self.assertEqual(telemetry["accepted_pipeline_run_id"], pipeline_run.id)
        self.assertEqual(report["pipeline"]["latest_run"]["id"], reaggregation_run.id)
        self.assertEqual(report["pipeline"]["latest_complete_run"]["id"], reaggregation_run.id)
        self.assertEqual(report["pipeline"]["accepted_complete_run"]["id"], pipeline_run.id)
        self.assertEqual(telemetry["accepted_run_invocation_count"], 1)
        self.assertEqual(telemetry["gemini_36_invocation_count"], 1)
        self.assertEqual(telemetry["explicit_cache_events"], {"reused": 1})
        self.assertEqual(telemetry["explicit_cache_names"], ["cachedContents/accepted-cache"])
        self.assertEqual(
            telemetry["corpus_cache_creation_names"],
            ["cachedContents/unrelated-cache"],
        )
        self.assertEqual(telemetry["matching_cache_creation_names"], [])
        self.assertEqual(telemetry["explicit_cache_zero_token_calls"], 0)
        checks = {str(check["name"]): check for check in report["checks"]}
        self.assertFalse(checks["explicit_cache_creation_logged"]["passed"])
        self.assertTrue(checks["explicit_cache_reuse_logged"]["passed"])
        self.assertTrue(checks["explicit_cache_calls_have_cached_tokens"]["passed"])
        self.assertTrue(checks["gemini_36_calls_log_explicit_cache"]["passed"])

    async def test_current_succeeded_posts_audit_every_backing_attempt(self) -> None:
        base = datetime.now(UTC) - timedelta(minutes=5)
        cache_name = "cachedContents/current-corpus"
        exact_pricing = {
            "input_usd_per_million_tokens": 1.5,
            "cached_input_usd_per_million_tokens": 0.15,
            "output_usd_per_million_tokens": 7.5,
            "cache_storage_usd_per_million_tokens_hour": 1.0,
        }

        old_pipeline = CorpusPipelineRun(
            id="pipeline-old-current-post",
            status="complete",
            source_config={"cached_content_name": cache_name},
            counters={"extracted_posts": 1},
            cost_microusd=0,
            started_at=base + timedelta(minutes=1),
            completed_at=base + timedelta(minutes=2),
        )
        accepted_pipeline = CorpusPipelineRun(
            id="pipeline-later-clean",
            status="complete",
            source_config={"cached_content_name": cache_name},
            counters={"extracted_posts": 1},
            cost_microusd=0,
            started_at=base + timedelta(minutes=3),
            completed_at=base + timedelta(minutes=4),
        )

        def post(post_id: str, *, selected: bool) -> CorpusPost:
            return CorpusPost(
                id=post_id,
                source_platform="reddit",
                source_id=post_id,
                source_url=f"https://www.reddit.com/r/visas/comments/{post_id}/interview/",
                subreddit="visas",
                title="Interview result",
                sanitized_text="The interview result was recorded.",
                top_comments=[],
                post_type="interview_experience",
                relevance_score=Decimal("1"),
                score=1,
                comment_count=0,
                source_created_at=base,
                harvest_date=base.date(),
                last_harvested_at=base,
                content_sha256=("a" if selected else "b") * 64,
                pii_scrub_version="v1",
                source_metadata={
                    "filter_classification": {"selected": selected},
                    "selection_active": selected,
                },
                extraction_status="succeeded",
                extraction_attempts=1,
                extracted_at=base,
            )

        old_run = CorpusExtractionRun(
            id="run-old-current-post",
            pipeline_run_id=old_pipeline.id,
            post_id="post-old-current",
            idempotency_key="1" * 64,
            attempt=1,
            status="succeeded",
            provider="google",
            model_id="gemini-3.6-flash",
            prompt_version="v1",
            input_sha256="2" * 64,
            output_sha256="3" * 64,
            ai_invocation_id="old-final-clean",
            artifact_counts={},
            created_at=base + timedelta(minutes=1),
            completed_at=base + timedelta(minutes=2),
        )
        superseded_run = CorpusExtractionRun(
            id="run-superseded-history",
            pipeline_run_id=old_pipeline.id,
            post_id="post-later-clean",
            idempotency_key="d" * 64,
            attempt=1,
            status="succeeded",
            provider="google",
            model_id="gemini-3.6-flash",
            prompt_version="v1",
            input_sha256="e" * 64,
            output_sha256="f" * 64,
            ai_invocation_id="superseded-history-bad",
            artifact_counts={},
            created_at=base + timedelta(seconds=30),
            completed_at=base + timedelta(seconds=45),
        )
        new_run = CorpusExtractionRun(
            id="run-later-clean",
            pipeline_run_id=accepted_pipeline.id,
            post_id="post-later-clean",
            idempotency_key="4" * 64,
            attempt=1,
            status="succeeded",
            provider="google",
            model_id="gemini-3.6-flash",
            prompt_version="v1",
            input_sha256="5" * 64,
            output_sha256="6" * 64,
            ai_invocation_id="later-clean",
            artifact_counts={},
            created_at=base + timedelta(minutes=3),
            completed_at=base + timedelta(minutes=4),
        )

        def invocation(
            invocation_id: str,
            *,
            pipeline_run_id: str,
            extraction_run_id: str | None,
            observed_at: datetime,
            cache_event: str | None,
            stale_pricing: bool = False,
            operation: str = "corpus_extract",
        ) -> AIInvocation:
            pricing = dict(exact_pricing)
            if stale_pricing:
                pricing["output_usd_per_million_tokens"] = 9.0
            params: dict[str, object] = {
                "corpus_pipeline_run_id": pipeline_run_id,
                "cached_input_tokens": 100 if cache_event else 0,
                "pricing": pricing,
            }
            if extraction_run_id is not None:
                params["corpus_extraction_run_id"] = extraction_run_id
            if cache_event is not None:
                explicit_cache: dict[str, object] = {
                    "name": cache_name,
                    "event": cache_event,
                    "cached_content_token_count": 100,
                }
                if cache_event == "created":
                    explicit_cache.update(
                        {
                            "total_tokens": 2_000,
                            "ttl_seconds": 3_600,
                            "storage_cost_microusd": 2_000,
                        }
                    )
                params["explicit_cache"] = explicit_cache
            return AIInvocation(
                id=invocation_id,
                org_id="org-test",
                role="extractor",
                operation=operation,
                provider="google",
                model_id="gemini-3.6-flash",
                params_json=params,
                input_sha256=f"{len(invocation_id):064x}",
                output_sha256=f"{len(invocation_id) + 1:064x}",
                input_tokens=100,
                output_tokens=10,
                cost_microusd=(2_090 if cache_event == "created" else 90 if cache_event else 225),
                latency_ms=1,
                status="succeeded" if not stale_pricing else "validation_failed",
                created_at=observed_at,
                completed_at=observed_at,
            )

        rows_by_model: dict[type[Any], list[Any]] = {
            CorpusPipelineRun: [old_pipeline, accepted_pipeline],
            CorpusPost: [
                post("post-old-current", selected=False),
                post("post-later-clean", selected=True),
            ],
            CorpusExtractionRun: [new_run, superseded_run, old_run],
            AIInvocation: [
                invocation(
                    "smoke-cache-created",
                    pipeline_run_id="pipeline-smoke",
                    extraction_run_id=None,
                    observed_at=base,
                    cache_event="created",
                ),
                invocation(
                    "old-stale-uncached",
                    pipeline_run_id=old_pipeline.id,
                    extraction_run_id=old_run.id,
                    observed_at=base + timedelta(minutes=1, seconds=1),
                    cache_event=None,
                    stale_pricing=True,
                    operation="mislabelled_extractor_attempt",
                ),
                invocation(
                    "superseded-history-bad",
                    pipeline_run_id=old_pipeline.id,
                    extraction_run_id=superseded_run.id,
                    observed_at=base + timedelta(seconds=40),
                    cache_event=None,
                    stale_pricing=True,
                ),
                invocation(
                    "old-final-clean",
                    pipeline_run_id=old_pipeline.id,
                    extraction_run_id=old_run.id,
                    observed_at=base + timedelta(minutes=1, seconds=2),
                    cache_event="reused",
                ),
                invocation(
                    "later-clean",
                    pipeline_run_id=accepted_pipeline.id,
                    extraction_run_id=new_run.id,
                    observed_at=base + timedelta(minutes=3, seconds=1),
                    cache_event="reused",
                ),
            ],
        }
        session = _FakeVerificationSession(
            rows_by_model,
            {
                CorpusPipelineRun.__tablename__,
                CorpusPost.__tablename__,
                CorpusExtractionRun.__tablename__,
                AIInvocation.__tablename__,
            },
        )

        report = await verify_corpus(
            session,  # type: ignore[arg-type]
            thresholds=CorpusVerificationThresholds(
                minimum_usable_experience_posts=0,
                minimum_question_archetypes=0,
                minimum_medium_high_heuristics=0,
                minimum_current_security_archetypes=0,
            ),
        )

        telemetry = report["ai_invocations"]
        self.assertEqual(telemetry["accepted_pipeline_run_id"], accepted_pipeline.id)
        self.assertEqual(telemetry["accepted_run_pricing_mismatch_ids"], [])
        self.assertEqual(telemetry["accepted_run_non_reuse_invocation_ids"], [])
        self.assertEqual(telemetry["backing_succeeded_post_count"], 2)
        self.assertEqual(telemetry["backing_extraction_run_count"], 2)
        self.assertEqual(telemetry["backing_invocation_count"], 3)
        self.assertEqual(
            telemetry["backing_pricing_mismatch_ids"],
            ["old-stale-uncached"],
        )
        self.assertEqual(
            telemetry["backing_missing_explicit_cache_invocation_ids"],
            ["old-stale-uncached"],
        )
        checks = {str(check["name"]): check for check in report["checks"]}
        self.assertTrue(checks["accepted_run_uses_exact_gemini_36_pricing"]["passed"])
        self.assertTrue(checks["accepted_run_reuses_configured_cache"]["passed"])
        self.assertFalse(checks["backing_invocations_use_exact_pricing"]["passed"])
        self.assertFalse(checks["backing_invocations_log_explicit_cache"]["passed"])
        self.assertFalse(checks["backing_invocations_have_positive_cached_tokens"]["passed"])

    async def test_cache_creation_inside_scaled_run_is_not_prior_smoke(self) -> None:
        base = datetime.now(UTC) - timedelta(minutes=2)
        cache_name = "cachedContents/created-during-scale"
        pipeline_run = CorpusPipelineRun(
            id="pipeline-created-cache-inside-scale",
            status="complete",
            source_config={"cached_content_name": cache_name},
            counters={"extracted_posts": 1},
            cost_microusd=2_090,
            started_at=base,
            completed_at=base + timedelta(minutes=1),
        )
        post = CorpusPost(
            id="post-created-cache-inside-scale",
            source_platform="reddit",
            source_id="created-cache-inside-scale",
            source_url=(
                "https://www.reddit.com/r/f1visa/comments/created_cache_inside_scale/interview/"
            ),
            subreddit="f1visa",
            title="F1 interview",
            sanitized_text="The interview was completed.",
            top_comments=[],
            post_type="interview_experience",
            relevance_score=Decimal("1"),
            score=1,
            comment_count=0,
            source_created_at=base,
            harvest_date=base.date(),
            last_harvested_at=base,
            content_sha256="7" * 64,
            pii_scrub_version="v1",
            source_metadata={"filter_classification": {"selected": True}},
            extraction_status="succeeded",
            extraction_attempts=1,
            extracted_at=base + timedelta(seconds=10),
        )
        extraction_run = CorpusExtractionRun(
            id="run-created-cache-inside-scale",
            pipeline_run_id=pipeline_run.id,
            post_id=post.id,
            idempotency_key="8" * 64,
            attempt=1,
            status="succeeded",
            provider="google",
            model_id="gemini-3.6-flash",
            prompt_version="v1",
            input_sha256="9" * 64,
            output_sha256="a" * 64,
            ai_invocation_id="invocation-created-cache-inside-scale",
            artifact_counts={},
            created_at=base,
            completed_at=base + timedelta(seconds=10),
        )
        invocation = AIInvocation(
            id="invocation-created-cache-inside-scale",
            org_id="org-test",
            role="extractor",
            operation="corpus_extract",
            provider="google",
            model_id="gemini-3.6-flash",
            params_json={
                "corpus_pipeline_run_id": pipeline_run.id,
                "corpus_extraction_run_id": extraction_run.id,
                "cached_input_tokens": 100,
                "pricing": {
                    "input_usd_per_million_tokens": 1.5,
                    "cached_input_usd_per_million_tokens": 0.15,
                    "output_usd_per_million_tokens": 7.5,
                    "cache_storage_usd_per_million_tokens_hour": 1.0,
                },
                "explicit_cache": {
                    "name": cache_name,
                    "event": "created",
                    "cached_content_token_count": 100,
                    "total_tokens": 2_000,
                    "ttl_seconds": 3_600,
                    "storage_cost_microusd": 2_000,
                },
            },
            input_sha256="b" * 64,
            output_sha256="c" * 64,
            input_tokens=100,
            output_tokens=10,
            cost_microusd=2_090,
            latency_ms=1,
            status="succeeded",
            created_at=base + timedelta(seconds=5),
            completed_at=base + timedelta(seconds=5),
        )
        session = _FakeVerificationSession(
            {
                CorpusPipelineRun: [pipeline_run],
                CorpusPost: [post],
                CorpusExtractionRun: [extraction_run],
                AIInvocation: [invocation],
            },
            {
                CorpusPipelineRun.__tablename__,
                CorpusPost.__tablename__,
                CorpusExtractionRun.__tablename__,
                AIInvocation.__tablename__,
            },
        )

        report = await verify_corpus(
            session,  # type: ignore[arg-type]
            thresholds=CorpusVerificationThresholds(
                minimum_usable_experience_posts=0,
                minimum_question_archetypes=0,
                minimum_medium_high_heuristics=0,
                minimum_current_security_archetypes=0,
            ),
        )

        telemetry = report["ai_invocations"]
        self.assertEqual(
            telemetry["accepted_run_creation_invocation_ids"],
            [invocation.id],
        )
        self.assertIsNone(telemetry["accepted_prior_cache_creation_invocation_id"])
        self.assertEqual(telemetry["matching_cache_creation_names"], [])
        checks = {str(check["name"]): check for check in report["checks"]}
        self.assertTrue(checks["backing_cache_names_have_creation_evidence"]["passed"])
        self.assertFalse(checks["accepted_run_reuses_configured_cache"]["passed"])
        self.assertFalse(checks["explicit_cache_creation_logged"]["passed"])

    async def test_full_readback_accepts_repair_link_and_current_v3_bank_rows(
        self,
    ) -> None:
        now = datetime.now(UTC)
        today = date.today()
        source_url = "https://www.reddit.com/r/f1visa/comments/test/interview/"
        pipeline_run = CorpusPipelineRun(
            id="pipeline-test",
            status="complete",
            source_config={"cached_content_name": "cachedContents/corpus-test"},
            counters={"extracted_posts": 1},
            cost_microusd=1_000,
            started_at=now,
            completed_at=now,
        )
        post = CorpusPost(
            id="post-test",
            source_platform="reddit",
            source_id="test",
            source_url=source_url,
            subreddit="f1visa",
            title="F1 interview experience",
            sanitized_text="Two security questions were asked and the visa was approved.",
            top_comments=[],
            post_type="interview_experience",
            relevance_score=Decimal("1"),
            score=10,
            comment_count=0,
            source_created_at=now,
            harvest_date=today,
            last_harvested_at=now,
            content_sha256="a" * 64,
            pii_scrub_version="v1",
            source_metadata={
                "filter_classification": {"selected": True},
                "model_classification": {
                    "primary_visa_class": "F1",
                    "usable": True,
                    "experience_bearing": True,
                    "evidence_quote": "The visa was approved after the interview.",
                },
            },
            extraction_status="succeeded",
            extraction_attempts=1,
            extracted_at=now,
        )
        cache_created_invocation = AIInvocation(
            id="invocation-cache-created",
            org_id="org-test",
            role="extractor",
            operation="corpus_extract",
            provider="google",
            model_id="gemini-3.6-flash",
            params_json={
                "corpus_pipeline_run_id": "prior-smoke-pipeline",
                "cached_input_tokens": 100,
                "pricing": {
                    "input_usd_per_million_tokens": 1.5,
                    "cached_input_usd_per_million_tokens": 0.15,
                    "output_usd_per_million_tokens": 7.5,
                    "cache_storage_usd_per_million_tokens_hour": 1.0,
                },
                "explicit_cache": {
                    "name": "cachedContents/corpus-test",
                    "event": "created",
                    "cached_content_token_count": 100,
                    "total_tokens": 2_000,
                    "ttl_seconds": 3_600,
                    "storage_cost_microusd": 2_000,
                },
            },
            input_sha256="1" * 64,
            output_sha256="2" * 64,
            input_tokens=100,
            output_tokens=25,
            cost_microusd=2_203,
            latency_ms=10,
            status="validation_failed",
            created_at=now - timedelta(minutes=1),
            completed_at=now - timedelta(minutes=1),
        )
        invocation = AIInvocation(
            id="invocation-test",
            org_id="org-test",
            role="extractor",
            operation="corpus_repair_validation",
            provider="google",
            model_id="gemini-3.6-flash",
            params_json={
                "corpus_pipeline_run_id": pipeline_run.id,
                "corpus_extraction_run_id": "extraction-test",
                "cached_input_tokens": 100,
                "pricing": {
                    "input_usd_per_million_tokens": 1.5,
                    "cached_input_usd_per_million_tokens": 0.15,
                    "output_usd_per_million_tokens": 7.5,
                    "cache_storage_usd_per_million_tokens_hour": 1.0,
                },
                "explicit_cache": {
                    "name": "cachedContents/corpus-test",
                    "event": "reused",
                    "cached_content_token_count": 100,
                },
            },
            input_sha256="b" * 64,
            output_sha256="c" * 64,
            input_tokens=100,
            output_tokens=50,
            cost_microusd=390,
            latency_ms=10,
            status="succeeded",
            created_at=now,
            completed_at=now,
        )
        extraction_run = CorpusExtractionRun(
            id="extraction-test",
            pipeline_run_id=pipeline_run.id,
            post_id=post.id,
            idempotency_key="d" * 64,
            attempt=1,
            status="succeeded",
            provider="google",
            model_id="gemini-3.6-flash",
            prompt_version="v1",
            input_sha256="e" * 64,
            output_sha256="f" * 64,
            ai_invocation_id=invocation.id,
            artifact_counts={"questions": 2, "heuristics": 1, "tips": 1, "outcomes": 1},
            created_at=now,
            completed_at=now,
        )
        archetype_ids = ("security-harm", "security-explosives")
        questions_text = (
            "Do you intend to harm anyone in the United States?",
            "Do you know how to make explosives?",
        )
        archetypes: list[CorpusQuestionArchetype] = []
        questions: list[CorpusQuestion] = []
        bank_entries: list[QuestionBankEntry] = []
        for index, (archetype_id, question_text) in enumerate(
            zip(archetype_ids, questions_text, strict=True)
        ):
            followups = (
                {
                    "total_count": 1,
                    "weighted_count": 1.0,
                    "targets": [{"archetype_id": archetype_ids[1], "count": 1}],
                }
                if index == 0
                else {"total_count": 0, "weighted_count": 0.0, "targets": []}
            )
            archetypes.append(
                CorpusQuestionArchetype(
                    id=archetype_id,
                    visa_type="F1",
                    version=2,
                    canonical_question=question_text,
                    topic="security_screening",
                    phrasing_variants=[f"Observed wording {index + 1}"],
                    frequency_count=1,
                    source_post_count=1,
                    weighted_frequency=Decimal("1"),
                    position_distribution={"closer": {"count": 1, "weighted_count": 1.0}},
                    followup_distribution=followups,
                    era_distribution={"current_2y": {"count": 1, "weighted_count": 1.0}},
                    active=True,
                    question_bank_entry_id=archetype_id,
                    question_bank_version=3,
                    created_at=now,
                    updated_at=now,
                )
            )
            questions.append(
                CorpusQuestion(
                    id=f"question-{index}",
                    source_post_id=post.id,
                    extraction_run_id=extraction_run.id,
                    archetype_id=archetype_id,
                    source_url=source_url,
                    evidence_quote=f"VO: {question_text}",
                    canonical_question=question_text,
                    phrasing_variants=[question_text],
                    topic="security_screening",
                    typical_position="closer",
                    sequence_index=index,
                    post_date=today,
                    content_sha256=str(index + 1) * 64,
                    created_at=now,
                )
            )
            source_notes = json.dumps(
                {
                    "schema_version": 2,
                    "source": "corpus_aggregate",
                    "archetype_id": archetype_id,
                }
            )
            bank_entries.extend(
                [
                    QuestionBankEntry(
                        id=archetype_id,
                        version=2,
                        active=False,
                        source_notes=source_notes,
                    ),
                    QuestionBankEntry(
                        id=archetype_id,
                        version=3,
                        active=True,
                        source_notes=source_notes,
                    ),
                ]
            )
        heuristic = CorpusHeuristic(
            id="heuristic-test",
            claim="Clear study intent raises approval odds.",
            direction="raises",
            topic="study_intent",
            profile_conditions={"degree_levels": ["masters"]},
            trigger_pattern={
                "summary": "Clear study intent",
                "answer_signals": ["curriculum"],
            },
            corroboration_count=2,
            source_post_count=2,
            direction_consistency=Decimal("1"),
            source_kind_counts={"officer_stated": 1},
            era_distribution={"current_2y": {"count": 2, "weighted_count": 2.0}},
            automated_confidence_tier="medium",
            confidence_tier="medium",
            killed=False,
            created_at=now,
            updated_at=now,
        )
        heuristic_evidence = CorpusHeuristicEvidence(
            id="heuristic-evidence-test",
            heuristic_id=heuristic.id,
            source_post_id=post.id,
            extraction_run_id=extraction_run.id,
            source_url=source_url,
            claim=heuristic.claim,
            direction="raises",
            topic="study_intent",
            profile_conditions=heuristic.profile_conditions,
            trigger_pattern=heuristic.trigger_pattern,
            source_kind="officer_stated",
            evidence_quotes=["The officer approved the clear study plan."],
            post_outcome="approved",
            post_date=today,
            content_sha256="1" * 64,
            created_at=now,
        )
        tip = CorpusTip(
            id="tip-test",
            source_post_id=post.id,
            extraction_run_id=extraction_run.id,
            source_url=source_url,
            advice="Answer briefly and directly.",
            topic="delivery",
            applies_to_profile={"degree_levels": ["masters"]},
            quality_signals={"author_credibility_markers": ["claimed former officer"]},
            evidence_quotes=["Keep the answer short."],
            post_date=today,
            content_sha256="2" * 64,
            created_at=now,
        )
        outcome = CorpusOutcome(
            id="outcome-test",
            source_post_id=post.id,
            extraction_run_id=extraction_run.id,
            source_url=source_url,
            evidence_quote="The officer said the visa was approved.",
            profile_sketch={"degree_level": "masters"},
            interview_month=today.replace(day=1),
            outcome="approved",
            security_questions_present=True,
            post_date=today,
            created_at=now,
        )
        era_metrics = [
            CorpusEraMetric(
                id=f"era-{metric_type}",
                pipeline_run_id=pipeline_run.id,
                metric_type=metric_type,
                era_label="current_2y",
                period_start=date(today.year - 2, 1, 1),
                period_end=today,
                dimensions={"kind": metric_type},
                dimensions_sha256=("3" if metric_type == "outcome_rate" else "4") * 64,
                sample_count=1,
                raw_value=Decimal("1"),
                weighted_value=Decimal("1"),
                computed_at=now,
            )
            for metric_type in ("outcome_rate", "question_frequency")
        ]
        rows_by_model: dict[type[Any], list[Any]] = {
            CorpusPipelineRun: [pipeline_run],
            CorpusPost: [post],
            CorpusExtractionRun: [extraction_run],
            CorpusQuestionArchetype: archetypes,
            CorpusQuestion: questions,
            CorpusHeuristic: [heuristic],
            CorpusHeuristicEvidence: [heuristic_evidence],
            CorpusTip: [tip],
            CorpusOutcome: [outcome],
            CorpusEraMetric: era_metrics,
            AIInvocation: [cache_created_invocation, invocation],
            QuestionBankEntry: bank_entries,
        }
        table_names = {
            *(model.__tablename__ for model in _CORPUS_MODELS),
            AIInvocation.__tablename__,
            QuestionBankEntry.__tablename__,
            "alembic_version",
        }
        session = _FakeVerificationSession(rows_by_model, table_names)
        report = await verify_corpus(
            session,  # type: ignore[arg-type]
            thresholds=CorpusVerificationThresholds(
                minimum_usable_experience_posts=1,
                minimum_question_archetypes=2,
                minimum_medium_high_heuristics=1,
                minimum_current_security_archetypes=2,
            ),
        )

        self.assertTrue(report["passed"], report["failures"])
        self.assertEqual(report["ai_invocations"]["count"], 2)
        self.assertEqual(report["ai_invocations"]["accepted_pipeline_run_id"], pipeline_run.id)
        self.assertEqual(report["ai_invocations"]["accepted_run_invocation_count"], 1)
        self.assertEqual(report["ai_invocations"]["gemini_36_invocation_count"], 1)
        self.assertEqual(
            report["ai_invocations"]["explicit_cache_events"],
            {"reused": 1},
        )
        self.assertEqual(
            report["ai_invocations"]["matching_cache_creation_names"],
            ["cachedContents/corpus-test"],
        )
        self.assertEqual(report["question_bank_v2"]["linked_version_distribution"], {"3": 2})
        self.assertEqual(report["question_bank_v2"]["current_two_security_question_posts"], 1)
        self.assertTrue(session.executed_sql[0].startswith("SET TRANSACTION READ ONLY"))


class _AtomicImportSession:
    def __init__(self) -> None:
        self.commit_calls = 0
        self.rollback_calls = 0

    async def commit(self) -> None:
        self.commit_calls += 1

    async def rollback(self) -> None:
        self.rollback_calls += 1


class _AtomicImportSessionContext:
    def __init__(self, session: _AtomicImportSession) -> None:
        self.session = session

    async def __aenter__(self) -> _AtomicImportSession:
        return self.session

    async def __aexit__(self, *args: object) -> None:
        return None


class _AtomicImportDatabase:
    def __init__(self, session: _AtomicImportSession) -> None:
        self.import_session = session
        self.check_calls = 0
        self.close_calls = 0

    async def check(self) -> None:
        self.check_calls += 1

    def session(self) -> _AtomicImportSessionContext:
        return _AtomicImportSessionContext(self.import_session)

    async def close(self) -> None:
        self.close_calls += 1


class CorpusMigrateImportTests(unittest.IsolatedAsyncioTestCase):
    def _arguments(self) -> Namespace:
        return Namespace(
            database_url="postgresql+asyncpg://example:example@localhost/example",
            gcs_uri="gs://bucket/corpus.json.gz",
            revision="0005_corpus",
            minimum_usable_experience_posts=1_000,
            minimum_question_archetypes=75,
            minimum_medium_high_heuristics=20,
            minimum_current_security_archetypes=2,
            expected_revision="0005_corpus",
        )

    async def test_migrate_import_resumes_failed_import_at_0005(self) -> None:
        incomplete_verification = {
            "passed": False,
            "verified_at": "2026-07-22T00:00:00+00:00",
            "failures": ["minimum_usable_experience_posts"],
        }
        complete_verification = {"passed": True, "checks": []}
        session = _AtomicImportSession()
        database = _AtomicImportDatabase(session)
        with (
            patch(
                "tools.corpus.cli.download_gcs_snapshot",
                return_value=Path("/tmp/corpus.json.gz"),
            ),
            patch(
                "tools.corpus.cli.validate_snapshot_file",
                return_value={"corpus_posts": 1},
            ),
            patch(
                "tools.corpus.cli._database_revisions",
                new=AsyncMock(side_effect=[["0005_corpus"], ["0005_corpus"]]),
            ),
            patch("tools.corpus.cli.alembic_command.upgrade") as upgrade,
            patch(
                "tools.corpus.cli.Database",
                return_value=database,
            ),
            patch(
                "tools.corpus.cli.import_snapshot",
                new=AsyncMock(return_value={"corpus_posts": 1}),
            ) as import_snapshot,
            patch(
                "tools.corpus.cli.verify_corpus",
                new=AsyncMock(return_value=complete_verification),
            ) as verify_corpus,
            patch(
                "tools.corpus.cli.run_verify",
                new=AsyncMock(return_value=incomplete_verification),
            ) as run_verify,
        ):
            result = await run_migrate_import(self._arguments())

        upgrade.assert_not_called()
        run_verify.assert_awaited_once()
        import_snapshot.assert_awaited_once_with(
            session,
            Path("/tmp/corpus.json.gz"),
            replace_existing=True,
        )
        self.assertIs(verify_corpus.await_args.args[0], session)
        self.assertFalse(verify_corpus.await_args.kwargs["enforce_read_only"])
        self.assertEqual(session.commit_calls, 1)
        self.assertEqual(session.rollback_calls, 0)
        self.assertEqual(database.close_calls, 1)
        self.assertTrue(result["passed"])
        self.assertEqual(result["revision_before"], ["0005_corpus"])
        self.assertEqual(result["revision_after"], ["0005_corpus"])
        self.assertEqual(result["migration_action"], "resume_incomplete_import")
        self.assertEqual(
            result["resume_guard"],
            {
                "verification_passed": False,
                "verified_at": "2026-07-22T00:00:00+00:00",
                "failures": ["minimum_usable_experience_posts"],
            },
        )

    async def test_migrate_import_refuses_already_verified_corpus_at_0005(self) -> None:
        with (
            patch(
                "tools.corpus.cli.download_gcs_snapshot",
                return_value=Path("/tmp/corpus.json.gz"),
            ),
            patch("tools.corpus.cli.validate_snapshot_file", return_value={}),
            patch(
                "tools.corpus.cli._database_revisions",
                new=AsyncMock(return_value=["0005_corpus"]),
            ),
            patch("tools.corpus.cli.alembic_command.upgrade") as upgrade,
            patch("tools.corpus.cli.import_snapshot", new=AsyncMock()) as import_snapshot,
            patch(
                "tools.corpus.cli.run_verify",
                new=AsyncMock(return_value={"passed": True, "failures": []}),
            ) as run_verify,
        ):
            with self.assertRaisesRegex(RuntimeError, "already verified complete corpus"):
                await run_migrate_import(self._arguments())

        upgrade.assert_not_called()
        import_snapshot.assert_not_awaited()
        run_verify.assert_awaited_once()

    async def test_migrate_import_refuses_later_revision(self) -> None:
        with (
            patch(
                "tools.corpus.cli.download_gcs_snapshot",
                return_value=Path("/tmp/corpus.json.gz"),
            ),
            patch("tools.corpus.cli.validate_snapshot_file", return_value={}),
            patch(
                "tools.corpus.cli._database_revisions",
                new=AsyncMock(return_value=["0006_m35_runtime_truth"]),
            ),
            patch("tools.corpus.cli.alembic_command.upgrade") as upgrade,
            patch("tools.corpus.cli.import_snapshot", new=AsyncMock()) as import_snapshot,
            patch("tools.corpus.cli.run_verify", new=AsyncMock()) as run_verify,
        ):
            with self.assertRaisesRegex(RuntimeError, "recoverable incomplete import"):
                await run_migrate_import(self._arguments())

        upgrade.assert_not_called()
        import_snapshot.assert_not_awaited()
        run_verify.assert_not_awaited()

    async def test_migrate_import_asserts_0005_then_imports_and_verifies(self) -> None:
        verification = {"passed": True, "checks": []}
        session = _AtomicImportSession()
        database = _AtomicImportDatabase(session)
        with (
            patch(
                "tools.corpus.cli.download_gcs_snapshot",
                return_value=Path("/tmp/corpus.json.gz"),
            ),
            patch(
                "tools.corpus.cli.validate_snapshot_file",
                return_value={"corpus_posts": 1},
            ),
            patch(
                "tools.corpus.cli._database_revisions",
                new=AsyncMock(
                    side_effect=[
                        ["0004_judgment_reports"],
                        ["0005_corpus"],
                        ["0005_corpus"],
                    ]
                ),
            ),
            patch("tools.corpus.cli.alembic_command.upgrade") as upgrade,
            patch(
                "tools.corpus.cli.Database",
                return_value=database,
            ),
            patch(
                "tools.corpus.cli.import_snapshot",
                new=AsyncMock(return_value={"corpus_posts": 1}),
            ) as import_snapshot,
            patch(
                "tools.corpus.cli.verify_corpus",
                new=AsyncMock(return_value=verification),
            ) as verify_corpus,
            patch("tools.corpus.cli.run_verify", new=AsyncMock()) as run_verify,
        ):
            result = await run_migrate_import(self._arguments())

        upgrade.assert_called_once()
        run_verify.assert_not_awaited()
        import_snapshot.assert_awaited_once_with(
            session,
            Path("/tmp/corpus.json.gz"),
            replace_existing=True,
        )
        self.assertIs(verify_corpus.await_args.args[0], session)
        self.assertFalse(verify_corpus.await_args.kwargs["enforce_read_only"])
        self.assertEqual(session.commit_calls, 1)
        self.assertEqual(session.rollback_calls, 0)
        self.assertTrue(result["passed"])
        self.assertEqual(result["revision_before"], ["0004_judgment_reports"])
        self.assertEqual(result["revision_after"], ["0005_corpus"])
        self.assertEqual(result["migration_action"], "apply_corpus_revision")
        self.assertIsNone(result["resume_guard"])
        self.assertEqual(result["verification"], verification)

    async def test_migrate_import_does_not_accept_failed_post_import_verification(self) -> None:
        verification = {
            "passed": False,
            "verified_at": "2026-07-22T01:00:00+00:00",
            "failures": ["zero_provenance_gaps"],
        }
        session = _AtomicImportSession()
        database = _AtomicImportDatabase(session)
        with (
            patch(
                "tools.corpus.cli.download_gcs_snapshot",
                return_value=Path("/tmp/corpus.json.gz"),
            ),
            patch("tools.corpus.cli.validate_snapshot_file", return_value={}),
            patch(
                "tools.corpus.cli._database_revisions",
                new=AsyncMock(
                    side_effect=[
                        ["0004_judgment_reports"],
                        ["0005_corpus"],
                        ["0005_corpus"],
                    ]
                ),
            ),
            patch("tools.corpus.cli.alembic_command.upgrade"),
            patch(
                "tools.corpus.cli.Database",
                return_value=database,
            ),
            patch(
                "tools.corpus.cli.import_snapshot",
                new=AsyncMock(return_value={"corpus_posts": 1}),
            ),
            patch(
                "tools.corpus.cli.verify_corpus",
                new=AsyncMock(return_value=verification),
            ),
            patch("tools.corpus.cli.run_verify", new=AsyncMock()) as run_verify,
        ):
            result = await run_migrate_import(self._arguments())

        run_verify.assert_not_awaited()
        self.assertEqual(session.commit_calls, 0)
        self.assertEqual(session.rollback_calls, 1)
        self.assertFalse(result["passed"])
        self.assertEqual(result["revision_after"], ["0005_corpus"])
        self.assertEqual(result["verification"], verification)

    async def test_migrate_import_rolls_back_when_transactional_verifier_raises(self) -> None:
        session = _AtomicImportSession()
        database = _AtomicImportDatabase(session)
        with (
            patch(
                "tools.corpus.cli.download_gcs_snapshot",
                return_value=Path("/tmp/corpus.json.gz"),
            ),
            patch("tools.corpus.cli.validate_snapshot_file", return_value={}),
            patch(
                "tools.corpus.cli._database_revisions",
                new=AsyncMock(side_effect=[["0004_judgment_reports"], ["0005_corpus"]]),
            ),
            patch("tools.corpus.cli.alembic_command.upgrade"),
            patch("tools.corpus.cli.Database", return_value=database),
            patch(
                "tools.corpus.cli.import_snapshot",
                new=AsyncMock(return_value={"corpus_posts": 1}),
            ),
            patch(
                "tools.corpus.cli.verify_corpus",
                new=AsyncMock(side_effect=RuntimeError("verification exploded")),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "verification exploded"):
                await run_migrate_import(self._arguments())

        self.assertEqual(session.commit_calls, 0)
        self.assertEqual(session.rollback_calls, 1)
        self.assertEqual(database.close_calls, 1)


class CorpusSnapshotIntegrityTests(unittest.TestCase):
    def _write_snapshot(self, path: Path, document: dict[str, object]) -> None:
        with gzip.open(path, "wt", encoding="utf-8") as output:
            json.dump(document, output, sort_keys=True)

    def _document(self, *, version: str = SNAPSHOT_SCHEMA_VERSION) -> dict[str, object]:
        tables = {model.__tablename__: [] for model in _IMPORT_ORDER}
        document: dict[str, object] = {
            "schema_version": version,
            "created_at": "2026-07-22T00:00:00+00:00",
            "counts": {table_name: 0 for table_name in tables},
            "tables": tables,
        }
        if version == SNAPSHOT_SCHEMA_VERSION:
            document["content_sha256"] = _snapshot_checksum(document)
        return document

    def test_v2_checksum_counts_and_legacy_v1_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "snapshot.json.gz"
            document = self._document()
            self._write_snapshot(path, document)
            self.assertTrue(all(value == 0 for value in validate_snapshot_file(path).values()))

            document["content_sha256"] = "0" * 64
            self._write_snapshot(path, document)
            with self.assertRaisesRegex(ValueError, "checksum"):
                validate_snapshot_file(path)

            document = self._document()
            document["counts"]["corpus_posts"] = 1  # type: ignore[index]
            document["content_sha256"] = _snapshot_checksum(document)
            self._write_snapshot(path, document)
            with self.assertRaisesRegex(ValueError, "count mismatch"):
                validate_snapshot_file(path)

            legacy = self._document(version=LEGACY_SNAPSHOT_SCHEMA_VERSION)
            self._write_snapshot(path, legacy)
            self.assertTrue(all(value == 0 for value in validate_snapshot_file(path).values()))

    def test_import_batches_stay_below_postgres_parameter_pressure(self) -> None:
        values = list(range((SNAPSHOT_IMPORT_BATCH_SIZE * 2) + 1))
        batches = list(_batches(values, SNAPSHOT_IMPORT_BATCH_SIZE))
        self.assertEqual([len(batch) for batch in batches], [500, 500, 1])
        self.assertEqual([item for batch in batches for item in batch], values)


if __name__ == "__main__":
    unittest.main()
