from __future__ import annotations

from backend.app.realtime.interruption import (
    CaseClaim,
    CaseContradictionEngine,
    InterruptionPolicy,
    OfficerInterruptionEngine,
)

LOAN_CLAIMS = (
    CaseClaim("extracted:loan-letter", "INR 38 lakh", 3_800_000, "INR"),
    CaseClaim("user_entered", "INR 40 lakh", 4_000_000, "INR"),
)


def test_neutral_persona_interrupts_once_at_patience_budget() -> None:
    engine = OfficerInterruptionEngine(InterruptionPolicy.neutral())
    engine.begin_turn(question_context="Why this university?")

    assert engine.evaluate(active_speech_ms=17_999, transcript="I chose it because") is None
    decision = engine.evaluate(active_speech_ms=18_000, transcript="I chose it because")

    assert decision is not None
    assert decision.reason == "patience_budget"
    assert decision.question_context == "Why this university?"
    assert decision.user_speech_duration_ms == 18_000
    assert "Interrupt now" in decision.instruction
    assert engine.evaluate(active_speech_ms=22_000, transcript="continued tail") is None


def test_missing_numeric_want_is_classified_at_the_patience_budget() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=18_000,
            want_grace_ms=9_000,
            style="curt re-ask",
        )
    )
    engine.begin_turn(
        question_context="How much is your education loan?",
        required_want="exact loan amount",
    )

    assert (
        engine.evaluate(
            active_speech_ms=9_000,
            transcript="My family discussed the loan and supports my education.",
        )
        is None
    )
    decision = engine.evaluate(
        active_speech_ms=18_000,
        transcript="My family discussed the loan and supports my education.",
    )

    assert decision is not None
    assert decision.reason == "missing_plan_want"
    assert decision.required_want == "exact loan amount"
    assert "exact loan amount" in decision.instruction
    assert decision.answer_excerpt == ("My family discussed the loan and supports my education.")
    payload = decision.event_payload()
    assert payload["answer_excerpt"] == decision.answer_excerpt
    assert len(str(payload["answer_excerpt_sha256"])) == 64
    assert payload["previous_question"] == "How much is your education loan?"
    assert payload["verbatim_reask_forbidden"] is True
    assert "Applicant words: My family discussed the loan" in decision.instruction


def test_required_want_never_shortens_the_advertised_persona_patience() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=6_000,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="How much is your education loan?",
        required_want="exact loan amount",
    )

    assert (
        engine.evaluate(
            active_speech_ms=10_999,
            transcript="My family arranged the funding after several discussions.",
        )
        is None
    )
    decision = engine.evaluate(
        active_speech_ms=11_000,
        transcript="My family arranged the funding after several discussions.",
    )

    assert decision is not None
    assert decision.user_speech_duration_ms == 11_000
    assert decision.reason == "missing_plan_want"


def test_transcriptless_required_want_waits_for_advertised_persona_patience() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=6_000,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="How much is your education loan?",
        required_want="exact loan amount",
    )

    assert engine.evaluate(active_speech_ms=10_999, transcript="") is None
    decision = engine.evaluate(active_speech_ms=11_000, transcript="")

    assert decision is not None
    assert decision.reason == "patience_budget"


def test_numeric_want_satisfaction_defers_to_normal_patience() -> None:
    engine = OfficerInterruptionEngine(InterruptionPolicy.neutral())
    engine.begin_turn(
        question_context="How much is your education loan?",
        required_want="exact loan amount",
    )

    assert (
        engine.evaluate(
            active_speech_ms=10_000,
            transcript="The sanctioned education loan is thirty-eight lakh rupees.",
        )
        is None
    )


def test_plan_want_normalization_accepts_a_correct_scholarship_coverage_paraphrase() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=7_000,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="What exactly does your scholarship cover?",
        required_want="exact scholarship coverage",
    )

    assert (
        engine.evaluate(
            active_speech_ms=7_000,
            transcript="My scholarship covers all tuition and laboratory fees.",
        )
        is None
    )


def test_transcriptless_plan_want_waits_for_full_patience_budget() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=2_500,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="How much is your education loan?",
        required_want="exact loan amount",
    )

    assert engine.evaluate(active_speech_ms=5_999, transcript="") is None
    assert engine.evaluate(active_speech_ms=10_999, transcript="") is None
    decision = engine.evaluate(active_speech_ms=11_000, transcript="")

    assert decision is not None
    assert decision.reason == "patience_budget"


def test_required_want_without_live_transcription_uses_patience_reason() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=7_000,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="What exactly does your scholarship cover?",
        required_want="exact scholarship coverage",
    )

    assert engine.evaluate(active_speech_ms=6_999, transcript="") is None
    assert engine.evaluate(active_speech_ms=10_999, transcript="") is None
    decision = engine.evaluate(active_speech_ms=11_000, transcript="")

    assert decision is not None
    assert decision.reason == "patience_budget"
    assert decision.required_want == "exact scholarship coverage"
    assert decision.user_speech_duration_ms == 11_000
    assert "obtains: exact scholarship coverage" in decision.instruction
    assert "Acknowledge that the applicant was still answering" in decision.instruction
    assert "Do not repeat the previous question verbatim" in decision.instruction


