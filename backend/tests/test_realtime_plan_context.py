from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.planner import InterviewPlan
from backend.app.realtime.plan_context import (
    RealtimePlanContextError,
    SqlAlchemyRealtimePlanContextLoader,
    build_realtime_plan_context,
)


def _plan() -> InterviewPlan:
    return InterviewPlan.model_validate(
        {
            "schema_version": 1,
            "plan_id": "plan_0123456789abcdef01234567",
            "case_file_id": "case-arjun",
            "case_file_version": 2,
            "visa_type": "F1",
            "persona_id": "strict",
            "time_budget_sec": 240,
            "opening": "Pass your passport. Why are you going to the United States?",
            "probe_areas": [
                {
                    "area": "finances",
                    "risk_rationale": "The loan figures must remain exact across the interview.",
                    "questions": ["What is the exact sanctioned education-loan amount?"],
                    "follow_up_branches": {"vague_answer": "Give me the exact amount."},
                    "wants": ["exact loan amount"],
                    "bank_entry_ids": ["F1-FI-006"],
                },
                {
                    "area": "university_choice",
                    "risk_rationale": "The university choice must use specific program evidence.",
                    "questions": ["Why Middlebrook State University?"],
                    "follow_up_branches": {"generic_answer": "What is specific there?"},
                    "wants": ["university-specific reason"],
                    "bank_entry_ids": ["F1-UC-001"],
                },
                {
                    "area": "academics",
                    "risk_rationale": "The recorded gap year needs a concise explanation.",
                    "questions": ["What did you do during your gap year?"],
                    "follow_up_branches": {"vague_answer": "Give me dates and activities."},
                    "wants": ["exact gap-year activity"],
                    "bank_entry_ids": ["F1-AC-001"],
                },
                {
                    "area": "post_study_intent",
                    "risk_rationale": "The return plan needs a concrete India-based role.",
                    "questions": ["What will you do in India after graduation?"],
                    "follow_up_branches": {"generic_answer": "Name the role and location."},
                    "wants": ["specific India return plan"],
                    "bank_entry_ids": ["F1-PS-001"],
                },
            ],
            "traps": [
                {
                    "id": "loan_amount_conflict",
                    "setup": "Ask for the sanctioned amount early.",
                    "probe": "Ask for the amount again near the end.",
                    "ground_truth": "The case has INR 3.8M and INR 4M claims.",
                    "checks": "The applicant must reconcile the two claims.",
                }
            ],
            "interruption_policy": {"patience_sec": 11, "style": "terse direct re-ask"},
            "closing_behavior": "End abruptly and never speak a verdict aloud.",
            "history_notes": "No prior sessions; establish a baseline.",
            "archetypes": ["loan_funded", "planted_financial_conflict"],
            "selected_bank_entry_ids": [
                "F1-FI-006",
                "F1-UC-001",
                "F1-AC-001",
                "F1-PS-001",
            ],
        }
    )


def _rows():
    plan = _plan()
    plan_row = SimpleNamespace(
        id=plan.plan_id,
        org_id="org-arjun",
        user_id="user-arjun",
        reserved_session_id="session-arjun",
        case_file_id=plan.case_file_id,
        case_file_version=plan.case_file_version,
        persona_id=plan.persona_id,
        persona_version=1,
        session_kind="interview",
        status="ready",
        plan_schema_version=1,
        time_budget_sec=240,
        plan_json=plan.model_dump(mode="json"),
    )
    persona_row = SimpleNamespace(
        id="strict",
        version=1,
        display_name="Strict",
        temperament="Terse, skeptical, and fast.",
        prompt_fragment=(
            "Conduct a visa interview simulation. Stay in character, use one or two sentences, "
            "never coach, give feedback, encourage the applicant, or speak a verdict. Never "
            "claim real government authority. If asked for feedback, say I ask the questions "
            "here and continue with the interview."
        ),
        patience_ms=11_000,
        want_grace_ms=7_000,
        interruption_style="terse direct re-ask",
        pace="fast",
        provider_voices={
            "gemini-3.1-flash-live-preview": "Charon",
            "gpt-realtime-2.1": "cedar",
            "gpt-realtime-2.1-mini": "cedar",
            "gpt-realtime-2": "cedar",
        },
        default_realism="standard",
        active=True,
    )
    case_row = SimpleNamespace(
        case_file_id="case-arjun",
        org_id="org-arjun",
        version=2,
        schema_version=1,
        claim_ids=["claim-loan-doc", "claim-loan-user"],
        resolved_data={"identity": {"full_name": "Arjun Mehta"}},
        conflicts=[{"field_key": "finances.education_loan", "status": "unresolved"}],
        archetypes=["loan_funded", "planted_financial_conflict"],
        completeness=100,
        content_sha256="b" * 64,
    )
    return plan_row, persona_row, case_row


