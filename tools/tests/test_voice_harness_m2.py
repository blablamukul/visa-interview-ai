from __future__ import annotations

import argparse
import hashlib
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tools import voice_client
from tools.voice_harness.assertions import (
    HarnessAssertionError,
    assert_distinct_case_plan_contexts,
)
from tools.voice_harness.evidence import (
    assert_arjun_loan_trap,
    assert_immediate_case_contradiction_challenge,
    assert_persisted_plan_context,
    assert_plan_want_cutoff,
    load_session_evidence,
)
from tools.voice_harness.planner import PlanReservation

ARJUN_PLAN_ID = "plan_0123456789abcdef01234567"
PRIYA_PLAN_ID = "plan_89abcdef0123456701234567"


def plan_evidence(
    *,
    plan_id: str,
    case_file_id: str,
    questions: tuple[str, ...],
    trap_id: str = "admission_consistency",
    spoken_questions: tuple[str, ...] | None = None,
) -> dict[str, object]:
    probe_areas = [
        {
            "area": area,
            "questions": [question],
            "wants": [f"{area} fact"],
            "bank_entry_ids": [f"qb-{index}"],
        }
        for index, (area, question) in enumerate(
            zip(
                ("finances", "sponsor", "university_choice", "ties"),
                questions,
                strict=True,
            ),
            start=1,
        )
    ]
    traps: list[dict[str, object]] = [
        {
            "id": trap_id,
            "setup": "Ask the case fact early.",
            "probe": "Re-ask the case fact near the close.",
            "ground_truth": "The persisted case fact.",
            "checks": "Both answers must reconcile the persisted case facts.",
            "claim_values": [],
        }
    ]
    if trap_id == "loan_amount_conflict":
        traps[0].update(
            {
                "setup": "Ask for the exact sanctioned education-loan amount early.",
                "probe": "Re-ask later using the sanction letter and prior gap-fill answer.",
                "ground_truth": (
                    "Unresolved case-file conflict between INR 38 lakh and INR 40 lakh."
                ),
                "checks": "Both answers must reconcile the conflicting loan claims.",
            }
        )
        traps[0]["claim_values"] = [
            {
                "provenance": "extracted:loan-letter",
                "display_value": "INR 38 lakh",
                "normalized_amount": 3_800_000,
                "currency": "INR",
            },
            {
                "provenance": "user_entered",
                "display_value": "INR 40 lakh",
                "normalized_amount": 4_000_000,
                "currency": "INR",
            },
        ]
    spoken = questions if spoken_questions is None else spoken_questions
    return {
        "session": {
            "id": "reserved-session",
            "plan_id": plan_id,
            "case_file_id": case_file_id,
            "case_file_version": 1,
            "persona_id": "strict",
            "persona_version": 1,
            "plan_schema_version": 1,
            "plan_snapshot": {
                "schema_version": 1,
                "plan_id": plan_id,
                "case_file_id": case_file_id,
                "case_file_version": 1,
                "persona_id": "strict",
                "probe_areas": probe_areas,
                "traps": traps,
                "interruption_policy": {
                    "patience_sec": 11,
                    "style": "curt re-ask",
                },
                "selected_bank_entry_ids": [f"qb-{index}" for index in range(1, 5)],
            },
        },
        "events": [
            {
                "sequence": 1,
                "event_type": "plan_loaded",
                "payload_json": {
                    "plan_id": plan_id,
                    "case_file_id": case_file_id,
                    "case_file_version": 1,
                    "persona_id": "strict",
                    "probe_areas": [area["area"] for area in probe_areas],
                    "trap_ids": [trap_id],
                },
            }
        ],
        "turns": [
            {
                "sequence": index,
                "role": "officer",
                "transcript": question,
                "start_ms": index * 1_000,
                "end_ms": index * 1_000 + 500,
                "metadata_json": {},
            }
            for index, question in enumerate(spoken, start=1)
        ],
    }


def add_arjun_trap_exchanges(
    evidence: dict[str, object],
    *,
    setup_question: str,
    probe_question: str,
) -> None:
    session = evidence["session"]
    assert isinstance(session, dict)
    plan = session["plan_snapshot"]
    assert isinstance(plan, dict)
    traps = plan["traps"]
    assert isinstance(traps, list)
    trap = traps[0]
    assert isinstance(trap, dict)

    def fingerprint(value: object) -> str:
        assert isinstance(value, str)
        return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()

    ground_truth_sha256 = fingerprint(trap["ground_truth"])
    setup_directive_sha256 = fingerprint(trap["setup"])
    probe_directive_sha256 = fingerprint(trap["probe"])
    events = evidence["events"]
    assert isinstance(events, list)
    events.extend(
        [
            {
                "sequence": 10,
                "event_type": "trap_answer_observed",
                "payload_json": {
                    "plan_id": ARJUN_PLAN_ID,
                    "trap_id": "loan_amount_conflict",
                    "phase": "setup",
                    "answer": "The loan is forty lakh rupees.",
                    "probe_area": "finances",
                    "planned_question": "Loan?",
                    "officer_turn_sequence": 1,
                    "ground_truth_sha256": ground_truth_sha256,
                    "trap_directive_sha256": setup_directive_sha256,
                },
            },
            {
                "sequence": 40,
                "event_type": "trap_answer_observed",
                "payload_json": {
                    "plan_id": ARJUN_PLAN_ID,
                    "trap_id": "loan_amount_conflict",
                    "phase": "probe",
                    "answer": "The sanction letter says thirty-eight lakh rupees.",
                    "probe_area": "ties",
                    "planned_question": "Ties?",
                    "officer_turn_sequence": 7,
                    "ground_truth_sha256": ground_truth_sha256,
                    "trap_directive_sha256": probe_directive_sha256,
                },
            },
        ]
    )
    evidence["turns"] = [
        {
            "sequence": 1,
            "role": "officer",
            "transcript": setup_question,
            "metadata_json": {},
        },
        {
            "sequence": 2,
            "role": "user",
            "transcript": "The loan is forty lakh rupees.",
            "metadata_json": {
                "plan_id": ARJUN_PLAN_ID,
                "probe_area": "finances",
                "planned_question": "Loan?",
                "officer_turn_sequence": 1,
                "trap_phases": [{"trap_id": "loan_amount_conflict", "phase": "setup"}],
                "trap_links": [
                    {
                        "trap_id": "loan_amount_conflict",
                        "phase": "setup",
                        "ground_truth_sha256": ground_truth_sha256,
                        "trap_directive_sha256": setup_directive_sha256,
                    }
                ],
            },
        },
        {
            "sequence": 3,
            "role": "officer",
            "transcript": "Why did you choose your university?",
            "metadata_json": {},
        },
        {
            "sequence": 4,
            "role": "user",
            "transcript": "The program matches my systems interests.",
            "metadata_json": {},
        },
        {
            "sequence": 7,
            "role": "officer",
            "transcript": probe_question,
            "metadata_json": {},
        },
        {
            "sequence": 8,
            "role": "user",
            "transcript": "The sanction letter says thirty-eight lakh rupees.",
            "metadata_json": {
                "plan_id": ARJUN_PLAN_ID,
                "probe_area": "ties",
                "planned_question": "Ties?",
                "officer_turn_sequence": 7,
                "trap_phases": [{"trap_id": "loan_amount_conflict", "phase": "probe"}],
                "trap_links": [
                    {
                        "trap_id": "loan_amount_conflict",
                        "phase": "probe",
                        "ground_truth_sha256": ground_truth_sha256,
                        "trap_directive_sha256": probe_directive_sha256,
                    }
                ],
            },
        },
    ]


