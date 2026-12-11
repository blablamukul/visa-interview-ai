from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class UniversityRankingTier:
    value: str
    confidence: float


_KNOWN_TIERS = {
    "cedar vale university": "teaching_focused",
    "middlebrook state university": "regional_mid",
    "northbridge institute of biosciences": "research_specialist",
}


def derive_university_ranking_tier(university: str) -> UniversityRankingTier:
    normalized = " ".join(university.casefold().split())
    if normalized in _KNOWN_TIERS:
        return UniversityRankingTier(_KNOWN_TIERS[normalized], 1.0)

    if re.search(r"\b(research|biosciences?|institute of technology)\b", normalized):
        return UniversityRankingTier("research_specialist", 0.7)
    if re.search(r"\b(state|regional|polytechnic)\b", normalized):
        return UniversityRankingTier("regional_mid", 0.65)
    if re.search(r"\b(college|teaching|community)\b", normalized):
        return UniversityRankingTier("teaching_focused", 0.65)
    return UniversityRankingTier("unclassified", 0.4)
