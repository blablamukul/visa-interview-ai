from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.planner.diversity import questions_are_near_duplicates

_SECURITY_STUBS: tuple[dict[str, Any], ...] = (
    {
        "id": "stub-security-past-harm-or-persecution",
        "version": 2,
        "visa_type": "F1",
        "category": "security_screening",
        "question_text": "Are you being harmed in your home country?",
        "intent": (
            "Fallback stub for the observed past-or-current harm and persecution screening."
        ),
        "follow_up_chains": [
            {
                "when": "answer_is_not_a_clear_no",
                "question": (
                    "Please answer yes or no: have you experienced harm, mistreatment, "
                    "persecution, or threats in your home country?"
                ),
            }
        ],
        "trigger_conditions": {"all": [], "any": []},
        "red_flag_mappings": {},
        "difficulty": 1,
        "active": True,
        "archetypes": ["all_applicants"],
        "source_notes": (
            '{"schema_version":2,"source":"planner_stub",'
            '"grounded_in_archetype":"cqa_b877a526ebd4b2079ce593e4","stub":true}'
        ),
        "corpus_metadata": {
            "schema_version": 2,
            "source": "planner_stub",
            "grounded_in_archetype": "cqa_b877a526ebd4b2079ce593e4",
            "stub": True,
            "security_kind": "past_harm_or_persecution",
            "variant_rank": 0,
        },
    },
    {
        "id": "stub-security-past-harm-or-persecution-alternate",
        "version": 2,
        "visa_type": "F1",
        "category": "security_screening",
        "question_text": "Have you faced any harm or mistreatment in India?",
        "intent": (
            "Fallback stub variant for observed past-or-current harm and persecution screening."
        ),
        "follow_up_chains": [
            {
                "when": "answer_is_not_a_clear_no",
                "question": (
                    "Please answer directly: have you ever been harmed, threatened, or "
                    "mistreated in India?"
                ),
            }
        ],
        "trigger_conditions": {"all": [], "any": []},
        "red_flag_mappings": {},
        "difficulty": 1,
        "active": True,
        "archetypes": ["all_applicants"],
        "source_notes": (
            '{"schema_version":2,"source":"planner_stub",'
            '"grounded_in_archetype":"cqa_f7506b593ac5a6545e37b71d","stub":true}'
        ),
        "corpus_metadata": {
            "schema_version": 2,
            "source": "planner_stub",
            "grounded_in_archetype": "cqa_f7506b593ac5a6545e37b71d",
            "stub": True,
            "security_kind": "past_harm_or_persecution",
            "variant_rank": 1,
        },
    },
    {
        "id": "stub-security-return-harm-or-persecution",
        "version": 2,
        "visa_type": "F1",
        "category": "security_screening",
        "question_text": "Do you fear returning to your home country?",
        "intent": "Fallback stub for the observed feared-harm-on-return screening.",
        "follow_up_chains": [
            {
                "when": "answer_is_not_a_clear_no",
                "question": (
                    "Please answer yes or no: do you fear harm, mistreatment, or persecution "
                    "if you return to your home country?"
                ),
            }
        ],
        "trigger_conditions": {"all": [], "any": []},
        "red_flag_mappings": {},
        "difficulty": 1,
        "active": True,
        "archetypes": ["all_applicants"],
        "source_notes": (
            '{"schema_version":2,"source":"planner_stub",'
            '"grounded_in_archetype":"cqa_7ded975b01703a606f2ead73","stub":true}'
        ),
        "corpus_metadata": {
            "schema_version": 2,
            "source": "planner_stub",
            "grounded_in_archetype": "cqa_7ded975b01703a606f2ead73",
            "stub": True,
            "security_kind": "return_harm_or_persecution",
            "variant_rank": 0,
        },
    },
    {
        "id": "stub-security-return-harm-or-persecution-alternate",
        "version": 2,
        "visa_type": "F1",
        "category": "security_screening",
        "question_text": (
            "Do you think you'll experience any harm or mistreatment in India if you returned?"
        ),
        "intent": "Fallback stub variant for observed feared-harm-on-return screening.",
        "follow_up_chains": [
            {
                "when": "answer_is_not_a_clear_no",
                "question": (
                    "Please answer directly: would you be harmed, threatened, or mistreated "
                    "if you returned to India?"
                ),
            }
        ],
        "trigger_conditions": {"all": [], "any": []},
        "red_flag_mappings": {},
        "difficulty": 1,
        "active": True,
        "archetypes": ["all_applicants"],
        "source_notes": (
            '{"schema_version":2,"source":"planner_stub",'
            '"grounded_in_archetype":"cqa_1362cebbd91f35393988252e","stub":true}'
        ),
        "corpus_metadata": {
            "schema_version": 2,
            "source": "planner_stub",
            "grounded_in_archetype": "cqa_1362cebbd91f35393988252e",
            "stub": True,
            "security_kind": "return_harm_or_persecution",
            "variant_rank": 1,
        },
    },
)

