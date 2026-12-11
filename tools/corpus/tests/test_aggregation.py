from __future__ import annotations

import json
import unittest
from datetime import date
from pathlib import Path

from tools.corpus.aggregation import (
    AggregationConfig,
    AggregationThresholdError,
    aggregate_corpus,
    aggregate_heuristics,
    aggregate_questions,
    compute_era_metrics,
    normalize_heuristic_topic,
)
from tools.corpus.question_bank import project_question_bank_entries
from tools.corpus.schemas import ExtractedQuestion

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "aggregation" / "extracted_artifacts.json"


def load_fixture() -> dict[str, object]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class QuestionAggregationTests(unittest.TestCase):
    def test_clusters_near_duplicates_with_stable_weighted_statistics(self) -> None:
        questions = load_fixture()["questions"]
        assert isinstance(questions, list)
        config = AggregationConfig(
            as_of=date(2026, 7, 22),
            minimum_question_archetypes=0,
        )

        aggregates = aggregate_questions(questions, config=config)
        reversed_aggregates = aggregate_questions(list(reversed(questions)), config=config)

        self.assertEqual(aggregates, reversed_aggregates)
        self.assertEqual(len(aggregates), 2)
        choice = next(
            item
            for item in aggregates
            if item["canonical_question"] == "Why did you choose this university?"
        )
        followup = next(
            item
            for item in aggregates
            if item["canonical_question"] == "Which other universities did you apply to?"
        )
        self.assertRegex(choice["id"], r"^cqa_[a-f0-9]{24}$")
        self.assertEqual(choice["frequency_count"], 3)
        self.assertEqual(choice["source_post_count"], 3)
        self.assertEqual(choice["position_distribution"]["opener"]["count"], 2)
        self.assertEqual(choice["position_distribution"]["mid"]["count"], 1)
        self.assertGreater(
            choice["era_distribution"]["current_2y"]["weighted_count"],
            choice["era_distribution"]["pre_2020"]["weighted_count"],
        )
        targets = choice["followup_distribution"]["targets"]
        self.assertEqual(targets[0]["archetype_id"], followup["id"])
        self.assertEqual(targets[0]["count"], 1)

    def test_incremental_member_reuses_the_existing_archetype_identity(self) -> None:
        base = [
            {
                "id": "question-1",
                "source_post_id": "post-1",
                "canonical_question": "Why did you choose this university?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-06-01",
            }
        ]
        config = AggregationConfig(minimum_question_archetypes=0)
        first = aggregate_questions(base, config=config)
        original_id = first[0]["id"]
        expanded = [
            *base,
            {
                "id": "question-2",
                "source_post_id": "post-2",
                "canonical_question": "Why did you choose this university program?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-07-01",
            },
        ]

        refreshed = aggregate_questions(
            expanded,
            config=config,
            prior_assignments={"question-1": original_id},
        )

        self.assertEqual(len(refreshed), 1)
        self.assertEqual(refreshed[0]["id"], original_id)
        self.assertEqual(
            refreshed[0]["canonical_question"],
            "Why did you choose this university program?",
        )

    def test_split_prior_identity_is_unique_and_prefers_maximum_overlap(self) -> None:
        base = [
            {
                "id": f"question-{index}",
                "source_post_id": f"post-{index}",
                "canonical_question": "Why did you choose this university?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-06-01",
            }
            for index in range(1, 4)
        ]
        config = AggregationConfig(minimum_question_archetypes=0)
        original_id = aggregate_questions(base, config=config)[0]["id"]
        split = [
            {**base[0], "topic": "program_choice"},
            {**base[1], "topic": "program_choice"},
            base[2],
        ]
        prior_assignments = {str(item["id"]): original_id for item in base}

        refreshed = aggregate_questions(
            split,
            config=config,
            prior_assignments=prior_assignments,
        )
        reversed_refresh = aggregate_questions(
            list(reversed(split)),
            config=config,
            prior_assignments=prior_assignments,
        )

        self.assertEqual(refreshed, reversed_refresh)
        self.assertEqual(len(refreshed), 2)
        self.assertEqual(len({str(item["id"]) for item in refreshed}), 2)
        program_choice = next(item for item in refreshed if item["topic"] == "program_choice")
        university_choice = next(item for item in refreshed if item["topic"] == "university_choice")
        self.assertEqual(program_choice["id"], original_id)
        self.assertNotEqual(university_choice["id"], original_id)

    def test_equal_overlap_split_uses_stable_component_tie_break(self) -> None:
        base = [
            {
                "id": question_id,
                "source_post_id": f"post-{question_id}",
                "canonical_question": "Why did you choose this university?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-06-01",
            }
            for question_id in ("question-a", "question-b")
        ]
        config = AggregationConfig(minimum_question_archetypes=0)
        original_id = aggregate_questions(base, config=config)[0]["id"]
        split = [{**base[0], "topic": "academics"}, base[1]]

        refreshed = aggregate_questions(
            split,
            config=config,
            prior_assignments={str(item["id"]): original_id for item in base},
        )

        academics = next(item for item in refreshed if item["topic"] == "academics")
        university_choice = next(item for item in refreshed if item["topic"] == "university_choice")
        self.assertEqual(academics["id"], original_id)
        self.assertNotEqual(university_choice["id"], original_id)

    def test_accepts_extracted_pydantic_questions_and_direct_followup_refs(self) -> None:
        source_url = "https://www.reddit.com/r/f1visa/comments/pydantic1"
        questions = [
            ExtractedQuestion(
                question_ref="funding_parent",
                canonical_question="How will you fund your studies?",
                phrasing_variants=["Who is paying for your education?"],
                topic="funding",
                typical_position="mid",
                sequence_index=0,
                post_date=date(2026, 3, 1),
                source_url=source_url,
                evidence_quote="VO: How will you fund your studies?",
            ),
            ExtractedQuestion(
                question_ref="funding_child",
                canonical_question="What is your sponsor's annual income?",
                phrasing_variants=["How much does your sponsor earn?"],
                topic="funding",
                typical_position="mid",
                sequence_index=1,
                followup_of="funding_parent",
                post_date=date(2026, 3, 1),
                source_url=source_url,
                evidence_quote="VO: What is your sponsor's annual income?",
            ),
        ]

        aggregates = aggregate_questions(
            questions,
            config=AggregationConfig(
                as_of=date(2026, 7, 22),
                minimum_question_archetypes=0,
            ),
        )

        parent = next(item for item in aggregates if item["canonical_question"].startswith("How"))
        child = next(item for item in aggregates if item["canonical_question"].startswith("What"))
        self.assertEqual(
            parent["followup_distribution"]["targets"][0]["archetype_id"],
            child["id"],
        )

    def test_followup_refs_are_scoped_to_their_source_post(self) -> None:
        questions = [
            {
                "id": "question-a-parent",
                "question_ref": "shared-parent",
                "source_post_id": "post-a",
                "canonical_question": "Why did you choose this university?",
                "phrasing_variants": [],
                "topic": "university_choice",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-06-01",
            },
            {
                "id": "question-b-parent",
                "question_ref": "shared-parent",
                "source_post_id": "post-b",
                "canonical_question": "Who is sponsoring your studies?",
                "phrasing_variants": [],
                "topic": "funding",
                "typical_position": "mid",
                "sequence_index": 0,
                "post_date": "2026-06-02",
            },
            {
                "id": "question-b-child",
                "question_ref": "funding-child",
                "source_post_id": "post-b",
                "canonical_question": "What is your sponsor's annual income?",
                "phrasing_variants": [],
                "topic": "funding",
                "typical_position": "mid",
                "sequence_index": 1,
                "followup_of": "shared-parent",
                "post_date": "2026-06-02",
            },
        ]

        aggregates = aggregate_questions(
            questions,
            config=AggregationConfig(minimum_question_archetypes=0),
        )

        university_parent = next(
            item for item in aggregates if item["canonical_question"].startswith("Why")
        )
        funding_parent = next(
            item for item in aggregates if item["canonical_question"].startswith("Who")
        )
        child = next(item for item in aggregates if item["canonical_question"].startswith("What"))
        self.assertEqual(university_parent["followup_distribution"]["total_count"], 0)
        self.assertEqual(
            funding_parent["followup_distribution"]["targets"][0]["archetype_id"],
            child["id"],
        )


