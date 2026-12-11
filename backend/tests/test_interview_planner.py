from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    ClaimSource,
    SourceKind,
    conflict_exposure_claim_ids,
    conflict_exposure_fingerprint,
)
from backend.app.models import AIInvocation
from backend.app.models import InterviewPlan as InterviewPlanRow
from backend.app.planner import (
    InterviewPlan,
    InterviewPlanner,
    MatchedCorpusHeuristic,
    PlannerPersistenceRecord,
    PlannerRequest,
    RuntimePlanTracker,
    SessionHistorySummary,
    StructuredOutputPlannerProvider,
    assemble_officer_prompt,
    build_case_context,
    derive_archetypes,
    eligible_questions,
    load_f1_question_bank,
    measure_plan_diversity,
    normalize_amount,
    plan_questions,
    questions_are_near_duplicates,
)
from backend.app.planner.persistence import stable_sha256
from backend.app.planner.provider import (
    PlannerProviderResult,
    _gemini_content_payload,
    _gemini_generation_options,
    _gemini_response_schema,
    _gemini_token_counts,
)
from backend.app.planner.repository import SqlAlchemyPlanRepository
from backend.app.planner.security_stub import REQUIRED_SECURITY_KINDS, security_kind
from backend.app.planner.service import (
    _opening_candidates,
    _provider_plan_schema,
    _safe_error_detail,
)

_FAKE_GOOGLE_API_KEY = "AIza" + ("A" * 35)
_FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0LXVzZXIifQ.fake-signature-value"
_FAKE_OPENAI_API_KEY = "sk-proj-" + ("B" * 32)
_FAKE_OAUTH_TOKEN = "ya29." + ("C" * 32)


def test_gemini_planner_usage_includes_thinking_tokens() -> None:
    usage = SimpleNamespace(
        prompt_token_count=100,
        candidates_token_count=20,
        thoughts_token_count=35,
    )

    assert _gemini_token_counts(usage) == (100, 55)


def test_gemini_planner_generation_options_support_bounded_thinking() -> None:
    assert _gemini_generation_options(
        {
            "temperature": 0.2,
            "max_output_tokens": 4096,
            "thinking_level": "low",
        }
    ) == {
        "temperature": 0.2,
        "max_output_tokens": 4096,
        "thinking_config": {"thinking_level": "LOW"},
    }


def test_gemini_planner_schema_uses_supported_reachable_subset() -> None:
    schema = _gemini_response_schema(_provider_plan_schema())
    rendered = json.dumps(schema, sort_keys=True)

    assert set(schema["$defs"]) == {
        "FollowUpBranch",
        "InterruptionPolicy",
        "ProbeArea",
    }
    for unsupported in (
        "additionalProperties",
        "const",
        "default",
        "maxLength",
        "minLength",
        "pattern",
    ):
        assert f'"{unsupported}"' not in rendered
    assert schema["properties"]["schema_version"]["enum"] == [1]
    assert '"$ref": "#/$defs/ProbeArea"' in rendered


def test_gemini_planner_content_does_not_duplicate_the_response_schema() -> None:
    payload = {"response_schema": {"type": "object"}, "case_context": {"visa": "F1"}}

    assert _gemini_content_payload(payload) == {"case_context": {"visa": "F1"}}


def test_question_similarity_detects_light_rephrasing_without_conflating_topics() -> None:
    assert questions_are_near_duplicates(
        "How will you pay for your studies?",
        "How do you plan to pay for your studies?",
    )
    assert not questions_are_near_duplicates(
        "How will you pay for your studies?",
        "Why did you choose this university?",
    )


def _arjun_request() -> PlannerRequest:
    documented = CaseClaim.new(
        field_key="finances.education_loan",
        value="3800000",
        currency="INR",
        entity_key="bank-of-ashwapur",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-loan",
            extraction_run_id="extract-loan",
        ),
        confidence=0.98,
    )
    self_reported = CaseClaim.new(
        field_key="finances.education_loan",
        value="4000000",
        currency="INR",
        entity_key="bank-of-ashwapur",
        source=ClaimSource(kind=SourceKind.USER_ENTERED, context="gap_fill"),
        confidence=1,
    )
    conflict = CaseConflict(
        field_key="finances.education_loan",
        entity_key="bank-of-ashwapur",
        status="unresolved",
        claims=(documented, self_reported),
    )
    fingerprint = conflict_exposure_fingerprint(
        field_key=conflict.field_key,
        entity_key=conflict.entity_key,
        claim_ids=conflict_exposure_claim_ids(conflict),
    )
    return PlannerRequest(
        case_file_id="case-arjun",
        case_file_version=2,
        visa_type="F1",
        persona_id="neutral_officer",
        persona_prompt_fragment="Professional, efficient, probing.",
        patience_sec=18,
        interruption_style="curt re-ask",
        case_data={
            "identity": {"full_name": "Arjun Mehta"},
            "admission": {
                "university": "Middlebrook State University",
                "program": "Master of Science in Computer Science",
                "degree_level": "masters",
                "ranking_tier": "regional_mid",
                "program_start": "2026-08-24",
                "other_applications": [{"institution": "Purdue University", "outcome": "rejected"}],
            },
            "academics": {"gap_years": 1, "backlogs_count": 0},
            "finances": {
                "first_year_cost": {"amount": 46_000, "currency": "USD"},
                "education_loan": {"cosigner": "father"},
                "primary_sponsor": {
                    "name": "Dinesh Mehta",
                    "relationship": "father",
                    "annual_income": {"amount": 1_400_000, "currency": "INR"},
                },
            },
            "ties": {
                "family_in_india": "Parents and grandmother in Indore",
                "post_study_plan": "Return to India for health-tech engineering.",
            },
            "history": {"prior_us_refusals": []},
        },
        conflicts=(conflict,),
        exposed_conflict_fingerprints=(fingerprint,),
        question_bank=load_f1_question_bank(),
    )


def _ds160_request() -> PlannerRequest:
    passport = CaseClaim.new(
        field_key="identity.date_of_birth",
        value="1998-02-14",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-passport",
            extraction_run_id="extract-passport",
            context="passport_biographical_page",
        ),
        confidence=0.99,
        page=1,
        verbatim="Date of birth: 14 FEB 1998",
    )
    ds160 = CaseClaim.new(
        field_key="identity.date_of_birth",
        value="1998-04-12",
        source=ClaimSource(
            kind=SourceKind.DS160_EXTRACTED,
            document_id="doc-ds160",
            extraction_run_id="extract-ds160",
            context="ds160:confirmation_document",
        ),
        confidence=1.0,
        page=2,
        verbatim="DS-160 Date of Birth: 12 APR 1998",
    )
    conflict = CaseConflict(
        field_key="identity.date_of_birth",
        entity_key=None,
        status="unresolved",
        claims=(passport, ds160),
    )
    fingerprint = conflict_exposure_fingerprint(
        field_key=conflict.field_key,
        entity_key=conflict.entity_key,
        claim_ids=conflict_exposure_claim_ids(conflict),
    )
    return replace(
        _arjun_request(),
        case_file_id="case-ds160-mismatch",
        case_data={
            **dict(_arjun_request().case_data),
            "identity": {
                "full_name": "Arjun Mehta",
                "date_of_birth": "1998-02-14",
            },
            "ds160": {
                "personal": {"date_of_birth": "1998-04-12"},
                "schema_version": "ds160.v1",
            },
        },
        conflicts=(conflict,),
        exposed_conflict_fingerprints=(fingerprint,),
    )


def _provider_payload(plan: InterviewPlan) -> dict[str, object]:
    payload = plan.model_dump(mode="json")
    payload.pop("traps")
    payload.pop("closing_behavior")
    payload.pop("exclusions")
    payload.pop("persona_strategy")
    payload.pop("matched_corpus_heuristics")
    return payload


