from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

CORPUS_PATH = Path(__file__).resolve().parents[1] / "backend" / "data" / "question_bank_f1_v1.json"

CATEGORY_COUNTS = {
    "study_plans": 12,
    "university_choice": 14,
    "academics": 14,
    "finances": 16,
    "sponsor": 12,
    "post_study_intent": 14,
    "ties": 14,
    "prior_refusal": 12,
    "work": 12,
}

REQUIRED_FIELDS = {
    "id",
    "visa_type",
    "category",
    "question_text",
    "intent",
    "trigger_conditions",
    "follow_up_chains",
    "red_flag_mappings",
    "difficulty",
    "archetypes",
    "version",
    "active",
    "source_metadata",
}

VALUE_OPERATORS = {"equals", "greater_than", "greater_than_or_equal"}
FIELD_OPERATORS = {"equals_field", "not_equals_field"}
FLAG_OPERATORS = {"conflict_exists", "exists", "is_true"}
ALLOWED_TRIGGER_OPERATORS = VALUE_OPERATORS | FIELD_OPERATORS | FLAG_OPERATORS

RUBRIC_DIMENSIONS = {
    "intent_to_return",
    "financial_credibility",
    "academic_purpose_credibility",
    "consistency",
    "delivery",
}

SOURCE_FAMILIES = {
    "educationusa_interview_preparation",
    "official_nonimmigrant_intent_guidance",
    "official_student_funding_guidance",
    "official_us_student_visa_guidance",
    "official_visa_refusal_guidance",
    "public_f1_interview_debriefs",
    "public_f1_question_compilations",
    "public_reapplication_debriefs",
    "university_international_office_guidance",
}

REQUIRED_ARCHETYPE_COVERAGE = {
    "backlogs",
    "family_in_us",
    "gap_years",
    "loan_funded",
    "low_english_score",
    "low_ranked_university",
    "phd_applicant",
    "planted_financial_conflict",
    "prior_refusal",
    "relative_sponsor",
    "scholarship_funded",
    "work_experience",
}

PLACEHOLDER_PATTERN = re.compile(r"\{\{([a-z][a-z0-9_.]*)\}\}")
PLACEHOLDER_TEXT_MARKERS = {"todo", "tbd", "insert here", "example question", "lorem ipsum"}


def _load_corpus() -> list[dict[str, object]]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


def test_f1_question_bank_contains_exactly_120_entries() -> None:
    assert len(_load_corpus()) == 120


def test_entries_have_stable_identity_version_and_category_distribution() -> None:
    corpus = _load_corpus()
    ids = [entry["id"] for entry in corpus]

    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"F1-(SP|UC|AC|FI|SO|PS|TI|PR|WK)-\d{3}", entry_id) for entry_id in ids)
    assert Counter(entry["category"] for entry in corpus) == CATEGORY_COUNTS

    for entry in corpus:
        assert set(entry) == REQUIRED_FIELDS
        assert entry["visa_type"] == "F1"
        assert entry["version"] == 1
        assert entry["active"] is True


def test_trigger_conditions_and_follow_up_chains_use_the_supported_schema() -> None:
    for entry in _load_corpus():
        trigger_conditions = entry["trigger_conditions"]
        assert set(trigger_conditions) == {"all", "any"}
        assert isinstance(trigger_conditions["all"], list)
        assert isinstance(trigger_conditions["any"], list)

        for predicate in trigger_conditions["all"] + trigger_conditions["any"]:
            assert re.fullmatch(r"[a-z][a-z0-9_.]*", predicate["field"])
            assert predicate["operator"] in ALLOWED_TRIGGER_OPERATORS
            if predicate["operator"] in VALUE_OPERATORS:
                assert set(predicate) == {"field", "operator", "value"}
            elif predicate["operator"] in FIELD_OPERATORS:
                assert set(predicate) == {"field", "operator", "value_field"}
                assert re.fullmatch(r"[a-z][a-z0-9_.]*", predicate["value_field"])
            else:
                assert set(predicate) == {"field", "operator"}

        follow_ups = entry["follow_up_chains"]
        assert len(follow_ups) >= 2
        assert len({follow_up["when"] for follow_up in follow_ups}) == len(follow_ups)
        for follow_up in follow_ups:
            assert set(follow_up) == {"when", "question"}
            assert re.fullmatch(r"[a-z][a-z0-9_]*", follow_up["when"])
            assert follow_up["question"].endswith(("?", "."))
            assert "!" not in follow_up["question"]
            assert len(follow_up["question"]) >= 12


