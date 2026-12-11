from __future__ import annotations

import argparse
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.deployed_voice_harness import build_execution_plan, execute_plan
from tools.voice_harness.assertions import HarnessAssertionError
from tools.voice_harness.evidence import (
    assert_m35_contextual_follow_up,
    assert_m35_contextual_interruption,
    assert_m35_ds160_acceptance,
    assert_m35_dynamic_plan,
    assert_m35_persona_diversity,
    assert_m35_report_corpus_grounding,
)
from tools.voice_harness.firebase_auth import (
    FIREBASE_WEB_API_KEY_ENV,
    TEST_EMAIL_ENV,
    TEST_PASSWORD_ENV,
)
from tools.voice_harness.m35_preparation import (
    load_m35_conflict_exposure_evidence,
    prepare_m35_ds160_case,
)
from tools.voice_harness.protocol import EventRecord
from tools.voice_harness.scenarios import (
    _CASE_PLAN_QUESTION_LIMIT,
    _M35_CASE_PLAN_EXTRA_TURN_LIMIT,
    HarnessScenarioRunner,
)

PAST_HARM_QUESTION = "Are you being harmed in your home country?"
RETURN_HARM_QUESTION = "Do you fear returning to your home country?"
STRICT_PAST_HARM_QUESTION = "Have you faced any harm or mistreatment in India?"
STRICT_RETURN_HARM_QUESTION = "Would you be harmed or mistreated if you returned to India?"


def _branch(
    condition_id: str,
    question: str,
    *,
    signals: list[str] | None = None,
) -> dict[str, object]:
    return {
        "condition_id": condition_id,
        "question": question,
        "answer_signals": signals or [condition_id.replace("_", " ")],
        "exclude_signals": [],
        "source": "corpus_observed",
    }


def _probe(
    area: str,
    question: str,
    entry_id: str,
    *,
    branch: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "area": area,
        "risk_rationale": f"Probe the applicant's {area} explanation.",
        "questions": [question],
        "follow_up_branches": [branch] if branch is not None else [],
        "wants": [f"specific {area} detail"],
        "bank_entry_ids": [entry_id],
    }