REQUIRED_SECURITY_KINDS = (
    "past_harm_or_persecution",
    "return_harm_or_persecution",
)
_MINIMUM_KIND_DEPTH = 2

_RETURN_HARM_OR_PERSECUTION_PATTERN = re.compile(
    r"\b(?:fear|afraid|compelled|threatened|unsafe)\b.{0,60}"
    r"\b(?:return(?:ed|ing)?|go(?:ing|ne)?\s+back)\b|"
    r"\b(?:return(?:ed|ing)?|go(?:ing|ne)?\s+back)\b.{0,60}"
    r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|threat(?:en(?:ed|ing)?)?|"
    r"persecut(?:ed|ion)|discriminat(?:ed|ion)|unsafe|danger)\b|"
    r"\b(?:will|would|could|might|do\s+you\s+think)\b.{0,60}"
    r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|threat(?:en(?:ed|ing)?)?|"
    r"persecut(?:ed|ion)|discriminat(?:ed|ion)|unsafe|danger)\b.{0,60}\b(?:if|when)\b"
    r".{0,30}\b(?:return(?:ed|ing)?|go(?:ing|ne)?\s+back)\b",
    re.IGNORECASE,
)
_PAST_HARM_OR_PERSECUTION_PATTERN = re.compile(
    r"\b(?:have|had|did|are|were)\s+you\b.{0,60}"
    r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|threat(?:en(?:ed|ing)?)?|"
    r"persecut(?:ed|ion)|discriminat(?:ed|ion))\b|"
    r"\b(?:face|faced|facing|experience|experienced)\b.{0,40}"
    r"\b(?:harm|threat|mistreatment|persecution|discrimination)\b|"
    r"\bdo\s+you\s+(?:feel\s+)?threatened\b|"
    r"\bany\s+(?:type\s+of\s+)?(?:harm|threat|mistreatment|persecution|"
    r"discrimination)\b",
    re.IGNORECASE,
)


def with_security_screening_stub(
    question_bank: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    entries = list(question_bank)
    existing_ids = {str(entry.get("id") or "") for entry in entries}
    by_kind: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for entry in entries:
        kind = security_question_kind(entry)
        if kind:
            by_kind[kind].append(entry)
    for kind in REQUIRED_SECURITY_KINDS:
        for stub in (item for item in _SECURITY_STUBS if security_kind(item) == kind):
            if len(by_kind[kind]) >= _MINIMUM_KIND_DEPTH:
                break
            if stub["id"] in existing_ids:
                continue
            if any(
                questions_are_near_duplicates(
                    str(stub["question_text"]),
                    str(existing.get("question_text") or ""),
                )
                for existing in by_kind[kind]
            ):
                continue
            entries.append(stub)
            existing_ids.add(str(stub["id"]))
            by_kind[kind].append(stub)
    return tuple(entries)


def is_security_entry(entry: Mapping[str, Any]) -> bool:
    category = str(entry.get("category") or "").casefold()
    return category.startswith("security") or security_kind(entry) is not None


def security_kind(entry: Mapping[str, Any]) -> str | None:
    metadata = entry.get("corpus_metadata")
    metadata_kind = ""
    detected_question_kind = security_question_kind(entry)
    if detected_question_kind:
        return detected_question_kind
    evidence: list[str] = []
    if isinstance(metadata, Mapping):
        metadata_kind = str(metadata.get("security_kind") or "")
        evidence.append(str(metadata.get("canonical_question") or ""))
        variants = metadata.get("phrasing_variants")
        if isinstance(variants, Sequence) and not isinstance(variants, (str, bytes)):
            evidence.extend(str(value) for value in variants)
    detected_kind = security_kind_from_text(" ".join(evidence))
    if detected_kind:
        return detected_kind
    return metadata_kind or None


def security_question_kind(entry: Mapping[str, Any]) -> str | None:
    """Classify the exact question that the officer would ask."""

    return security_kind_from_text(
        str(entry.get("rendered_question") or entry.get("question_text") or "")
    )


def security_kind_from_text(text: str) -> str | None:
    """Classify the two corpus-observed screening intents, with return taking precedence."""

    normalized = unicodedata.normalize("NFKC", text)
    if _RETURN_HARM_OR_PERSECUTION_PATTERN.search(normalized):
        return "return_harm_or_persecution"
    if _PAST_HARM_OR_PERSECUTION_PATTERN.search(normalized):
        return "past_harm_or_persecution"
    return None