class PydanticLikeArtifact:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def model_dump(self, *, mode: str) -> dict[str, object]:
        assert mode == "python"
        return self.payload


class HeuristicAggregationTests(unittest.TestCase):
    def test_credibility_consistency_and_corroboration_drive_active_tiers(self) -> None:
        heuristics = load_fixture()["heuristics"]
        assert isinstance(heuristics, list)
        inputs = [*heuristics[:-1], PydanticLikeArtifact(heuristics[-1])]
        config = AggregationConfig(
            as_of=date(2026, 7, 22),
            minimum_question_archetypes=0,
        )

        aggregates = aggregate_heuristics(inputs, config=config)
        reversed_aggregates = aggregate_heuristics(list(reversed(inputs)), config=config)

        self.assertEqual(aggregates, reversed_aggregates)
        self.assertEqual(len(aggregates), 3)
        entrepreneurship = next(item for item in aggregates if item["topic"] == "immigrant_intent")
        self.assertRegex(entrepreneurship["id"], r"^ch_[a-f0-9]{24}$")
        self.assertEqual(entrepreneurship["corroboration_count"], 5)
        self.assertEqual(entrepreneurship["source_post_count"], 5)
        self.assertEqual(entrepreneurship["direction"], "lowers")
        self.assertGreaterEqual(entrepreneurship["direction_consistency"], 0.8)
        self.assertEqual(entrepreneurship["source_kind_counts"]["officer_stated"], 1)
        self.assertEqual(entrepreneurship["source_kind_counts"]["commenter_diagnosis"], 2)
        self.assertEqual(entrepreneurship["automated_confidence_tier"], "high")
        self.assertEqual(entrepreneurship["confidence_tier"], "high")
        self.assertTrue(entrepreneurship["active"])
        self.assertNotIn("evidence_quotes", entrepreneurship)
        self.assertNotIn("source_url", entrepreneurship)

        funding = next(item for item in aggregates if item["topic"] == "funding")
        self.assertEqual(funding["confidence_tier"], "medium")
        self.assertTrue(funding["active"])

        anecdote = next(item for item in aggregates if item["topic"] == "presentation")
        self.assertEqual(anecdote["confidence_tier"], "low")
        self.assertFalse(anecdote["active"])

    def test_incremental_member_reuses_the_existing_heuristic_identity(self) -> None:
        profile = {"degree_levels": ["masters"]}
        trigger = {
            "summary": "Applicant gives a vague funding explanation",
            "answer_signals": ["not sure who pays"],
            "exclusions": [],
        }
        base = [
            {
                "id": "heuristic-1",
                "source_post_id": "post-1",
                "claim": "Vague funding explanations lower approval odds.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": profile,
                "trigger_pattern": trigger,
                "source_kind": "commenter_diagnosis",
                "post_date": "2026-06-01",
            }
        ]
        first = aggregate_heuristics(base)
        original_id = first[0]["id"]
        expanded = [
            *base,
            {
                "id": "heuristic-2",
                "source_post_id": "post-2",
                "claim": "Unclear funding explanations reduce visa approval chances.",
                "direction": "lowers",
                "topic": "funding_source",
                "profile_conditions": profile,
                "trigger_pattern": trigger,
                "source_kind": "ama_expert",
                "post_date": "2026-07-01",
            },
        ]

        refreshed = aggregate_heuristics(
            expanded,
            prior_assignments={"heuristic-1": original_id},
        )

        self.assertEqual(len(refreshed), 1)
        self.assertEqual(refreshed[0]["id"], original_id)
        self.assertEqual(
            refreshed[0]["claim"],
            "Unclear funding explanations reduce visa approval chances.",
        )

    def test_split_prior_identity_is_unique_and_prefers_maximum_overlap(self) -> None:
        profile = {"degree_levels": ["masters"]}
        trigger = {
            "summary": "Applicant gives a vague funding explanation",
            "answer_signals": ["not sure who pays"],
            "exclusions": [],
        }
        base = [
            {
                "id": f"heuristic-{index}",
                "source_post_id": f"post-{index}",
                "claim": "Vague funding explanations lower approval odds.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": profile,
                "trigger_pattern": trigger,
                "source_kind": "commenter_diagnosis",
                "post_date": "2026-06-01",
            }
            for index in range(1, 4)
        ]
        original_id = aggregate_heuristics(base)[0]["id"]
        split = [
            {**base[0], "topic": "presentation"},
            {**base[1], "topic": "presentation"},
            base[2],
        ]
        prior_assignments = {str(item["id"]): original_id for item in base}

        refreshed = aggregate_heuristics(split, prior_assignments=prior_assignments)
        reversed_refresh = aggregate_heuristics(
            list(reversed(split)),
            prior_assignments=prior_assignments,
        )

        self.assertEqual(refreshed, reversed_refresh)
        self.assertEqual(len(refreshed), 2)
        self.assertEqual(len({str(item["id"]) for item in refreshed}), 2)
        presentation = next(item for item in refreshed if item["topic"] == "presentation")
        funding = next(item for item in refreshed if item["topic"] == "funding")
        self.assertEqual(presentation["id"], original_id)
        self.assertNotEqual(funding["id"], original_id)

    def test_equal_overlap_split_uses_stable_component_tie_break(self) -> None:
        profile = {"degree_levels": ["masters"]}
        trigger = {
            "summary": "Applicant gives a vague funding explanation",
            "answer_signals": ["not sure who pays"],
            "exclusions": [],
        }
        base = [
            {
                "id": heuristic_id,
                "source_post_id": f"post-{heuristic_id}",
                "claim": "Vague funding explanations lower approval odds.",
                "direction": "lowers",
                "topic": "funding",
                "profile_conditions": profile,
                "trigger_pattern": trigger,
                "source_kind": "commenter_diagnosis",
                "post_date": "2026-06-01",
            }
            for heuristic_id in ("heuristic-a", "heuristic-b")
        ]
        original_id = aggregate_heuristics(base)[0]["id"]
        split = [{**base[0], "topic": "presentation"}, base[1]]

        refreshed = aggregate_heuristics(
            split,
            prior_assignments={str(item["id"]): original_id for item in base},
        )

        presentation = next(item for item in refreshed if item["topic"] == "presentation")
        funding = next(item for item in refreshed if item["topic"] == "funding")
        self.assertEqual(presentation["id"], original_id)
        self.assertNotEqual(funding["id"], original_id)

    def test_canonical_topics_cluster_independent_near_duplicate_claims(self) -> None:
        base = {
            "direction": "lowers",
            "profile_conditions": {
                "academic_gap": None,
                "career_change": None,
                "degree_levels": [],
                "funding_types": [],
                "home_countries": [],
                "prior_refusal": None,
                "program_fields": [],
                "work_experience_bands": [],
            },
            "trigger_pattern": {
                "summary": "Applicant cannot demonstrate ties to the home country",
                "answer_signals": ["no clear reason to return home"],
                "exclusions": [],
            },
            "source_kind": "commenter_diagnosis",
            "post_date": "2026-06-01",
        }
        heuristics = [
            {
                **base,
                "id": "h-home-1",
                "source_post_id": "post-1",
                "topic": "ties_to_home_country",
                "claim": "Lack of strong home-country ties lowers F-1 approval odds.",
            },
            {
                **base,
                "id": "h-home-2",
                "source_post_id": "post-2",
                "topic": "home country ties",
                "claim": "Weak ties to the applicant's home country lower approval odds.",
            },
        ]

        aggregates = aggregate_heuristics(heuristics)

        self.assertEqual(normalize_heuristic_topic("Home country ties"), "home_ties")
        self.assertEqual(len(aggregates), 1)
        self.assertEqual(aggregates[0]["topic"], "home_ties")
        self.assertEqual(aggregates[0]["corroboration_count"], 2)
        self.assertEqual(aggregates[0]["confidence_tier"], "medium")

    def test_topic_aliases_do_not_merge_distinct_funding_claims(self) -> None:
        common = {
            "profile_conditions": {
                "academic_gap": None,
                "career_change": None,
                "degree_levels": [],
                "funding_types": [],
                "home_countries": [],
                "prior_refusal": None,
                "program_fields": [],
                "work_experience_bands": [],
            },
            "source_kind": "commenter_diagnosis",
            "post_date": "2026-06-01",
        }
        heuristics = [
            {
                **common,
                "id": "h-funding-1",
                "source_post_id": "post-1",
                "topic": "funding_source",
                "direction": "raises",
                "claim": "A fully funded offer improves approval odds.",
                "trigger_pattern": {
                    "summary": "Program is fully funded",
                    "answer_signals": ["full scholarship"],
                    "exclusions": [],
                },
            },
            {
                **common,
                "id": "h-funding-2",
                "source_post_id": "post-2",
                "topic": "funding proof",
                "direction": "lowers",
                "claim": "Unexplained sponsor income lowers approval odds.",
                "trigger_pattern": {
                    "summary": "Sponsor income is unexplained",
                    "answer_signals": ["cannot document sponsor income"],
                    "exclusions": [],
                },
            },
        ]

        aggregates = aggregate_heuristics(heuristics)

        self.assertEqual(len(aggregates), 2)
        self.assertEqual({item["topic"] for item in aggregates}, {"funding"})
        self.assertTrue(all(item["confidence_tier"] == "low" for item in aggregates))


