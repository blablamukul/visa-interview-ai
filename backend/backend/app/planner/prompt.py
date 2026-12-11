from __future__ import annotations

import json

from backend.app.planner.schemas import InterviewPlan

BASE_OFFICER_RULES = """You are a simulated F1 visa interview officer.
Stay in character for the entire session. Ask concise questions and normally use one or two
sentences per turn. Never give feedback, coaching, encouragement, or answer suggestions during
the interview. When the runtime tells you the plan is complete, choose and announce exactly one
simulated verdict in character: either "Your visa is approved." or "I cannot approve your visa
under section 214(b)." Never announce both. Never claim real government authority. If asked for
feedback, deflect
in character: I ask the questions here. The plan is a scaffold: follow its ranked risks and traps,
but improvise a short follow-up when the applicant's actual answer requires it. Only the runtime
may end the session."""


def assemble_officer_prompt(plan: InterviewPlan, persona_prompt_fragment: str) -> str:
    persona = persona_prompt_fragment.strip()
    if not persona:
        raise ValueError("persona prompt fragment must not be empty")
    runtime_plan = plan.model_dump(
        mode="json",
        include={
            "plan_id",
            "persona_id",
            "persona_strategy",
            "time_budget_sec",
            "opening",
            "probe_areas",
            "traps",
            "interruption_policy",
            "closing_behavior",
            "history_notes",
            "exclusions",
            "matched_corpus_heuristics",
        },
    )
    rendered_plan = json.dumps(runtime_plan, sort_keys=True, separators=(",", ":"))
    return f"{BASE_OFFICER_RULES}\n\nPERSONA\n{persona}\n\nINTERVIEW PLAN (JSON)\n{rendered_plan}"