def _plan(
    *,
    plan_id: str,
    persona_id: str,
    strict_wording: bool = False,
    exclusions: list[str] | None = None,
    traps: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    if strict_wording:
        areas = [
            _probe(
                "finances",
                "State the exact rupee amount available for your first academic year.",
                "cq_strict_finances",
                branch=_branch(
                    "answer_mentions_scholarship",
                    "What exact percentage of your costs does the scholarship cover?",
                    signals=["eighty percent scholarship"],
                ),
            ),
            _probe(
                "post_study_intent",
                "Name the role in India you will pursue immediately after graduation.",
                "cq_strict_intent",
            ),
            _probe(
                "academics",
                "Which laboratory method is central to your doctoral research?",
                "cq_strict_academics",
            ),
            {
                "area": "security_harm",
                "risk_rationale": "Use the current Indian-post security screening pattern.",
                "questions": [
                    STRICT_PAST_HARM_QUESTION,
                    STRICT_RETURN_HARM_QUESTION,
                ],
                "follow_up_branches": [],
                "wants": ["direct harm answer", "direct explosives answer"],
                "bank_entry_ids": [
                    "cqa_f7506b593ac5a6545e37b71d",
                    "cqa_1362cebbd91f35393988252e",
                ],
            },
        ]
        strategy = {
            "probe_weights": {
                "finances": 1.7,
                "academics": 0.8,
                "post_study_intent": 1.6,
                "security_harm": 1.0,
            },
            "follow_up_target": 2,
            "pacing": "fast",
        }
        opening = "Passport. State your program and why it is necessary now."
    else:
        areas = [
            _probe(
                "academics",
                "What research question will your doctoral work answer?",
                "cq_neutral_academics",
                branch=_branch(
                    "answer_mentions_scholarship",
                    "How does that scholarship support the research plan?",
                    signals=["eighty percent scholarship"],
                ),
            ),
            _probe(
                "study_plans",
                "Which two courses best fit the work you want to do?",
                "cq_neutral_study",
            ),
            _probe(
                "university_choice",
                "Why is this institute a better fit than your other options?",
                "cq_neutral_university",
            ),
            {
                "area": "security_harm",
                "risk_rationale": "Use the current Indian-post security screening pattern.",
                "questions": [PAST_HARM_QUESTION, RETURN_HARM_QUESTION],
                "follow_up_branches": [],
                "wants": ["direct harm answer", "direct explosives answer"],
                "bank_entry_ids": [
                    "cqa_b877a526ebd4b2079ce593e4",
                    "cqa_7ded975b01703a606f2ead73",
                ],
            },
        ]
        strategy = {
            "probe_weights": {
                "finances": 1.15,
                "academics": 1.55,
                "study_plans": 1.45,
                "security_harm": 1.0,
            },
            "follow_up_target": 1,
            "pacing": "medium",
        }
        opening = "Please show me your passport and explain your academic purpose."
    selected_ids = [entry_id for area in areas for entry_id in area["bank_entry_ids"]]
    return {
        "schema_version": 1,
        "plan_id": plan_id,
        "case_file_id": "case-priya",
        "case_file_version": 3,
        "visa_type": "F1",
        "persona_id": persona_id,
        "persona_strategy": strategy,
        "time_budget_sec": 240,
        "opening": opening,
        "probe_areas": areas,
        "traps": traps or [],
        "interruption_policy": {
            "patience_sec": 11 if persona_id == "strict" else 18,
            "style": "direct",
        },
        "closing_behavior": "Announce exactly one simulated verdict in character.",
        "history_notes": "Use prior questions only as hard exclusions.",
        "exclusions": exclusions or [],
        "matched_corpus_heuristics": [
            {
                "id": "ch_0123456789abcdef01234567",
                "confidence_tier": "high",
                "claim": "A specific return plan can be a positive signal.",
                "direction": "raises",
                "topic": "post_study_intent",
                "profile_conditions": {"work_experience_band": "high"},
                "trigger_summary": "Applicant gives a specific India return role.",
                "answer_signals": ["role in India"],
                "exclusions": [],
                "corroboration_count": 7,
            }
        ],
        "archetypes": ["all_applicants"],
        "selected_bank_entry_ids": selected_ids,
    }


def _officer_turn(sequence: int, transcript: str) -> dict[str, object]:
    return {
        "sequence": sequence,
        "role": "officer",
        "transcript": transcript,
        "interrupted": False,
        "metadata_json": {"playback_status": "played"},
    }


def _user_turn(sequence: int, transcript: str) -> dict[str, object]:
    return {
        "sequence": sequence,
        "role": "user",
        "transcript": transcript,
        "interrupted": False,
        "metadata_json": {},
    }


def _evidence(plan: dict[str, object], spoken_questions: list[str]) -> dict[str, object]:
    turns = [
        _officer_turn(index * 2 + 1, question) for index, question in enumerate(spoken_questions)
    ]
    return {
        "session": {
            "plan_id": plan["plan_id"],
            "case_file_id": plan["case_file_id"],
            "case_file_version": plan["case_file_version"],
            "persona_id": plan["persona_id"],
            "plan_snapshot": plan,
        },
        "turns": turns,
        "events": [],
    }


class M35DynamicPlanEvidenceTests(unittest.TestCase):
    def test_clean_plan_requires_persona_weights_security_and_spoken_pattern(
        self,
    ) -> None:
        plan = _plan(
            plan_id="plan_0123456789abcdef01234567",
            persona_id="neutral",
        )
        evidence = _evidence(
            plan,
            [
                "What research question will your doctoral work answer?",
                PAST_HARM_QUESTION,
                RETURN_HARM_QUESTION,
            ],
        )
        evidence["canonical_transcript"] = {"turns": copy.deepcopy(evidence["turns"])}
        evidence["turns"] = [_officer_turn(1, "A fabricated live-caption question?")]

        result = assert_m35_dynamic_plan(
            evidence,
            expected_plan_id=str(plan["plan_id"]),
            expected_persona_id="neutral",
            require_prior_exclusions=False,
            trap_expectation="clean",
        )

        self.assertTrue(result["m35_dynamic_plan_verified"])
        self.assertEqual(result["m35_security_questions_spoken"], 2)
        self.assertTrue(result["m35_clean_case_zero_traps"])
        self.assertEqual(result["m35_plan_follow_up_target"], 1)

        stub_security = copy.deepcopy(evidence)
        stub_security["session"]["plan_snapshot"]["probe_areas"][3]["bank_entry_ids"][0] = (
            "stub-security-harm"
        )
        with self.assertRaisesRegex(HarnessAssertionError, "stub"):
            assert_m35_dynamic_plan(
                stub_security,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="neutral",
                require_prior_exclusions=False,
                trap_expectation="clean",
            )

        retired_security_pattern = copy.deepcopy(evidence)
        retired_security_pattern["session"]["plan_snapshot"]["probe_areas"][3]["questions"] = [
            "Do you intend to harm anyone in the United States?",
            "Do you know how to make explosives?",
        ]
        with self.assertRaisesRegex(HarnessAssertionError, "current-era kinds"):
            assert_m35_dynamic_plan(
                retired_security_pattern,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="neutral",
                require_prior_exclusions=False,
                trap_expectation="clean",
            )

        wrong_corpus_kind_link = copy.deepcopy(evidence)
        wrong_corpus_kind_link["session"]["plan_snapshot"]["probe_areas"][3][
            "bank_entry_ids"
        ].reverse()
        with self.assertRaisesRegex(HarnessAssertionError, "reported corpus taxonomy"):
            assert_m35_dynamic_plan(
                wrong_corpus_kind_link,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="neutral",
                require_prior_exclusions=False,
                trap_expectation="clean",
            )

    def test_unspoken_contingent_repeat_does_not_invalidate_dynamic_plan(self) -> None:
        prior_follow_up = "What happened after you returned to your home country?"
        plan = _plan(
            plan_id="plan_0123456789abcdef01234567",
            persona_id="neutral",
            exclusions=[prior_follow_up],
        )
        plan["probe_areas"][3]["follow_up_branches"] = [_branch("return_detail", prior_follow_up)]
        evidence = _evidence(
            plan,
            [PAST_HARM_QUESTION, RETURN_HARM_QUESTION],
        )

        result = assert_m35_dynamic_plan(
            evidence,
            expected_plan_id=str(plan["plan_id"]),
            expected_persona_id="neutral",
            require_prior_exclusions=True,
            trap_expectation="clean",
        )

        self.assertTrue(result["m35_dynamic_plan_verified"])

    def test_armed_trap_requires_seen_unresolved_confident_distinct_claims(
        self,
    ) -> None:
        trap = {
            "id": "loan_amount_conflict",
            "setup": "What is the exact sanctioned education-loan amount?",
            "probe": "Which is correct, thirty-eight lakh or forty lakh rupees?",
            "ground_truth": "Unresolved case-file conflict between 38L and 40L.",
            "checks": "Both answers must reconcile the two claims.",
            "claim_values": [
                {
                    "claim_id": "claim-extracted",
                    "provenance": "extracted:loan.pdf",
                    "display_value": "₹38 lakh",
                    "normalized_amount": 3_800_000,
                    "currency": "INR",
                    "confidence": 0.98,
                },
                {
                    "claim_id": "claim-manual",
                    "provenance": "user_entered",
                    "display_value": "₹40 lakh",
                    "normalized_amount": 4_000_000,
                    "currency": "INR",
                    "confidence": 1.0,
                },
            ],
            "armed": True,
            "arming_evidence": {
                "conflict_status": "unresolved",
                "user_seen": True,
                "semantic_values_differ": True,
                "conflict_fingerprint": "a" * 64,
                "minimum_claim_confidence": 0.98,
                "confidence_threshold": 0.9,
                "claim_ids": ["claim-extracted", "claim-manual"],
            },
        }
        plan = _plan(
            plan_id="plan_89abcdef0123456701234567",
            persona_id="strict",
            strict_wording=True,
            traps=[trap],
        )
        plan["case_file_id"] = "case-arjun"
        evidence = _evidence(
            plan,
            [
                "State the exact rupee amount available for your first academic year.",
                STRICT_PAST_HARM_QUESTION,
                STRICT_RETURN_HARM_QUESTION,
                str(trap["probe"]),
            ],
        )
        evidence["m35_exposure_plan_id"] = plan["plan_id"]
        evidence["m35_plan_created_at"] = "2026-07-22T10:00:01+00:00"
        evidence["conflict_exposures"] = [
            {
                "id": "exposure-loan",
                "case_file_id": "case-arjun",
                "case_file_version": plan["case_file_version"],
                "field_key": "funding.loan_amount",
                "entity_key": None,
                "claim_ids": ["claim-extracted", "claim-manual"],
                "conflict_fingerprint": "a" * 64,
                "exposed_at": "2026-07-22T10:00:00+00:00",
            }
        ]
        evidence["events"] = [
            {
                "event_type": "officer_question_observed",
                "payload_json": {
                    "plan_id": plan["plan_id"],
                    "question_kind": "trap",
                    "planned_question": trap["probe"],
                    "actual_officer_question": trap["probe"],
                    "question_turn_sequence": 7,
                },
            }
        ]

        result = assert_m35_dynamic_plan(
            evidence,
            expected_plan_id=str(plan["plan_id"]),
            expected_persona_id="strict",
            require_prior_exclusions=False,
            trap_expectation="armed_conflict",
        )

        self.assertTrue(result["m35_trap_gating_verified"])
        self.assertTrue(result["m35_trap_exposure_verified"])
        self.assertTrue(result["m35_trap_spoken_verified"])
        self.assertEqual(result["m35_trap_spoken_ids"], ["loan_amount_conflict"])

        equal_claims = copy.deepcopy(evidence)
        equal_claims["session"]["plan_snapshot"]["traps"][0]["claim_values"][1][
            "normalized_amount"
        ] = 3_800_000
        with self.assertRaisesRegex(HarnessAssertionError, "semantically equal"):
            assert_m35_dynamic_plan(
                equal_claims,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="strict",
                require_prior_exclusions=False,
                trap_expectation="armed_conflict",
            )

        wrong_exposure_version = copy.deepcopy(evidence)
        wrong_exposure_version["conflict_exposures"][0]["case_file_version"] = 2
        with self.assertRaisesRegex(HarnessAssertionError, "version and claim IDs"):
            assert_m35_dynamic_plan(
                wrong_exposure_version,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="strict",
                require_prior_exclusions=False,
                trap_expectation="armed_conflict",
            )

        wrong_exposure_claims = copy.deepcopy(evidence)
        wrong_exposure_claims["conflict_exposures"][0]["claim_ids"] = [
            "claim-extracted",
            "claim-stale",
        ]
        with self.assertRaisesRegex(HarnessAssertionError, "version and claim IDs"):
            assert_m35_dynamic_plan(
                wrong_exposure_claims,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="strict",
                require_prior_exclusions=False,
                trap_expectation="armed_conflict",
            )

        wrong_exposure_fingerprint = copy.deepcopy(evidence)
        wrong_exposure_fingerprint["conflict_exposures"][0]["conflict_fingerprint"] = "b" * 64
        with self.assertRaisesRegex(HarnessAssertionError, "exact conflict exposure"):
            assert_m35_dynamic_plan(
                wrong_exposure_fingerprint,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="strict",
                require_prior_exclusions=False,
                trap_expectation="armed_conflict",
            )

        unquoted_trap = copy.deepcopy(evidence)
        unquoted_trap["events"][0]["payload_json"]["actual_officer_question"] = (
            "Which loan amount is correct?"
        )
        unquoted_trap["turns"][3]["transcript"] = "Which loan amount is correct?"
        with self.assertRaisesRegex(HarnessAssertionError, "both current values"):
            assert_m35_dynamic_plan(
                unquoted_trap,
                expected_plan_id=str(plan["plan_id"]),
                expected_persona_id="strict",
                require_prior_exclusions=False,
                trap_expectation="armed_conflict",
            )

    def test_same_case_personas_pass_independent_plan_and_spoken_diversity_gate(
        self,
    ) -> None:
        neutral_questions = [
            "What research question will your doctoral work answer?",
            "Which two courses best fit the work you want to do?",
            "Why is this institute a better fit than your other options?",
            PAST_HARM_QUESTION,
            RETURN_HARM_QUESTION,
        ]
        neutral = _plan(
            plan_id="plan_0123456789abcdef01234567",
            persona_id="neutral",
        )
        strict = _plan(
            plan_id="plan_89abcdef0123456701234567",
            persona_id="strict",
            strict_wording=True,
            exclusions=neutral_questions,
        )
        strict_questions = [
            "State the exact rupee amount available for your first academic year.",
            "Name the role in India you will pursue immediately after graduation.",
            "Which laboratory method is central to your doctoral research?",
            STRICT_PAST_HARM_QUESTION,
            STRICT_RETURN_HARM_QUESTION,
        ]

        result = assert_m35_persona_diversity(
            _evidence(neutral, neutral_questions),
            _evidence(strict, strict_questions),
            first_plan_id=str(neutral["plan_id"]),
            second_plan_id=str(strict["plan_id"]),
        )

        self.assertTrue(result["m35_persona_diversity_verified"])
        self.assertTrue(result["m35_probe_emphasis_verified"])
        self.assertEqual(result["m35_spoken_near_duplicate_count"], 0)


class M35RuntimeEvidenceTests(unittest.TestCase):
    def test_interruption_references_actual_ramble_and_never_reasks(self) -> None:
        plan = _plan(
            plan_id="plan_0123456789abcdef01234567",
            persona_id="strict",
            strict_wording=True,
        )
        excerpt = "we looked at scholarships and assistantships and the university laboratories"
        evidence = _evidence(plan, [])
        evidence["turns"] = [
            _officer_turn(1, "How will you fund your first year?"),
            {
                **_user_turn(2, f"My family discussed funding and {excerpt} for many months."),
                "interrupted": True,
            },
            _officer_turn(
                3,
                "You mentioned assistantships. What exact amount is guaranteed?",
            ),
        ]
        evidence["events"] = [
            {
                "event_type": "officer_interruption",
                "payload_json": {
                    "plan_id": plan["plan_id"],
                    "reason": "patience_budget",
                    "previous_question": "How will you fund your first year?",
                    "answer_excerpt": excerpt,
                    "answer_excerpt_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
                    "contextual_reaction_required": True,
                    "verbatim_reask_forbidden": True,
                    "officer_turn_sequence": 1,
                    "user_turn_sequence": 2,
                },
            }
        ]

        result = assert_m35_contextual_interruption(
            evidence,
            expected_plan_id=str(plan["plan_id"]),
        )

        self.assertTrue(result["m35_contextual_interruption_verified"])
        self.assertGreater(result["m35_interruption_reaction_token_count"], 0)

        evidence["turns"][2]["transcript"] = "How will you fund your first year?"
        with self.assertRaisesRegex(HarnessAssertionError, "repeated"):
            assert_m35_contextual_interruption(
                evidence,
                expected_plan_id=str(plan["plan_id"]),
            )

    def test_follow_up_chain_is_linked_to_answer_signal_and_persisted_turns(
        self,
    ) -> None:
        plan = _plan(
            plan_id="plan_0123456789abcdef01234567",
            persona_id="neutral",
        )
        answer_excerpt = "My doctorate has an eighty percent scholarship from the institute."
        follow_up = "What exact percentage of your costs does the scholarship cover?"
        base_payload = {
            "plan_id": plan["plan_id"],
            "probe_area": "finances",
            "answer_turn_sequence": 2,
            "question_turn_sequence": 1,
            "follow_up_officer_turn_sequence": 3,
            "planned_question": "How will you fund the degree?",
            "actual_question": "How will you fund the degree?",
            "actual_follow_up_question": follow_up,
            "answer_excerpt": answer_excerpt,
            "answer_excerpt_sha256": hashlib.sha256(answer_excerpt.encode()).hexdigest(),
            "candidate_branches": [
                _branch(
                    "answer_mentions_scholarship",
                    follow_up,
                    signals=["eighty percent scholarship"],
                )
            ],
            "selection_mode": "runtime_signal_match",
            "selected_condition_id": "answer_mentions_scholarship",
            "selected_question": follow_up,
            "selected_source": "corpus_observed",
            "verbatim_reask_forbidden": True,
        }
        evidence = _evidence(plan, [])
        evidence["turns"] = [
            _officer_turn(1, "How will you fund the degree?"),
            _user_turn(2, answer_excerpt),
            _officer_turn(3, follow_up),
            _user_turn(4, "It covers tuition and the institute covers my stipend."),
        ]
        evidence["events"] = [
            {
                "event_type": "contextual_follow_up_delivered",
                "payload_json": base_payload,
            },
            {
                "event_type": "contextual_follow_up_completed",
                "payload_json": {
                    **base_payload,
                    "follow_up_answer_turn_sequence": 4,
                    "follow_up_answer_excerpt": "It covers tuition and my stipend.",
                },
            },
        ]

        result = assert_m35_contextual_follow_up(
            evidence,
            expected_plan_id=str(plan["plan_id"]),
        )

        self.assertTrue(result["m35_contextual_follow_up_verified"])
        self.assertEqual(result["m35_contextual_follow_up_count"], 1)
        self.assertEqual(result["m35_contextual_follow_up_modes"], ["runtime_signal_match"])


class M35RambleScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def test_ramble_scenario_waits_for_the_contextual_officer_reaction(
        self,
    ) -> None:
        class Client:
            def __init__(self) -> None:
                self.events: list[EventRecord] = []
                self.waits: list[set[str]] = []

            def event_cursor(self) -> int:
                return len(self.events)

            async def stream_wav(self, path: Path) -> None:
                self.assert_fixture = path.name

            async def wait_for_event(
                self,
                event_types: str | set[str],
                *,
                after: int = 0,
                timeout_seconds: float = 15,
            ) -> EventRecord:
                del after, timeout_seconds
                requested = {event_types} if isinstance(event_types, str) else event_types
                self.waits.append(set(requested))
                if "officer_interruption" in requested:
                    record = EventRecord(
                        sequence=0,
                        received_monotonic=0,
                        type="officer_interruption",
                        payload={
                            "reason": "patience_budget",
                            "question_context": "How will you fund your studies?",
                            "user_speech_duration_ms": 11_000,
                        },
                    )
                else:
                    record = EventRecord(
                        sequence=1,
                        received_monotonic=1,
                        type="assistant_audio_end",
                        payload={},
                    )
                self.events.append(record)
                return record

        class Runner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.client = Client()  # type: ignore[assignment]
                self.fixture_dir = Path("/fixtures")

            async def wait_for_opener(self) -> EventRecord:
                return EventRecord(
                    sequence=0,
                    received_monotonic=0,
                    type="assistant_audio_end",
                    payload={},
                )

        runner = Runner()

        interruption = await runner.ramble_interruption(
            patience_budget_ms=11_000,
            expected_reason="patience_budget",
        )

        self.assertEqual(interruption.type, "officer_interruption")
        self.assertIn(
            {"assistant_audio_end", "session_ended"},
            runner.client.waits,
        )


class M35CorpusGroundingEvidenceTests(unittest.TestCase):
    def test_report_grounding_uses_only_matched_ids_and_canonical_tier_language(
        self,
    ) -> None:
        plan = _plan(
            plan_id="plan_0123456789abcdef01234567",
            persona_id="neutral",
        )
        evidence = _evidence(plan, [])
        evidence["turns"] = [
            _user_turn(2, "I will return for a specific role in India after graduation.")
        ]
        evidence["report"] = {
            "id": "report-m35",
            "status": "ready",
            "report_json": {
                "dimensions": [
                    {
                        "key": "intent_to_return",
                        "findings": [
                            {
                                "severity": "good",
                                "text": "The return role was specific.",
                                "corpus_grounding": [
                                    {
                                        "heuristic_id": "ch_0123456789abcdef01234567",
                                        "corroboration_tier": "high",
                                        "direction": "raises",
                                        "language": "Widely reported positive signal.",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        }

        result = assert_m35_report_corpus_grounding(
            evidence,
            expected_plan_id=str(plan["plan_id"]),
            require_grounding=True,
        )

        self.assertEqual(result["m35_report_corpus_grounding_count"], 1)
        self.assertTrue(result["m35_report_raw_corpus_absent"])
        self.assertEqual(
            result["m35_report_active_corpus_heuristic_ids"],
            ["ch_0123456789abcdef01234567"],
        )

        stub_grounding = copy.deepcopy(evidence)
        stub_grounding["session"]["plan_snapshot"]["matched_corpus_heuristics"][0]["id"] = (
            "stub-heuristic-return-plan"
        )
        stub_grounding["report"]["report_json"]["dimensions"][0]["findings"][0]["corpus_grounding"][
            0
        ]["heuristic_id"] = "stub-heuristic-return-plan"
        with self.assertRaisesRegex(HarnessAssertionError, "stub"):
            assert_m35_report_corpus_grounding(
                stub_grounding,
                expected_plan_id=str(plan["plan_id"]),
                require_grounding=True,
            )

        inactive_grounding = copy.deepcopy(evidence)
        inactive_grounding["session"]["plan_snapshot"]["matched_corpus_heuristics"][0]["active"] = (
            False
        )
        with self.assertRaisesRegex(HarnessAssertionError, "inactive"):
            assert_m35_report_corpus_grounding(
                inactive_grounding,
                expected_plan_id=str(plan["plan_id"]),
                require_grounding=True,
            )

        untriggered_grounding = copy.deepcopy(evidence)
        untriggered_grounding["turns"] = [_user_turn(2, "My research focuses on protein folding.")]
        with self.assertRaisesRegex(HarnessAssertionError, "untriggered"):
            assert_m35_report_corpus_grounding(
                untriggered_grounding,
                expected_plan_id=str(plan["plan_id"]),
            )

        triggered_without_grounding = copy.deepcopy(evidence)
        triggered_without_grounding["turns"] = [
            _user_turn(2, "I will return for a specific role in India after graduation.")
        ]
        triggered_without_grounding["report"]["report_json"]["dimensions"][0]["findings"][0][
            "corpus_grounding"
        ] = []
        with self.assertRaisesRegex(HarnessAssertionError, "transcript-matched"):
            assert_m35_report_corpus_grounding(
                triggered_without_grounding,
                expected_plan_id=str(plan["plan_id"]),
            )

        evidence["report"]["report_json"]["dimensions"][0]["findings"][0]["corpus_grounding"][0][
            "source_url"
        ] = "https://reddit.example/post"
        with self.assertRaisesRegex(HarnessAssertionError, "raw corpus"):
            assert_m35_report_corpus_grounding(
                evidence,
                expected_plan_id=str(plan["plan_id"]),
            )


class M35DS160EvidenceTests(unittest.TestCase):
    def test_clean_and_mismatched_ds160_cases_preserve_planner_and_judge_receipts(
        self,
    ) -> None:
        clean_plan = _plan(
            plan_id="plan_aaaaaaaaaaaaaaaaaaaaaaaa",
            persona_id="neutral",
        )
        clean_evidence = _evidence(
            clean_plan,
            [PAST_HARM_QUESTION, RETURN_HARM_QUESTION],
        )
        clean_evidence["session"]["case_snapshot"] = {
            "ds160": {"personal": {"date_of_birth": "1998-02-14"}}
        }
        clean_evidence["m35_exposure_plan_id"] = clean_plan["plan_id"]
        clean_evidence["m35_plan_created_at"] = "2026-07-22T10:00:01+00:00"
        clean_evidence["conflict_exposures"] = []
        clean_evidence["report"] = {
            "status": "ready",
            "report_json": {"traps": []},
        }

        clean = assert_m35_ds160_acceptance(
            clean_evidence,
            expected_plan_id=str(clean_plan["plan_id"]),
            expectation="clean",
        )

        self.assertTrue(clean["m35_ds160_clean_zero_probes"])

        dirty_clean_evidence = copy.deepcopy(clean_evidence)
        dirty_clean_evidence["events"] = [
            {
                "event_type": "trap_answer_observed",
                "payload_json": {"trap_id": "unexpected", "phase": "probe"},
            }
        ]
        with self.assertRaisesRegex(HarnessAssertionError, "discrepancy artifacts"):
            assert_m35_ds160_acceptance(
                dirty_clean_evidence,
                expected_plan_id=str(clean_plan["plan_id"]),
                expectation="clean",
            )

        document_value = "Cedar Vale University"
        ds160_value = "Cedar Valley University"
        document_receipt = "I-20 school receipt [doc-i20] · p.1"
        ds160_receipt = "DS-160 manual entry"
        trap = {
            "id": "ds160_admission_university_a1b2c3d4_conflict",
            "setup": "State the exact university recorded in your application.",
            "probe": (
                f'{document_receipt} records "{document_value}", while {ds160_receipt} '
                f'records "{ds160_value}". Which university is correct, and why do '
                "these receipts differ?"
            ),
            "ground_truth": (
                f'Unresolved case-file conflict: "{document_value}" from {document_receipt} '
                f'and "{ds160_value}" from {ds160_receipt}.'
            ),
            "checks": "The answer must reconcile both university receipts.",
            "claim_values": [
                {
                    "claim_id": "claim-i20-university",
                    "field_key": "admission.university",
                    "provenance": "extracted:doc-i20",
                    "source_kind": "extracted",
                    "source_context": "i20_school_receipt",
                    "receipt_label": document_receipt,
                    "display_value": document_value,
                    "normalized_value": "text:cedar vale university",
                    "normalized_amount": None,
                    "currency": None,
                    "confidence": 0.99,
                    "document_id": "doc-i20",
                    "page": 1,
                    "verbatim": f"School name: {document_value}",
                },
                {
                    "claim_id": "claim-ds160-university",
                    "field_key": "admission.university",
                    "provenance": "ds160_manual",
                    "source_kind": "ds160_manual",
                    "source_context": "ds160:manual",
                    "receipt_label": ds160_receipt,
                    "display_value": ds160_value,
                    "normalized_value": "text:cedar valley university",
                    "normalized_amount": None,
                    "currency": None,
                    "confidence": 1.0,
                    "document_id": None,
                    "page": None,
                    "verbatim": f"DS-160 school name: {ds160_value}",
                },
            ],
            "armed": True,
            "arming_evidence": {
                "conflict_status": "unresolved",
                "user_seen": True,
                "semantic_values_differ": True,
                "conflict_fingerprint": "b" * 64,
                "minimum_claim_confidence": 0.99,
                "confidence_threshold": 0.9,
                "claim_ids": ["claim-i20-university", "claim-ds160-university"],
            },
        }
        mismatch_plan = _plan(
            plan_id="plan_bbbbbbbbbbbbbbbbbbbbbbbb",
            persona_id="strict",
            strict_wording=True,
            traps=[trap],
        )
        mismatch_plan["case_file_id"] = "case-rohit"
        mismatch_evidence = _evidence(
            mismatch_plan,
            [STRICT_PAST_HARM_QUESTION, STRICT_RETURN_HARM_QUESTION],
        )
        mismatch_evidence["session"]["case_snapshot"] = {
            "ds160": {"student_exchange": {"school_name": ds160_value}}
        }
        mismatch_evidence["m35_exposure_plan_id"] = mismatch_plan["plan_id"]
        mismatch_evidence["m35_plan_created_at"] = "2026-07-22T10:00:01+00:00"
        mismatch_evidence["conflict_exposures"] = [
            {
                "id": "exposure-rendered-rohit",
                "case_file_id": "case-rohit",
                "case_file_version": mismatch_plan["case_file_version"],
                "field_key": "admission.university",
                "entity_key": None,
                "claim_ids": ["claim-i20-university", "claim-ds160-university"],
                "conflict_fingerprint": "b" * 64,
                "exposed_at": "2026-07-22T10:00:00+00:00",
            }
        ]
        probe_answer = "The I-20 university is correct; the DS-160 entry has a spelling error."
        mismatch_evidence["turns"] = [
            _officer_turn(1, str(trap["setup"])),
            _user_turn(2, document_value),
            _officer_turn(3, str(trap["probe"])),
            {
                **_user_turn(4, probe_answer),
                "metadata_json": {
                    "plan_id": mismatch_plan["plan_id"],
                    "officer_turn_sequence": 3,
                    "trap_phases": [{"trap_id": trap["id"], "phase": "probe"}],
                },
            },
        ]
        mismatch_evidence["events"] = [
            {
                "event_type": "officer_question_observed",
                "payload_json": {
                    "plan_id": mismatch_plan["plan_id"],
                    "question_turn_sequence": 3,
                    "planned_question": trap["probe"],
                    "actual_officer_question": trap["probe"],
                    "question_kind": "trap",
                },
            },
            {
                "event_type": "trap_answer_observed",
                "payload_json": {
                    "plan_id": mismatch_plan["plan_id"],
                    "trap_id": trap["id"],
                    "phase": "probe",
                    "answer": probe_answer,
                    "planned_question": trap["probe"],
                    "officer_turn_sequence": 3,
                    "trap_directive_sha256": hashlib.sha256(
                        str(trap["probe"]).encode("utf-8")
                    ).hexdigest(),
                },
            },
        ]
        mismatch_evidence["report"] = {
            "status": "ready",
            "report_json": {
                "traps": [
                    {
                        "id": trap["id"],
                        "case_file_statement": (
                            f"{document_receipt} records {document_value}; "
                            f"{ds160_receipt} records {ds160_value}."
                        ),
                    }
                ]
            },
        }

        mismatch = assert_m35_ds160_acceptance(
            mismatch_evidence,
            expected_plan_id=str(mismatch_plan["plan_id"]),
            expectation="mismatch",
        )

        self.assertTrue(mismatch["m35_ds160_mismatch_grounded"])
        self.assertEqual(mismatch["m35_ds160_probe_count"], 1)
        self.assertTrue(mismatch["m35_ds160_probe_spoken_verified"])
        self.assertEqual(mismatch["m35_ds160_probe_event_count"], 1)
        self.assertTrue(mismatch["m35_ds160_document_mismatch_verified"])
        self.assertTrue(mismatch["m35_ds160_exposure_verified"])

        missing_exposure = copy.deepcopy(mismatch_evidence)
        missing_exposure["conflict_exposures"] = []
        with self.assertRaisesRegex(HarnessAssertionError, "render-time conflict exposure"):
            assert_m35_ds160_acceptance(
                missing_exposure,
                expected_plan_id=str(mismatch_plan["plan_id"]),
                expectation="mismatch",
            )

        late_exposure = copy.deepcopy(mismatch_evidence)
        late_exposure["conflict_exposures"][0]["exposed_at"] = "2026-07-22T10:00:02+00:00"
        with self.assertRaisesRegex(HarnessAssertionError, "after plan creation"):
            assert_m35_ds160_acceptance(
                late_exposure,
                expected_plan_id=str(mismatch_plan["plan_id"]),
                expectation="mismatch",
            )

        duplicate_trap = copy.deepcopy(mismatch_evidence)
        duplicate_trap["session"]["plan_snapshot"]["traps"].append(copy.deepcopy(trap))
        with self.assertRaisesRegex(HarnessAssertionError, "exactly one"):
            assert_m35_ds160_acceptance(
                duplicate_trap,
                expected_plan_id=str(mismatch_plan["plan_id"]),
                expectation="mismatch",
            )

        plan_and_report_only = copy.deepcopy(mismatch_evidence)
        plan_and_report_only["events"] = []
        with self.assertRaisesRegex(HarnessAssertionError, "observed exactly once"):
            assert_m35_ds160_acceptance(
                plan_and_report_only,
                expected_plan_id=str(mismatch_plan["plan_id"]),
                expectation="mismatch",
            )

        unspoken_receipt = copy.deepcopy(mismatch_evidence)
        unspoken_receipt["turns"][2]["transcript"] = (
            f"{document_value} and {ds160_value} differ. Which university is correct?"
        )
        with self.assertRaisesRegex(HarnessAssertionError, "spoken officer turn"):
            assert_m35_ds160_acceptance(
                unspoken_receipt,
                expected_plan_id=str(mismatch_plan["plan_id"]),
                expectation="mismatch",
            )

        missing_receipt = copy.deepcopy(mismatch_evidence)
        missing_receipt["session"]["plan_snapshot"]["traps"][0]["probe"] = (
            f'The records show "{document_value}" and "{ds160_value}". Which is correct?'
        )
        with self.assertRaisesRegex(HarnessAssertionError, "exact values and receipts"):
            assert_m35_ds160_acceptance(
                missing_receipt,
                expected_plan_id=str(mismatch_plan["plan_id"]),
                expectation="mismatch",
            )


class M35DS160PreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_exposure_loader_scopes_rows_to_persisted_plan_owner_and_version(
        self,
    ) -> None:
        class Connection:
            def __init__(self) -> None:
                self.closed = False
                self.exposure_args: tuple[object, ...] = ()

            async def fetchrow(self, query: str, session_id: str) -> dict[str, object]:
                self.assert_query = query
                self.assert_session_id = session_id
                return {
                    "org_id": "org-rohit",
                    "user_id": "user-rohit",
                    "case_file_id": "case-rohit",
                    "case_file_version": 2,
                    "plan_id": "plan_dddddddddddddddddddddddd",
                    "plan_created_at": "2026-07-22T10:00:01+00:00",
                }

            async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
                self.exposure_query = query
                self.exposure_args = args
                return [
                    {
                        "id": "exposure-rendered-rohit",
                        "case_file_id": "case-rohit",
                        "case_file_version": 2,
                        "field_key": "admission.university",
                        "entity_key": None,
                        "claim_ids": ["claim-doc", "claim-ds160"],
                        "conflict_fingerprint": "a" * 64,
                        "exposed_at": "2026-07-22T10:00:00+00:00",
                    }
                ]

            async def close(self) -> None:
                self.closed = True

        connection = Connection()

        async def connector(url: str) -> Connection:
            self.assertEqual(url, "postgresql://example")
            return connection

        result = await load_m35_conflict_exposure_evidence(
            "postgresql+asyncpg://example",
            "session-rohit",
            connector=connector,
        )

        self.assertEqual(result["m35_exposure_plan_id"], "plan_dddddddddddddddddddddddd")
        self.assertEqual(len(result["conflict_exposures"]), 1)
        self.assertEqual(
            connection.exposure_args,
            ("org-rohit", "user-rohit", "case-rohit", 2),
        )
        self.assertIn("p.created_at", connection.assert_query)
        self.assertIn("case_conflict_exposures", connection.exposure_query)
        self.assertTrue(connection.closed)

    async def test_clean_priya_renders_zero_conflicts_without_recording_exposure(
        self,
    ) -> None:
        calls: list[tuple[str, str, bytes | None]] = []

        def requester(
            method: str,
            url: str,
            body: bytes | None,
            headers: object,
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            del headers, timeout_seconds
            calls.append((method, url, body))
            return 200, json.dumps(
                {
                    "form": {"case_file_id": "case-priya"},
                    "case_version": 2,
                    "conflicts": [],
                }
            ).encode()

        result = await prepare_m35_ds160_case(
            "wss://example.test/ws/browser",
            environment={},
            expectation="clean",
            token_override="fresh-priya-token",
            requester=requester,
        )

        self.assertTrue(result["m35_ds160_preparation_verified"])
        self.assertEqual(result["m35_ds160_rendered_conflict_count"], 0)
        self.assertFalse(result["m35_ds160_render_exposure_recorded"])
        self.assertEqual(
            calls,
            [("GET", "https://example.test/api/ds160/current", None)],
        )

    async def test_rohit_records_exact_rendered_ds160_document_exposure(self) -> None:
        claim_ids = ["claim-i20", "claim-admission", "claim-ds160"]
        fingerprint = "c" * 64
        conflict = {
            "field_key": "admission.university",
            "entity_key": None,
            "claim_ids": claim_ids,
            "conflict_fingerprint": fingerprint,
            "status": "unresolved",
            "claims": [
                {
                    "id": "claim-i20",
                    "field_key": "admission.university",
                    "page": 1,
                    "source": {
                        "kind": "extracted",
                        "document_id": "doc-i20",
                        "context": "i20_school_receipt",
                    },
                },
                {
                    "id": "claim-admission",
                    "field_key": "admission.university",
                    "page": 1,
                    "source": {
                        "kind": "extracted",
                        "document_id": "doc-admission",
                        "context": "admission_letter",
                    },
                },
                {
                    "id": "claim-ds160",
                    "field_key": "admission.university",
                    "page": None,
                    "source": {
                        "kind": "ds160_manual",
                        "document_id": None,
                        "context": "ds160:seed",
                    },
                },
            ],
            "options": [
                {
                    "value": "Cedar Vale University",
                    "currency": None,
                    "claims": [{"id": "claim-i20"}, {"id": "claim-admission"}],
                },
                {
                    "value": "Cedar Valley University",
                    "currency": None,
                    "claims": [{"id": "claim-ds160"}],
                },
            ],
        }
        calls: list[tuple[str, str, bytes | None]] = []

        def requester(
            method: str,
            url: str,
            body: bytes | None,
            headers: object,
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            del headers, timeout_seconds
            calls.append((method, url, body))
            if method == "GET":
                return 200, json.dumps(
                    {
                        "form": {"case_file_id": "case-rohit"},
                        "case_version": 2,
                        "conflicts": [conflict],
                    }
                ).encode()
            return 200, json.dumps(
                {
                    "exposure": {
                        "id": "exposure-rendered-rohit",
                        "case_file_id": "case-rohit",
                        "case_file_version": 2,
                        "field_key": "admission.university",
                        "entity_key": None,
                        "claim_ids": claim_ids,
                        "conflict_fingerprint": fingerprint,
                        "exposed_at": "2026-07-22T10:00:00+00:00",
                    }
                }
            ).encode()

        result = await prepare_m35_ds160_case(
            "wss://example.test/ws/browser?ignored=yes",
            environment={},
            expectation="mismatch",
            token_override="fresh-rohit-token",
            requester=requester,
        )

        self.assertTrue(result["m35_ds160_render_exposure_recorded"])
        self.assertEqual(result["m35_ds160_rendered_conflict_count"], 1)
        self.assertEqual(result["m35_ds160_render_exposure_field_key"], "admission.university")
        self.assertEqual(result["m35_ds160_render_exposure_claim_count"], 3)
        self.assertEqual(
            [call[:2] for call in calls],
            [
                ("GET", "https://example.test/api/ds160/current"),
                (
                    "POST",
                    "https://example.test/api/case-files/current/conflict-exposures",
                ),
            ],
        )
        self.assertEqual(
            json.loads(calls[1][2] or b"{}"),
            {
                "field_key": "admission.university",
                "entity_key": None,
                "claim_ids": claim_ids,
            },
        )

    async def test_rohit_rejects_non_exact_or_non_document_mismatch(self) -> None:
        def requester(
            method: str,
            url: str,
            body: bytes | None,
            headers: object,
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            del method, url, body, headers, timeout_seconds
            return 200, json.dumps(
                {
                    "form": {"case_file_id": "case-rohit"},
                    "case_version": 2,
                    "conflicts": [
                        {
                            "field_key": "admission.university",
                            "entity_key": None,
                            "claim_ids": ["claim-a", "claim-b"],
                            "conflict_fingerprint": "d" * 64,
                            "status": "unresolved",
                            "claims": [
                                {
                                    "id": "claim-a",
                                    "field_key": "admission.university",
                                    "source": {
                                        "kind": "ds160_manual",
                                        "document_id": None,
                                        "context": "ds160:seed",
                                    },
                                },
                                {
                                    "id": "claim-b",
                                    "field_key": "admission.university",
                                    "source": {
                                        "kind": "user_entered",
                                        "document_id": None,
                                        "context": "review",
                                    },
                                },
                            ],
                            "options": [
                                {
                                    "value": "Cedar Valley University",
                                    "currency": None,
                                    "claims": [{"id": "claim-a"}],
                                },
                                {
                                    "value": "Cedar Vale University",
                                    "currency": None,
                                    "claims": [{"id": "claim-b"}],
                                },
                            ],
                        }
                    ],
                }
            ).encode()

        with self.assertRaisesRegex(HarnessAssertionError, "DS-160 and document"):
            await prepare_m35_ds160_case(
                "wss://example.test/ws/browser",
                environment={},
                expectation="mismatch",
                token_override="fresh-rohit-token",
                requester=requester,
            )


class M35DeployedSuiteTests(unittest.IsolatedAsyncioTestCase):
    async def test_rohit_driver_reserves_tail_budget_for_discrepancy_probe(
        self,
    ) -> None:
        class RecordingRunner(HarnessScenarioRunner):
            def __init__(self) -> None:
                self.answer_fixtures: list[str] = []

            async def wait_for_opener(self) -> EventRecord:
                return EventRecord(
                    sequence=0,
                    received_monotonic=0,
                    type="assistant_audio_end",
                    payload={},
                )

            async def _answer_and_wait_for_officer(self, fixture_name: str) -> bool:
                self.answer_fixtures.append(fixture_name)
                return True

        runner = RecordingRunner()

        await runner.case_plan_interview("rohit")

        self.assertEqual(
            len(runner.answer_fixtures),
            1 + _CASE_PLAN_QUESTION_LIMIT + _M35_CASE_PLAN_EXTRA_TURN_LIMIT,
        )
        self.assertEqual(runner.answer_fixtures[:2], ["rohit_refusal_answer.wav"] * 2)

    async def test_m35_e_suite_orchestrates_clean_and_mismatched_ds160_cases(
        self,
    ) -> None:
        plan = build_execution_plan("m35-e")
        self.assertEqual(
            [run.label for run in plan],
            [
                "m35-e-priya-ds160-clean",
                "m35-e-rohit-ds160-mismatch",
            ],
        )
        self.assertEqual(
            [run.m35_ds160_expectation for run in plan],
            ["clean", "mismatch"],
        )
        self.assertTrue(all(run.verify_m35_ds160 for run in plan))
        self.assertEqual([run.case_profile for run in plan], ["priya", "rohit"])

        exposure_id = "exposure-rendered-rohit"
        exposure_fingerprint = "9" * 64
        execution_order: list[str] = []

        async def preparer(
            websocket_url: str,
            environment: object,
            expectation: str,
        ) -> dict[str, object]:
            del environment
            self.assertEqual(websocket_url, "wss://example.test/ws/browser")
            execution_order.append(f"prepare:{expectation}")
            if expectation == "clean":
                return {
                    "m35_ds160_preparation_verified": True,
                    "m35_ds160_rendered_conflict_count": 0,
                    "m35_ds160_render_exposure_recorded": False,
                    "m35_ds160_render_source_contract_verified": True,
                }
            return {
                "m35_ds160_preparation_verified": True,
                "m35_ds160_rendered_conflict_count": 1,
                "m35_ds160_render_exposure_recorded": True,
                "m35_ds160_render_source_contract_verified": True,
                "m35_ds160_render_exposure_id": exposure_id,
                "m35_ds160_render_exposure_case_file_id": "case-rohit",
                "m35_ds160_render_exposure_case_version": 2,
                "m35_ds160_render_exposure_field_key": "admission.university",
                "m35_ds160_render_exposure_claim_count": 3,
                "m35_ds160_render_exposure_fingerprint": exposure_fingerprint,
            }

        async def exposure_loader(database_url: str, session_id: str) -> dict[str, object]:
            self.assertEqual(database_url, "postgresql://redacted")
            self.assertIn(session_id, {"session-clean", "session-mismatch"})
            return {}

        async def runner(args: argparse.Namespace) -> dict[str, object]:
            is_clean = args.case_profile == "priya"
            execution_order.append(f"run:{args.case_profile}")
            plan_id = (
                "plan_cccccccccccccccccccccccc" if is_clean else "plan_dddddddddddddddddddddddd"
            )
            return {
                "session_id": "session-clean" if is_clean else "session-mismatch",
                "plan_id": plan_id,
                "persisted_plan_id": plan_id,
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": args.realism,
                "config_snapshot_realism_level": args.realism,
                "case_file_id": "case-priya" if is_clean else "case-rohit",
                "plan_question_fingerprint": "c" * 64 if is_clean else "d" * 64,
                "plan_question_samples": ["Question one", "Question two"],
                "spoken_question_count": 4,
                "spoken_plan_match_count": 4,
                "spoken_question_fingerprint": "e" * 64 if is_clean else "f" * 64,
                "spoken_question_samples": ["Spoken one", "Spoken two"],
                "plan_question_semantic_tokens": ["academic", "funding"],
                "spoken_question_semantic_tokens": ["academic", "funding"],
                "planner_provider_backed": True,
                "planner_invocation_fingerprints_verified": True,
                "planner_invocation_count": 1,
                "planner_succeeded_invocation_count": 1,
                "planner_invocation_providers": ["gemini"],
                "planner_invocation_models": ["gemini-3.1-pro-preview"],
                "planner_invocation_statuses": ["succeeded"],
                "canonical_transcript_verified": True,
                "overlap_engine_source": "separated_audio_vad",
                "unplanned_overlap_ms": 0,
                "spoken_verdict": "approved",
                "report_canonical_transcript_verified": True,
                "report_ready_latency_ms": 20_000,
                "report_verdict": "approved",
            }

        async def evidence_loader(database_url: str, session_id: str) -> dict[str, object]:
            self.assertEqual(database_url, "postgresql://redacted")
            plan_id = (
                "plan_cccccccccccccccccccccccc"
                if session_id == "session-clean"
                else "plan_dddddddddddddddddddddddd"
            )
            return {
                "session": {
                    "plan_id": plan_id,
                    "plan_snapshot": {"plan_id": plan_id},
                }
            }

        environment = {
            TEST_EMAIL_ENV: "arjun@example.test",
            TEST_PASSWORD_ENV: "arjun-secret",
            FIREBASE_WEB_API_KEY_ENV: "firebase-key",
            "VISAVOICE_PRIYA_TEST_EMAIL": "priya@example.test",
            "VISAVOICE_PRIYA_TEST_PASSWORD": "priya-secret",
            "VISAVOICE_ROHIT_TEST_EMAIL": "rohit@example.test",
            "VISAVOICE_ROHIT_TEST_PASSWORD": "rohit-secret",
            "DATABASE_URL": "postgresql://redacted",
        }
        with (
            patch(
                "tools.deployed_voice_harness.assert_m35_dynamic_plan",
                side_effect=[
                    {"m35_dynamic_plan_verified": True},
                    {
                        "m35_dynamic_plan_verified": True,
                        "m35_trap_gating_verified": True,
                        "m35_trap_exposure_verified": True,
                        "m35_trap_spoken_verified": True,
                    },
                ],
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_ds160_acceptance",
                side_effect=[
                    {
                        "m35_ds160_material_consumed": True,
                        "m35_ds160_clean_zero_probes": True,
                        "m35_ds160_mismatch_grounded": False,
                        "m35_ds160_probe_count": 0,
                    },
                    {
                        "m35_ds160_material_consumed": True,
                        "m35_ds160_clean_zero_probes": False,
                        "m35_ds160_mismatch_grounded": True,
                        "m35_ds160_probe_count": 1,
                        "m35_ds160_trap_ids": ["ds160_admission_university_conflict"],
                        "m35_ds160_probe_spoken_verified": True,
                        "m35_ds160_probe_event_count": 1,
                        "m35_ds160_exposure_verified": True,
                        "m35_ds160_exposure_id": exposure_id,
                        "m35_ds160_exposure_case_file_id": "case-rohit",
                        "m35_ds160_exposure_case_version": 2,
                        "m35_ds160_exposure_field_key": "admission.university",
                        "m35_ds160_exposure_claim_count": 3,
                        "m35_ds160_exposure_fingerprint": exposure_fingerprint,
                        "m35_ds160_exposure_preceded_plan": True,
                    },
                ],
            ),
            tempfile.TemporaryDirectory() as directory,
        ):
            result = await execute_plan(
                plan,
                repeat=1,
                websocket_url="wss://example.test/ws/browser",
                provider="gemini",
                azure_role=None,
                target_seconds=180,
                patience_budget_ms=18_000,
                expected_interruption_reason="patience_budget",
                minimum_glass_attenuation_db=10,
                fixture_dir=Path("/fixtures"),
                capture_dir=Path(directory),
                environment=environment,
                runner=runner,
                evidence_loader=evidence_loader,
                m35_ds160_preparer=preparer,
                m35_exposure_loader=exposure_loader,
            )

        self.assertTrue(result["m35_e_verified"])
        self.assertEqual(result["m35_e_clean_verifications"], 1)
        self.assertEqual(result["m35_e_mismatch_verifications"], 1)
        self.assertEqual(result["m35_e_clean_render_preparations"], 1)
        self.assertEqual(result["m35_e_mismatch_render_preparations"], 1)
        self.assertEqual(result["m35_e_render_exposures_recorded"], 1)
        self.assertEqual(
            execution_order,
            ["prepare:clean", "run:priya", "prepare:mismatch", "run:rohit"],
        )

    async def test_m35_c_suite_orchestrates_pair_followups_trap_and_interruption(
        self,
    ) -> None:
        plan = build_execution_plan("m35-c")
        self.assertEqual(
            [run.label for run in plan],
            [
                "m35-c-priya-neutral",
                "m35-c-priya-strict",
                "m35-c-arjun-conflict",
                "m35-c-contextual-interruption",
            ],
        )
        self.assertTrue(plan[1].require_m35_prior_exclusions)
        self.assertEqual(plan[2].m35_trap_expectation, "armed_conflict")
        self.assertTrue(plan[3].verify_m35_contextual_interruption)

        observed: list[argparse.Namespace] = []
        exposure_loads: list[str] = []

        async def runner(args: argparse.Namespace) -> dict[str, object]:
            observed.append(args)
            index = len(observed)
            payload: dict[str, object] = {
                "session_id": f"session-{index}",
                "plan_id": f"plan_{index:024x}",
                "session_evidence_verified": True,
                "recording_objects_verified": True,
                "persisted_realism_level": args.realism,
                "config_snapshot_realism_level": args.realism,
            }
            if args.scenario == "ramble-interruption":
                payload.update(
                    {
                        "interruption_reason": "patience_budget",
                        "interruption_duration_ms": 11_000,
                    }
                )
                return payload
            payload.update(
                {
                    "persisted_plan_id": payload["plan_id"],
                    "case_file_id": "case-priya" if args.case_profile == "priya" else "case-arjun",
                    "plan_question_fingerprint": f"{index}" * 64,
                    "plan_question_samples": ["Question one", "Question two"],
                    "spoken_question_count": 4,
                    "spoken_plan_match_count": 4,
                    "spoken_question_fingerprint": f"{index + 4}" * 64,
                    "spoken_question_samples": ["Spoken one", "Spoken two"],
                    "plan_question_semantic_tokens": ["academic", "funding"],
                    "spoken_question_semantic_tokens": ["academic", "funding"],
                    "planner_provider_backed": True,
                    "planner_invocation_fingerprints_verified": True,
                    "planner_invocation_count": 1,
                    "planner_succeeded_invocation_count": 1,
                    "planner_invocation_providers": ["gemini"],
                    "planner_invocation_models": ["gemini-3.1-pro-preview"],
                    "planner_invocation_statuses": ["succeeded"],
                }
            )
            if args.verify_canonical_transcript:
                payload.update(
                    {
                        "canonical_transcript_verified": True,
                        "overlap_engine_source": "separated_audio_vad",
                        "unplanned_overlap_ms": 0,
                        "spoken_verdict": "approved",
                    }
                )
            if args.verify_report_canonical:
                payload.update(
                    {
                        "report_canonical_transcript_verified": True,
                        "report_ready_latency_ms": 20_000,
                        "report_verdict": "approved",
                    }
                )
            return payload

        async def evidence_loader(database_url: str, session_id: str) -> dict[str, object]:
            self.assertEqual(database_url, "postgresql://redacted")
            index = int(session_id.rsplit("-", 1)[1])
            return {
                "session": {
                    "plan_id": f"plan_{index:024x}",
                    "plan_snapshot": {"plan_id": f"plan_{index:024x}"},
                }
            }

        async def exposure_loader(database_url: str, session_id: str) -> dict[str, object]:
            self.assertEqual(database_url, "postgresql://redacted")
            exposure_loads.append(session_id)
            return {
                "m35_exposure_plan_id": f"plan_{3:024x}",
                "m35_plan_created_at": "2026-07-22T10:00:01+00:00",
                "conflict_exposures": [],
            }

        environment = {
            TEST_EMAIL_ENV: "arjun@example.test",
            TEST_PASSWORD_ENV: "arjun-secret",
            FIREBASE_WEB_API_KEY_ENV: "firebase-key",
            "VISAVOICE_PRIYA_TEST_EMAIL": "priya@example.test",
            "VISAVOICE_PRIYA_TEST_PASSWORD": "priya-secret",
            "DATABASE_URL": "postgresql://redacted",
        }
        dynamic_results = [
            {
                "m35_dynamic_plan_verified": True,
                "m35_trap_gating_verified": False,
            },
            {
                "m35_dynamic_plan_verified": True,
                "m35_trap_gating_verified": False,
            },
            {
                "m35_dynamic_plan_verified": True,
                "m35_trap_gating_verified": True,
                "m35_trap_exposure_verified": True,
                "m35_trap_exposure_fingerprints": ["a" * 64],
                "m35_trap_exposure_case_versions": [3],
                "m35_trap_exposure_claim_ids": [["claim-extracted", "claim-manual"]],
                "m35_trap_spoken_verified": True,
                "m35_trap_spoken_ids": ["loan_amount_conflict"],
                "m35_trap_spoken_question_fingerprints": ["b" * 64],
                "m35_trap_spoken_officer_turn_sequences": [7],
            },
        ]
        with (
            patch(
                "tools.deployed_voice_harness.assert_m35_dynamic_plan",
                side_effect=dynamic_results,
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_contextual_follow_up",
                return_value={
                    "m35_contextual_follow_up_verified": True,
                    "m35_contextual_follow_up_count": 1,
                },
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_contextual_interruption",
                return_value={"m35_contextual_interruption_verified": True},
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_report_corpus_grounding",
                side_effect=[
                    {
                        "m35_report_corpus_grounding_verified": True,
                        "m35_report_corpus_grounding_count": 1,
                    },
                    {
                        "m35_report_corpus_grounding_verified": True,
                        "m35_report_corpus_grounding_count": 0,
                    },
                ],
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_persona_diversity",
                return_value={"m35_persona_diversity_verified": True},
            ),
            tempfile.TemporaryDirectory() as directory,
        ):
            result = await execute_plan(
                plan,
                repeat=1,
                websocket_url="wss://example.test/ws/browser",
                provider="gemini",
                azure_role=None,
                target_seconds=180,
                patience_budget_ms=18_000,
                expected_interruption_reason="patience_budget",
                minimum_glass_attenuation_db=10,
                fixture_dir=Path("/fixtures"),
                capture_dir=Path(directory),
                environment=environment,
                runner=runner,
                evidence_loader=evidence_loader,
                m35_exposure_loader=exposure_loader,
            )

        self.assertEqual(len(observed), 4)
        self.assertEqual(exposure_loads, ["session-3"])
        self.assertTrue(result["m35_c_verified"])
        self.assertEqual(result["m35_c_contextual_follow_up_verifications"], 2)
        self.assertEqual(result["m35_c_contextual_interruption_verifications"], 1)
        self.assertEqual(result["m35_c_trap_gating_verifications"], 1)
        self.assertEqual(result["m35_c_report_corpus_grounding_count"], 1)
        self.assertTrue(result["m35_c_report_corpus_grounding_observed"])
        armed_run = result["runs"][2]
        self.assertEqual(armed_run["m35_trap_exposure_fingerprints"], ["a" * 64])
        self.assertEqual(armed_run["m35_trap_exposure_case_versions"], [3])
        self.assertEqual(
            armed_run["m35_trap_exposure_claim_ids"],
            [["claim-extracted", "claim-manual"]],
        )
        self.assertEqual(armed_run["m35_trap_spoken_ids"], ["loan_amount_conflict"])

        zero_grounding_dynamic_results = [
            {
                "m35_dynamic_plan_verified": True,
                "m35_trap_gating_verified": False,
            },
            {
                "m35_dynamic_plan_verified": True,
                "m35_trap_gating_verified": False,
            },
            {
                "m35_dynamic_plan_verified": True,
                "m35_trap_gating_verified": True,
                "m35_trap_exposure_verified": True,
                "m35_trap_spoken_verified": True,
            },
        ]
        with (
            patch(
                "tools.deployed_voice_harness.assert_m35_dynamic_plan",
                side_effect=zero_grounding_dynamic_results,
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_contextual_follow_up",
                return_value={"m35_contextual_follow_up_verified": True},
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_contextual_interruption",
                return_value={"m35_contextual_interruption_verified": True},
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_report_corpus_grounding",
                return_value={
                    "m35_report_corpus_grounding_verified": True,
                    "m35_report_corpus_grounding_count": 0,
                },
            ),
            patch(
                "tools.deployed_voice_harness.assert_m35_persona_diversity",
                return_value={"m35_persona_diversity_verified": True},
            ),
            tempfile.TemporaryDirectory() as directory,
        ):
            with self.assertRaisesRegex(AssertionError, "corpus-grounded"):
                await execute_plan(
                    plan,
                    repeat=1,
                    websocket_url="wss://example.test/ws/browser",
                    provider="gemini",
                    azure_role=None,
                    target_seconds=180,
                    patience_budget_ms=18_000,
                    expected_interruption_reason="patience_budget",
                    minimum_glass_attenuation_db=10,
                    fixture_dir=Path("/fixtures"),
                    capture_dir=Path(directory),
                    environment=environment,
                    runner=runner,
                    evidence_loader=evidence_loader,
                    m35_exposure_loader=exposure_loader,
                )


if __name__ == "__main__":
    unittest.main()