class EraMetricTests(unittest.TestCase):
    def test_computes_outcome_rates_and_question_frequencies_per_era(self) -> None:
        fixture = load_fixture()
        questions = fixture["questions"]
        outcomes = fixture["outcomes"]
        assert isinstance(questions, list)
        assert isinstance(outcomes, list)
        config = AggregationConfig(
            as_of=date(2026, 7, 22),
            minimum_question_archetypes=0,
        )

        metrics = compute_era_metrics(
            questions=questions,
            outcomes=outcomes,
            pipeline_run_id="pipeline-run-1",
            config=config,
        )
        reversed_metrics = compute_era_metrics(
            questions=list(reversed(questions)),
            outcomes=list(reversed(outcomes)),
            pipeline_run_id="pipeline-run-1",
            config=config,
        )

        self.assertEqual(metrics, reversed_metrics)
        current_approved = next(
            metric
            for metric in metrics
            if metric["metric_type"] == "outcome_rate"
            and metric["era_label"] == "current_2y"
            and metric["dimensions"] == {"outcome": "approved"}
        )
        self.assertRegex(current_approved["id"], r"^cem_[a-f0-9]{24}$")
        self.assertEqual(current_approved["pipeline_run_id"], "pipeline-run-1")
        self.assertEqual(current_approved["sample_count"], 2)
        self.assertEqual(current_approved["raw_value"], 0.5)
        self.assertGreater(current_approved["weighted_value"], 0.5)

        historical_approved = next(
            metric
            for metric in metrics
            if metric["metric_type"] == "outcome_rate"
            and metric["era_label"] == "pre_2020"
            and metric["dimensions"] == {"outcome": "approved"}
        )
        self.assertEqual(historical_approved["raw_value"], 1.0)

        question_metrics = [
            metric for metric in metrics if metric["metric_type"] == "question_frequency"
        ]
        self.assertTrue(question_metrics)
        self.assertTrue(all(metric["dimensions"]["archetype_id"] for metric in question_metrics))
        self.assertAlmostEqual(
            sum(
                metric["raw_value"]
                for metric in question_metrics
                if metric["era_label"] == "current_2y"
            ),
            1.0,
            places=6,
        )


