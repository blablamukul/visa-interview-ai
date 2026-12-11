from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.planner.context import case_context_value
from backend.app.planner.schemas import MatchedCorpusHeuristic


def match_corpus_heuristics(
    heuristics: Sequence[MatchedCorpusHeuristic],
    *,
    case_context: Mapping[str, Any],
) -> tuple[MatchedCorpusHeuristic, ...]:
    matched = [
        heuristic
        for heuristic in heuristics
        if _profile_matches(heuristic.profile_conditions, case_context)
    ]
    return tuple(
        sorted(
            matched,
            key=lambda item: (
                0 if item.confidence_tier == "high" else 1,
                -item.corroboration_count,
                item.topic,
                item.id,
            ),
        )[:24]
    )


def _profile_matches(conditions: Mapping[str, Any], context: Mapping[str, Any]) -> bool:
    degree_levels = _strings(conditions.get("degree_levels"))
    degree = str(
        case_context_value(
            context,
            "admission.degree_level_normalized",
            case_context_value(context, "admission.degree_level", ""),
        )
    ).casefold()
    if degree_levels and degree not in degree_levels:
        return False

    work_bands = _strings(conditions.get("work_experience_bands"))
    if work_bands and _work_band(context) not in work_bands:
        return False

    funding_types = _strings(conditions.get("funding_types"))
    observed_funding = _funding_types(context)
    if funding_types and not observed_funding.intersection(funding_types):
        return False

    program_fields = _strings(conditions.get("program_fields"))
    program = " ".join(
        str(
            case_context_value(
                context,
                path,
                "",
            )
        ).casefold()
        for path in ("admission.program", "admission.program_major", "academics.degree")
    )
    if program_fields and not any(value in program for value in program_fields):
        return False

    home_countries = _strings(conditions.get("home_countries"))
    home_country = str(
        case_context_value(
            context,
            "identity.home_country",
            case_context_value(context, "personal.home_country", "india"),
        )
    ).casefold()
    if home_countries and home_country not in home_countries:
        return False

    boolean_conditions = {
        "prior_refusal": bool(case_context_value(context, "history.prior_us_refusals_count", 0)),
        "academic_gap": bool(case_context_value(context, "academics.gap_years", 0)),
        "career_change": bool(case_context_value(context, "academics.career_change", False)),
    }
    for key, observed in boolean_conditions.items():
        expected = conditions.get(key)
        if isinstance(expected, bool) and observed is not expected:
            return False
    return True


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value.strip().casefold()} if value.strip() else set()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return set()
    return {str(item).strip().casefold() for item in value if str(item).strip()}


def _work_band(context: Mapping[str, Any]) -> str:
    try:
        months = float(case_context_value(context, "work.total_experience_months", 0) or 0)
    except (TypeError, ValueError):
        months = 0
    if months <= 0:
        return "none"
    if months < 24:
        return "under_2_years"
    if months < 60:
        return "2_to_5_years"
    if months < 120:
        return "5_to_9_years"
    return "10_plus_years"


def _funding_types(context: Mapping[str, Any]) -> set[str]:
    sources = case_context_value(context, "finances.funding_sources", ())
    values = _strings(sources)
    normalized: set[str] = set()
    for value in values:
        if value == "savings":
            normalized.add("self")
        elif value == "sponsor":
            normalized.add("family")
        else:
            normalized.add(value)
    if len(normalized) > 1:
        normalized.add("mixed")
    return normalized
