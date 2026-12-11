"""PII scrubbing for corpus material persisted outside Reddit.

The corpus keeps source permalinks for provenance, but identity is not useful to
the extraction or aggregation stages.  These helpers therefore remove Reddit
author metadata and redact common identifiers from every persisted text field.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

REDACTION = "[redacted]"

_EMAIL_RE = re.compile(
    r"(?<![\w@])[^\s@<>()\[\],;:]+@"
    r"(?:[^\s@<>()\[\],;:]+\.)+[^\s@<>()\[\],;:.]{2,}",
    re.IGNORECASE,
)
_REDDIT_USER_RE = re.compile(
    r"(?<![\w/])(?:/?u/)[A-Z0-9_-]{2,32}(?![\w-])",
    re.IGNORECASE,
)
_REDDIT_PROFILE_URL_RE = re.compile(
    r"\b(?:https?://)?(?:www\.|old\.)?reddit\.com/(?:u|user)/[A-Z0-9_-]{2,32}/?",
    re.IGNORECASE,
)
_LABELED_IDENTITY_RE = re.compile(
    r"\b(?:(?:reddit\s+)?(?:username|handle)\s*[:=]\s*(?:@|/?u/)?[A-Z0-9_.-]{2,64}"
    r"|(?:author|user)\s*[:=]\s*(?:@|/?u/)[A-Z0-9_.-]{2,64})",
    re.IGNORECASE,
)
_PERSON_NAME_WORD = (
    r"(?:[A-Z\u00c0-\u00d6\u00d8-\u00de]"
    r"(?:[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u00ff]|['\u2019-]"
    r"(?=[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u00ff]))+"
    r"|[A-Z\u00c0-\u00d6\u00d8-\u00de]\.)"
)
_PERSON_NAME = rf"{_PERSON_NAME_WORD}(?:[ \t]+{_PERSON_NAME_WORD}){{1,3}}"
_LABELED_PERSON_NAME_PATTERNS = (
    re.compile(
        rf"(?P<label>\b(?i:my[ \t]+(?:full[ \t]+)?name[ \t]+is[ \t]+))"
        rf"(?P<name>{_PERSON_NAME})"
    ),
    re.compile(
        rf"^(?P<label>[ \t]*(?:[-*\u2022][ \t]+)?"
        rf"(?i:(?:(?:applicant|student|candidate|interviewee|officer|author|user)"
        rf"[ \t]+)?(?:full[ \t]+)?name)[ \t]*[:=][ \t]*)"
        rf"(?P<name>{_PERSON_NAME})",
        re.MULTILINE,
    ),
)
_INSTITUTION_NAME_MARKERS = frozenset(
    {
        "academy",
        "bank",
        "college",
        "company",
        "consulate",
        "corporation",
        "department",
        "embassy",
        "foundation",
        "hospital",
        "inc",
        "institute",
        "limited",
        "llc",
        "ltd",
        "ministry",
        "school",
        "university",
    }
)
_SOCIAL_HANDLE_RE = re.compile(r"(?<![\w@])@[A-Z0-9_][A-Z0-9_.-]{1,39}", re.IGNORECASE)
_SOCIAL_PROFILE_URL_RE = re.compile(
    r"\b(?:https?://)?(?:www\.)?"
    r"(?:instagram\.com|x\.com|twitter\.com|tiktok\.com|facebook\.com|"
    r"linkedin\.com/in)/[A-Z0-9_.-]+/?(?:\?[^\s]*)?",
    re.IGNORECASE,
)
_PHONE_CANDIDATE_RE = re.compile(r"(?<![\w₹$€£])\+?\d[\d(). \t-]{7,22}\d(?![\w])")
_SSN_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_SEVIS_ID_RE = re.compile(r"\bN\d{10}\b", re.IGNORECASE)
_PASSPORT_ID_RE = re.compile(
    r"\b(passport(?:\s+(?:number|no\.?|#))?\s*[:#=-]?\s*)"
    r"(?=[A-Z0-9]{6,12}\b)(?=[A-Z0-9]*\d)[A-Z0-9]{6,12}\b",
    re.IGNORECASE,
)
_DS160_ID_RE = re.compile(
    r"\b(ds[-\s]?160(?:\s+confirmation)?(?:\s+(?:number|no\.?|id))?\s*[:#=-]?\s*)"
    r"(?=[A-Z0-9]{8,16}\b)(?=[A-Z0-9]*\d)[A-Z0-9]{8,16}\b",
    re.IGNORECASE,
)
_REPEATED_REDACTION_RE = re.compile(
    rf"{re.escape(REDACTION)}(?:[\s,;:/|+-]+{re.escape(REDACTION)})+",
    re.IGNORECASE,
)


def _redact_phone_candidate(match: re.Match[str]) -> str:
    candidate = match.group(0)
    digit_count = sum(character.isdigit() for character in candidate)
    before = match.string[max(0, match.start() - 16) : match.start()].casefold()
    after = match.string[match.end() : match.end() + 12].casefold()
    if re.search(r"(?:₹|\$|€|£|\binr|\busd|\beur|\bgbp|amount|rupees?)\s*$", before):
        return candidate
    if re.match(r"\s*(?:lakh|lac|crore|million|billion)\b", after):
        return candidate
    # Ten digits covers standard US/Indian numbers while avoiding years, dates,
    # dollar values, and short visa/reference numbers.
    if 10 <= digit_count <= 15:
        return REDACTION
    return candidate


def _is_labeled_person_name(match: re.Match[str]) -> bool:
    words = {word.casefold().rstrip(".") for word in match.group("name").split()}
    return words.isdisjoint(_INSTITUTION_NAME_MARKERS)


def _redact_labeled_person_name(match: re.Match[str]) -> str:
    if not _is_labeled_person_name(match):
        return match.group(0)
    return f"{match.group('label')}{REDACTION}"


def _contains_labeled_person_name(text: str) -> bool:
    return any(
        _is_labeled_person_name(match)
        for pattern in _LABELED_PERSON_NAME_PATTERNS
        for match in pattern.finditer(text)
    )


def redact_text(value: str | None) -> str:
    """Return text with common direct identifiers replaced deterministically."""

    if not value:
        return ""
    text = str(value)
    # Match emails before standalone @handles so the two patterns cannot leave a
    # domain fragment behind.
    for pattern in (
        _EMAIL_RE,
        _REDDIT_PROFILE_URL_RE,
        _SOCIAL_PROFILE_URL_RE,
        _REDDIT_USER_RE,
        _LABELED_IDENTITY_RE,
        _SOCIAL_HANDLE_RE,
        _SSN_RE,
        _SEVIS_ID_RE,
    ):
        text = pattern.sub(REDACTION, text)
    for pattern in _LABELED_PERSON_NAME_PATTERNS:
        text = pattern.sub(_redact_labeled_person_name, text)
    text = _PASSPORT_ID_RE.sub(lambda match: f"{match.group(1)}{REDACTION}", text)
    text = _DS160_ID_RE.sub(lambda match: f"{match.group(1)}{REDACTION}", text)
    text = _PHONE_CANDIDATE_RE.sub(_redact_phone_candidate, text)
    return _REPEATED_REDACTION_RE.sub(REDACTION, text)


def is_author_field(key: str) -> bool:
    """Return whether a Reddit/API key carries an author's identity metadata."""

    snake_case = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
    normalized = snake_case.casefold().replace("-", "_").replace(" ", "_")
    return (
        normalized == "author"
        or normalized.startswith("author_")
        or normalized.endswith("_author")
        or normalized.startswith("profile_")
        or "username" in normalized
        or normalized
        in {
            "account_name",
            "approved_by",
            "banned_by",
            "display_name",
            "mod_reason_by",
            "removed_by",
            "user_id",
            "user_reports",
        }
    )