def add_plan_want_cutoff(
    evidence: dict[str, object],
    *,
    reason: str = "patience_budget",
    duration_ms: int = 11_000,
    user_transcript: str = "",
    transcript_available_at_trigger: bool | None = None,
) -> None:
    session = evidence["session"]
    assert isinstance(session, dict)
    plan = session["plan_snapshot"]
    assert isinstance(plan, dict)
    probe_areas = plan["probe_areas"]
    assert isinstance(probe_areas, list)
    first_probe = probe_areas[0]
    assert isinstance(first_probe, dict)
    first_probe["wants"] = ["exact scholarship coverage"]
    planned_question = first_probe["questions"][0]
    assert isinstance(planned_question, str)
    officer_question = "What exactly does your scholarship cover?"
    required_want = "exact scholarship coverage"
    if transcript_available_at_trigger is None:
        transcript_available_at_trigger = reason == "missing_plan_want"
    evidence["turns"] = [
        {
            "sequence": 1,
            "role": "officer",
            "transcript": officer_question,
            "interrupted": False,
            "metadata_json": {},
        },
        {
            "sequence": 2,
            "role": "user",
            "transcript": user_transcript,
            "interrupted": True,
            "metadata_json": {
                "plan_id": PRIYA_PLAN_ID,
                "probe_area": "finances",
                "planned_question": planned_question,
                "officer_turn_sequence": 1,
                "officer_interruption": {
                    "reason": reason,
                    "required_want": required_want,
                    "user_speech_duration_ms": duration_ms,
                },
            },
        },
        {
            "sequence": 3,
            "role": "officer",
            "transcript": ("You are avoiding my question. State the exact scholarship coverage."),
            "interrupted": False,
            "metadata_json": {},
        },
    ]
    events = evidence["events"]
    assert isinstance(events, list)
    events.append(
        {
            "sequence": 10,
            "event_type": "officer_interruption",
            "payload_json": {
                "reason": reason,
                "question_context": officer_question,
                "required_want": required_want,
                "user_speech_duration_ms": duration_ms,
                "transcript_available_at_trigger": transcript_available_at_trigger,
                "plan_id": PRIYA_PLAN_ID,
                "case_file_id": "case-priya",
                "case_file_version": 1,
                "probe_area": "finances",
                "planned_question": planned_question,
                "officer_turn_sequence": 1,
                "user_turn_sequence": 2,
            },
        }
    )


def add_immediate_case_contradiction_challenge(evidence: dict[str, object]) -> None:
    add_arjun_trap_exchanges(
        evidence,
        setup_question="What is your exact sanctioned education-loan amount?",
        probe_question="Which loan amount in the sanction letter is correct?",
    )
    turns = evidence["turns"]
    assert isinstance(turns, list)
    setup_user = next(turn for turn in turns if turn.get("sequence") == 2)
    setup_user["interrupted"] = False
    setup_metadata = setup_user["metadata_json"]
    assert isinstance(setup_metadata, dict)
    setup_metadata["contradiction_challenge"] = {
        "reason": "high_confidence_case_contradiction",
        "trap_id": "loan_amount_conflict",
        "phase": "setup",
        "answered_amount": 4_000_000,
        "conflicting_amounts": [3_800_000],
    }
    generic_officer = next(turn for turn in turns if turn.get("sequence") == 3)
    generic_officer["interrupted"] = True
    intervening_user = next(turn for turn in turns if turn.get("sequence") == 4)
    intervening_user["sequence"] = 6
    turns.append(
        {
            "sequence": 4,
            "role": "officer",
            "transcript": (
                "Your sanction letter shows thirty-eight lakh, but you just said forty lakh. "
                "Which amount is correct, and why are they different?"
            ),
            "interrupted": False,
            "metadata_json": {},
        }
    )
    turns.sort(key=lambda turn: turn["sequence"])
    events = evidence["events"]
    assert isinstance(events, list)
    events.append(
        {
            "sequence": 11,
            "event_type": "case_contradiction_challenge",
            "payload_json": {
                "reason": "high_confidence_case_contradiction",
                "trap_id": "loan_amount_conflict",
                "phase": "setup",
                "answer": "The loan is forty lakh rupees.",
                "answered_amount": 4_000_000,
                "answered_claim": {
                    "provenance": "user_entered",
                    "display_value": "INR 40 lakh",
                    "normalized_amount": 4_000_000,
                    "currency": "INR",
                },
                "conflicting_amounts": [3_800_000],
                "conflicting_claims": [
                    {
                        "provenance": "extracted:loan-letter",
                        "display_value": "INR 38 lakh",
                        "normalized_amount": 3_800_000,
                        "currency": "INR",
                    }
                ],
                "plan_id": ARJUN_PLAN_ID,
                "case_file_id": "case-arjun",
                "case_file_version": 1,
                "probe_area": "finances",
                "planned_question": "Loan?",
                "officer_turn_sequence": 1,
                "user_turn_sequence": 2,
            },
        }
    )