def test_context_assembles_only_persona_and_compact_plan_for_the_provider() -> None:
    plan_row, persona_row, case_row = _rows()

    context = build_realtime_plan_context(
        plan_row=plan_row,
        persona_row=persona_row,
        case_version_row=case_row,
        expected_plan_id=plan_row.id,
        expected_session_id="session-arjun",
        expected_org_id="org-arjun",
        expected_user_id="user-arjun",
    )

    assert context.plan.plan_id == plan_row.id
    assert context.case_file_version == 2
    assert context.persona_version == 1
    assert context.voice_for("gemini-3.1-flash-live-preview") == "Charon"
    assert context.voice_for("gpt-realtime-2.1-mini") == "cedar"
    assert context.plan.opening in context.system_instruction
    assert "terse direct re-ask" in context.system_instruction
    assert "Arjun Mehta" not in context.system_instruction
    assert context.prompt_snapshot["sha256"] == context.prompt_snapshot_sha256
    assert context.case_snapshot["resolved_data"]["identity"]["full_name"] == "Arjun Mehta"


@pytest.mark.parametrize(
    ("field", "value", "code"),
    (
        ("org_id", "other-org", "plan_not_found"),
        ("user_id", "other-user", "plan_not_found"),
        ("reserved_session_id", "other-session", "plan_not_found"),
        ("status", "pending", "plan_not_ready"),
    ),
)
def test_context_rejects_unowned_unreserved_or_unready_plan(
    field: str,
    value: str,
    code: str,
) -> None:
    plan_row, persona_row, case_row = _rows()
    setattr(plan_row, field, value)

    with pytest.raises(RealtimePlanContextError) as failure:
        build_realtime_plan_context(
            plan_row=plan_row,
            persona_row=persona_row,
            case_version_row=case_row,
            expected_plan_id="plan_0123456789abcdef01234567",
            expected_session_id="session-arjun",
            expected_org_id="org-arjun",
            expected_user_id="user-arjun",
        )

    assert failure.value.code == code


@pytest.mark.asyncio
async def test_sql_loader_scopes_plan_to_plan_session_tenant_and_user() -> None:
    plan_row, persona_row, case_row = _rows()

    class FakeSession:
        def __init__(self) -> None:
            self.rows = [plan_row, persona_row, case_row]
            self.statements = []

        async def scalar(self, statement):
            self.statements.append(statement)
            return self.rows.pop(0)

    db = FakeSession()
    context = await SqlAlchemyRealtimePlanContextLoader(db).load(  # type: ignore[arg-type]
        plan_id=plan_row.id,
        session_id="session-arjun",
        org_id="org-arjun",
        user_id="user-arjun",
    )

    assert context.plan.plan_id == plan_row.id
    assert len(db.statements) == 3
    plan_parameters = set(db.statements[0].compile().params.values())
    assert {
        plan_row.id,
        "session-arjun",
        "org-arjun",
        "user-arjun",
    } <= plan_parameters