def test_transcriptless_plan_want_does_not_reserve_hidden_patience_headroom() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=6_500,
            want_grace_ms=6_500,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="Who will repay the loan?",
        required_want="who repays",
    )

    assert engine.evaluate(active_speech_ms=5_499, transcript="") is None
    assert engine.evaluate(active_speech_ms=6_499, transcript="") is None
    decision = engine.evaluate(active_speech_ms=6_500, transcript="")

    assert decision is not None
    assert decision.reason == "patience_budget"


def test_any_structured_plan_want_honors_the_same_patience_floor() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=7_000,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(
        question_context="What will you do after graduation?",
        required_want="Clear, non-memorized explanation of return intent",
    )

    assert engine.evaluate(active_speech_ms=6_999, transcript="") is None
    assert engine.evaluate(active_speech_ms=10_999, transcript="") is None
    decision = engine.evaluate(active_speech_ms=11_000, transcript="")

    assert decision is not None
    assert decision.reason == "patience_budget"


def test_trap_answer_uses_the_same_patience_floor_with_or_without_transcript() -> None:
    policy = InterruptionPolicy(
        patience_ms=11_000,
        want_grace_ms=7_000,
        style="terse direct re-ask",
    )
    engine = OfficerInterruptionEngine(policy)
    engine.begin_turn(
        question_context="What is the exact sanctioned loan amount?",
        required_want="exact loan amount",
        allow_transcriptless_want=False,
    )

    assert engine.evaluate(active_speech_ms=7_000, transcript="") is None
    decision = engine.evaluate(active_speech_ms=11_000, transcript="")
    assert decision is not None
    assert decision.reason == "patience_budget"

    transcript_backed = OfficerInterruptionEngine(policy)
    transcript_backed.begin_turn(
        question_context="What is the exact sanctioned loan amount?",
        required_want="exact loan amount",
        allow_transcriptless_want=False,
    )
    assert (
        transcript_backed.evaluate(
            active_speech_ms=7_000,
            transcript="My family discussed the loan and supports my education.",
        )
        is None
    )
    decision = transcript_backed.evaluate(
        active_speech_ms=11_000,
        transcript="My family discussed the loan and supports my education.",
    )
    assert decision is not None
    assert decision.reason == "missing_plan_want"


def test_no_required_want_without_transcription_waits_for_persona_patience() -> None:
    engine = OfficerInterruptionEngine(
        InterruptionPolicy(
            patience_ms=11_000,
            want_grace_ms=7_000,
            style="terse direct re-ask",
        )
    )
    engine.begin_turn(question_context="Why did you choose this university?")

    assert engine.evaluate(active_speech_ms=10_999, transcript="") is None
    decision = engine.evaluate(active_speech_ms=11_000, transcript="")

    assert decision is not None
    assert decision.reason == "patience_budget"
    assert decision.required_want is None


def test_reset_rearms_engine_for_next_question() -> None:
    engine = OfficerInterruptionEngine(InterruptionPolicy.strict())
    engine.begin_turn(question_context="First question")
    assert engine.evaluate(active_speech_ms=10_000, transcript="long answer") is not None

    engine.begin_turn(question_context="Second question")
    assert engine.evaluate(active_speech_ms=2_000, transcript="short answer") is None


def test_short_exact_case_claim_triggers_a_numeric_contradiction_challenge() -> None:
    decision = CaseContradictionEngine().evaluate_completed_answer(
        transcript="My education loan is forty lakh rupees.",
        trap_id="loan_amount_conflict",
        phase="setup",
        claim_values=LOAN_CLAIMS,
    )

    assert decision is not None
    assert decision.answered_claim.normalized_amount == 4_000_000
    assert [claim.normalized_amount for claim in decision.conflicting_claims] == [3_800_000]
    assert "INR 38 lakh" in decision.instruction
    assert "INR 40 lakh" in decision.instruction


def test_negated_or_uncertain_amount_is_not_treated_as_an_affirmative_case_claim() -> None:
    engine = CaseContradictionEngine()

    for transcript in (
        "It is not forty lakh; I do not know the exact amount.",
        "I am unsure, but maybe it was forty lakh rupees.",
        "I cannot recall whether the loan was forty lakh.",
    ):
        assert (
            engine.evaluate_completed_answer(
                transcript=transcript,
                trap_id="loan_amount_conflict",
                phase="setup",
                claim_values=LOAN_CLAIMS,
            )
            is None
        )


def test_reconciled_or_unrelated_answers_do_not_receive_generic_wrong_answer_scoring() -> None:
    engine = CaseContradictionEngine()

    assert (
        engine.evaluate_completed_answer(
            transcript=(
                "The letter says thirty-eight lakh and my form says forty lakh, so I need "
                "to reconcile them."
            ),
            trap_id="loan_amount_conflict",
            phase="setup",
            claim_values=LOAN_CLAIMS,
        )
        is None
    )
    assert (
        engine.evaluate_completed_answer(
            transcript="I chose the program for its distributed systems curriculum.",
            trap_id="loan_amount_conflict",
            phase="setup",
            claim_values=LOAN_CLAIMS,
        )
        is None
    )