async def test_rule_fallback_builds_a_strict_case_specific_arjun_plan() -> None:
    result = await InterviewPlanner().plan(_arjun_request())

    assert result.source == "rule_fallback"
    plan = result.plan
    assert InterviewPlan.model_validate(plan.model_dump(mode="json")) == plan
    assert plan.case_file_id == "case-arjun"
    assert plan.case_file_version == 2
    assert 4 <= len(plan.probe_areas) <= 6
    assert len(plan.selected_bank_entry_ids) < 20
    rendered_questions = " ".join(
        (
            *(question for area in plan.probe_areas for question in area.questions),
            *(branch.question for area in plan.probe_areas for branch in area.follow_up_branches),
        )
    )
    assert any(
        case_fact in rendered_questions
        for case_fact in ("Middlebrook State University", "Purdue University")
    )
    assert "₹38 lakh" in rendered_questions or "₹40 lakh" in rendered_questions

    conflict_trap = next(trap for trap in plan.traps if trap.id == "loan_amount_conflict")
    assert [(claim.provenance, claim.display_value) for claim in conflict_trap.claim_values] == [
        ("extracted:doc-loan", "₹38 lakh"),
        ("user_entered", "₹40 lakh"),
    ]
    assert "unresolved" in conflict_trap.ground_truth.lower()
    assert conflict_trap.setup == "What is the exact sanctioned education-loan amount?"
    assert "₹38 lakh" in conflict_trap.probe
    assert "₹40 lakh" in conflict_trap.probe
    assert conflict_trap.probe.endswith("?")


async def test_prior_session_questions_are_persisted_as_hard_exclusions() -> None:
    baseline = (await InterviewPlanner().plan(_arjun_request())).plan
    prior_question = baseline.probe_areas[0].questions[0]
    request = replace(
        _arjun_request(),
        session_history=(
            SessionHistorySummary(
                questions_asked=(f"  {prior_question.upper()}  ",),
            ),
        ),
    )

    plan = (await InterviewPlanner().plan(request)).plan

    assert plan.exclusions == (prior_question.upper(),)
    planned_questions = [
        plan.opening,
        *(question for area in plan.probe_areas for question in area.questions),
        *(branch.question for area in plan.probe_areas for branch in area.follow_up_branches),
    ]
    assert not any(
        questions_are_near_duplicates(prior_question, question) for question in planned_questions
    )


async def test_rule_fallback_uses_case_specific_opening_after_standard_bank_is_exhausted() -> None:
    prior_openings = (
        "Pass your passport. Why are you going to the United States?",
        "Passport, please. What is the purpose of your trip to the United States?",
        "Let me see your passport. Why do you need an F1 visa?",
    )
    request = replace(
        _arjun_request(),
        session_history=(SessionHistorySummary(questions_asked=prior_openings),),
    )

    plan = (await InterviewPlanner().plan(request)).plan

    assert "Middlebrook State University" in plan.opening
    assert "Master of Science in Computer Science" in plan.opening
    assert not any(questions_are_near_duplicates(plan.opening, prior) for prior in prior_openings)


async def test_rule_fallback_uses_unused_bank_question_after_all_static_openings() -> None:
    baseline_request = _arjun_request()
    baseline = (await InterviewPlanner().plan(baseline_request)).plan
    context = build_case_context(baseline_request.case_data, baseline_request.conflicts)
    prior_questions = (*plan_questions(baseline), *_opening_candidates(context))
    request = replace(
        baseline_request,
        reserved_session_id="session-bank-opening-fallback",
        session_history=(SessionHistorySummary(questions_asked=prior_questions),),
    )

    plan = (await InterviewPlanner().plan(request)).plan
    current_without_opening = plan_questions(plan)[1:]

    assert plan.opening not in _opening_candidates(context)
    assert not any(questions_are_near_duplicates(plan.opening, prior) for prior in prior_questions)
    assert not any(
        questions_are_near_duplicates(plan.opening, current) for current in current_without_opening
    )


async def test_provider_cannot_reintroduce_a_prior_session_question() -> None:
    baseline = (await InterviewPlanner().plan(_arjun_request())).plan
    prior_question = baseline.probe_areas[0].questions[0]
    request = replace(
        _arjun_request(),
        session_history=(SessionHistorySummary(questions_asked=(prior_question,)),),
    )
    fallback = (await InterviewPlanner().plan(request)).plan

    class RepeatingProvider:
        async def generate_plan(self, provider_request):
            assert "exclusions" not in provider_request.schema["properties"]
            assert all(
                not questions_are_near_duplicates(
                    str(entry["rendered_question"]),
                    prior_question,
                )
                for entry in provider_request.matched_questions
            )
            payload = _provider_payload(fallback)
            payload["probe_areas"][0]["questions"] = [prior_question]
            return payload

    result = await InterviewPlanner(RepeatingProvider()).plan(request)

    assert result.source == "rule_fallback"
    assert result.provider_failure == "ValueError"
    assert result.plan.exclusions == (prior_question,)


async def test_server_owned_contingent_repeat_does_not_invalidate_provider_plan() -> None:
    baseline = (await InterviewPlanner().plan(_arjun_request())).plan
    security = next(area for area in baseline.probe_areas if area.area == "security_harm")
    prior_follow_up = security.follow_up_branches[0].question
    request = replace(
        _arjun_request(),
        session_history=(SessionHistorySummary(questions_asked=(prior_follow_up,)),),
    )
    fallback = (await InterviewPlanner().plan(request)).plan

    class ValidProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            return _provider_payload(fallback)

    result = await InterviewPlanner(ValidProvider()).plan(request)

    assert result.source == "provider"
    assert result.provider_failure is None
    assert result.plan.exclusions == (prior_follow_up,)
    assert any(
        questions_are_near_duplicates(branch.question, prior_follow_up)
        for area in result.plan.probe_areas
        for branch in area.follow_up_branches
    )


async def test_personas_apply_distinct_probe_weights_and_pass_diversity_gate() -> None:
    strict_request = replace(
        _arjun_request(),
        persona_id="strict",
        reserved_session_id="session-strict-diversity",
    )
    neutral_request = replace(
        _arjun_request(),
        persona_id="neutral",
        reserved_session_id="session-neutral-diversity",
    )

    strict = (await InterviewPlanner().plan(strict_request)).plan
    neutral = (await InterviewPlanner().plan(neutral_request)).plan
    report = measure_plan_diversity(strict, neutral)

    strict_weights = strict.persona_strategy.probe_weights
    neutral_weights = neutral.persona_strategy.probe_weights
    assert strict_weights["finances"] > strict_weights["academics"]
    assert neutral_weights["academics"] > neutral_weights["finances"]
    assert strict.persona_strategy.follow_up_target == 2
    assert neutral.persona_strategy.follow_up_target == 1
    assert [area.area for area in strict.probe_areas] != [area.area for area in neutral.probe_areas]
    assert report.passes is True
    assert report.near_duplicate_fraction <= report.maximum_fraction


async def test_plan_includes_two_current_era_security_harm_questions() -> None:
    plan = (await InterviewPlanner().plan(_arjun_request())).plan

    security = next(area for area in plan.probe_areas if area.area == "security_harm")
    assert security.questions == (
        "Are you being harmed in your home country?",
        "Do you fear returning to your home country?",
    )
    assert security.bank_entry_ids == (
        "stub-security-past-harm-or-persecution",
        "stub-security-return-harm-or-persecution",
    )
    assert all(branch.source == "planner" for branch in security.follow_up_branches)


def test_return_harm_security_kind_takes_precedence_over_past_harm_language() -> None:
    assert (
        security_kind(
            {
                "category": "security_screening",
                "question_text": (
                    "Do you fear returning or experiencing harm in your home country?"
                ),
                "corpus_metadata": {
                    "security_kind": "past_harm_or_persecution",
                },
            }
        )
        == "return_harm_or_persecution"
    )