class QuestionBankProjectionTests(unittest.TestCase):
    def test_projects_v2_rows_with_aggregate_only_notes_and_followups(self) -> None:
        questions = load_fixture()["questions"]
        assert isinstance(questions, list)
        config = AggregationConfig(
            as_of=date(2026, 7, 22),
            minimum_question_archetypes=0,
        )
        archetypes = aggregate_questions(questions, config=config)
        contaminated = [dict(item) for item in archetypes]
        contaminated[0]["source_url"] = "https://www.reddit.com/u/raw_username"
        contaminated[0]["evidence_quote"] = "verbatim raw quote"

        entries = project_question_bank_entries(contaminated)
        reversed_entries = project_question_bank_entries(list(reversed(contaminated)))

        self.assertEqual(entries, reversed_entries)
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertEqual(entry["version"], 2)
            self.assertEqual(entry["visa_type"], "F1")
            self.assertEqual(entry["corpus_archetype_id"], entry["id"])
            self.assertTrue(entry["follow_up_chains"])
            self.assertTrue(entry["active"])
            self.assertLessEqual(len(entry["id"]), 64)
            source_notes = json.loads(entry["source_notes"])
            self.assertEqual(source_notes["source"], "corpus_aggregate")
            self.assertEqual(source_notes["archetype_id"], entry["id"])
            self.assertIn("frequency_count", source_notes)
            self.assertNotIn("phrasing_variants", source_notes)
            self.assertNotIn("source_url", source_notes)
            self.assertNotIn("evidence_quote", source_notes)
            rendered = json.dumps(entry, sort_keys=True).casefold()
            self.assertNotIn("raw_username", rendered)
            self.assertNotIn("verbatim raw quote", rendered)

        university_choice = next(
            entry
            for entry in entries
            if entry["question_text"] == "Why did you choose this university?"
        )
        self.assertEqual(
            university_choice["follow_up_chains"][0]["question"],
            "Which other universities did you apply to?",
        )
        with self.assertRaisesRegex(ValueError, "version 2 or newer"):
            project_question_bank_entries(contaminated, version=1)


