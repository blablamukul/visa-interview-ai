"""Deterministic first-pass filtering for harvested F-1 Reddit posts."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from .pii import contains_direct_identifier, redact_text

PostType = Literal[
    "interview_experience",
    "tips",
    "question_compilation",
    "rejection_analysis",
    "officer_ama",
    "discussion",
]
PrimaryVisaScope = Literal["f1", "other", "unclear"]

PII_SCRUB_VERSION = "regex-v2"
MINIMUM_SIGNAL_SCORE = 7
MAXIMUM_SIGNAL_SCORE = 24

_EXPLICIT_F1_CONTEXT = re.compile(r"\bf[\s-]?1(?:\s+visa)?\b", re.IGNORECASE)
_PRIMARY_NON_F1_TITLE = re.compile(
    r"(?:^|[\-:|])\s*(?:h[\s-]?1b?|j[\s-]?1|b[\s-]?1(?:\s*/\s*b[\s-]?2)?|"
    r"b[\s-]?2|l[\s-]?1|o[\s-]?1|k[\s-]?1|f[\s-]?2|m[\s-]?1)"
    r"(?:\s+visa)?\b|"
    r"\b(?:h[\s-]?1b?|j[\s-]?1|b[\s-]?1(?:\s*/\s*b[\s-]?2)?|b[\s-]?2|"
    r"l[\s-]?1|o[\s-]?1|k[\s-]?1|f[\s-]?2|m[\s-]?1)\s+"
    r"(?:visa\s+)?(?:interview|experience|appointment|refusal|rejection|approved|denied)\b",
    re.IGNORECASE,
)
_GENERIC_STUDENT_CONTEXT = re.compile(
    r"\b(?:student\s+visa|study\s+visa|international\s+student)\b",
    re.IGNORECASE,
)
_US_ABBREVIATION = re.compile(r"\b(?:US|USA)\b|\bU\.S\.(?=\s|$)")
_US_WORD_CONTEXT = re.compile(r"\b(?:united\s+states|american)\b", re.IGNORECASE)
_INTERVIEW_CONTEXT = re.compile(
    r"\b(?:visa\s+interview|consular\s+interview|interviewed|consulat(?:e|ion)|"
    r"visa\s+officer|consular\s+officer|\bvo\b|embassy\s+interview)\b",
    re.IGNORECASE,
)
_OPERATIONAL_NOISE = re.compile(
    r"\b(?:opt|cpt|ead|sevis\s+transfer|appointment\s+slot|portal\s+error|"
    r"premium\s+processing|i-?765|stem\s+extension)\b",
    re.IGNORECASE,
)
_EMPTY_BODY_MARKERS = frozenset({"", "[deleted]", "[removed]", "deleted", "removed"})
_STRONG_TRANSCRIPT_SIGNALS = frozenset({"dialogue_transcript", "first_person_questions"})


@dataclass(frozen=True, slots=True)
class Classification:
    """Stable result used by both harvesting and database loading."""

    post_type: PostType
    relevance_score: float
    signal_score: int
    selected: bool
    matched_signals: tuple[str, ...]

    @property
    def score(self) -> float:
        """Backward-friendly alias for the normalized relevance score."""

        return self.relevance_score

    @property
    def has_strong_transcript_signal(self) -> bool:
        return bool(_STRONG_TRANSCRIPT_SIGNALS.intersection(self.matched_signals))

    @property
    def evidence_tier(self) -> int:
        """Return a deterministic extraction-priority tier, highest first."""

        if self.post_type == "officer_ama":
            return 4
        if self.has_strong_transcript_signal:
            return 3
        if self.post_type in {
            "interview_experience",
            "question_compilation",
            "rejection_analysis",
        }:
            return 2
        if self.post_type == "tips":
            return 1
        return 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "post_type": self.post_type,
            "relevance_score": self.relevance_score,
            "signal_score": self.signal_score,
            "selected": self.selected,
            "matched_signals": list(self.matched_signals),
            "evidence_tier": self.evidence_tier,
            "has_strong_transcript_signal": self.has_strong_transcript_signal,
        }


def _matches(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None


def _category_scores(text: str) -> tuple[dict[PostType, int], list[str]]:
    scores: dict[PostType, int] = {
        "interview_experience": 0,
        "tips": 0,
        "question_compilation": 0,
        "rejection_analysis": 0,
        "officer_ama": 0,
        "discussion": 1,
    }
    signals: list[str] = []

    rules: tuple[tuple[PostType, str, int, str], ...] = (
        (
            "interview_experience",
            r"\b(?:visa\s+)?interview\s+experience\b|\bmy\s+(?:f[\s-]?1\s+)?interview\b",
            7,
            "experience_label",
        ),
        (
            "interview_experience",
            r"(?:^|\n)\s*(?:vo|officer)\s*[:\-].*(?:\n|$)",
            5,
            "dialogue_transcript",
        ),
        (
            "interview_experience",
            r"\b(?:asked\s+me|the\s+officer\s+asked|at\s+the\s+window)\b",
            3,
            "first_person_questions",
        ),
        (
            "interview_experience",
            r"\b(?:approved|visa\s+granted|refused|rejected|denied)\b|\b214\s*\(?b\)?",
            2,
            "outcome_reported",
        ),
        (
            "rejection_analysis",
            r"\b214\s*\(?b\)?",
            7,
            "section_214b",
        ),
        (
            "rejection_analysis",
            r"\b(?:visa\s+)?(?:refus(?:ed|al)|reject(?:ed|ion)|deni(?:ed|al))\b",
            4,
            "refusal",
        ),
        (
            "question_compilation",
            r"\b(?:questions?\s+(?:they\s+)?asked|interview\s+questions?|"
            r"questions?\s+for\s+f[\s-]?1)\b",
            5,
            "question_list",
        ),
        (
            "question_compilation",
            r"\b(?:list|common|frequent(?:ly)?|compilation|bank)\s+(?:of\s+)?questions?\b",
            5,
            "question_compilation",
        ),
        (
            "tips",
            r"\b(?:tips?|advice|guide|dos?\s+and\s+don'?ts?|lessons?\s+learned)\b",
            6,
            "advice_label",
        ),
        (
            "tips",
            r"\b(?:how\s+to\s+(?:prepare|answer)|preparation|mock\s+interview|"
            r"documents?\s+to\s+carry)\b",
            3,
            "preparation_guidance",
        ),
    )
    for post_type, pattern, points, label in rules:
        if _matches(pattern, text):
            scores[post_type] += points
            signals.append(label)

    if scores["rejection_analysis"] >= 4 and _matches(
        r"\b(?:why|reason|analysis|what\s+went\s+wrong|red\s+flag|mistake)\b",
        text,
    ):
        scores["rejection_analysis"] += 3
        signals.append("causal_analysis")

    officer_identity = _matches(
        r"\b(?:(?:former|retired|ex)\s+|ex-)(?:us\s+)?(?:consular|visa)\s+officer\b|"
        r"\bi\s+(?:worked|work|served|serve)\s+(?:as|at|in)\s+(?:a\s+)?"
        r"(?:us\s+)?(?:consular\s+officer|visa\s+officer|consulate)\b",
        text,
    )
    ama = _matches(r"\bama\b|\bask\s+me\s+anything\b|\bi\s+will\s+answer\b", text)
    if officer_identity:
        signals.append("officer_identity")
    if ama:
        signals.append("ama")
    if officer_identity and ama:
        scores["officer_ama"] = 13
    if text.count("?") >= 4:
        scores["question_compilation"] += 3
        signals.append("multiple_questions")
    return scores, signals


def classify_text(
    title: str,
    body: str = "",
    *,
    subreddit: str = "",
    minimum_signal_score: int = MINIMUM_SIGNAL_SCORE,
) -> Classification:
    """Classify title/body without a model call or mutable external state."""

    clean_title = title.strip()
    clean_body = body.strip()
    body_available = clean_body.casefold() not in _EMPTY_BODY_MARKERS
    text = f"{clean_title}\n{clean_body if body_available else ''}"
    primary_visa_scope = classify_primary_visa_scope(
        clean_title,
        clean_body if body_available else "",
        subreddit=subreddit,
    )
    title_is_non_f1_primary = bool(_PRIMARY_NON_F1_TITLE.search(clean_title))
    # r/f1visa supplies a deterministic F-1 scope signal. Broader visa
    # subreddits must name F-1 explicitly; generic "student visa" language is
    # too noisy and previously admitted large numbers of J-1/B-1/B-2 posts.
    f1_context = primary_visa_scope == "f1"
    interview_context = bool(_INTERVIEW_CONTEXT.search(text))
    scores, signals = _category_scores(text)
    experience_without_body = not body_available and scores["interview_experience"] > 0
    if experience_without_body:
        scores["interview_experience"] = 0
        signals.append("missing_experience_body")
    if title_is_non_f1_primary:
        signals.append("non_f1_primary_title")

    context_score = 0
    if f1_context:
        context_score += 3
        signals.append("f1_context")
    if interview_context:
        context_score += 3
        signals.append("interview_context")
    if _matches(r"\b(?:interview|officer|consulate|embassy)\b|\b214\s*\(?b\)?", text):
        context_score += 1

    # A scheduling/OPT post in an F-1 subreddit is not interview evidence.  The
    # penalty is applied only when no interview signal is present.
    noise_penalty = 4 if _OPERATIONAL_NOISE.search(text) else 0
    if noise_penalty:
        signals.append("operational_noise")

    priority: tuple[PostType, ...] = (
        "officer_ama",
        "interview_experience",
        "rejection_analysis",
        "question_compilation",
        "tips",
        "discussion",
    )
    post_type = max(priority, key=lambda candidate: (scores[candidate], -priority.index(candidate)))
    category_score = scores[post_type]
    signal_score = max(0, min(MAXIMUM_SIGNAL_SCORE, context_score + category_score - noise_penalty))

    category_evidence = max(scores.values()) >= 5
    has_visa_interview_context = f1_context and (interview_context or category_evidence)
    selected = (
        has_visa_interview_context
        and not experience_without_body
        and signal_score >= minimum_signal_score
    )
    relevance_score = round(signal_score / MAXIMUM_SIGNAL_SCORE, 4)
    return Classification(
        post_type=post_type,
        relevance_score=relevance_score,
        signal_score=signal_score,
        selected=selected,
        matched_signals=tuple(sorted(set(signals))),
    )


def classify_primary_visa_scope(
    title: str,
    body: str = "",
    *,
    subreddit: str = "",
) -> PrimaryVisaScope:
    """Conservatively classify the primary visa scope without model output.

    A clearly non-F1 interview takes precedence over incidental F1 mentions. The
    dedicated F1 subreddit is otherwise a useful scope signal for generic titles.
    """

    clean_title = title.strip()
    clean_body = body.strip()
    if _PRIMARY_NON_F1_TITLE.search(clean_title):
        return "other"
    combined = f"{clean_title}\n{clean_body}"
    if _EXPLICIT_F1_CONTEXT.search(combined):
        return "f1"
    if _PRIMARY_NON_F1_TITLE.search(combined):
        return "other"
    if subreddit.casefold().removeprefix("r/") == "f1visa":
        return "f1"
    return "unclear"


def classify_post(
    post: Mapping[str, Any], *, minimum_signal_score: int = MINIMUM_SIGNAL_SCORE
) -> Classification:
    return classify_text(
        str(post.get("title") or ""),
        str(post.get("selftext") or post.get("body") or post.get("sanitized_text") or ""),
        subreddit=str(post.get("subreddit") or ""),
        minimum_signal_score=minimum_signal_score,
    )


def _source_url(post: Mapping[str, Any]) -> str:
    permalink = str(post.get("permalink") or post.get("url") or "").strip()
    if permalink.startswith("/"):
        path = permalink
    else:
        parts = urlsplit(permalink)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("Reddit post is missing a valid permalink")
        hostname = parts.hostname.casefold()
        if hostname != "reddit.com" and not hostname.endswith(".reddit.com"):
            raise ValueError("Corpus provenance must be a Reddit permalink")
        path = parts.path
    if re.fullmatch(r"/r/[A-Za-z0-9_]+/comments/[A-Za-z0-9_]+(?:/[^?#]*)?", path) is None:
        raise ValueError("Corpus provenance must identify a Reddit comments permalink")
    return f"https://www.reddit.com{path}"


def _utc_datetime(value: Any) -> datetime:
    try:
        timestamp = float(value)
        if not 0 < timestamp < 32_503_680_000:
            raise ValueError
        return datetime.fromtimestamp(timestamp, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError) as error:
        raise ValueError("Reddit record is missing a valid created_utc timestamp") from error


def _int_or_zero(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def normalize_comment(comment: Mapping[str, Any]) -> dict[str, Any]:
    """Return the comment subset needed for extraction, without author data."""

    body = redact_text(str(comment.get("body") or ""))
    return {
        "source_id": str(comment.get("id") or ""),
        "parent_id": str(comment.get("parent_id") or ""),
        "body": body,
        "score": _int_or_zero(comment.get("score")),
        "is_submitter": bool(comment.get("is_submitter", False)),
        "source_created_at": _utc_datetime(comment.get("created_utc")).isoformat(),
    }


def normalized_content_sha256(
    title: str,
    sanitized_text: str,
    top_comments: Sequence[Mapping[str, Any]],
) -> str:
    """Hash the exact normalized source text supplied to corpus extraction."""

    content_material = "\n".join(
        [title, sanitized_text, *(str(comment.get("body") or "") for comment in top_comments)]
    )
    return hashlib.sha256(content_material.encode("utf-8")).hexdigest()


def normalize_post(
    post: Mapping[str, Any],
    *,
    classification: Classification | None = None,
    comments: list[Mapping[str, Any]] | None = None,
    max_comments: int = 25,
) -> dict[str, Any]:
    """Build a database-ready, author-free ``corpus_posts`` record."""

    classification = classification or classify_post(post)
    source_id = str(post.get("id") or "").strip()
    if not source_id:
        raise ValueError("Reddit post is missing its source ID")
    if max_comments < 0:
        raise ValueError("max_comments must be non-negative")
    title = redact_text(str(post.get("title") or "")).strip()
    text = redact_text(str(post.get("selftext") or post.get("body") or "")).strip()
    normalized_comments = sorted(
        (normalize_comment(comment) for comment in comments or []),
        key=lambda comment: (
            -int(comment["score"]),
            str(comment["source_created_at"]),
            str(comment["source_id"]),
        ),
    )[:max_comments]
    content_sha256 = normalized_content_sha256(title, text, normalized_comments)
    normalized = {
        "id": f"reddit_{source_id}",
        "source_platform": "reddit",
        "source_id": source_id,
        "source_url": _source_url(post),
        "subreddit": str(post.get("subreddit") or "").removeprefix("r/"),
        "title": title,
        "sanitized_text": text,
        "top_comments": normalized_comments,
        "post_type": classification.post_type,
        "relevance_score": classification.relevance_score,
        "score": max(_int_or_zero(post.get("score")), 0),
        "comment_count": max(_int_or_zero(post.get("num_comments")), 0),
        "source_created_at": _utc_datetime(post.get("created_utc")),
        "content_sha256": content_sha256,
        "pii_scrub_version": PII_SCRUB_VERSION,
        "source_metadata": {
            "link_flair_text": redact_text(str(post.get("link_flair_text") or "")),
            "over_18": bool(post.get("over_18", False)),
            "filter_classification": classification.as_dict(),
            "matched_signals": list(classification.matched_signals),
            "signal_score": classification.signal_score,
            "selection_rank": {
                "evidence_tier": classification.evidence_tier,
                "strong_transcript_signal": int(classification.has_strong_transcript_signal),
                "signal_score": classification.signal_score,
                "content_richness_score": _content_richness_score(
                    title,
                    text,
                    normalized_comments,
                ),
            },
        },
    }
    for persisted_text in (
        normalized["title"],
        normalized["sanitized_text"],
        *(comment["body"] for comment in normalized_comments),
    ):
        if contains_direct_identifier(str(persisted_text)):
            raise ValueError("PII scrub left a direct identifier in normalized corpus text")
    return normalized


def _content_richness_score(
    title: str,
    body: str,
    comments: list[Mapping[str, Any]] | None = None,
) -> int:
    """Estimate evidence density without rewarding raw post age."""

    combined = "\n".join(
        [title, body, *(str(comment.get("body") or "") for comment in comments or [])]
    )
    words = re.findall(r"[A-Za-z0-9]+", combined)
    dialogue_lines = len(re.findall(r"(?im)^\s*(?:vo|officer|me|applicant)\s*[:\-]", combined))
    return min(10_000, len(words) + (combined.count("?") * 4) + (dialogue_lines * 12))
