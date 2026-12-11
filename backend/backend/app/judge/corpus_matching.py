from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

_WORD_RE = re.compile(r"[a-z0-9]+")
_NEGATION_WORDS = frozenset(
    {"cannot", "cant", "lack", "lacks", "lacking", "never", "no", "not", "unable", "without"}
)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "later",
        "me",
        "my",
        "near",
        "of",
        "on",
        "or",
        "please",
        "re",
        "state",
        "tell",
        "that",
        "the",
        "this",
        "to",
        "using",
        "was",
        "were",
        "what",
        "when",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)
_ALIASES = {
    "agree": "match",
    "agreement": "match",
    "america": "us",
    "american": "us",
    "approval": "sanction",
    "approve": "sanction",
    "approved": "sanction",
    "borrowed": "loan",
    "borrowing": "loan",
    "brother": "family",
    "brothers": "family",
    "choose": "choice",
    "chose": "choice",
    "college": "university",
    "compare": "match",
    "compared": "match",
    "comparison": "match",
    "consistent": "consistency",
    "cost": "funding",
    "costs": "funding",
    "cover": "funding",
    "covered": "funding",
    "coverage": "funding",
    "degree": "program",
    "doctorate": "program",
    "employment": "work",
    "expenses": "funding",
    "fees": "funding",
    "fund": "funding",
    "funded": "funding",
    "funds": "funding",
    "h1b": "us",
    "institution": "university",
    "job": "work",
    "major": "program",
    "masters": "program",
    "ms": "program",
    "paid": "funding",
    "pay": "funding",
    "phd": "program",
    "pick": "choice",
    "picked": "choice",
    "relative": "family",
    "relatives": "family",
    "reply": "answer",
    "replies": "answer",
    "response": "answer",
    "responses": "answer",
    "salary": "income",
    "school": "university",
    "select": "choice",
    "selected": "choice",
    "sibling": "family",
    "siblings": "family",
    "sister": "family",
    "sisters": "family",
    "tuition": "funding",
    "usa": "us",
}


def answer_signal_matches(signal: str, transcript: str) -> bool:
    """Conservatively match one corpus trigger against an applicant answer."""

    signal_words = _normalized_words(signal)
    transcript_words = _normalized_words(transcript)
    if not signal_words or not transcript_words:
        return False
    signal_tokens = _semantic_tokens(signal)
    if _negative_polarity_near(signal_words, signal_tokens) != _negative_polarity_near(
        transcript_words,
        signal_tokens,
    ):
        return False
    if _contains_token_sequence(transcript_words, signal_words):
        return True
    transcript_tokens = _semantic_tokens(transcript)
    shared = signal_tokens & transcript_tokens
    return bool(signal_tokens) and len(shared) >= 2 and len(shared) / len(signal_tokens) >= 0.6


def matching_answer_signal_turns(
    heuristic: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> set[str] | None:
    raw_signals = heuristic.get("answer_signals")
    if raw_signals is None:
        return None
    if not isinstance(raw_signals, list) or any(
        not isinstance(signal, str) or not signal.strip() for signal in raw_signals
    ):
        raise ValueError("judge corpus heuristic answer signals must be a list of strings")
    raw_exclusions = heuristic.get("exclusions", [])
    if not isinstance(raw_exclusions, list) or any(
        not isinstance(exclusion, str) or not exclusion.strip() for exclusion in raw_exclusions
    ):
        raise ValueError("judge corpus heuristic exclusions must be a list of strings")
    transcript = payload.get("transcript")
    rows = transcript if isinstance(transcript, list) else []
    matched: set[str] = set()
    for row in rows:
        if (
            not isinstance(row, Mapping)
            or row.get("role") != "user"
            or not isinstance(row.get("turn_id"), str)
            or not isinstance(row.get("transcript"), str)
        ):
            continue
        transcript_text = row["transcript"]
        if any(answer_signal_matches(exclusion, transcript_text) for exclusion in raw_exclusions):
            continue
        if any(answer_signal_matches(signal, transcript_text) for signal in raw_signals):
            matched.add(row["turn_id"])
    return matched


def _contains_token_sequence(haystack: Sequence[str], needle: Sequence[str]) -> bool:
    if len(needle) > len(haystack):
        return False
    width = len(needle)
    return any(
        list(haystack[index : index + width]) == list(needle)
        for index in range(len(haystack) - width + 1)
    )


def _normalized_words(value: str) -> list[str]:
    normalized = value.casefold().replace("\u2019", "'")
    normalized = re.sub(r"\b(?:can't|cant)\b", "cannot", normalized)
    normalized = re.sub(r"\b(?:won't|wont)\b", "will not", normalized)
    normalized = re.sub(r"n't\b", " not", normalized)
    return _WORD_RE.findall(normalized)


def _negative_polarity_near(words: Sequence[str], signal_tokens: set[str]) -> bool:
    if not signal_tokens:
        return False
    for index, word in enumerate(words):
        if word not in _NEGATION_WORDS:
            continue
        window = " ".join(words[max(0, index - 1) : index + 5])
        if _semantic_tokens(window) & signal_tokens:
            return True
    return False


def _semantic_tokens(value: str) -> set[str]:
    normalized = re.sub(r"\bunited\s+states\b", "us", value.casefold())
    normalized = re.sub(r"\bu\s+s\b", "us", normalized)
    normalized = re.sub(r"\bhow\s+much\b", "amount", normalized)
    tokens: set[str] = set()
    for raw in _normalized_words(normalized):
        if len(raw) <= 1 or raw in _STOPWORDS:
            continue
        token = _ALIASES.get(raw, raw)
        if len(token) > 5 and token.endswith("ing"):
            token = token[:-3]
        elif len(token) > 4 and token.endswith("ed"):
            token = token[:-2]
        elif len(token) > 4 and token.endswith("s") and not token.endswith(("ss", "us")):
            token = token[:-1]
        token = _ALIASES.get(token, token)
        if token and token not in _STOPWORDS:
            tokens.add(token)
    return tokens
