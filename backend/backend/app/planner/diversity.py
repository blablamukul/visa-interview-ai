from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from backend.app.planner.schemas import InterviewPlan

_WORD_RE = re.compile(r"[a-z0-9]+")
_NEAR_DUPLICATE_SEQUENCE_THRESHOLD = 0.82
_NEAR_DUPLICATE_TOKEN_THRESHOLD = 0.75
DEFAULT_MAX_NEAR_DUPLICATE_FRACTION = 0.25
_QUESTION_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "are",
        "did",
        "do",
        "for",
        "have",
        "how",
        "is",
        "of",
        "plan",
        "the",
        "this",
        "to",
        "what",
        "why",
        "will",
        "you",
        "your",
    }
)
_TOKEN_ALIASES = {
    "chosen": "choose",
    "college": "university",
    "finance": "fund",
    "funding": "fund",
    "paid": "fund",
    "pay": "fund",
    "school": "university",
    "selected": "choose",
    "studies": "study",
}


@dataclass(frozen=True, slots=True)
class PlanDiversityReport:
    first_question_count: int
    second_question_count: int
    near_duplicate_pairs: tuple[tuple[str, str], ...]
    near_duplicate_fraction: float
    maximum_fraction: float
    passes: bool


def normalize_question(value: str) -> str:
    return " ".join(_WORD_RE.findall(value.casefold()))


def questions_are_near_duplicates(left: str, right: str) -> bool:
    normalized_left = normalize_question(left)
    normalized_right = normalize_question(right)
    if not normalized_left or not normalized_right:
        return False
    if normalized_left == normalized_right:
        return True
    left_tokens = set(normalized_left.split())
    right_tokens = set(normalized_right.split())
    union = left_tokens | right_tokens
    token_similarity = len(left_tokens & right_tokens) / len(union) if union else 0.0
    sequence_similarity = SequenceMatcher(
        None,
        normalized_left,
        normalized_right,
        autojunk=False,
    ).ratio()
    semantic_left = _semantic_tokens(normalized_left)
    semantic_right = _semantic_tokens(normalized_right)
    semantic_union = semantic_left | semantic_right
    semantic_similarity = (
        len(semantic_left & semantic_right) / len(semantic_union) if semantic_union else 0.0
    )
    return (
        sequence_similarity >= _NEAR_DUPLICATE_SEQUENCE_THRESHOLD
        or token_similarity >= _NEAR_DUPLICATE_TOKEN_THRESHOLD
        or (
            min(len(semantic_left), len(semantic_right)) >= 2
            and semantic_similarity >= _NEAR_DUPLICATE_TOKEN_THRESHOLD
        )
    )


def _semantic_tokens(normalized_question: str) -> set[str]:
    return {
        _TOKEN_ALIASES.get(token, token)
        for token in normalized_question.split()
        if token not in _QUESTION_STOP_WORDS
    }


def plan_questions(plan: InterviewPlan) -> tuple[str, ...]:
    questions = [plan.opening]
    for area in plan.probe_areas:
        questions.extend(area.questions)
        questions.extend(branch.question for branch in area.follow_up_branches)
    questions.extend(trap.setup for trap in plan.traps)
    questions.extend(trap.probe for trap in plan.traps)
    return tuple(dict.fromkeys(question.strip() for question in questions if question.strip()))


def _primary_plan_questions(plan: InterviewPlan) -> tuple[str, ...]:
    questions = [plan.opening]
    questions.extend(
        question
        for area in plan.probe_areas
        if area.area != "security_harm"
        for question in area.questions
    )
    return tuple(dict.fromkeys(question.strip() for question in questions if question.strip()))


def measure_plan_diversity(
    first: InterviewPlan,
    second: InterviewPlan,
    *,
    maximum_fraction: float = DEFAULT_MAX_NEAR_DUPLICATE_FRACTION,
) -> PlanDiversityReport:
    if not 0 <= maximum_fraction <= 1:
        raise ValueError("maximum diversity overlap fraction must be between zero and one")
    # Contingent follow-ups and server-canonical traps are not guaranteed to be
    # spoken. The acceptance metric compares the primary question selection.
    first_questions = _primary_plan_questions(first)
    second_questions = _primary_plan_questions(second)
    remaining = list(second_questions)
    pairs: list[tuple[str, str]] = []
    for question in first_questions:
        match_index = next(
            (
                index
                for index, candidate in enumerate(remaining)
                if questions_are_near_duplicates(question, candidate)
            ),
            None,
        )
        if match_index is None:
            continue
        pairs.append((question, remaining.pop(match_index)))
    denominator = min(len(first_questions), len(second_questions))
    fraction = len(pairs) / denominator if denominator else 0.0
    return PlanDiversityReport(
        first_question_count=len(first_questions),
        second_question_count=len(second_questions),
        near_duplicate_pairs=tuple(pairs),
        near_duplicate_fraction=fraction,
        maximum_fraction=maximum_fraction,
        passes=fraction <= maximum_fraction,
    )