@pytest.mark.parametrize(
    "question",
    (
        "Do you intend to harm anyone in the United States?",
        "Do you know how to make explosives?",
    ),
)
def test_unrelated_security_concepts_do_not_satisfy_the_observed_pair(question: str) -> None:
    assert security_kind({"category": "security_screening", "question_text": question}) is None


async def test_second_plan_uses_fresh_security_phrasings_without_losing_either_kind() -> None:
    first = (await InterviewPlanner().plan(_arjun_request())).plan
    prior_questions = tuple(question for area in first.probe_areas for question in area.questions)
    second_request = replace(
        _arjun_request(),
        persona_id="strict",
        reserved_session_id="session-security-second",
        session_history=(SessionHistorySummary(questions_asked=prior_questions),),
    )

    second = (await InterviewPlanner().plan(second_request)).plan
    first_security = next(area for area in first.probe_areas if area.area == "security_harm")
    second_security = next(area for area in second.probe_areas if area.area == "security_harm")

    assert second_security.bank_entry_ids == (
        "stub-security-past-harm-or-persecution-alternate",
        "stub-security-return-harm-or-persecution-alternate",
    )
    assert len(second_security.questions) == 2
    assert not any(
        questions_are_near_duplicates(old, new)
        for old in first_security.questions
        for new in second_security.questions
    )


async def test_follow_up_branches_are_answer_conditioned_not_scripted_questions() -> None:
    plan = (await InterviewPlanner().plan(_arjun_request())).plan
    area = next(area for area in plan.probe_areas if area.area != "security_harm")

    assert area.follow_up_branches
    assert all(branch.condition_id for branch in area.follow_up_branches)
    assert all(branch.answer_signals for branch in area.follow_up_branches)
    assert all(branch.question not in area.questions for branch in area.follow_up_branches)


async def test_traps_require_seen_high_confidence_semantically_distinct_conflicts() -> None:
    armed = (await InterviewPlanner().plan(_arjun_request())).plan.traps[0]

    assert armed.armed is True
    assert armed.arming_evidence is not None
    assert armed.arming_evidence.conflict_status == "unresolved"
    assert armed.arming_evidence.user_seen is True
    assert armed.arming_evidence.semantic_values_differ is True
    assert armed.arming_evidence.minimum_claim_confidence >= (
        armed.arming_evidence.confidence_threshold
    )

    unseen = await InterviewPlanner().plan(
        replace(_arjun_request(), exposed_conflict_fingerprints=())
    )
    low_confidence_conflict = _arjun_request().conflicts[0]
    low_confidence = replace(
        _arjun_request(),
        conflicts=(
            replace(
                low_confidence_conflict,
                claims=(
                    replace(low_confidence_conflict.claims[0], confidence=0.74),
                    low_confidence_conflict.claims[1],
                ),
            ),
        ),
    )

    assert unseen.plan.traps == ()
    assert (await InterviewPlanner().plan(low_confidence)).plan.traps == ()


async def test_ds160_conflict_requires_exact_current_exposure_and_quotes_receipts() -> None:
    request = _ds160_request()

    plan = (await InterviewPlanner().plan(request)).plan

    assert len(plan.traps) == 1
    trap = plan.traps[0]
    assert trap.id.startswith("ds160_identity_date_of_birth_")
    assert trap.arming_evidence is not None
    assert trap.arming_evidence.conflict_fingerprint == (request.exposed_conflict_fingerprints[0])
    assert {claim.display_value for claim in trap.claim_values} == {
        "1998-02-14",
        "1998-04-12",
    }
    receipts = {claim.receipt_label for claim in trap.claim_values}
    assert receipts == {
        "passport biographical page [doc-passport] · p.1",
        "DS-160 confirmation document [doc-ds160] · p.2",
    }
    for claim in trap.claim_values:
        assert claim.display_value in trap.probe
        assert claim.receipt_label is not None and claim.receipt_label in trap.probe

    original_conflict = request.conflicts[0]
    changed_ds160 = CaseClaim.new(
        field_key="identity.date_of_birth",
        value="1998-05-11",
        source=ClaimSource(
            kind=SourceKind.DS160_EXTRACTED,
            document_id="doc-ds160",
            extraction_run_id="extract-ds160-v2",
            context="ds160:confirmation_document",
        ),
        confidence=1.0,
        page=2,
    )
    stale = replace(
        request,
        conflicts=(
            replace(
                original_conflict,
                claims=(original_conflict.claims[0], changed_ds160),
            ),
        ),
    )

    assert (await InterviewPlanner().plan(stale)).plan.traps == ()


async def test_consistent_ds160_case_produces_no_probe() -> None:
    request = replace(
        _ds160_request(),
        conflicts=(),
        exposed_conflict_fingerprints=(),
        case_file_id="case-ds160-clean",
    )

    assert (await InterviewPlanner().plan(request)).plan.traps == ()


async def test_repeated_genuine_conflict_uses_fresh_value_accurate_trap_wording() -> None:
    first = (await InterviewPlanner().plan(_arjun_request())).plan.traps[0]
    request = replace(
        _arjun_request(),
        reserved_session_id="session-fresh-trap-wording",
        session_history=(SessionHistorySummary(questions_asked=(first.setup, first.probe)),),
    )

    second = (await InterviewPlanner().plan(request)).plan.traps[0]

    assert not questions_are_near_duplicates(first.setup, second.setup)
    assert not questions_are_near_duplicates(first.probe, second.probe)
    assert "₹38 lakh" in second.probe
    assert "₹40 lakh" in second.probe


async def test_plan_persists_only_profile_matched_corpus_heuristics() -> None:
    matching = MatchedCorpusHeuristic(
        id="heuristic-loan-masters",
        confidence_tier="high",
        claim="Loan-funded masters applicants should be ready to explain repayment capacity.",
        direction="lowers",
        topic="financial_credibility",
        profile_conditions={
            "degree_levels": ["masters"],
            "funding_types": ["education_loan"],
        },
        trigger_summary="The answer avoids how the education loan will be repaid.",
        answer_signals=("repayment is not clear",),
        corroboration_count=7,
    )
    nonmatching = matching.model_copy(
        update={
            "id": "heuristic-bachelors-only",
            "profile_conditions": {"degree_levels": ["bachelors"]},
        }
    )
    request = replace(
        _arjun_request(),
        corpus_heuristics=(nonmatching, matching),
    )

    plan = (await InterviewPlanner().plan(request)).plan

    assert plan.matched_corpus_heuristics == (matching,)
    assert "heuristic-bachelors-only" not in assemble_officer_prompt(
        plan,
        request.persona_prompt_fragment,
    )
    assert "heuristic-loan-masters" in assemble_officer_prompt(
        plan,
        request.persona_prompt_fragment,
    )


async def test_provider_adapter_uses_a_strict_provider_owned_plan_schema() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan

    class ValidProvider:
        async def generate_plan(self, provider_request):
            assert provider_request.schema["additionalProperties"] is False
            assert "traps" not in provider_request.schema["properties"]
            assert "traps" not in provider_request.schema["required"]
            assert "closing_behavior" not in provider_request.schema["properties"]
            assert "closing_behavior" not in provider_request.schema["required"]
            assert "exclusions" not in provider_request.schema["properties"]
            assert "persona_strategy" not in provider_request.schema["properties"]
            assert "matched_corpus_heuristics" not in provider_request.schema["properties"]
            assert len(provider_request.matched_questions) < len(request.question_bank)
            payload = _provider_payload(fallback)
            payload["opening"] = "Show me your passport. Why this program in the United States?"
            payload["history_notes"] = "Provider plan grounded in the selected case risks."
            return payload

    result = await InterviewPlanner(ValidProvider()).plan(request)

    assert result.source == "provider"
    assert result.provider_failure is None
    assert result.plan.history_notes.startswith("Provider plan")
    assert result.plan.traps == fallback.traps
    assert result.plan.closing_behavior == fallback.closing_behavior