class CorpusAggregationTests(unittest.TestCase):
    def test_returns_all_projections_and_enforces_configured_question_floor(self) -> None:
        fixture = load_fixture()
        questions = fixture["questions"]
        heuristics = fixture["heuristics"]
        outcomes = fixture["outcomes"]
        assert isinstance(questions, list)
        assert isinstance(heuristics, list)
        assert isinstance(outcomes, list)

        result = aggregate_corpus(
            questions=questions,
            heuristics=heuristics,
            outcomes=outcomes,
            pipeline_run_id="pipeline-run-1",
            config=AggregationConfig(
                as_of=date(2026, 7, 22),
                minimum_question_archetypes=2,
            ),
        )

        self.assertEqual(len(result["question_archetypes"]), 2)
        self.assertEqual(len(result["heuristic_aggregates"]), 3)
        self.assertTrue(result["era_metrics"])
        self.assertEqual(set(result["question_assignments"]), {item["id"] for item in questions})
        self.assertEqual(
            set(result["heuristic_assignments"]),
            {item["id"] for item in heuristics},
        )
        self.assertEqual(
            len(set(result["question_assignments"].values())),
            len(result["question_archetypes"]),
        )
        self.assertEqual(
            len(set(result["heuristic_assignments"].values())),
            len(result["heuristic_aggregates"]),
        )
        with self.assertRaisesRegex(AggregationThresholdError, "configured minimum is 3"):
            aggregate_corpus(
                questions=questions,
                heuristics=heuristics,
                outcomes=outcomes,
                pipeline_run_id="pipeline-run-1",
                config=AggregationConfig(
                    as_of=date(2026, 7, 22),
                    minimum_question_archetypes=3,
                ),
            )


if __name__ == "__main__":
    unittest.main()