def sanitize_record(value: Any) -> Any:
    """Recursively remove identity keys and scrub all string values.

    Mappings are copied rather than changed in place.  Tuple/list shape is
    retained because Arctic Shift comment trees contain nested list payloads.
    """

    if isinstance(value, Mapping):
        return {
            str(key): sanitize_record(item)
            for key, item in value.items()
            if not is_author_field(str(key))
        }
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, tuple):
        return tuple(sanitize_record(item) for item in value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [sanitize_record(item) for item in value]
    return value


def has_author_fields(value: Any) -> bool:
    """Return ``True`` when any nested mapping still has an identity key."""

    if isinstance(value, Mapping):
        return any(
            is_author_field(str(key)) or has_author_fields(item) for key, item in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(has_author_fields(item) for item in value)
    return False


def contains_direct_identifier(text: str) -> bool:
    """Conservative leak check used immediately before corpus persistence."""

    if _contains_labeled_person_name(text):
        return True
    if any(
        pattern.search(text)
        for pattern in (
            _EMAIL_RE,
            _REDDIT_PROFILE_URL_RE,
            _SOCIAL_PROFILE_URL_RE,
            _REDDIT_USER_RE,
            _LABELED_IDENTITY_RE,
            _SOCIAL_HANDLE_RE,
            _SSN_RE,
            _SEVIS_ID_RE,
            _PASSPORT_ID_RE,
            _DS160_ID_RE,
        )
    ):
        return True
    return any(
        _redact_phone_candidate(match) == REDACTION for match in _PHONE_CANDIDATE_RE.finditer(text)
    )