async def test_provider_plan_canonicalizes_redundant_selected_question_ids() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan

    class ProviderWithStaleSummary:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            payload["selected_bank_entry_ids"] = payload["selected_bank_entry_ids"][:-1]
            return payload

    result = await InterviewPlanner(ProviderWithStaleSummary()).plan(request)

    assert result.source == "provider"
    assert result.provider_failure is None
    expected_ids = {
        entry_id for area in result.plan.probe_areas for entry_id in area.bank_entry_ids
    }
    assert set(result.plan.selected_bank_entry_ids) == expected_ids


async def test_provider_plan_cannot_drop_the_two_kind_security_screening_area() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan

    class MissingSecurityProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            payload["probe_areas"] = [
                area for area in payload["probe_areas"] if area["area"] != "security_harm"
            ]
            return payload

    result = await InterviewPlanner(MissingSecurityProvider()).plan(request)

    assert result.source == "rule_fallback"
    assert result.provider_failure == "ValueError"


async def test_provider_plan_repairs_partial_two_kind_security_screening_area() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan

    class PartialSecurityProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            security = next(
                area for area in payload["probe_areas"] if area["area"] == "security_harm"
            )
            security["questions"] = security["questions"][:1]
            security["follow_up_branches"] = [
                {
                    "condition_id": "unclear_return_harm_response",
                    "question": (
                        "Please answer yes or no: do you fear harm or persecution "
                        "if you return home?"
                    ),
                    "answer_signals": ["answer is not a clear no"],
                    "exclude_signals": [],
                    "source": "planner",
                }
            ]
            return payload

    result = await InterviewPlanner(PartialSecurityProvider()).plan(request)
    security = next(area for area in result.plan.probe_areas if area.area == "security_harm")

    assert result.source == "provider"
    assert result.provider_failure is None
    assert len(security.questions) == 2
    assert len(security.follow_up_branches) == 2
    assert security.bank_entry_ids == next(
        area.bank_entry_ids for area in fallback.probe_areas if area.area == "security_harm"
    )


async def test_provider_plan_repairs_mislabeled_duplicate_security_question_kinds() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan
    fallback_security = next(area for area in fallback.probe_areas if area.area == "security_harm")

    class DuplicatePastHarmProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            security = next(
                area for area in payload["probe_areas"] if area["area"] == "security_harm"
            )
            security["questions"] = [
                "Have you ever been harmed in your home country?",
                "Have you faced threats or mistreatment in India?",
            ]
            security["follow_up_branches"] = [
                {
                    "condition_id": "past_harm_one",
                    "question": "Please explain the harm you experienced in India.",
                    "answer_signals": ["yes"],
                    "exclude_signals": [],
                    "source": "planner",
                },
                {
                    "condition_id": "past_harm_two",
                    "question": "Who threatened or mistreated you in your home country?",
                    "answer_signals": ["yes"],
                    "exclude_signals": [],
                    "source": "planner",
                },
            ]
            return payload

    result = await InterviewPlanner(DuplicatePastHarmProvider()).plan(request)
    security = next(area for area in result.plan.probe_areas if area.area == "security_harm")

    assert result.source == "provider"
    assert security == fallback_security
    assert {security_kind({"question_text": question}) for question in security.questions} == set(
        REQUIRED_SECURITY_KINDS
    )
    assert {
        security_kind({"question_text": branch.question}) for branch in security.follow_up_branches
    } == set(REQUIRED_SECURITY_KINDS)


async def test_provider_plan_normalizes_structurally_valid_follow_up_conditions() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan

    class UppercaseConditionProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            non_security = next(
                area for area in payload["probe_areas"] if area["area"] != "security_harm"
            )
            branch = non_security["follow_up_branches"][0]
            branch["condition_id"] = "FI-001"
            branch["answer_signals"] = ["Maybe", "maybe", ""]
            branch["exclude_signals"] = ["Exact", "exact", ""]
            return payload

    result = await InterviewPlanner(UppercaseConditionProvider()).plan(request)
    area = next(area for area in result.plan.probe_areas if area.area != "security_harm")
    branch = area.follow_up_branches[0]

    assert result.source == "provider"
    assert branch.condition_id == "fi_001"
    assert branch.answer_signals == ("maybe",)
    assert branch.exclude_signals == ("exact",)


async def test_provider_plan_repairs_missing_persona_follow_up_budget() -> None:
    request = replace(
        _arjun_request(),
        persona_id="strict",
        reserved_session_id="session-strict-follow-up-repair",
    )
    fallback = (await InterviewPlanner().plan(request)).plan

    class SparseFollowUpProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            for area in payload["probe_areas"]:
                if area["area"] != "security_harm":
                    area["follow_up_branches"] = area["follow_up_branches"][:1]
            return payload

    result = await InterviewPlanner(SparseFollowUpProvider()).plan(request)

    assert result.source == "provider"
    assert result.plan.persona_strategy.follow_up_target == 2
    assert all(
        len(area.follow_up_branches) == 2
        for area in result.plan.probe_areas
        if area.area != "security_harm"
    )


async def test_security_corpus_follow_ups_are_bounded_to_one_per_required_kind() -> None:
    def corpus_security_entry(kind: str, question: str) -> dict[str, object]:
        return {
            "id": f"corpus-{kind}",
            "version": 2,
            "visa_type": "F1",
            "category": "security_screening",
            "question_text": question,
            "intent": "Observed current-era security screening.",
            "follow_up_chains": [
                {
                    "when": f"answer_needs_detail_{index}",
                    "question": (
                        "Have you experienced harm or mistreatment in your home country?"
                        if kind == "past_harm_or_persecution"
                        else "Would you face harm or mistreatment if you returned home?"
                    ),
                }
                for index in range(4)
            ],
            "trigger_conditions": {"all": [], "any": []},
            "red_flag_mappings": {},
            "difficulty": 1,
            "active": True,
            "archetypes": ["all_applicants"],
            "source_notes": '{"schema_version":2,"source":"corpus_aggregate"}',
            "corpus_metadata": {
                "schema_version": 2,
                "source": "corpus_aggregate",
                "security_kind": kind,
                "weighted_frequency": 100,
            },
        }

    request = _arjun_request()
    request = replace(
        request,
        question_bank=(
            *request.question_bank,
            corpus_security_entry(
                "past_harm_or_persecution",
                "Have you faced any harm or mistreatment in your home country?",
            ),
            corpus_security_entry(
                "return_harm_or_persecution",
                "Do you fear harm or mistreatment if you return to your home country?",
            ),
        ),
    )

    plan = (await InterviewPlanner().plan(request)).plan
    security = next(area for area in plan.probe_areas if area.area == "security_harm")

    assert security.bank_entry_ids == (
        "corpus-past_harm_or_persecution",
        "corpus-return_harm_or_persecution",
    )
    assert len(security.follow_up_branches) == 2
    assert {
        security_kind({"question_text": branch.question}) for branch in security.follow_up_branches
    } == set(REQUIRED_SECURITY_KINDS)


