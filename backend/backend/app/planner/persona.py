from __future__ import annotations

from backend.app.planner.schemas import PersonaStrategy

_BASE_WEIGHTS = {
    "finances": 1.0,
    "sponsor": 1.0,
    "university_choice": 1.0,
    "academics": 1.0,
    "study_plans": 1.0,
    "post_study_intent": 1.0,
    "ties": 1.0,
    "prior_refusal": 1.0,
    "work": 1.0,
    "security_harm": 1.0,
}

_STRATEGIES = {
    "strict": PersonaStrategy(
        probe_weights={
            **_BASE_WEIGHTS,
            "finances": 1.7,
            "post_study_intent": 1.6,
            "ties": 1.4,
            "sponsor": 1.3,
            "work": 1.2,
            "academics": 0.8,
            "study_plans": 0.85,
            "university_choice": 0.9,
        },
        follow_up_target=2,
        pacing="fast",
    ),
    "neutral": PersonaStrategy(
        probe_weights={
            **_BASE_WEIGHTS,
            "academics": 1.55,
            "study_plans": 1.45,
            "university_choice": 1.35,
            "finances": 1.15,
            "ties": 1.05,
            "post_study_intent": 0.95,
        },
        follow_up_target=1,
        pacing="medium",
    ),
    "warm_probing": PersonaStrategy(
        probe_weights={
            **_BASE_WEIGHTS,
            "study_plans": 1.35,
            "post_study_intent": 1.3,
            "work": 1.25,
            "ties": 1.2,
            "sponsor": 1.15,
            "finances": 0.95,
        },
        follow_up_target=2,
        pacing="measured",
    ),
}


def persona_strategy_for(persona_id: str) -> PersonaStrategy:
    normalized = persona_id.strip().casefold()
    if normalized in _STRATEGIES:
        return _STRATEGIES[normalized]
    if "strict" in normalized:
        return _STRATEGIES["strict"]
    if "warm" in normalized:
        return _STRATEGIES["warm_probing"]
    return _STRATEGIES["neutral"]
