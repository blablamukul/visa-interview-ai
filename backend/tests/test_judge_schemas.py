from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.judge.corpus_matching import answer_signal_matches
from backend.app.judge.schemas import (
    JudgeAssessment,
    ReferenceTarget,
    corpus_grounding_language,
    readiness_band,
    readiness_score,
    rubric_dimension_weights,
    validate_corpus_grounding,
    validate_ds160_trap_grounding,
    validate_model_answer_grounding,
    validate_playable_references,
    validate_trap_coverage,
)


def _assessment_payload() -> dict:
    dimensions = []
    scores = {
        "intent_to_return": 50,
        "financial_credibility": 60,
        "academic_purpose_credibility": 70,
        "consistency": 40,
        "delivery": 80,
    }
    for index, (key, score) in enumerate(scores.items(), start=1):
        dimensions.append(
            {
                "key": key,
                "score": score,
                "summary": f"Specific summary for {key}.",
                "findings": [
                    {
                        "severity": "warning",
                        "text": f"Finding {index} is grounded in the answer.",
                        "refs": [{"turn_id": f"user-{index}", "start_ms": 1_000, "end_ms": 2_000}],
                        "model_answer": (
                            "My education loan is INR 38 lakh. "
                            "My father is the co-signer for that loan."
                        ),
                        "drill_category": key,
                        "corpus_grounding": [],
                    }
                ],
            }
        )
    return {
        "verdict": {
            "outcome": "refused_214b",
            "officer_note": (
                "The financing answer changed when challenged. "
                "That inconsistency made the funding explanation unreliable."
            ),
            "turning_point_ref": {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
        },
        "dimensions": dimensions,
        "traps": [
            {
                "id": "loan-conflict",
                "outcome": "contradicted",
                "detail": "The loan amount changed between the setup and probe.",
                "applicant_statement": "You said INR 40 lakh.",
                "case_file_statement": "The document records INR 38 lakh.",
                "refs": [
                    {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
                    {"turn_id": "user-4", "start_ms": 1_000, "end_ms": 2_000},
                ],
            }
        ],
        "key_moments": [
            {
                "type": "contradiction",
                "ref": {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
                "text": "The documented and spoken loan amounts diverged.",
            }
        ],
        "drill_recommendations": [
            {
                "category": "financial_credibility",
                "reason": "State the sanctioned amount consistently.",
                "priority": 1,
            }
        ],
    }


def test_assessment_enforces_the_rubric_and_playable_citations() -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    targets = {
        f"user-{index}": ReferenceTarget(
            turn_id=f"user-{index}",
            start_ms=500,
            end_ms=2_500,
            playable=True,
        )
        for index in range(1, 6)
    }

    validate_playable_references(assessment, targets)
    validate_model_answer_grounding(
        assessment,
        {"finances": {"education_loan": "INR 38 lakh", "co_signer": "father"}},
    )

    assert readiness_score(assessment.dimensions) == 59
    assert readiness_band(59) == "borderline"


def test_assessment_rejects_non_spoken_or_ungrounded_model_answers() -> None:
    one_sentence = _assessment_payload()
    one_sentence["dimensions"][0]["findings"][0]["model_answer"] = (
        "State the requested fact directly."
    )
    with pytest.raises(ValidationError, match="two or three"):
        JudgeAssessment.model_validate(one_sentence)

    assessment = JudgeAssessment.model_validate(_assessment_payload())
    with pytest.raises(ValueError, match="not grounded"):
        validate_model_answer_grounding(
            assessment,
            {"academics": {"program": "Marine archaeology"}},
        )


def test_assessment_requires_two_or_three_sentence_officer_note() -> None:
    one_sentence = _assessment_payload()
    one_sentence["verdict"]["officer_note"] = "The funding explanation was inconsistent."

    with pytest.raises(ValidationError, match="officer note must contain two or three"):
        JudgeAssessment.model_validate(one_sentence)


def test_readiness_score_uses_validated_registry_weights() -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    weights = rubric_dimension_weights(
        {
            "dimensions": [
                {"key": "intent_to_return", "weight": 0.10},
                {"key": "financial_credibility", "weight": 0.10},
                {"key": "academic_purpose_credibility", "weight": 0.10},
                {"key": "consistency", "weight": 0.10},
                {"key": "delivery", "weight": 0.60},
            ]
        }
    )

    assert readiness_score(assessment.dimensions, weights=weights) == 70

    with pytest.raises(ValueError, match="sum to 1"):
        rubric_dimension_weights(
            {
                "dimensions": [
                    {"key": key, "weight": 0.10}
                    for key in (
                        "intent_to_return",
                        "financial_credibility",
                        "academic_purpose_credibility",
                        "consistency",
                        "delivery",
                    )
                ]
            }
        )


def test_assessment_rejects_missing_dimensions_and_uncited_findings() -> None:
    missing_dimension = _assessment_payload()
    missing_dimension["dimensions"].pop()
    with pytest.raises(ValidationError):
        JudgeAssessment.model_validate(missing_dimension)

    uncited = _assessment_payload()
    uncited["dimensions"][0]["findings"][0]["refs"] = []
    with pytest.raises(ValidationError):
        JudgeAssessment.model_validate(uncited)


def test_assessment_rejects_non_playable_or_out_of_range_references() -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    targets = {
        f"user-{index}": ReferenceTarget(
            turn_id=f"user-{index}",
            start_ms=1_100 if index == 2 else 500,
            end_ms=2_500,
            playable=index != 4,
        )
        for index in range(1, 6)
    }

    with pytest.raises(ValueError, match="outside its persisted turn"):
        validate_playable_references(assessment, targets)


def test_trap_coverage_rejects_missing_unknown_and_duplicate_ids() -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    validate_trap_coverage(assessment, ("loan-conflict",))

    with pytest.raises(ValueError, match="exactly"):
        validate_trap_coverage(assessment, ("loan-conflict", "second-trap"))

    duplicate = _assessment_payload()
    duplicate["traps"].append(dict(duplicate["traps"][0]))
    with pytest.raises(ValidationError, match="trap IDs must be unique"):
        JudgeAssessment.model_validate(duplicate)


def test_ds160_trap_grounding_requires_exact_values_and_receipts() -> None:
    payload = _assessment_payload()
    payload["traps"][0]["id"] = "ds160_identity_date_of_birth_conflict"
    payload["traps"][0]["case_file_statement"] = (
        "Passport biographical page [doc-passport] · p.1 records 1998-02-14; "
        "DS-160 manual entry records 1998-04-12."
    )
    assessment = JudgeAssessment.model_validate(payload)
    plan = {
        "traps": [
            {
                "id": "ds160_identity_date_of_birth_conflict",
                "claim_values": [
                    {
                        "field_key": "identity.date_of_birth",
                        "source_kind": "extracted",
                        "source_context": "passport_biographical_page",
                        "display_value": "1998-02-14",
                        "normalized_value": "text:1998 02 14",
                        "receipt_label": "Passport biographical page [doc-passport] · p.1",
                    },
                    {
                        "field_key": "identity.date_of_birth",
                        "source_kind": "ds160_manual",
                        "source_context": "ds160:manual",
                        "display_value": "1998-04-12",
                        "normalized_value": "text:1998 04 12",
                        "receipt_label": "DS-160 manual entry",
                    },
                ],
            }
        ]
    }

    validate_ds160_trap_grounding(assessment, plan)

    ungrounded = assessment.model_copy(
        update={
            "traps": [
                assessment.traps[0].model_copy(
                    update={"case_file_statement": "The date of birth differs."}
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="exact values and receipts"):
        validate_ds160_trap_grounding(ungrounded, plan)


def test_not_observed_trap_may_have_no_reference_but_observed_outcomes_may_not() -> None:
    not_observed = _assessment_payload()
    not_observed["traps"][0]["outcome"] = "not_observed"
    not_observed["traps"][0]["refs"] = []
    assessment = JudgeAssessment.model_validate(not_observed)
    assert assessment.traps[0].refs == []

    contradicted = _assessment_payload()
    contradicted["traps"][0]["refs"] = []
    with pytest.raises(ValidationError, match="observed trap outcomes"):
        JudgeAssessment.model_validate(contradicted)


def test_corpus_grounding_requires_an_active_exact_heuristic_match() -> None:
    raw = _assessment_payload()
    raw["dimensions"][0]["findings"][0]["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-finance-1",
            "corroboration_tier": "high",
            "direction": "lowers",
        }
    ]
    assessment = JudgeAssessment.model_validate(raw)
    payload = {
        "corpus_heuristics": [
            {
                "heuristic_id": "heuristic-finance-1",
                "corroboration_tier": "high",
                "direction": "lowers",
            }
        ]
    }

    validate_corpus_grounding(assessment, payload)

    assert corpus_grounding_language("high", "lowers") == ("Widely reported refusal trigger.")
    assert corpus_grounding_language("medium", "raises") == (
        "Occasionally reported positive signal."
    )

    payload["corpus_heuristics"][0]["corroboration_tier"] = "medium"
    with pytest.raises(ValueError, match="does not match"):
        validate_corpus_grounding(assessment, payload)

    payload["corpus_heuristics"] = []
    with pytest.raises(ValueError, match="unavailable"):
        validate_corpus_grounding(assessment, payload)


def test_matching_answer_signal_requires_grounding_on_the_matching_turn() -> None:
    payload = {
        "corpus_heuristics": [
            {
                "heuristic_id": "heuristic-intent-1",
                "corroboration_tier": "high",
                "direction": "lowers",
                "answer_signals": ["launch my company"],
                "exclusions": ["existing operating company"],
            }
        ],
        "transcript": [
            {
                "turn_id": "user-1",
                "role": "user",
                "transcript": "After graduation I plan to launch my own company in India.",
            }
        ],
    }
    ungrounded = JudgeAssessment.model_validate(_assessment_payload())

    with pytest.raises(ValueError, match="require corpus grounding"):
        validate_corpus_grounding(ungrounded, payload)

    grounded_payload = _assessment_payload()
    grounded_payload["dimensions"][0]["findings"][0]["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-intent-1",
            "corroboration_tier": "high",
            "direction": "lowers",
        }
    ]
    grounded = JudgeAssessment.model_validate(grounded_payload)

    validate_corpus_grounding(grounded, payload)


def test_unmatched_answer_signal_preserves_zero_corpus_grounding() -> None:
    payload = {
        "corpus_heuristics": [
            {
                "heuristic_id": "heuristic-intent-1",
                "corroboration_tier": "medium",
                "direction": "lowers",
                "answer_signals": ["launch my company"],
                "exclusions": [],
            }
        ],
        "transcript": [
            {
                "turn_id": "user-1",
                "role": "user",
                "transcript": "I will return to my current engineering role in Pune.",
            }
        ],
    }
    ungrounded = JudgeAssessment.model_validate(_assessment_payload())

    validate_corpus_grounding(ungrounded, payload)

    wrongly_grounded_payload = _assessment_payload()
    wrongly_grounded_payload["dimensions"][0]["findings"][0]["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-intent-1",
            "corroboration_tier": "medium",
            "direction": "lowers",
        }
    ]
    wrongly_grounded = JudgeAssessment.model_validate(wrongly_grounded_payload)

    with pytest.raises(ValueError, match="without a matched answer signal"):
        validate_corpus_grounding(wrongly_grounded, payload)


def test_answer_signal_matching_accepts_conservative_semantic_equivalents() -> None:
    assert answer_signal_matches(
        "salary pays tuition",
        "My income covers the university fees.",
    )
    assert not answer_signal_matches(
        "salary pays tuition",
        "My sister lives in California.",
    )
    assert answer_signal_matches("yes", "Yes, that is correct.")
    assert not answer_signal_matches("yes", "Yesterday I reviewed the document.")
    assert not answer_signal_matches(
        "I can document my sponsor income",
        "I cannot document my sponsor income.",
    )
    assert answer_signal_matches(
        "cannot document sponsor income",
        "I can't document my sponsor income.",
    )
    assert answer_signal_matches(
        "return to India",
        "I don't have relatives abroad, but I will return to India.",
    )


def test_corpus_heuristic_cannot_be_cited_by_multiple_findings() -> None:
    raw = _assessment_payload()
    grounding = {
        "heuristic_id": "heuristic-intent-1",
        "corroboration_tier": "high",
        "direction": "lowers",
    }
    raw["dimensions"][0]["findings"][0]["corpus_grounding"] = [grounding]
    raw["dimensions"][1]["findings"][0]["corpus_grounding"] = [grounding]
    assessment = JudgeAssessment.model_validate(raw)

    with pytest.raises(ValueError, match="only once"):
        validate_corpus_grounding(
            assessment,
            {
                "corpus_heuristics": [
                    {
                        "heuristic_id": "heuristic-intent-1",
                        "corroboration_tier": "high",
                        "direction": "lowers",
                    }
                ]
            },
        )