async def test_provider_trap_variation_is_rejected_without_claiming_provider_success() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-invalid-provider-trap",
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
        },
    )
    fallback = (await InterviewPlanner().plan(request)).plan

    class ProviderWithHallucinatedTrapFacts:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(fallback)
            payload["traps"] = [
                {
                    "id": "loan_amount_conflict",
                    "setup": "Ask a generic funding question.",
                    "probe": "Repeat the same generic funding question.",
                    "ground_truth": "The loan amount is unknown.",
                    "checks": "Notice whether the applicant sounds confident.",
                    "claim_values": [],
                }
            ]
            return payload

    result = await InterviewPlanner(
        ProviderWithHallucinatedTrapFacts(),
        Repository(),
    ).plan(request)

    assert result.source == "rule_fallback"
    assert result.provider_failure == "ValueError"
    assert result.plan.traps == fallback.traps
    assert records[0].invocation is not None
    assert records[0].invocation.status == "validation_failed"
    assert records[0].invocation.output_sha256 is not None


async def test_provider_receives_a_bounded_ranked_question_set() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan
    observed_ids: tuple[str, ...] = ()

    class ObservingProvider:
        async def generate_plan(self, provider_request):
            nonlocal observed_ids
            observed_ids = tuple(str(entry["id"]) for entry in provider_request.matched_questions)
            return _provider_payload(fallback)

    result = await InterviewPlanner(ObservingProvider()).plan(request)

    assert result.source == "provider"
    assert 4 <= len(observed_ids) <= 18
    assert set(fallback.selected_bank_entry_ids) <= set(observed_ids)


async def test_structured_output_provider_adapter_accepts_json_object_only() -> None:
    request = _arjun_request()
    fallback = (await InterviewPlanner().plan(request)).plan
    observed_payloads = []

    async def invoke(payload):
        observed_payloads.append(payload)
        rendered = json.dumps(_provider_payload(fallback))
        return rendered

    result = await InterviewPlanner(StructuredOutputPlannerProvider(invoke)).plan(request)

    assert result.source == "provider"
    assert observed_payloads[0]["response_schema"]["additionalProperties"] is False
    assert len(observed_payloads[0]["matched_questions"]) < len(request.question_bank)
    assert "coverage plan" in observed_payloads[0]["instructions"]
    assert "Never repeat" in observed_payloads[0]["instructions"]
    assert "follow_up_branches" in observed_payloads[0]["instructions"]


async def test_provider_timeout_or_invalid_json_falls_back_deterministically() -> None:
    request = _arjun_request()
    expected = (await InterviewPlanner().plan(request)).plan

    class TimedOutProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            raise TimeoutError("provider request timed out")

    result = await InterviewPlanner(TimedOutProvider()).plan(request)

    assert result.source == "rule_fallback"
    assert result.provider_failure == "TimeoutError"
    assert result.plan == expected

    class InvalidProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(expected)
            payload["full_case_file"] = request.case_data
            return payload

    invalid = await InterviewPlanner(InvalidProvider()).plan(request)
    assert invalid.source == "rule_fallback"
    assert invalid.provider_failure == "ValidationError"
    assert invalid.plan == expected

    class CrossCaseProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(expected)
            payload["case_file_id"] = "case-priya"
            return payload

    cross_case = await InterviewPlanner(CrossCaseProvider()).plan(request)
    assert cross_case.source == "rule_fallback"
    assert cross_case.provider_failure == "ValueError"
    assert cross_case.plan == expected

    class UnrenderedProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            payload = _provider_payload(expected)
            payload["probe_areas"][0]["questions"][0] = "Why {{admission.university}}?"
            return payload

    unrendered = await InterviewPlanner(UnrenderedProvider()).plan(request)
    assert unrendered.source == "rule_fallback"
    assert unrendered.provider_failure == "ValidationError"


async def test_configured_provider_can_recover_from_one_invalid_structured_plan() -> None:
    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-retry",
        planner_model_role="planner",
        planner_model_version=3,
        planner_model_snapshot={"provider": "gemini", "model_id": "gemini-3.6-flash"},
    )
    fallback = (await InterviewPlanner().plan(request)).plan
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    class RetryingProvider:
        max_attempts = 2

        def __init__(self) -> None:
            self.calls = 0

        async def generate_plan(self, provider_request):
            del provider_request
            self.calls += 1
            if self.calls == 1:
                return PlannerProviderResult(
                    output={"not": "an interview plan"},
                    input_tokens=11,
                    output_tokens=3,
                )
            return PlannerProviderResult(
                output=_provider_payload(fallback),
                input_tokens=13,
                output_tokens=5,
            )

    provider = RetryingProvider()
    result = await InterviewPlanner(provider, Repository()).plan(request)

    assert provider.calls == 2
    assert result.source == "provider"
    assert result.provider_failure is None
    invocation = records[0].invocation
    assert invocation is not None
    assert invocation.status == "succeeded"
    assert (invocation.input_tokens, invocation.output_tokens) == (24, 8)


@pytest.mark.parametrize(
    ("raw", "currency", "amount", "display"),
    [
        ("₹38L", None, 3_800_000, "₹38 lakh"),
        ("INR 38,00,000", None, 3_800_000, "₹38 lakh"),
        ("0.4 crore", "INR", 4_000_000, "₹40 lakh"),
        ("$45,238", None, 45_238, "$45,238"),
        ("$45,238 dollars", None, 45_238, "$45,238"),
    ],
)
def test_amount_normalization_handles_indian_and_us_interview_notation(
    raw: str,
    currency: str | None,
    amount: int,
    display: str,
) -> None:
    normalized = normalize_amount(raw, currency)

    assert normalized is not None
    assert normalized.amount == amount
    assert normalized.display_value == display


def test_profile_archetypes_derive_from_case_facts_not_profile_names() -> None:
    arjun = derive_archetypes(_arjun_request().case_data, _arjun_request().conflicts)
    priya = derive_archetypes(
        {
            "admission": {"degree_level": "PhD"},
            "finances": {"scholarship": {"amount": 36_000, "currency": "USD"}},
            "ties": {
                "family_abroad": [
                    {"relationship": "sister", "country": "United States", "status": "H1B"}
                ]
            },
        }
    )
    rohit = derive_archetypes(
        {
            "admission": {"degree_level": "masters"},
            "academics": {"historical_backlogs": 2, "ielts": {"overall": 6.0}},
            "finances": {"primary_sponsor": {"relationship": "maternal uncle"}},
            "history": {
                "prior_us_refusals": [{"date": "2026-02-19", "section": "214(b)"}],
                "work_experience": [{"role": "Logistics Coordinator"}],
            },
        }
    )

    assert {"loan_funded", "gap_years", "low_ranked_university"} <= set(arjun)
    assert {"phd_applicant", "scholarship_funded", "family_in_us"} <= set(priya)
    assert {
        "prior_refusal",
        "relative_sponsor",
        "low_english_score",
        "backlogs",
        "work_experience",
    } <= set(rohit)
    assert set(arjun) != set(priya) != set(rohit)


async def test_officer_prompt_contains_only_persona_rules_and_selected_plan() -> None:
    request = _arjun_request()
    plan = (await InterviewPlanner().plan(request)).plan

    prompt = assemble_officer_prompt(plan, request.persona_prompt_fragment)

    assert "Professional, efficient, probing." in prompt
    assert plan.opening in prompt
    assert "Never give feedback" in prompt
    assert "announce exactly one" in prompt
    assert "Your visa is approved" in prompt
    assert "F1-FI-006" in prompt
    assert "F1-WK-012" not in prompt
    assert "Arjun Mehta" not in prompt
    assert "social_media" not in prompt
    assert len(prompt) < 10_000