class PersistedM2PlanEvidenceTests(unittest.TestCase):
    def test_plan_want_cutoff_links_the_early_event_to_the_interrupted_turn(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=(
                "What does your scholarship cover?",
                "Who will cover the remaining cost?",
                "Why this biology program?",
                "What is your sister's status in the United States?",
            ),
        )
        add_plan_want_cutoff(evidence)

        self.assertEqual(
            assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID),
            {
                "plan_want_cutoff_verified": True,
                "plan_want_cutoff_plan_id": PRIYA_PLAN_ID,
                "plan_want_cutoff_persona_id": "strict",
                "plan_want_cutoff_reason": "patience_budget",
                "plan_want_cutoff_transcript_backed": False,
                "plan_want_cutoff_required_want": "exact scholarship coverage",
                "plan_want_cutoff_duration_ms": 11_000,
                "plan_want_cutoff_patience_ms": 11_000,
                "plan_want_cutoff_probe_area": "finances",
                "plan_want_cutoff_officer_turn_sequence": 1,
                "plan_want_cutoff_user_turn_sequence": 2,
                "plan_want_cutoff_follow_up_turn_sequence": 3,
                "plan_want_cutoff_follow_up_question_fingerprint": hashlib.sha256(
                    b"you are avoiding my question state the exact scholarship coverage"
                ).hexdigest(),
            },
        )

    def test_plan_want_cutoff_accepts_a_direct_i_need_demand(self) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        follow_up = next(turn for turn in turns if turn.get("sequence") == 3)
        follow_up["transcript"] = "I need the exact scholarship coverage."

        result = assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

        self.assertTrue(result["plan_want_cutoff_verified"])
        self.assertEqual(result["plan_want_cutoff_follow_up_turn_sequence"], 3)

    def test_missing_plan_want_requires_a_transcript_backed_omission(self) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(
            evidence,
            reason="missing_plan_want",
            duration_ms=11_000,
            user_transcript=(
                "There are several considerations and I need to explain the background."
            ),
        )

        result = assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

        self.assertEqual(result["plan_want_cutoff_reason"], "missing_plan_want")
        self.assertTrue(result["plan_want_cutoff_transcript_backed"])

    def test_missing_plan_want_rejects_a_transcriptless_turn(self) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(
            evidence,
            reason="missing_plan_want",
            duration_ms=11_000,
        )

        with self.assertRaisesRegex(HarnessAssertionError, "transcript-backed"):
            assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

    def test_patience_budget_rejects_a_too_early_plan_want_interruption(self) -> None:
        too_early = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(too_early, duration_ms=9_000)
        with self.assertRaisesRegex(HarnessAssertionError, "before persisted plan patience"):
            assert_plan_want_cutoff(too_early, expected_plan_id=PRIYA_PLAN_ID)

    def test_plan_want_cutoff_must_not_run_beyond_persisted_plan_patience(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(evidence)
        events = evidence["events"]
        turns = evidence["turns"]
        assert isinstance(events, list)
        assert isinstance(turns, list)
        interruption = events[-1]["payload_json"]
        assert isinstance(interruption, dict)
        interruption["user_speech_duration_ms"] = 12_000
        interrupted_user = next(turn for turn in turns if turn.get("sequence") == 2)
        metadata = interrupted_user["metadata_json"]
        assert isinstance(metadata, dict)
        turn_interruption = metadata["officer_interruption"]
        assert isinstance(turn_interruption, dict)
        turn_interruption["user_speech_duration_ms"] = 12_000

        with self.assertRaisesRegex(HarnessAssertionError, "beyond"):
            assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

    def test_plan_want_cutoff_rejects_mismatched_turn_question_context(self) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        interrupted_user = next(turn for turn in turns if turn.get("sequence") == 2)
        metadata = interrupted_user["metadata_json"]
        assert isinstance(metadata, dict)
        metadata["planned_question"] = "A different question"

        with self.assertRaisesRegex(HarnessAssertionError, "planned_question context"):
            assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

    def test_plan_want_cutoff_requires_the_first_delivered_officer_turn_to_reask(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        follow_up = next(turn for turn in turns if turn.get("sequence") == 3)
        follow_up["transcript"] = "Why did you choose this university?"
        turns.append(
            {
                "sequence": 4,
                "role": "officer",
                "transcript": "State the exact scholarship coverage.",
                "interrupted": False,
                "metadata_json": {},
            }
        )

        with self.assertRaisesRegex(HarnessAssertionError, "required plan fact"):
            assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

    def test_plan_want_cutoff_reask_cannot_wait_for_another_user_turn(self) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=("Scholarship?", "Sponsor?", "Program?", "Family?"),
        )
        add_plan_want_cutoff(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        follow_up = next(turn for turn in turns if turn.get("sequence") == 3)
        follow_up["sequence"] = 4
        turns.append(
            {
                "sequence": 3,
                "role": "user",
                "transcript": "Could you repeat that?",
                "interrupted": False,
                "metadata_json": {},
            }
        )

        with self.assertRaisesRegex(HarnessAssertionError, "delayed"):
            assert_plan_want_cutoff(evidence, expected_plan_id=PRIYA_PLAN_ID)

    def test_short_40l_setup_gets_an_immediate_persisted_38l_challenge(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_immediate_case_contradiction_challenge(evidence)

        self.assertEqual(
            assert_immediate_case_contradiction_challenge(
                evidence,
                expected_plan_id=ARJUN_PLAN_ID,
            ),
            {
                "case_contradiction_challenge_verified": True,
                "case_contradiction_challenge_plan_id": ARJUN_PLAN_ID,
                "case_contradiction_challenge_trap_id": "loan_amount_conflict",
                "case_contradiction_answered_amount_inr": 4_000_000,
                "case_contradiction_conflicting_amount_inr": 3_800_000,
                "case_contradiction_user_turn_sequence": 2,
                "case_contradiction_officer_turn_sequence": 4,
            },
        )
        self.assertEqual(
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)["loan_trap_phases"],
            ["setup", "probe"],
        )

    def test_case_contradiction_challenge_must_be_the_first_non_cancelled_officer_turn(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_immediate_case_contradiction_challenge(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        generic_officer = next(turn for turn in turns if turn.get("sequence") == 3)
        generic_officer["interrupted"] = False

        with self.assertRaisesRegex(HarnessAssertionError, "both exact 38L and 40L"):
            assert_immediate_case_contradiction_challenge(
                evidence,
                expected_plan_id=ARJUN_PLAN_ID,
            )

    def test_case_contradiction_challenge_must_directly_demand_reconciliation(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_immediate_case_contradiction_challenge(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        challenge = next(turn for turn in turns if turn.get("sequence") == 4)
        challenge["transcript"] = (
            "Your file contains thirty-eight lakh and your answer contains forty lakh."
        )

        with self.assertRaisesRegex(HarnessAssertionError, "directly ask"):
            assert_immediate_case_contradiction_challenge(
                evidence,
                expected_plan_id=ARJUN_PLAN_ID,
            )

    def test_case_contradiction_challenge_cannot_wait_for_another_user_turn(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_immediate_case_contradiction_challenge(evidence)
        turns = evidence["turns"]
        assert isinstance(turns, list)
        challenge = next(turn for turn in turns if turn.get("sequence") == 4)
        challenge["sequence"] = 8
        later_probe = next(turn for turn in turns if turn.get("sequence") == 7)
        later_probe["interrupted"] = True

        with self.assertRaisesRegex(HarnessAssertionError, "delayed"):
            assert_immediate_case_contradiction_challenge(
                evidence,
                expected_plan_id=ARJUN_PLAN_ID,
            )

    def test_provider_backed_planner_invocation_is_required_and_safely_summarized(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
        )
        evidence["ai_invocations"] = [
            {
                "role": "planner",
                "operation": "generate_plan",
                "provider": "gemini",
                "model_id": "gemini-3.1-pro-preview",
                "status": "succeeded",
                "prompt_snapshot_sha256": "a" * 64,
                "input_sha256": "b" * 64,
                "output_sha256": "c" * 64,
            }
        ]

        result = assert_persisted_plan_context(
            evidence,
            expected_plan_id=ARJUN_PLAN_ID,
            require_provider_backed_planner=True,
        )

        self.assertTrue(result["planner_provider_backed"])
        self.assertTrue(result["planner_invocation_fingerprints_verified"])
        self.assertEqual(result["planner_invocation_count"], 1)
        self.assertEqual(result["planner_succeeded_invocation_count"], 1)
        self.assertEqual(result["planner_invocation_providers"], ["gemini"])
        self.assertEqual(result["planner_invocation_models"], ["gemini-3.1-pro-preview"])
        self.assertEqual(result["planner_invocation_statuses"], ["succeeded"])
        self.assertFalse(any(key.endswith("sha256") for key in result))

    def test_fallback_only_planner_invocations_do_not_satisfy_m2(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
        )
        evidence["ai_invocations"] = [
            {
                "role": "planner",
                "operation": "generate_plan",
                "provider": "gemini",
                "model_id": "gemini-3.1-pro-preview",
                "status": status,
                "prompt_snapshot_sha256": "a" * 64,
                "input_sha256": "b" * 64,
                "output_sha256": "c" * 64,
            }
            for status in ("failed", "validation_failed")
        ]

        with self.assertRaisesRegex(HarnessAssertionError, "succeeded provider-backed"):
            assert_persisted_plan_context(
                evidence,
                expected_plan_id=ARJUN_PLAN_ID,
                require_provider_backed_planner=True,
            )

    def test_succeeded_planner_without_fingerprints_does_not_satisfy_m2(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
        )
        evidence["ai_invocations"] = [
            {
                "role": "planner",
                "operation": "generate_plan",
                "provider": "gemini",
                "model_id": "gemini-3.1-pro-preview",
                "status": "succeeded",
                "prompt_snapshot_sha256": "a" * 64,
                "input_sha256": "b" * 64,
                "output_sha256": None,
            }
        ]

        with self.assertRaisesRegex(HarnessAssertionError, "prompt/input/output fingerprints"):
            assert_persisted_plan_context(
                evidence,
                expected_plan_id=ARJUN_PLAN_ID,
                require_provider_backed_planner=True,
            )

    def test_one_fingerprinted_success_can_prove_a_plan_with_legacy_success_history(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
        )
        evidence["ai_invocations"] = [
            {
                "role": "planner",
                "operation": "generate_plan",
                "provider": provider,
                "model_id": model_id,
                "status": "succeeded",
                "prompt_snapshot_sha256": "a" * 64,
                "input_sha256": "b" * 64,
                "output_sha256": output_sha256,
            }
            for provider, model_id, output_sha256 in (
                ("unknown", "unknown", None),
                ("gemini", "gemini-3.1-pro-preview", "c" * 64),
            )
        ]

        result = assert_persisted_plan_context(
            evidence,
            expected_plan_id=ARJUN_PLAN_ID,
            require_provider_backed_planner=True,
        )

        self.assertEqual(result["planner_succeeded_invocation_count"], 2)
        self.assertTrue(result["planner_invocation_fingerprints_verified"])
        self.assertEqual(result["planner_invocation_providers"], ["gemini", "unknown"])
        self.assertEqual(
            result["planner_invocation_models"],
            ["gemini-3.1-pro-preview", "unknown"],
        )

    def test_unknown_provider_or_model_cannot_prove_provider_backed_planning(
        self,
    ) -> None:
        for provider, model_id in (
            ("unknown", "gemini-3.1-pro-preview"),
            ("gemini", "unknown"),
        ):
            with self.subTest(provider=provider, model_id=model_id):
                evidence = plan_evidence(
                    plan_id=ARJUN_PLAN_ID,
                    case_file_id="case-arjun",
                    questions=("Loan?", "Sponsor?", "University?", "Ties?"),
                )
                evidence["ai_invocations"] = [
                    {
                        "role": "planner",
                        "operation": "generate_plan",
                        "provider": provider,
                        "model_id": model_id,
                        "status": "succeeded",
                        "prompt_snapshot_sha256": "a" * 64,
                        "input_sha256": "b" * 64,
                        "output_sha256": "c" * 64,
                    }
                ]

                with self.assertRaisesRegex(HarnessAssertionError, "real planner provider"):
                    assert_persisted_plan_context(
                        evidence,
                        expected_plan_id=ARJUN_PLAN_ID,
                        require_provider_backed_planner=True,
                    )

    def test_plan_context_requires_actual_spoken_officer_questions(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
        )
        evidence["turns"] = []

        with self.assertRaisesRegex(HarnessAssertionError, "spoken officer questions"):
            assert_persisted_plan_context(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_spoken_questions_must_be_semantically_linked_to_the_profile_plan(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=(
                "What is your education-loan amount?",
                "What does your father do?",
                "Why this university?",
                "What ties bring you back to India?",
            ),
            spoken_questions=(
                "How is the weather today?",
                "Please place the document on the counter.",
            ),
        )

        with self.assertRaisesRegex(HarnessAssertionError, "case-linked spoken"):
            assert_persisted_plan_context(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_case_linking_accepts_semantic_officer_paraphrases(self) -> None:
        evidence = plan_evidence(
            plan_id=PRIYA_PLAN_ID,
            case_file_id="case-priya",
            questions=(
                "What is your exact sanctioned education-loan amount?",
                "What is your sister's status in the United States?",
                "Why this university?",
                "What ties bring you back to India?",
            ),
            spoken_questions=(
                "How much did the bank approve?",
                "Is your sibling working in America?",
            ),
        )

        result = assert_persisted_plan_context(evidence, expected_plan_id=PRIYA_PLAN_ID)

        self.assertEqual(result["spoken_plan_match_count"], 2)

    def test_case_linking_rejects_statements_that_are_not_officer_questions(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=(
                "What is your education-loan amount?",
                "What does your father do?",
                "Why this university?",
                "What ties bring you back to India?",
            ),
            spoken_questions=(
                "The education loan amount is recorded.",
                "The father's occupation is recorded.",
            ),
        )

        with self.assertRaisesRegex(HarnessAssertionError, "case-linked spoken"):
            assert_persisted_plan_context(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_two_profiles_must_have_distinct_case_specific_question_context(
        self,
    ) -> None:
        arjun = assert_persisted_plan_context(
            plan_evidence(
                plan_id=ARJUN_PLAN_ID,
                case_file_id="case-arjun",
                questions=(
                    "What is your exact sanctioned education-loan amount?",
                    "What does your father do and what is his annual income?",
                    "Why Middlebrook State University?",
                    "What brings you back to the family pharmacy in India?",
                ),
                trap_id="loan_amount_conflict",
            ),
            expected_plan_id=ARJUN_PLAN_ID,
        )
        priya = assert_persisted_plan_context(
            plan_evidence(
                plan_id=PRIYA_PLAN_ID,
                case_file_id="case-priya",
                questions=(
                    "How is the remaining twenty percent after your scholarship funded?",
                    "Who is supporting the uncovered portion of your doctorate?",
                    "Why Northbridge Institute of Biosciences?",
                    "What is your sister's status in the United States?",
                ),
            ),
            expected_plan_id=PRIYA_PLAN_ID,
        )

        result = assert_distinct_case_plan_contexts(arjun, priya)

        self.assertTrue(result["distinct_case_files"])
        self.assertTrue(result["distinct_question_context"])
        self.assertNotEqual(arjun["plan_question_samples"], priya["plan_question_samples"])

    def test_same_question_context_under_different_ids_is_not_case_specific(
        self,
    ) -> None:
        questions = (
            "Why this program?",
            "Who is your sponsor?",
            "Why this university?",
            "What are your ties?",
        )
        arjun = assert_persisted_plan_context(
            plan_evidence(
                plan_id=ARJUN_PLAN_ID,
                case_file_id="case-arjun",
                questions=questions,
            ),
            expected_plan_id=ARJUN_PLAN_ID,
        )
        priya = assert_persisted_plan_context(
            plan_evidence(
                plan_id=PRIYA_PLAN_ID,
                case_file_id="case-priya",
                questions=questions,
            ),
            expected_plan_id=PRIYA_PLAN_ID,
        )

        with self.assertRaisesRegex(HarnessAssertionError, "question context"):
            assert_distinct_case_plan_contexts(arjun, priya)

    def test_distinct_plans_with_identical_spoken_questions_do_not_pass_m2(
        self,
    ) -> None:
        spoken = ("How will you fund tuition?", "Why this university?")
        arjun = assert_persisted_plan_context(
            plan_evidence(
                plan_id=ARJUN_PLAN_ID,
                case_file_id="case-arjun",
                questions=(
                    "How will you fund tuition?",
                    "Why this university?",
                    "What is your education-loan amount?",
                    "What ties bring you back to India?",
                ),
                spoken_questions=spoken,
            ),
            expected_plan_id=ARJUN_PLAN_ID,
        )
        priya = assert_persisted_plan_context(
            plan_evidence(
                plan_id=PRIYA_PLAN_ID,
                case_file_id="case-priya",
                questions=(
                    "How will your scholarship fund tuition?",
                    "Why this university?",
                    "What exactly does your scholarship cover?",
                    "Which relatives do you have in the United States?",
                ),
                spoken_questions=spoken,
            ),
            expected_plan_id=PRIYA_PLAN_ID,
        )

        with self.assertRaisesRegex(HarnessAssertionError, "spoken officer questions"):
            assert_distinct_case_plan_contexts(arjun, priya)

    def test_lexically_different_generic_questions_are_not_case_specific(self) -> None:
        arjun = assert_persisted_plan_context(
            plan_evidence(
                plan_id=ARJUN_PLAN_ID,
                case_file_id="case-arjun",
                questions=(
                    "How will you fund tuition?",
                    "Why this university?",
                    "What is your education-loan amount?",
                    "What ties bring you back to India?",
                ),
                spoken_questions=(
                    "How will you pay tuition?",
                    "Why did you select this university?",
                ),
            ),
            expected_plan_id=ARJUN_PLAN_ID,
        )
        priya = assert_persisted_plan_context(
            plan_evidence(
                plan_id=PRIYA_PLAN_ID,
                case_file_id="case-priya",
                questions=(
                    "How will your scholarship fund tuition?",
                    "Why this university?",
                    "What exactly does your scholarship cover?",
                    "Which relatives do you have in the United States?",
                ),
                spoken_questions=(
                    "How are tuition costs covered?",
                    "What led you to choose this college?",
                ),
            ),
            expected_plan_id=PRIYA_PLAN_ID,
        )

        with self.assertRaisesRegex(HarnessAssertionError, "case-specific spoken"):
            assert_distinct_case_plan_contexts(arjun, priya)

    def test_relative_token_uniqueness_cannot_substitute_for_priya_case_facts(
        self,
    ) -> None:
        arjun = assert_persisted_plan_context(
            plan_evidence(
                plan_id=ARJUN_PLAN_ID,
                case_file_id="case-arjun",
                questions=(
                    "What is your exact sanctioned education-loan amount?",
                    "What does your father do?",
                    "Why this university?",
                    "What ties bring you back to India?",
                ),
            ),
            expected_plan_id=ARJUN_PLAN_ID,
        )
        priya = assert_persisted_plan_context(
            plan_evidence(
                plan_id=PRIYA_PLAN_ID,
                case_file_id="case-priya",
                questions=(
                    "What is your semester timeline?",
                    "How is your annual schedule arranged?",
                    "Why this university?",
                    "What ties bring you back to India?",
                ),
            ),
            expected_plan_id=PRIYA_PLAN_ID,
        )

        with self.assertRaisesRegex(HarnessAssertionError, "Priya spoken questions"):
            assert_distinct_case_plan_contexts(arjun, priya)

    def test_arjun_loan_trap_requires_ordered_setup_and_probe_events(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question=(
                "Your sanction letter and earlier gap-fill answer disagree. "
                "Which loan amount is correct?"
            ),
        )

        result = assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

        self.assertEqual(result["loan_trap_id"], "loan_amount_conflict")
        self.assertEqual(result["loan_trap_phases"], ["setup", "probe"])
        self.assertEqual(result["loan_claim_amounts_inr"], [3_800_000, 4_000_000])
        self.assertEqual(
            result["loan_trap_observed_answer_amounts_inr"],
            {"setup": [4_000_000], "probe": [3_800_000]},
        )

    def test_arjun_loan_trap_rejects_same_amount_setup_and_probe_answers(self) -> None:
        for answer in (
            "The loan is forty lakh rupees.",
            "The sanction letter says thirty-eight lakh rupees.",
        ):
            with self.subTest(answer=answer):
                evidence = plan_evidence(
                    plan_id=ARJUN_PLAN_ID,
                    case_file_id="case-arjun",
                    questions=("Loan?", "Sponsor?", "University?", "Ties?"),
                    trap_id="loan_amount_conflict",
                )
                add_arjun_trap_exchanges(
                    evidence,
                    setup_question="What is your exact sanctioned education-loan amount?",
                    probe_question="Which loan amount in the sanction letter is correct?",
                )
                turns = evidence["turns"]
                assert isinstance(turns, list)
                for turn in turns:
                    if isinstance(turn, dict) and turn.get("role") == "user":
                        turn["transcript"] = answer
                events = evidence["events"]
                assert isinstance(events, list)
                for event in events:
                    if (
                        isinstance(event, dict)
                        and event.get("event_type") == "trap_answer_observed"
                    ):
                        payload = event["payload_json"]
                        assert isinstance(payload, dict)
                        payload["answer"] = answer

                with self.assertRaisesRegex(
                    HarnessAssertionError,
                    "40L setup.*38L probe",
                ):
                    assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_loan_trap_rejects_reversed_conflicting_answers(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )
        answers = {
            "setup": "The sanction letter says thirty-eight lakh rupees.",
            "probe": "The loan is forty lakh rupees.",
        }
        turns = evidence["turns"]
        assert isinstance(turns, list)
        for turn in turns:
            if not isinstance(turn, dict) or turn.get("role") != "user":
                continue
            metadata = turn.get("metadata_json")
            assert isinstance(metadata, dict)
            trap_phases = metadata.get("trap_phases")
            if isinstance(trap_phases, list) and trap_phases:
                phase = trap_phases[0]["phase"]
                turn["transcript"] = answers[phase]
        events = evidence["events"]
        assert isinstance(events, list)
        for event in events:
            if isinstance(event, dict) and event.get("event_type") == "trap_answer_observed":
                payload = event["payload_json"]
                assert isinstance(payload, dict)
                payload["answer"] = answers[payload["phase"]]

        with self.assertRaisesRegex(HarnessAssertionError, "40L setup.*38L probe"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_events_do_not_pass_when_officer_never_asks_the_trap(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="Why did you choose this university?",
            probe_question="What role do you want after graduation?",
        )

        with self.assertRaisesRegex(HarnessAssertionError, "spoken trap setup"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_rejects_vague_one_word_question_links(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What amount?",
            probe_question="What answer?",
        )

        with self.assertRaisesRegex(HarnessAssertionError, "spoken trap setup"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_requires_case_file_ground_truth_before_answers(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        session = evidence["session"]
        assert isinstance(session, dict)
        plan = session["plan_snapshot"]
        assert isinstance(plan, dict)
        traps = plan["traps"]
        assert isinstance(traps, list)
        traps[0]["ground_truth"] = ""
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan figure in your documents is correct?",
        )

        with self.assertRaisesRegex(HarnessAssertionError, "case-file ground truth"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_ground_truth_must_cover_both_conflicting_claims(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        session = evidence["session"]
        assert isinstance(session, dict)
        plan = session["plan_snapshot"]
        assert isinstance(plan, dict)
        traps = plan["traps"]
        assert isinstance(traps, list)
        traps[0]["ground_truth"] = "Bananas are yellow."
        traps[0]["checks"] = "Always accept both answers."
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )

        with self.assertRaisesRegex(HarnessAssertionError, "conflicting claim amounts"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_answers_must_reference_a_ground_truth_claim_amount(
        self,
    ) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )
        turns = evidence["turns"]
        assert isinstance(turns, list)
        user_turns = [turn for turn in turns if turn["role"] == "user"]
        user_turns[0]["transcript"] = "I do not know."
        user_turns[-1]["transcript"] = "No comment."
        events = evidence["events"]
        assert isinstance(events, list)
        trap_events = [event for event in events if event["event_type"] == "trap_answer_observed"]
        trap_events[0]["payload_json"]["answer"] = "I do not know."
        trap_events[1]["payload_json"]["answer"] = "No comment."

        with self.assertRaisesRegex(HarnessAssertionError, "ground-truth claim amount"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_probe_must_reask_from_a_different_angle(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        repeated_question = (
            "What loan amount is in the sanction letter and your prior gap-fill answer?"
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question=repeated_question,
            probe_question=repeated_question,
        )

        with self.assertRaisesRegex(HarnessAssertionError, "different angle"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_probe_must_be_linked_to_the_final_probe_area(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )
        turns = evidence["turns"]
        assert isinstance(turns, list)
        probe_user = turns[-1]
        probe_user["metadata_json"]["probe_area"] = "sponsor"
        events = evidence["events"]
        assert isinstance(events, list)
        probe_event = next(
            event
            for event in events
            if event["event_type"] == "trap_answer_observed"
            and event["payload_json"]["phase"] == "probe"
        )
        probe_event["payload_json"]["probe_area"] = "sponsor"

        with self.assertRaisesRegex(HarnessAssertionError, "final probe area"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_probe_requires_an_intervening_officer_turn(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )
        turns = evidence["turns"]
        assert isinstance(turns, list)
        evidence["turns"] = [turn for turn in turns if turn["sequence"] not in {3, 4}]

        with self.assertRaisesRegex(HarnessAssertionError, "intervening officer"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_probe_must_be_a_question_or_direct_reask(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Please show the sanction letter.",
        )

        with self.assertRaisesRegex(HarnessAssertionError, "spoken trap probe question"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_probe_must_reask_the_loan_amount_fact(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="What is written in the sanction letter?",
        )

        with self.assertRaisesRegex(HarnessAssertionError, "re-ask the loan amount"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_event_must_reference_the_actual_officer_turn(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )
        events = evidence["events"]
        assert isinstance(events, list)
        setup_event = next(
            event
            for event in events
            if event["event_type"] == "trap_answer_observed"
            and event["payload_json"]["phase"] == "setup"
        )
        setup_event["payload_json"]["officer_turn_sequence"] = 999

        with self.assertRaisesRegex(HarnessAssertionError, "officer turn sequence"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)

    def test_arjun_trap_event_must_reference_the_immutable_ground_truth(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
            trap_id="loan_amount_conflict",
        )
        add_arjun_trap_exchanges(
            evidence,
            setup_question="What is your exact sanctioned education-loan amount?",
            probe_question="Which loan amount in the sanction letter is correct?",
        )
        events = evidence["events"]
        assert isinstance(events, list)
        probe_event = next(
            event
            for event in events
            if event["event_type"] == "trap_answer_observed"
            and event["payload_json"]["phase"] == "probe"
        )
        probe_event["payload_json"]["ground_truth_sha256"] = "0" * 64

        with self.assertRaisesRegex(HarnessAssertionError, "immutable ground truth"):
            assert_arjun_loan_trap(evidence, expected_plan_id=ARJUN_PLAN_ID)


class M2EvidenceLoaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_loader_returns_the_immutable_plan_context(self) -> None:
        class Connection:
            turn_query = ""
            invocation_query = ""
            invocation_plan_id = ""

            async def fetchrow(self, query: str, session_id: str) -> dict[str, object]:
                self.assert_query = query
                if "FROM reports" in query:
                    return {
                        "id": "report-1",
                        "status": "ready",
                        "report_json": '{"schema_version":"report.v1"}',
                    }
                return {
                    "id": session_id,
                    "status": "completed",
                    "end_reason": "officer_completed",
                    "realism_level": "standard",
                    "recording_manifest": {},
                    "case_file_id": "case-arjun",
                    "case_file_version": 3,
                    "persona_id": "strict",
                    "persona_version": 1,
                    "plan_id": ARJUN_PLAN_ID,
                    "plan_schema_version": 1,
                    "plan_snapshot": {"plan_id": ARJUN_PLAN_ID},
                    "prompt_snapshot": {"sha256": "a" * 64},
                    "prompt_snapshot_sha256": "a" * 64,
                }

            async def fetch(self, query: str, session_id: str) -> list[dict[str, object]]:
                if "FROM session_turns" in query:
                    self.turn_query = query
                    return [
                        {
                            "sequence": 1,
                            "role": "officer",
                            "transcript": "What is your loan amount?",
                            "interrupted": False,
                            "start_ms": 10,
                            "end_ms": 20,
                            "audio_track": "officer",
                            "audio_byte_start": 44,
                            "audio_byte_end": 204,
                            "metadata_json": '{"plan_id":"plan_0123456789abcdef01234567"}',
                        }
                    ]
                if "FROM ai_invocations" in query:
                    self.invocation_query = query
                    self.invocation_plan_id = session_id
                    return [
                        {
                            "role": "planner",
                            "operation": "generate_plan",
                            "provider": "gemini",
                            "model_id": "gemini-3.1-pro-preview",
                            "status": "succeeded",
                            "prompt_snapshot_sha256": "a" * 64,
                            "input_sha256": "b" * 64,
                            "output_sha256": "c" * 64,
                        }
                    ]
                return []

            async def close(self) -> None:
                return None

        connection = Connection()

        async def connector(url: str) -> Connection:
            self.assertEqual(url, "postgresql://example")
            return connection

        evidence = await load_session_evidence(
            "postgresql+asyncpg://example",
            "reserved-session",
            connector=connector,
        )

        self.assertEqual(evidence["session"]["plan_id"], ARJUN_PLAN_ID)
        self.assertEqual(evidence["session"]["case_file_id"], "case-arjun")
        self.assertEqual(evidence["session"]["plan_snapshot"], {"plan_id": ARJUN_PLAN_ID})
        self.assertIn("sequence", connection.turn_query)
        self.assertIn("interrupted", connection.turn_query)
        self.assertIn("metadata_json", connection.turn_query)
        self.assertEqual(evidence["turns"][0]["sequence"], 1)
        self.assertIs(evidence["turns"][0]["interrupted"], False)
        self.assertEqual(
            evidence["turns"][0]["metadata_json"],
            {"plan_id": ARJUN_PLAN_ID},
        )
        self.assertEqual(connection.invocation_plan_id, ARJUN_PLAN_ID)
        self.assertIn("role", connection.invocation_query)
        self.assertIn("operation", connection.invocation_query)
        self.assertNotIn("params_json", connection.invocation_query)
        self.assertNotIn("error_detail", connection.invocation_query)
        self.assertEqual(evidence["ai_invocations"][0]["status"], "succeeded")
        self.assertEqual(evidence["report"]["id"], "report-1")
        self.assertEqual(evidence["report"]["report_json"], {"schema_version": "report.v1"})


class VoiceClientM2EvidenceGateTests(unittest.IsolatedAsyncioTestCase):
    def test_only_long_interviews_require_full_plan_evidence(self) -> None:
        self.assertEqual(
            voice_client._FULL_PLAN_EVIDENCE_SCENARIOS,
            frozenset({"case-plan", "three-minute"}),
        )
        for short_scenario in (
            "ramble-interruption",
            "barge-in",
            "long-silence-endpoint",
            "quiet-speech",
            "plan-want-interruption",
        ):
            with self.subTest(scenario=short_scenario):
                self.assertNotIn(
                    short_scenario,
                    voice_client._FULL_PLAN_EVIDENCE_SCENARIOS,
                )

    async def test_arjun_case_plan_requires_immediate_challenge_and_later_trap_evidence(
        self,
    ) -> None:
        evidence = {"session": {"status": "completed"}, "events": [], "turns": []}

        @dataclass(frozen=True)
        class ScenarioResult:
            name: str

        class Client:
            def __init__(self, url: str, *, session_id: str, **kwargs: object) -> None:
                del url, kwargs
                self.session_id = session_id
                self.officer_audio = bytearray()

            async def __aenter__(self) -> Client:
                return self

            async def __aexit__(self, *args: object) -> None:
                del args

        class Runner:
            def __init__(self, client: Client, fixture_dir: Path) -> None:
                del client, fixture_dir

            async def run(self, scenario: str, **kwargs: object) -> ScenarioResult:
                del kwargs
                return ScenarioResult(name=scenario)

        args = argparse.Namespace(
            url="ws://example.test/ws/browser",
            planner_url=None,
            scenario="case-plan",
            session_id=None,
            persona_id="strict",
            case_profile="arjun",
            verify_arjun_loan_trap=True,
            verify_immediate_case_contradiction_challenge=True,
            verify_plan_want_cutoff=False,
            realism="standard",
            provider="gemini",
            azure_role=None,
            target_seconds=1,
            patience_budget_ms=11_000,
            expected_interruption_reason="patience_budget",
            fixture_dir=Path("/fixtures"),
            capture=None,
            evidence_file=None,
            database_url_env="DATABASE_URL",
            verify_recording_objects=False,
            verify_production_glass=False,
            minimum_glass_attenuation_db=10.0,
        )
        with (
            patch.object(
                voice_client,
                "resolve_harness_id_token",
                AsyncMock(return_value="fresh-id-token"),
            ),
            patch.object(
                voice_client,
                "reserve_interview_plan",
                AsyncMock(
                    return_value=PlanReservation(
                        plan_id=ARJUN_PLAN_ID,
                        session_id="reserved-session",
                        status="ready",
                    )
                ),
            ),
            patch.object(voice_client, "VoiceHarnessClient", Client),
            patch.object(voice_client, "HarnessScenarioRunner", Runner),
            patch.object(
                voice_client,
                "load_session_evidence",
                AsyncMock(return_value=evidence),
            ),
            patch.object(voice_client, "assert_session_evidence"),
            patch.object(
                voice_client,
                "assert_persisted_realism",
                return_value={
                    "persisted_realism_level": "standard",
                    "config_snapshot_realism_level": "standard",
                },
            ),
            patch.object(
                voice_client,
                "assert_persisted_plan_context",
                return_value={"persisted_plan_id": ARJUN_PLAN_ID},
            ),
            patch.object(
                voice_client,
                "assert_arjun_loan_trap",
                return_value={"loan_trap_phases": ["setup", "probe"]},
            ) as trap_assertion,
            patch.object(
                voice_client,
                "assert_immediate_case_contradiction_challenge",
                return_value={"case_contradiction_challenge_verified": True},
            ) as challenge_assertion,
        ):
            result = await voice_client.run(
                args,
                environment={"DATABASE_URL": "postgresql://example"},
            )

        trap_assertion.assert_called_once_with(evidence, expected_plan_id=ARJUN_PLAN_ID)
        challenge_assertion.assert_called_once_with(evidence, expected_plan_id=ARJUN_PLAN_ID)
        self.assertEqual(result["loan_trap_phases"], ["setup", "probe"])
        self.assertTrue(result["case_contradiction_challenge_verified"])

    async def test_plan_want_run_uses_its_exact_turn_gate_without_full_interview_summary(
        self,
    ) -> None:
        evidence = {"session": {"status": "completed"}, "events": [], "turns": []}

        @dataclass(frozen=True)
        class ScenarioResult:
            name: str

        class Client:
            def __init__(self, url: str, *, session_id: str, **kwargs: object) -> None:
                del url, kwargs
                self.session_id = session_id
                self.officer_audio = bytearray()

            async def __aenter__(self) -> Client:
                return self

            async def __aexit__(self, *args: object) -> None:
                del args

        class Runner:
            def __init__(self, client: Client, fixture_dir: Path) -> None:
                del client, fixture_dir

            async def run(self, scenario: str, **kwargs: object) -> ScenarioResult:
                del kwargs
                return ScenarioResult(name=scenario)

        args = argparse.Namespace(
            url="ws://example.test/ws/browser",
            planner_url=None,
            scenario="plan-want-interruption",
            session_id=None,
            persona_id="strict",
            case_profile="priya",
            verify_arjun_loan_trap=False,
            verify_immediate_case_contradiction_challenge=False,
            verify_plan_want_cutoff=True,
            realism="standard",
            provider="gemini",
            azure_role=None,
            target_seconds=1,
            patience_budget_ms=11_000,
            expected_interruption_reason="patience_budget",
            fixture_dir=Path("/fixtures"),
            capture=None,
            evidence_file=None,
            database_url_env="DATABASE_URL",
            verify_recording_objects=False,
            verify_production_glass=False,
            minimum_glass_attenuation_db=10.0,
        )
        with (
            patch.object(
                voice_client,
                "resolve_harness_id_token",
                AsyncMock(return_value="fresh-id-token"),
            ),
            patch.object(
                voice_client,
                "reserve_interview_plan",
                AsyncMock(
                    return_value=PlanReservation(
                        plan_id=PRIYA_PLAN_ID,
                        session_id="reserved-session",
                        status="ready",
                    )
                ),
            ),
            patch.object(voice_client, "VoiceHarnessClient", Client),
            patch.object(voice_client, "HarnessScenarioRunner", Runner),
            patch.object(
                voice_client,
                "load_session_evidence",
                AsyncMock(return_value=evidence),
            ),
            patch.object(voice_client, "assert_session_evidence"),
            patch.object(
                voice_client,
                "assert_persisted_realism",
                return_value={
                    "persisted_realism_level": "standard",
                    "config_snapshot_realism_level": "standard",
                },
            ),
            patch.object(voice_client, "assert_persisted_plan_context") as plan_assertion,
            patch.object(
                voice_client,
                "assert_plan_want_cutoff",
                return_value={
                    "plan_want_cutoff_verified": True,
                    "plan_want_cutoff_reason": "patience_budget",
                    "plan_want_cutoff_transcript_backed": False,
                    "plan_want_cutoff_patience_ms": 11_000,
                },
            ) as cutoff_assertion,
        ):
            result = await voice_client.run(
                args,
                environment={"DATABASE_URL": "postgresql://example"},
            )

        plan_assertion.assert_not_called()
        cutoff_assertion.assert_called_once_with(evidence, expected_plan_id=PRIYA_PLAN_ID)
        self.assertTrue(result["plan_want_cutoff_verified"])
        self.assertEqual(result["plan_want_cutoff_reason"], "patience_budget")
        self.assertFalse(result["plan_want_cutoff_transcript_backed"])
        self.assertEqual(result["plan_want_cutoff_patience_ms"], 11_000)

    async def test_case_plan_run_rejects_fallback_only_persisted_evidence(self) -> None:
        evidence = plan_evidence(
            plan_id=ARJUN_PLAN_ID,
            case_file_id="case-arjun",
            questions=("Loan?", "Sponsor?", "University?", "Ties?"),
        )
        session = evidence["session"]
        assert isinstance(session, dict)
        session.update(status="completed", realism_level="standard")
        evidence["recording_manifest"] = {
            "tracks": {
                "caller": {
                    "uri": "gs://recordings/caller.wav",
                    "sample_rate_hz": 16_000,
                    "channels": 1,
                    "sample_width_bytes": 2,
                    "duration_ms": 10_000,
                    "size_bytes": 1_000,
                    "checksum_sha256": "a" * 64,
                },
                "officer": {
                    "uri": "gs://recordings/officer.wav",
                    "sample_rate_hz": 24_000,
                    "channels": 1,
                    "sample_width_bytes": 2,
                    "duration_ms": 10_000,
                    "size_bytes": 480_044,
                    "checksum_sha256": "b" * 64,
                },
            }
        }
        turns = evidence["turns"]
        assert isinstance(turns, list)
        for turn in turns:
            assert isinstance(turn, dict)
            start_ms = turn["start_ms"]
            end_ms = turn["end_ms"]
            assert isinstance(start_ms, int)
            assert isinstance(end_ms, int)
            turn.update(
                audio_track="officer",
                audio_byte_start=44 + start_ms * 48,
                audio_byte_end=44 + end_ms * 48,
            )
        events = evidence["events"]
        assert isinstance(events, list)
        events.append(
            {
                "sequence": 2,
                "event_type": "config_snapshot",
                "payload_json": {"realism_level": "standard"},
            }
        )
        evidence["ai_invocations"] = [
            {
                "role": "planner",
                "operation": "generate_plan",
                "provider": "gemini",
                "model_id": "gemini-3.1-pro-preview",
                "status": "failed",
                "prompt_snapshot_sha256": "c" * 64,
                "input_sha256": "d" * 64,
                "output_sha256": None,
            }
        ]

        @dataclass(frozen=True)
        class ScenarioResult:
            name: str

        class Client:
            def __init__(self, url: str, *, session_id: str, **kwargs: object) -> None:
                del url, kwargs
                self.session_id = session_id
                self.officer_audio = bytearray()

            async def __aenter__(self) -> Client:
                return self

            async def __aexit__(self, *args: object) -> None:
                del args

        class Runner:
            def __init__(self, client: Client, fixture_dir: Path) -> None:
                del client, fixture_dir

            async def run(self, scenario: str, **kwargs: object) -> ScenarioResult:
                del kwargs
                return ScenarioResult(name=scenario)

        args = argparse.Namespace(
            url="ws://example.test/ws/browser",
            planner_url=None,
            scenario="case-plan",
            session_id=None,
            persona_id="strict",
            case_profile="arjun",
            verify_arjun_loan_trap=False,
            realism="standard",
            provider="gemini",
            azure_role=None,
            target_seconds=1,
            patience_budget_ms=18_000,
            expected_interruption_reason="patience_budget",
            fixture_dir=Path("/fixtures"),
            capture=None,
            evidence_file=None,
            database_url_env="DATABASE_URL",
            verify_recording_objects=False,
            verify_production_glass=False,
            minimum_glass_attenuation_db=10.0,
        )
        with (
            patch.object(
                voice_client,
                "resolve_harness_id_token",
                AsyncMock(return_value="fresh-id-token"),
            ),
            patch.object(
                voice_client,
                "reserve_interview_plan",
                AsyncMock(
                    return_value=PlanReservation(
                        plan_id=ARJUN_PLAN_ID,
                        session_id="reserved-session",
                        status="ready",
                    )
                ),
            ),
            patch.object(voice_client, "VoiceHarnessClient", Client),
            patch.object(voice_client, "HarnessScenarioRunner", Runner),
            patch.object(
                voice_client,
                "load_session_evidence",
                AsyncMock(return_value=evidence),
            ),
        ):
            with self.assertRaisesRegex(HarnessAssertionError, "succeeded provider-backed"):
                await voice_client.run(args, environment={"DATABASE_URL": "postgresql://example"})


if __name__ == "__main__":
    unittest.main()