def test_rubric_archetype_difficulty_and_source_metadata_are_curated() -> None:
    corpus = _load_corpus()
    covered_archetypes: set[str] = set()
    difficulty_counts: Counter[int] = Counter()

    for entry in corpus:
        mappings = entry["red_flag_mappings"]
        assert mappings
        for signal, dimensions in mappings.items():
            assert re.fullmatch(r"[a-z][a-z0-9_]*", signal)
            assert dimensions
            assert set(dimensions) <= RUBRIC_DIMENSIONS

        assert entry["archetypes"]
        assert len(entry["archetypes"]) == len(set(entry["archetypes"]))
        assert all(re.fullmatch(r"[a-z][a-z0-9_]*", value) for value in entry["archetypes"])
        covered_archetypes.update(entry["archetypes"])

        assert isinstance(entry["difficulty"], int)
        assert 1 <= entry["difficulty"] <= 5
        difficulty_counts[entry["difficulty"]] += 1

        source_metadata = entry["source_metadata"]
        assert set(source_metadata) == {"source_families", "derivation", "rewritten"}
        assert source_metadata["rewritten"] is True
        assert source_metadata["source_families"]
        assert set(source_metadata["source_families"]) <= SOURCE_FAMILIES
        assert "no source wording was copied verbatim" in source_metadata["derivation"]

    assert REQUIRED_ARCHETYPE_COVERAGE <= covered_archetypes
    assert set(difficulty_counts) == {1, 2, 3, 4, 5}


def test_questions_are_distinct_human_readable_and_case_groundable() -> None:
    corpus = _load_corpus()
    normalized_questions: set[str] = set()
    four_word_stems: Counter[str] = Counter()
    entries_with_case_seams = 0

    for entry in corpus:
        question = entry["question_text"]
        assert 20 <= len(question) <= 220
        assert question.endswith(("?", "."))
        assert "!" not in question

        intent = entry["intent"]
        assert 25 <= len(intent) <= 220
        assert intent.endswith(".")

        normalized = re.sub(r"[^a-z0-9]+", " ", question.lower()).strip()
        assert normalized not in normalized_questions
        normalized_questions.add(normalized)
        four_word_stems[" ".join(normalized.split()[:4])] += 1

        all_dialogue = [question, *(item["question"] for item in entry["follow_up_chains"])]
        dialogue_text = " ".join(all_dialogue)
        lower_dialogue = dialogue_text.lower()
        assert not any(marker in lower_dialogue for marker in PLACEHOLDER_TEXT_MARKERS)
        assert dialogue_text.count("{{") == dialogue_text.count("}}")
        assert dialogue_text.count("{{") == len(PLACEHOLDER_PATTERN.findall(dialogue_text))
        if "{{" in dialogue_text:
            entries_with_case_seams += 1

    assert entries_with_case_seams >= 50
    assert len(four_word_stems) >= 110
    assert max(four_word_stems.values()) <= 2


def test_mock_profile_archetypes_produce_distinct_probe_sets_and_one_real_trap() -> None:
    corpus = _load_corpus()

    arjun_archetypes = {"loan_funded", "gap_years", "low_ranked_university"}
    priya_archetypes = {"phd_applicant", "scholarship_funded", "family_in_us"}
    rohit_archetypes = {"prior_refusal", "relative_sponsor", "low_english_score", "backlogs"}

    def matched_ids(archetypes: set[str]) -> set[str]:
        return {entry["id"] for entry in corpus if archetypes.intersection(entry["archetypes"])}

    arjun_ids = matched_ids(arjun_archetypes)
    priya_ids = matched_ids(priya_archetypes)
    rohit_ids = matched_ids(rohit_archetypes)
    assert len(arjun_ids) >= 12
    assert len(priya_ids) >= 12
    assert len(rohit_ids) >= 12
    assert arjun_ids != priya_ids != rohit_ids

    traps = [entry for entry in corpus if "planted_financial_conflict" in entry["archetypes"]]
    assert len(traps) == 1
    trap = traps[0]
    assert trap["category"] == "finances"
    assert trap["difficulty"] == 5
    assert len(trap["follow_up_chains"]) >= 3
    assert {predicate["operator"] for predicate in trap["trigger_conditions"]["all"]} == {
        "conflict_exists"
    }
    trap_dimensions = {
        dimension for dimensions in trap["red_flag_mappings"].values() for dimension in dimensions
    }
    assert {"consistency", "financial_credibility"} <= trap_dimensions