def test_question_bank_matching_is_triggered_rendered_and_profile_distinct() -> None:
    bank = load_f1_question_bank()
    arjun_request = _arjun_request()
    profiles = (
        (arjun_request.case_data, arjun_request.conflicts),
        (
            {
                "admission": {
                    "university": "Northbridge Institute of Biosciences",
                    "program": "PhD in Biological Sciences",
                    "degree_level": "PhD",
                },
                "finances": {"scholarship": {"amount": 36_000, "currency": "USD"}},
                "ties": {
                    "family_abroad": [
                        {
                            "relationship": "sister",
                            "country": "United States",
                            "status": "H1B",
                        }
                    ]
                },
            },
            (),
        ),
        (
            {
                "admission": {
                    "university": "Cedar Vale University",
                    "program": "MS in Supply Chain Analytics",
                    "degree_level": "masters",
                },
                "academics": {"historical_backlogs": 2, "ielts": {"overall": 6.0}},
                "finances": {"primary_sponsor": {"relationship": "maternal uncle"}},
                "history": {"prior_us_refusals": [{"date": "2026-02-19", "section": "214(b)"}]},
            },
            (),
        ),
    )
    matched_sets: list[set[str]] = []
    for case_data, conflicts in profiles:
        context = build_case_context(case_data, conflicts)
        archetypes = derive_archetypes(case_data, conflicts)
        matched = eligible_questions(
            bank,
            case_context=context,
            archetypes=archetypes,
            visa_type="F1",
        )
        matched_sets.append({entry["id"] for entry in matched})
        assert all("{{" not in entry["rendered_question"] for entry in matched)
        assert all(entry["rendered_follow_ups"] for entry in matched)

    assert "F1-FI-006" in matched_sets[0]
    assert "F1-FI-006" not in matched_sets[1]
    assert "F1-FI-006" not in matched_sets[2]
    assert matched_sets[0] != matched_sets[1] != matched_sets[2]


def test_flat_claim_snapshot_is_expanded_without_losing_provenance_wrappers() -> None:
    context = build_case_context(
        {
            "admission.university": {
                "value": "Middlebrook State University",
                "claim_id": "claim-university",
                "provenance": "extracted:admit-letter",
            },
            "admission.program": {
                "value": "MS Computer Science",
                "claim_id": "claim-program",
                "provenance": "extracted:i20",
            },
            "academics.gap_years": {
                "value": "1",
                "claim_id": "claim-gap",
                "provenance": "user_entered",
            },
        },
        (),
    )

    assert context["admission"]["university"]["value"] == "Middlebrook State University"
    assert context["admission"]["program"]["provenance"] == "extracted:i20"
    assert "gap_years" in derive_archetypes(context)


def test_claim_envelopes_drive_nested_archetypes_and_trigger_context() -> None:
    case_data = {
        "admission.degree_level": {
            "value": "masters",
            "claim_id": "claim-degree-level",
            "provenance": "extracted:i20",
        },
        "admission.ranking_tier": {
            "value": "teaching_focused",
            "claim_id": "claim-ranking",
            "provenance": "user_entered",
        },
        "academics.gap_years": {
            "value": "1",
            "claim_id": "claim-gap",
            "provenance": "user_entered",
        },
        "academics.backlogs_count": {
            "value": "2",
            "claim_id": "claim-backlogs",
            "provenance": "extracted:transcript",
        },
        "academics.english_test": {
            "value": '{"name":"IELTS","score":6.0}',
            "claim_id": "claim-ielts",
            "provenance": "user_entered",
        },
        "finances.scholarship": {
            "value": "39600",
            "currency": "USD",
            "claim_id": "claim-scholarship",
            "provenance": "extracted:fellowship",
        },
        "finances.primary_sponsor.relationship": {
            "value": "maternal uncle",
            "claim_id": "claim-sponsor",
            "provenance": "user_entered",
        },
        "ties.family_abroad": {
            "value": '[{"country":"United States","status":"H1B"}]',
            "claim_id": "claim-family",
            "provenance": "user_entered",
        },
        "history.prior_us_refusal": {
            "value": '[{"section":"214(b)"}]',
            "claim_id": "claim-refusal",
            "provenance": "user_entered",
        },
    }

    context = build_case_context(case_data, ())
    archetypes = set(derive_archetypes(case_data, ()))

    assert context["admission"]["degree_level"]["provenance"] == "extracted:i20"
    assert context["finances"]["scholarship"] == {
        "amount": 39_600,
        "currency": "USD",
    }
    assert context["history"]["prior_us_refusals_count"] == 1
    assert "family_in_us" in archetypes
    assert "gap_years" in archetypes
    assert "backlogs" in archetypes
    assert "low_ranked_university" in archetypes
    assert "masters_applicant" in archetypes
    assert "scholarship_funded" in archetypes
    assert "sponsor_funded" in archetypes
    assert "prior_refusal" in archetypes
    assert "relative_sponsor" in archetypes
    assert "low_english_score" in archetypes


def test_negative_free_text_answers_do_not_create_risk_archetypes() -> None:
    case_data = {
        "finances.education_loan": {
            "value": "none",
            "claim_id": "claim-loan-none",
            "provenance": "user_entered",
        },
        "ties.family_abroad": {
            "value": "none",
            "claim_id": "claim-family-none",
            "provenance": "user_entered",
        },
        "history.prior_us_refusal": {
            "value": "no prior refusals",
            "claim_id": "claim-refusal-none",
            "provenance": "user_entered",
        },
    }

    context = build_case_context(case_data, ())
    archetypes = set(derive_archetypes(case_data, ()))

    assert context["history"]["prior_us_refusals_count"] == 0
    assert "loan_funded" not in archetypes
    assert "family_in_us" not in archetypes
    assert "prior_refusal" not in archetypes


def test_manual_finance_family_and_work_text_populates_planner_paths() -> None:
    case_data = {
        "finances.first_year_cost": {
            "value": "$52,000",
            "claim_id": "claim-cost",
            "provenance": "user_entered",
        },
        "finances.savings": {
            "value": "INR 20 lakh",
            "claim_id": "claim-savings",
            "provenance": "user_entered",
        },
        "finances.scholarship": {
            "value": "$10,000 merit scholarship",
            "claim_id": "claim-scholarship",
            "provenance": "user_entered",
        },
        "finances.sponsor": {
            "value": "My father is sponsoring me from his pharmacy income.",
            "claim_id": "claim-sponsor",
            "provenance": "user_entered",
        },
        "ties.family_abroad": {
            "value": "My sister is in US on H1B.",
            "claim_id": "claim-family",
            "provenance": "user_entered",
        },
        "history.work_experience": {
            "value": "Current logistics coordinator at Pinkstone Components",
            "claim_id": "claim-work",
            "provenance": "user_entered",
        },
    }

    context = build_case_context(case_data, ())
    archetypes = set(derive_archetypes(case_data, ()))

    assert context["finances"]["first_year_cost"] == {
        "amount": 52_000,
        "currency": "USD",
    }
    assert context["finances"]["savings"] == {
        "amount": 2_000_000,
        "currency": "INR",
    }
    assert context["finances"]["scholarship"] == {
        "amount": 10_000,
        "currency": "USD",
    }
    assert context["ties"]["family_in_us"] is True
    assert context["work"]["total_experience_months"] == 1
    assert context["work"]["currently_employed"] is True
    assert "high_first_year_cost" in archetypes
    assert "savings_funded" in archetypes
    assert "self_funded" in archetypes
    assert "scholarship_funded" in archetypes
    assert "sponsor_funded" in archetypes
    assert "multiple_funding_sources" in archetypes
    assert "family_in_us" in archetypes
    assert "work_experience" in archetypes

    context["archetypes"] = {archetype: True for archetype in archetypes}
    matched_ids = {
        entry["id"]
        for entry in eligible_questions(
            load_f1_question_bank(),
            case_context=context,
            archetypes=tuple(archetypes),
            visa_type="F1",
        )
    }
    assert {
        "F1-FI-001",
        "F1-FI-007",
        "F1-FI-009",
        "F1-SO-001",
        "F1-WK-001",
        "F1-WK-003",
    } <= matched_ids


async def test_clean_case_does_not_create_a_default_admission_trap() -> None:
    request = replace(
        _arjun_request(),
        case_data={
            "admission.university": {
                "value": "Middlebrook State University",
                "claim_id": "claim-university",
                "provenance": "extracted:admit-letter",
            },
            "admission.program_major": {
                "value": "MS Computer Science",
                "claim_id": "claim-program",
                "provenance": "extracted:i20",
            },
        },
        conflicts=(),
    )

    result = await InterviewPlanner().plan(request)

    assert result.plan.traps == ()


async def test_semantically_equal_loan_discrepancy_never_creates_a_trap() -> None:
    request = replace(
        _arjun_request(),
        case_data={
            "admission.university": "Middlebrook State University",
            "admission.program_major": "MS Computer Science",
            "consistency.material_discrepancies": [
                {
                    "key": "education_loan_amount",
                    "documented_amount_inr": "₹78 lakh",
                    "self_reported_amount_inr": "7800000",
                }
            ],
        },
        conflicts=(),
    )

    result = await InterviewPlanner().plan(request)

    assert result.plan.traps == ()
    assert "planted_financial_conflict" not in result.plan.archetypes


async def test_planner_materializes_derived_archetype_predicates_before_matching() -> None:
    matched_ids: set[str] = set()

    class CaptureProvider:
        async def generate_plan(self, provider_request):
            matched_ids.update(entry["id"] for entry in provider_request.matched_questions)
            raise RuntimeError("stop after capturing matched questions")

    request = replace(
        _arjun_request(),
        case_data={
            "admission.university": "Middlebrook State University",
            "admission.program_major": "MS Computer Science",
            "finances.education_loan": {
                "value": "INR 38 lakh",
                "claim_id": "claim-loan",
                "provenance": "extracted:loan-letter",
            },
        },
        conflicts=(),
    )

    result = await InterviewPlanner(CaptureProvider()).plan(request)

    assert result.source == "rule_fallback"
    assert "F1-FI-005" in matched_ids


async def test_runtime_plan_tracker_exposes_current_wants_transitions_and_trap_answers() -> None:
    plan = (await InterviewPlanner().plan(_arjun_request())).plan
    tracker = RuntimePlanTracker(plan)

    assert tracker.current_probe.area == "finances"
    assert tracker.current_wants == plan.probe_areas[0].wants
    first_question = tracker.next_planned_question
    assert first_question is not None
    assert tracker.mark_question_asked() == first_question

    transition = tracker.advance_probe()
    assert transition.previous_area == "finances"
    assert transition.current_area == plan.probe_areas[1].area
    assert transition.typing_cue is True
    assert tracker.question_context == tracker.next_planned_question

    tracker.record_trap_answer("loan_amount_conflict", phase="setup", answer="₹40 lakh")
    tracker.record_trap_answer("loan_amount_conflict", phase="probe", answer="₹38 lakh")
    state = tracker.snapshot()

    assert state.probe_area == plan.probe_areas[1].area
    assert state.asked_questions == (first_question,)
    assert [(record.phase, record.answer) for record in state.trap_answers] == [
        ("setup", "₹40 lakh"),
        ("probe", "₹38 lakh"),
    ]


async def test_planner_persists_exact_case_version_plan_and_runtime_prompt() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-reserved",
        persona_version=3,
    )
    result = await InterviewPlanner(repository=Repository()).plan(request)

    assert len(records) == 1
    record = records[0]
    assert record.plan_id == result.plan.plan_id
    assert record.org_id == "org-demo"
    assert record.user_id == "user-arjun"
    assert record.reserved_session_id == "session-reserved"
    assert record.case_file_id == "case-arjun"
    assert record.case_file_version == 2
    assert record.persona_id == "neutral_officer"
    assert record.persona_version == 3
    assert record.plan_json == result.plan.model_dump(mode="json")
    assert record.plan_sha256 != record.input_sha256
    assert result.plan.opening in record.officer_prompt


async def test_each_reserved_session_gets_a_distinct_plan_identity() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    planner = InterviewPlanner(repository=Repository())
    base = replace(_arjun_request(), org_id="org-demo", user_id="user-arjun")
    first = await planner.plan(replace(base, reserved_session_id="session-first"))
    second = await planner.plan(replace(base, reserved_session_id="session-second"))

    assert first.plan.plan_id != second.plan.plan_id
    assert records[0].input_sha256 == records[1].input_sha256
    assert records[0].plan_sha256 != records[1].plan_sha256


async def test_planner_invocation_accounting_is_persisted_with_the_plan() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    prompt_sha256 = "a" * 64
    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-accounted",
        planner_model_role="planner",
        planner_model_version=3,
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
            "params": {"temperature": 0.2},
            "pricing": {
                "input_usd_per_million_tokens": 1.25,
                "output_usd_per_million_tokens": 10,
            },
        },
        planner_prompt_key="planner.f1",
        planner_prompt_version=4,
        planner_prompt_snapshot={"content_sha256": prompt_sha256},
    )
    provider_plan = (await InterviewPlanner().plan(request)).plan
    observed_provider_request = None

    class UsageProvider:
        async def generate_plan(self, provider_request):
            nonlocal observed_provider_request
            observed_provider_request = provider_request
            return PlannerProviderResult(
                output=_provider_payload(provider_plan),
                input_tokens=100,
                output_tokens=20,
            )

    result = await InterviewPlanner(UsageProvider(), Repository()).plan(request)

    assert result.source == "provider"
    invocation = records[0].invocation
    assert invocation is not None
    assert invocation.status == "succeeded"
    assert (invocation.provider, invocation.model_id) == (
        "gemini",
        "gemini-3.1-pro-preview",
    )
    assert (invocation.input_tokens, invocation.output_tokens) == (100, 20)
    assert invocation.cost_microusd == 325
    assert (invocation.prompt_key, invocation.prompt_version) == ("planner.f1", 4)
    assert invocation.prompt_snapshot_sha256 == prompt_sha256
    assert invocation.params_json["reserved_session_id"] == "session-accounted"
    assert invocation.params_json["server_canonical_fields"] == [
        "traps",
        "closing_behavior",
        "exclusions",
        "persona_strategy",
        "matched_corpus_heuristics",
    ]
    assert observed_provider_request is not None
    assert invocation.input_sha256 == stable_sha256(observed_provider_request)
    assert invocation.input_sha256 != records[0].input_sha256

    class CaptureSession:
        def __init__(self) -> None:
            self.rows = []
            self.committed = False

        def add(self, row) -> None:
            self.rows.append(row)

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            self.committed = True

        async def rollback(self) -> None:
            raise AssertionError("successful persistence must not roll back")

    session = CaptureSession()
    await SqlAlchemyPlanRepository(session).save_plan(records[0])  # type: ignore[arg-type]

    assert session.committed
    assert isinstance(session.rows[0], InterviewPlanRow)
    assert isinstance(session.rows[1], AIInvocation)
    assert session.rows[1].plan_id == result.plan.plan_id
    assert session.rows[1].session_id is None
    assert session.rows[1].case_file_id == "case-arjun"


async def test_provider_request_fingerprint_is_independent_of_provider_question_selection() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-provider-input",
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
        },
    )
    fallback = (await InterviewPlanner().plan(request)).plan

    class Provider:
        def __init__(self, *, choose_alternate: bool) -> None:
            self._choose_alternate = choose_alternate

        async def generate_plan(self, provider_request):
            payload = _provider_payload(fallback)
            if self._choose_alternate:
                first_area = payload["probe_areas"][0]
                category = first_area["area"]
                current_id = first_area["bank_entry_ids"][0]
                alternate_id = next(
                    str(entry["id"])
                    for entry in provider_request.matched_questions
                    if entry["category"] == category and entry["id"] != current_id
                )
                first_area["bank_entry_ids"] = [alternate_id]
            return payload

    first = await InterviewPlanner(Provider(choose_alternate=False), Repository()).plan(request)
    second = await InterviewPlanner(Provider(choose_alternate=True), Repository()).plan(request)

    assert first.source == second.source == "provider"
    assert first.plan.selected_bank_entry_ids != second.plan.selected_bank_entry_ids
    assert records[0].invocation is not None
    assert records[1].invocation is not None
    assert records[0].input_sha256 == records[1].input_sha256
    assert records[0].invocation.input_sha256 == records[1].invocation.input_sha256
    assert records[0].invocation.output_sha256 != records[1].invocation.output_sha256
    assert records[0].plan_sha256 != records[1].plan_sha256


async def test_plan_and_invocation_persistence_roll_back_as_one_transaction() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-atomic",
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
        },
    )
    provider_plan = (await InterviewPlanner().plan(request)).plan

    class Provider:
        async def generate_plan(self, provider_request):
            del provider_request
            return _provider_payload(provider_plan)

    result = await InterviewPlanner(Provider(), Repository()).plan(request)
    assert result.source == "provider"

    class FailingCommitSession:
        def __init__(self) -> None:
            self.pending_rows = []
            self.flush_count = 0
            self.rows_at_commit = 0
            self.rolled_back = False

        def add(self, row) -> None:
            self.pending_rows.append(row)

        async def flush(self) -> None:
            self.flush_count += 1

        async def commit(self) -> None:
            self.rows_at_commit = len(self.pending_rows)
            raise RuntimeError("simulated invocation transaction failure")

        async def rollback(self) -> None:
            self.rolled_back = True
            self.pending_rows.clear()

    session = FailingCommitSession()
    with pytest.raises(RuntimeError, match="simulated invocation transaction failure"):
        await SqlAlchemyPlanRepository(session).save_plan(records[0])  # type: ignore[arg-type]

    assert session.flush_count == 1
    assert session.rows_at_commit == 2
    assert session.rolled_back is True
    assert session.pending_rows == []


async def test_invalid_registry_pricing_does_not_break_plan_persistence() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-invalid-pricing",
        planner_model_role="planner",
        planner_model_version=3,
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
            "params": {},
            "pricing": {
                "input_usd_per_million_tokens": "n/a",
                "output_usd_per_million_tokens": "NaN",
            },
        },
    )
    provider_plan = (await InterviewPlanner().plan(request)).plan

    class UsageProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            return PlannerProviderResult(
                output=_provider_payload(provider_plan),
                input_tokens=100,
                output_tokens=50,
            )

    result = await InterviewPlanner(UsageProvider(), Repository()).plan(request)

    assert result.source == "provider"
    invocation = records[0].invocation
    assert invocation is not None
    assert invocation.cost_microusd == 0
    assert invocation.params_json["pricing_diagnostics"] == {
        "cost_defaulted": True,
        "invalid_keys": [
            "input_usd_per_million_tokens",
            "output_usd_per_million_tokens",
        ],
    }


async def test_failed_and_invalid_planner_calls_record_distinct_outcomes() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-failed",
        planner_model_role="planner",
        planner_model_version=3,
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
        },
    )

    class FailedProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            raise TimeoutError("planner provider timed out")

    failed = await InterviewPlanner(FailedProvider(), Repository()).plan(request)
    assert failed.provider_failure == "TimeoutError"
    assert records[-1].invocation is not None
    assert records[-1].invocation.status == "failed"
    assert records[-1].invocation.error_code == "TimeoutError"

    class InvalidProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            return PlannerProviderResult(
                output={"not": "an interview plan"},
                input_tokens=12,
                output_tokens=4,
            )

    invalid = await InterviewPlanner(InvalidProvider(), Repository()).plan(
        replace(request, reserved_session_id="session-invalid")
    )
    assert invalid.provider_failure == "ValidationError"
    assert records[-1].invocation is not None
    assert records[-1].invocation.status == "validation_failed"
    assert (records[-1].invocation.input_tokens, records[-1].invocation.output_tokens) == (
        12,
        4,
    )
    assert records[-1].invocation.output_sha256 is not None


@pytest.mark.parametrize(
    ("message", "secrets", "diagnostics"),
    [
        (
            "Gemini returned 401 request_id=req-42 "
            f"headers={{'Authorization': 'Bearer {_FAKE_JWT}', "
            f"'x-goog-api-key': '{_FAKE_GOOGLE_API_KEY}'}}",
            (_FAKE_JWT, _FAKE_GOOGLE_API_KEY),
            ("Gemini returned 401", "request_id=req-42", "Authorization", "x-goog-api-key"),
        ),
        (
            "POST https://db-user:db-password@api.example.test/v1/models"
            "?key=url-secret-value&trace=trace-7 returned 503",
            ("db-user", "db-password", "url-secret-value"),
            ("api.example.test/v1/models", "trace=trace-7", "returned 503"),
        ),
        (
            "OAuth exchange failed client_secret='client secret with spaces' "
            f"access_token={_FAKE_OAUTH_TOKEN} request_id=oauth-7",
            ("client secret with spaces", _FAKE_OAUTH_TOKEN),
            ("OAuth exchange failed", "request_id=oauth-7"),
        ),
        (
            f"Provider rejected standalone credential {_FAKE_OPENAI_API_KEY} for request_id=req-9",
            (_FAKE_OPENAI_API_KEY,),
            ("Provider rejected standalone credential", "request_id=req-9"),
        ),
        (
            "TLS auth failed -----BEGIN PRIVATE KEY-----\n"
            "VERY-SECRET-KEY-MATERIAL\n"
            "-----END PRIVATE KEY----- request_id=tls-5",
            ("VERY-SECRET-KEY-MATERIAL",),
            ("TLS auth failed", "request_id=tls-5"),
        ),
    ],
)
def test_safe_error_detail_redacts_credentials_without_losing_diagnostics(
    message: str,
    secrets: tuple[str, ...],
    diagnostics: tuple[str, ...],
) -> None:
    detail = _safe_error_detail(RuntimeError(message))

    assert "[REDACTED]" in detail
    assert all(secret not in detail for secret in secrets)
    assert all(diagnostic in detail for diagnostic in diagnostics)
    assert len(detail) <= 2000


def test_safe_error_detail_cannot_break_failure_persistence_when_str_is_unsafe() -> None:
    class UnsafeStringError(Exception):
        def __str__(self) -> str:
            raise RuntimeError("string conversion failed with api_key=also-sensitive")

    assert _safe_error_detail(UnsafeStringError()) == "Error detail unavailable"


async def test_sensitive_planner_error_is_sanitized_before_invocation_persistence() -> None:
    records: list[PlannerPersistenceRecord] = []

    class Repository:
        async def save_plan(self, record: PlannerPersistenceRecord) -> None:
            records.append(record)

    secret = "transport-secret-123"

    class SensitiveFailureProvider:
        async def generate_plan(self, provider_request):
            del provider_request
            raise TimeoutError(
                "provider transport timed out status=504 "
                f"api_key={secret} request_id=provider-17 retry_after=2"
            )

    request = replace(
        _arjun_request(),
        org_id="org-demo",
        user_id="user-arjun",
        reserved_session_id="session-sensitive-failure",
        planner_model_snapshot={
            "provider": "gemini",
            "model_id": "gemini-3.1-pro-preview",
        },
    )
    result = await InterviewPlanner(SensitiveFailureProvider(), Repository()).plan(request)

    assert result.provider_failure == "TimeoutError"
    invocation = records[0].invocation
    assert invocation is not None
    assert invocation.status == "failed"
    assert invocation.error_detail is not None
    assert secret not in invocation.error_detail
    assert "api_key=[REDACTED]" in invocation.error_detail
    assert "status=504" in invocation.error_detail
    assert "request_id=provider-17" in invocation.error_detail
    assert "retry_after=2" in invocation.error_detail
