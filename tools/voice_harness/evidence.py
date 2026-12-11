"""Read persisted session evidence for harness postconditions."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import wave
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import unquote, urlsplit

from backend.app.judge.corpus_matching import answer_signal_matches

from .assertions import HarnessAssertionError

RecordingObjectReader = Callable[[str, str | None], Awaitable[bytes]]

_WORD_RE = re.compile(r"[a-z0-9]+")
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_SAFE_INVOCATION_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
_REAL_PLANNER_PROVIDERS = frozenset({"azure", "gemini"})
_M35_CORPUS_QUESTION_ID_RE = re.compile(r"cqa_[0-9a-f]{24}")
_M35_ACTIVE_HEURISTIC_ID_RE = re.compile(r"ch_[0-9a-f]{24}")
_M35_STUB_CORPUS_ID_PREFIXES = ("stub-", "stub_")
_M35_SECURITY_KIND_PATTERNS = (
    (
        "return_harm_or_persecution",
        re.compile(
            r"\b(?:fear|afraid|unsafe|danger|harm(?:ed)?|hurt|mistreat(?:ed|ment)?|"
            r"persecut(?:ed|ion)|discriminat(?:ed|ion)|threat(?:en(?:ed|ing)?)?)\b.{0,80}"
            r"\b(?:return(?:ed|ing)?|go(?:ing|ne)?\s+back)\b|"
            r"\b(?:return(?:ed|ing)?|go(?:ing|ne)?\s+back)\b.{0,80}"
            r"\b(?:fear|afraid|unsafe|danger|harm(?:ed)?|hurt|mistreat(?:ed|ment)?|"
            r"persecut(?:ed|ion)|discriminat(?:ed|ion)|threat(?:en(?:ed|ing)?)?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "past_harm_or_persecution",
        re.compile(
            r"\b(?:harm(?:ed)?|hurt|mistreat(?:ed|ment)?|persecut(?:ed|ion)|"
            r"discriminat(?:ed|ion)|threat(?:en(?:ed|ing)?)?)\b",
            re.IGNORECASE,
        ),
    ),
)
_M35_SECURITY_CORPUS_IDS_BY_KIND = {
    "past_harm_or_persecution": frozenset(
        {
            "cqa_b877a526ebd4b2079ce593e4",
            "cqa_f7506b593ac5a6545e37b71d",
        }
    ),
    "return_harm_or_persecution": frozenset(
        {
            "cqa_7ded975b01703a606f2ead73",
            "cqa_1362cebbd91f35393988252e",
        }
    ),
}
_M35_REQUIRED_SECURITY_KINDS = frozenset(_M35_SECURITY_CORPUS_IDS_BY_KIND)
_M35_MAX_NEAR_DUPLICATE_FRACTION = 0.25
_M35_NEAR_DUPLICATE_SEQUENCE_THRESHOLD = 0.82
_M35_NEAR_DUPLICATE_TOKEN_THRESHOLD = 0.75
_M35_CORPUS_GROUNDING_LANGUAGE = {
    ("high", "lowers"): "Widely reported refusal trigger.",
    ("medium", "lowers"): "Occasionally reported refusal trigger.",
    ("high", "raises"): "Widely reported positive signal.",
    ("medium", "raises"): "Occasionally reported positive signal.",
}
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
_SEMANTIC_ALIASES = {
    "agree": "match",
    "agreement": "match",
    "america": "us",
    "american": "us",
    "approval": "sanction",
    "approve": "sanction",
    "approved": "sanction",
    "borrowed": "loan",
    "borrowing": "loan",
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
    "pick": "choice",
    "picked": "choice",
    "phd": "program",
    "salary": "income",
    "school": "university",
    "select": "choice",
    "selected": "choice",
    "relative": "family",
    "relatives": "family",
    "brother": "family",
    "brothers": "family",
    "sibling": "family",
    "siblings": "family",
    "sister": "family",
    "sisters": "family",
    "reply": "answer",
    "replies": "answer",
    "response": "answer",
    "responses": "answer",
    "tuition": "funding",
    "usa": "us",
    "choose": "choice",
    "chose": "choice",
}
_NUMBER_WORD_VALUES = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}


def _json_object(value: object, *, field_name: str) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise HarnessAssertionError(f"Persisted {field_name} must be a JSON object")
    return value


def _normalized_text(value: str) -> str:
    return " ".join(_WORD_RE.findall(value.casefold()))


def _semantic_tokens(value: str) -> frozenset[str]:
    normalized = re.sub(r"\bunited\s+states\b", "us", value.casefold())
    normalized = re.sub(r"\bu\s+s\b", "us", normalized)
    normalized = re.sub(r"\bhow\s+much\b", "amount", normalized)
    tokens: set[str] = set()
    for raw in _WORD_RE.findall(normalized):
        if len(raw) <= 1 or raw in _STOPWORDS:
            continue
        token = _SEMANTIC_ALIASES.get(raw, raw)
        if len(token) > 5 and token.endswith("ing"):
            token = token[:-3]
        elif len(token) > 4 and token.endswith("ed"):
            token = token[:-2]
        elif len(token) > 4 and token.endswith("s") and not token.endswith(("ss", "us")):
            token = token[:-1]
        token = _SEMANTIC_ALIASES.get(token, token)
        if token and token not in _STOPWORDS:
            tokens.add(token)
    return frozenset(tokens)


def _semantic_link_score(actual: str, expected: str) -> float:
    actual_normalized = _normalized_text(actual)
    expected_normalized = _normalized_text(expected)
    if not actual_normalized or not expected_normalized:
        return 0.0
    if (
        len(actual_normalized) >= 12
        and len(expected_normalized) >= 12
        and (actual_normalized in expected_normalized or expected_normalized in actual_normalized)
    ):
        return 1.0
    actual_tokens = _semantic_tokens(actual)
    expected_tokens = _semantic_tokens(expected)
    if not actual_tokens or not expected_tokens:
        return 0.0
    shared = actual_tokens & expected_tokens
    if not shared:
        return 0.0
    smaller = min(len(actual_tokens), len(expected_tokens))
    overlap = len(shared) / smaller
    if len(shared) == 1 and smaller > 2:
        return 0.0
    if overlap < 0.4:
        return 0.0
    return overlap + (len(shared) / len(actual_tokens | expected_tokens))


def _extract_inr_amounts(value: str) -> frozenset[int]:
    normalized = value.casefold().replace("₹", " inr ")
    amounts: set[int] = set()
    for match in re.finditer(
        r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>crores?|lakhs?|lacs?|l)\b",
        normalized,
    ):
        multiplier = 10_000_000 if match.group("unit").startswith("crore") else 100_000
        amounts.add(round(float(match.group("number")) * multiplier))
    word_pattern = "|".join(sorted(_NUMBER_WORD_VALUES, key=len, reverse=True))
    for match in re.finditer(
        rf"(?P<number>{word_pattern})(?:[-\s]+(?P<ones>one|two|three|four|five|six|seven|eight|nine))?\s+"
        r"(?P<unit>crores?|lakhs?|lacs?)\b",
        normalized,
    ):
        number = _NUMBER_WORD_VALUES[match.group("number")]
        if match.group("ones") and number >= 20:
            number += _NUMBER_WORD_VALUES[match.group("ones")]
        multiplier = 10_000_000 if match.group("unit").startswith("crore") else 100_000
        amounts.add(number * multiplier)
    for match in re.finditer(r"(?<!\d)(?P<number>\d[\d,]{5,})(?!\d)", normalized):
        digits = match.group("number").replace(",", "")
        if digits.isdigit():
            amounts.add(int(digits))
    return frozenset(amounts)


def _looks_like_question_or_direct_reask(value: str) -> bool:
    if "?" in value:
        return True
    words = _WORD_RE.findall(value.casefold())
    if not words:
        return False
    if words[0] in {
        "are",
        "can",
        "clarify",
        "could",
        "did",
        "do",
        "does",
        "explain",
        "how",
        "is",
        "reconcile",
        "state",
        "tell",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "would",
    }:
        return True
    return bool({"answer", "clarify", "explain", "reconcile", "state", "tell"} & set(words))


def _spoken_plan_evidence(
    turns: object,
    *,
    planned_questions: list[str],
) -> dict[str, Any]:
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    officer_turns = sorted(
        (
            turn
            for turn in turns
            if isinstance(turn, dict)
            and turn.get("role") == "officer"
            and isinstance(turn.get("sequence"), int)
            and isinstance(turn.get("transcript"), str)
            and turn["transcript"].strip()
        ),
        key=lambda turn: turn["sequence"],
    )
    if not officer_turns:
        raise HarnessAssertionError("Persisted session does not contain spoken officer questions")

    matched: list[tuple[str, str]] = []
    used_question_indexes: set[int] = set()
    for turn in officer_turns:
        transcript = str(turn["transcript"]).strip()
        if not _looks_like_question_or_direct_reask(transcript):
            continue
        candidates = [
            (_semantic_link_score(transcript, question), index, question)
            for index, question in enumerate(planned_questions)
            if index not in used_question_indexes
        ]
        if not candidates:
            continue
        score, question_index, planned_question = max(candidates, default=(0.0, -1, ""))
        if score <= 0.0:
            continue
        used_question_indexes.add(question_index)
        matched.append((transcript, planned_question))

    required_matches = min(2, len(planned_questions))
    if len(matched) < required_matches:
        raise HarnessAssertionError(
            "Persisted session does not contain enough case-linked spoken officer questions"
        )
    spoken_questions = [transcript for transcript, _ in matched]
    plan_semantic_tokens = sorted(
        {token for question in planned_questions for token in _semantic_tokens(question)}
    )
    spoken_semantic_tokens = sorted(
        {token for question in spoken_questions for token in _semantic_tokens(question)}
    )
    fingerprint = hashlib.sha256(
        json.dumps(
            [_normalized_text(question) for question in spoken_questions],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "spoken_question_count": len(spoken_questions),
        "spoken_plan_match_count": len(matched),
        "spoken_question_fingerprint": fingerprint,
        "spoken_question_samples": spoken_questions[:2],
        "plan_question_semantic_tokens": plan_semantic_tokens,
        "spoken_question_semantic_tokens": spoken_semantic_tokens,
    }


def _asyncpg_url(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _safe_invocation_label(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise HarnessAssertionError(f"Planner invocation has an invalid {field_name}")
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > max_length
        or _SAFE_INVOCATION_LABEL_RE.fullmatch(normalized) is None
    ):
        raise HarnessAssertionError(f"Planner invocation has an unsafe {field_name}")
    return normalized


def _assert_provider_backed_planner_invocation(
    evidence: dict[str, Any],
) -> dict[str, Any]:
    invocations = evidence.get("ai_invocations")
    if not isinstance(invocations, list):
        raise HarnessAssertionError("Session evidence is missing plan-linked AI invocations")
    planner_invocations = [
        invocation
        for invocation in invocations
        if isinstance(invocation, dict)
        and invocation.get("role") == "planner"
        and invocation.get("operation") == "generate_plan"
    ]
    if not planner_invocations:
        raise HarnessAssertionError(
            "Persisted plan has no planner/generate_plan invocation evidence"
        )

    providers = sorted(
        {
            _safe_invocation_label(
                invocation.get("provider"),
                field_name="provider",
                max_length=64,
            )
            for invocation in planner_invocations
        }
    )
    models = sorted(
        {
            _safe_invocation_label(
                invocation.get("model_id"),
                field_name="model ID",
                max_length=255,
            )
            for invocation in planner_invocations
        }
    )
    statuses = sorted(
        {
            _safe_invocation_label(
                invocation.get("status"),
                field_name="status",
                max_length=32,
            )
            for invocation in planner_invocations
        }
    )
    succeeded = [
        invocation for invocation in planner_invocations if invocation.get("status") == "succeeded"
    ]
    if not succeeded:
        raise HarnessAssertionError(
            "Persisted plan lacks a succeeded provider-backed planner invocation"
        )
    fingerprint_fields = (
        "prompt_snapshot_sha256",
        "input_sha256",
        "output_sha256",
    )
    fingerprinted_succeeded = [
        invocation
        for invocation in succeeded
        if all(
            isinstance(invocation.get(field), str)
            and _SHA256_RE.fullmatch(invocation[field]) is not None
            for field in fingerprint_fields
        )
    ]
    if not fingerprinted_succeeded:
        raise HarnessAssertionError(
            "Succeeded planner invocation is missing safe prompt/input/output fingerprints"
        )
    provider_backed_succeeded = [
        invocation
        for invocation in fingerprinted_succeeded
        if _safe_invocation_label(
            invocation.get("provider"),
            field_name="provider",
            max_length=64,
        )
        in _REAL_PLANNER_PROVIDERS
        and _safe_invocation_label(
            invocation.get("model_id"),
            field_name="model ID",
            max_length=255,
        ).casefold()
        != "unknown"
    ]
    if not provider_backed_succeeded:
        raise HarnessAssertionError(
            "Succeeded planner invocation does not identify a real planner provider and model"
        )
    return {
        "planner_provider_backed": True,
        "planner_invocation_fingerprints_verified": True,
        "planner_invocation_count": len(planner_invocations),
        "planner_succeeded_invocation_count": len(succeeded),
        "planner_invocation_providers": providers,
        "planner_invocation_models": models,
        "planner_invocation_statuses": statuses,
    }


async def load_session_evidence(
    database_url: str,
    session_id: str,
    *,
    connector: Callable[[str], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    if not database_url.strip():
        raise ValueError("database_url must not be empty")
    if not session_id.strip():
        raise ValueError("session_id must not be empty")
    if connector is None:
        try:
            import asyncpg
        except ModuleNotFoundError as exc:  # pragma: no cover - dependency gate
            raise RuntimeError("asyncpg is required for persisted harness evidence") from exc
        connector = asyncpg.connect

    connection = await connector(_asyncpg_url(database_url))
    try:
        session = await connection.fetchrow(
            """
            SELECT id, status, end_reason, realism_level, recording_manifest,
                   case_file_id, case_file_version, persona_id, persona_version,
                   case_snapshot, plan_id, plan_schema_version, plan_snapshot,
                   prompt_snapshot, prompt_snapshot_sha256,
                   transcript_status, transcript_model, canonical_transcript,
                   announced_verdict
            FROM interview_sessions
            WHERE id = $1
            """,
            session_id,
        )
        if session is None:
            raise LookupError(f"Persisted interview session was not found: {session_id}")
        turns = await connection.fetch(
            """
            SELECT sequence, role, transcript, interrupted, start_ms, end_ms, audio_track,
                   audio_byte_start, audio_byte_end, metadata_json
            FROM session_turns
            WHERE session_id = $1
            ORDER BY sequence
            """,
            session_id,
        )
        events = await connection.fetch(
            """
            SELECT sequence, event_type, source, occurred_ms, payload_json
            FROM session_events
            WHERE session_id = $1
            ORDER BY sequence
            """,
            session_id,
        )
        ai_invocations = await connection.fetch(
            """
            SELECT role, operation, provider, model_id, status,
                   prompt_snapshot_sha256, input_sha256, output_sha256
            FROM ai_invocations
            WHERE plan_id = $1
            ORDER BY created_at, id
            """,
            session["plan_id"],
        )
        report = await connection.fetchrow(
            """
            SELECT id, status, report_json,
                   ROUND(EXTRACT(EPOCH FROM (ready_at - created_at)) * 1000)::bigint
                       AS ready_latency_ms
            FROM reports
            WHERE session_id = $1
            ORDER BY created_at DESC
            LIMIT 1
            """,
            session_id,
        )
    finally:
        await connection.close()

    manifest = session["recording_manifest"]
    if isinstance(manifest, str):
        manifest = json.loads(manifest)
    plan_snapshot = session["plan_snapshot"]
    if isinstance(plan_snapshot, str):
        plan_snapshot = json.loads(plan_snapshot)
    case_snapshot = session.get("case_snapshot")
    if isinstance(case_snapshot, str):
        case_snapshot = json.loads(case_snapshot)
    prompt_snapshot = session["prompt_snapshot"]
    if isinstance(prompt_snapshot, str):
        prompt_snapshot = json.loads(prompt_snapshot)
    canonical_transcript = session.get("canonical_transcript")
    if isinstance(canonical_transcript, str):
        canonical_transcript = json.loads(canonical_transcript)
    normalized_report: dict[str, Any] | None = None
    if report is not None:
        normalized_report = dict(report)
        report_json = normalized_report.get("report_json")
        if isinstance(report_json, str):
            normalized_report["report_json"] = json.loads(report_json)
    normalized_events: list[dict[str, Any]] = []
    for row in events:
        event = dict(row)
        payload = event.get("payload_json")
        if isinstance(payload, str):
            event["payload_json"] = json.loads(payload)
        normalized_events.append(event)
    normalized_turns: list[dict[str, Any]] = []
    for row in turns:
        turn = dict(row)
        metadata = turn.get("metadata_json")
        if isinstance(metadata, str):
            turn["metadata_json"] = json.loads(metadata)
        normalized_turns.append(turn)
    return {
        "session": {
            "id": session["id"],
            "status": session["status"],
            "end_reason": session["end_reason"],
            "realism_level": session["realism_level"],
            "case_file_id": session["case_file_id"],
            "case_file_version": session["case_file_version"],
            "persona_id": session["persona_id"],
            "persona_version": session["persona_version"],
            "case_snapshot": case_snapshot,
            "plan_id": session["plan_id"],
            "plan_schema_version": session["plan_schema_version"],
            "plan_snapshot": plan_snapshot,
            "prompt_snapshot": prompt_snapshot,
            "prompt_snapshot_sha256": session["prompt_snapshot_sha256"],
            "transcript_status": session.get("transcript_status"),
            "transcript_model": session.get("transcript_model"),
            "announced_verdict": session.get("announced_verdict"),
        },
        "recording_manifest": manifest,
        "canonical_transcript": canonical_transcript,
        "report": normalized_report,
        "turns": normalized_turns,
        "events": normalized_events,
        "ai_invocations": [dict(row) for row in ai_invocations],
    }


def assert_persisted_realism(
    evidence: dict[str, Any],
    *,
    expected_realism: str,
) -> dict[str, str]:
    """Assert both the session row and runtime snapshot kept the requested realism."""

    expected = expected_realism.strip().lower().replace("-", "_").replace(" ", "_")
    if expected == "full":
        expected = "full_consulate"
    session = evidence.get("session")
    if not isinstance(session, dict):
        raise HarnessAssertionError("Session evidence is missing the persisted session row")
    persisted = session.get("realism_level")
    if persisted != expected:
        raise HarnessAssertionError(
            f"Persisted session realism is {persisted!r}, expected {expected!r}"
        )

    events = evidence.get("events")
    if not isinstance(events, list):
        raise HarnessAssertionError("Session evidence is missing timeline events")
    config_snapshots = [
        event
        for event in events
        if isinstance(event, dict) and event.get("event_type") == "config_snapshot"
    ]
    if not config_snapshots:
        raise HarnessAssertionError("Persisted session is missing its config_snapshot event")
    snapshot_payload = _json_object(
        config_snapshots[-1].get("payload_json", config_snapshots[-1].get("payload")),
        field_name="config_snapshot payload",
    )
    snapshot_realism = snapshot_payload.get("realism_level")
    if snapshot_realism != expected:
        raise HarnessAssertionError(
            f"Config snapshot realism is {snapshot_realism!r}, expected {expected!r}"
        )
    return {
        "persisted_realism_level": persisted,
        "config_snapshot_realism_level": snapshot_realism,
    }


def assert_persisted_plan_context(
    evidence: dict[str, Any],
    *,
    expected_plan_id: str,
    require_provider_backed_planner: bool = False,
) -> dict[str, Any]:
    """Verify the exact reserved plan and expose a credential-free M2 summary."""

    session = evidence.get("session")
    if not isinstance(session, dict):
        raise HarnessAssertionError("Session evidence is missing the persisted session row")
    if session.get("plan_id") != expected_plan_id:
        raise HarnessAssertionError("Persisted session does not reference the reserved plan")
    plan = _json_object(session.get("plan_snapshot"), field_name="plan_snapshot")
    if plan.get("plan_id") != expected_plan_id:
        raise HarnessAssertionError(
            "Persisted plan snapshot identity does not match the reservation"
        )

    identity_fields = ("case_file_id", "case_file_version", "persona_id")
    for field in identity_fields:
        if not plan.get(field) or session.get(field) != plan.get(field):
            raise HarnessAssertionError(f"Persisted plan context has an inconsistent {field}")

    probe_areas = plan.get("probe_areas")
    if not isinstance(probe_areas, list) or len(probe_areas) < 4:
        raise HarnessAssertionError("Persisted plan does not contain four probe areas")
    area_names: list[str] = []
    questions: list[str] = []
    for raw_area in probe_areas:
        if not isinstance(raw_area, dict):
            raise HarnessAssertionError("Persisted plan probe area must be an object")
        area = raw_area.get("area")
        raw_questions = raw_area.get("questions")
        if not isinstance(area, str) or not area.strip():
            raise HarnessAssertionError("Persisted plan probe area is missing its name")
        if not isinstance(raw_questions, list) or not raw_questions:
            raise HarnessAssertionError(f"Persisted plan area {area!r} has no questions")
        normalized_questions = [
            question.strip()
            for question in raw_questions
            if isinstance(question, str) and question.strip()
        ]
        if len(normalized_questions) != len(raw_questions):
            raise HarnessAssertionError(f"Persisted plan area {area!r} has an invalid question")
        area_names.append(area)
        questions.extend(normalized_questions)

    events = evidence.get("events")
    if not isinstance(events, list):
        raise HarnessAssertionError("Session evidence is missing timeline events")
    loaded_events = [
        event
        for event in events
        if isinstance(event, dict) and event.get("event_type") == "plan_loaded"
    ]
    if not loaded_events:
        raise HarnessAssertionError("Persisted session is missing its plan_loaded event")
    loaded = _json_object(
        loaded_events[-1].get("payload_json", loaded_events[-1].get("payload")),
        field_name="plan_loaded payload",
    )
    if (
        loaded.get("plan_id") != expected_plan_id
        or loaded.get("case_file_id") != plan.get("case_file_id")
        or loaded.get("probe_areas") != area_names
    ):
        raise HarnessAssertionError("Runtime plan_loaded evidence does not match the plan snapshot")

    question_fingerprint = hashlib.sha256(
        json.dumps(questions, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    spoken_evidence = _spoken_plan_evidence(
        evidence.get("turns"),
        planned_questions=questions,
    )
    planner_evidence = (
        _assert_provider_backed_planner_invocation(evidence)
        if require_provider_backed_planner
        else {}
    )
    return {
        "persisted_plan_id": expected_plan_id,
        "case_file_id": plan["case_file_id"],
        "case_file_version": plan["case_file_version"],
        "persona_id": plan["persona_id"],
        "plan_probe_areas": area_names,
        "plan_question_count": len(questions),
        "plan_question_fingerprint": question_fingerprint,
        "plan_question_samples": questions[:2],
        **spoken_evidence,
        **planner_evidence,
    }


def _m35_plan_snapshot(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    session = evidence.get("session")
    if not isinstance(session, Mapping):
        raise HarnessAssertionError("Session evidence is missing the persisted session row")
    plan = _json_object(session.get("plan_snapshot"), field_name="plan_snapshot")
    if session.get("plan_id") != expected_plan_id or plan.get("plan_id") != expected_plan_id:
        raise HarnessAssertionError("M3.5 plan evidence references the wrong plan")
    if session.get("case_file_id") != plan.get("case_file_id"):
        raise HarnessAssertionError("M3.5 plan has inconsistent case identity")
    return session, plan


def _m35_plan_questions(plan: Mapping[str, Any]) -> list[str]:
    questions: list[str] = []
    opening = plan.get("opening")
    if isinstance(opening, str) and opening.strip():
        questions.append(opening.strip())
    areas = plan.get("probe_areas")
    if isinstance(areas, list):
        for area in areas:
            if not isinstance(area, Mapping):
                continue
            raw_questions = area.get("questions")
            if isinstance(raw_questions, list):
                questions.extend(
                    question.strip()
                    for question in raw_questions
                    if isinstance(question, str) and question.strip()
                )
            raw_branches = area.get("follow_up_branches")
            if isinstance(raw_branches, Mapping):
                questions.extend(
                    str(question).strip()
                    for question in raw_branches.values()
                    if str(question).strip()
                )
            elif isinstance(raw_branches, list):
                questions.extend(
                    str(branch.get("question") or "").strip()
                    for branch in raw_branches
                    if isinstance(branch, Mapping) and str(branch.get("question") or "").strip()
                )
    traps = plan.get("traps")
    if isinstance(traps, list):
        for trap in traps:
            if not isinstance(trap, Mapping):
                continue
            for field in ("setup", "probe"):
                question = trap.get(field)
                if isinstance(question, str) and question.strip():
                    questions.append(question.strip())
    return list(dict.fromkeys(questions))


def _m35_unconditional_plan_questions(plan: Mapping[str, Any]) -> list[str]:
    questions: list[str] = []
    opening = plan.get("opening")
    if isinstance(opening, str) and opening.strip():
        questions.append(opening.strip())
    areas = plan.get("probe_areas")
    if isinstance(areas, list):
        for area in areas:
            if not isinstance(area, Mapping):
                continue
            raw_questions = area.get("questions")
            if not isinstance(raw_questions, list):
                continue
            questions.extend(
                question.strip()
                for question in raw_questions
                if isinstance(question, str) and question.strip()
            )
    return list(dict.fromkeys(questions))


def _m35_questions_are_near_duplicates(left: str, right: str) -> bool:
    normalized_left = _normalized_text(left)
    normalized_right = _normalized_text(right)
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
    return (
        sequence_similarity >= _M35_NEAR_DUPLICATE_SEQUENCE_THRESHOLD
        or token_similarity >= _M35_NEAR_DUPLICATE_TOKEN_THRESHOLD
    )


def _m35_diversity_fraction(first: Sequence[str], second: Sequence[str]) -> tuple[float, int]:
    remaining = list(second)
    matches = 0
    for question in first:
        match_index = next(
            (
                index
                for index, candidate in enumerate(remaining)
                if _m35_questions_are_near_duplicates(question, candidate)
            ),
            None,
        )
        if match_index is None:
            continue
        matches += 1
        remaining.pop(match_index)
    denominator = min(len(first), len(second))
    return (matches / denominator if denominator else 0.0, matches)


def _m35_spoken_questions(evidence: Mapping[str, Any]) -> list[str]:
    canonical = evidence.get("canonical_transcript")
    turns = canonical.get("turns") if isinstance(canonical, Mapping) else evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    questions: list[str] = []
    for turn in turns:
        if not isinstance(turn, Mapping) or turn.get("role") != "officer":
            continue
        if turn.get("interrupted") is True:
            continue
        metadata = turn.get("metadata_json", turn.get("metadata"))
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        if isinstance(metadata, Mapping) and metadata.get("playback_status") == "cancelled":
            continue
        transcript = turn.get("transcript")
        if isinstance(transcript, str) and _looks_like_question_or_direct_reask(transcript):
            questions.append(transcript.strip())
    return list(dict.fromkeys(questions))


def _m35_event_payloads(
    evidence: Mapping[str, Any],
    event_type: str,
) -> list[dict[str, Any]]:
    events = evidence.get("events")
    if not isinstance(events, list):
        raise HarnessAssertionError("Session evidence is missing timeline events")
    payloads: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, Mapping) or event.get("event_type") != event_type:
            continue
        payloads.append(
            _json_object(
                event.get("payload_json", event.get("payload")),
                field_name=f"{event_type} payload",
            )
        )
    return payloads


def _m35_security_kind(question: str) -> str | None:
    for kind, pattern in _M35_SECURITY_KIND_PATTERNS:
        if pattern.search(question):
            return kind
    return None


def _m35_is_stub_corpus_id(value: str) -> bool:
    return value.casefold().startswith(_M35_STUB_CORPUS_ID_PREFIXES)


def _m35_claim_semantic_key(claim: Mapping[str, Any]) -> tuple[object, ...]:
    normalized_amount = claim.get("normalized_amount")
    if normalized_amount is not None:
        return ("money", normalized_amount, claim.get("currency"))
    display_value = str(claim.get("normalized_value") or claim.get("display_value") or "")
    return ("text", _normalized_text(display_value))


def _m35_question_quotes_claim_values(
    question: str,
    claims: Sequence[Mapping[str, Any]],
) -> bool:
    amounts = _extract_inr_amounts(question)
    normalized_question = _normalized_text(question)
    semantic_values: dict[tuple[object, ...], Mapping[str, Any]] = {}
    for claim in claims:
        semantic_values.setdefault(_m35_claim_semantic_key(claim), claim)
    if len(semantic_values) < 2:
        return False
    for semantic_key, claim in semantic_values.items():
        if semantic_key[0] == "money":
            if semantic_key[1] not in amounts:
                return False
            continue
        normalized_value = _normalized_text(
            str(claim.get("normalized_value") or claim.get("display_value") or "")
        )
        if not normalized_value or normalized_value not in normalized_question:
            return False
    return True


def _assert_m35_armed_trap_exposure(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    session: Mapping[str, Any],
    plan: Mapping[str, Any],
    trap_id: str,
    fingerprint: str,
    claim_ids: Sequence[str],
) -> dict[str, Any]:
    if evidence.get("m35_exposure_plan_id") != expected_plan_id:
        raise HarnessAssertionError("M3.5 armed-trap exposure evidence references the wrong plan")
    if session.get("case_file_version") != plan.get("case_file_version"):
        raise HarnessAssertionError(
            "M3.5 armed trap does not match the persisted case-file version"
        )
    exposures = evidence.get("conflict_exposures")
    if not isinstance(exposures, list):
        raise HarnessAssertionError("M3.5 armed trap lacks conflict exposure evidence")
    matching = [
        exposure
        for exposure in exposures
        if isinstance(exposure, Mapping) and exposure.get("conflict_fingerprint") == fingerprint
    ]
    if len(matching) != 1:
        raise HarnessAssertionError(f"M3.5 armed trap {trap_id} lacks one exact conflict exposure")
    exposure = matching[0]
    persisted_claim_ids = exposure.get("claim_ids")
    if (
        not isinstance(exposure.get("id"), str)
        or not exposure.get("id")
        or exposure.get("case_file_id") != session.get("case_file_id")
        or exposure.get("case_file_version") != session.get("case_file_version")
        or not isinstance(persisted_claim_ids, list)
        or tuple(sorted(str(value) for value in persisted_claim_ids)) != tuple(sorted(claim_ids))
    ):
        raise HarnessAssertionError(
            f"M3.5 armed trap {trap_id} does not match exposure version and claim IDs"
        )
    exposed_at = _coerce_datetime(exposure.get("exposed_at"), field_name="armed-trap exposure time")
    plan_created_at = _coerce_datetime(
        evidence.get("m35_plan_created_at"),
        field_name="armed-trap plan creation time",
    )
    if exposed_at > plan_created_at:
        raise HarnessAssertionError(
            f"M3.5 armed trap {trap_id} was planned before the conflict was exposed"
        )
    return {
        "trap_id": trap_id,
        "exposure_id": exposure["id"],
        "case_file_version": exposure["case_file_version"],
        "claim_ids": sorted(claim_ids),
        "fingerprint": fingerprint,
    }


def _assert_m35_armed_trap_spoken(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    trap: Mapping[str, Any],
    claims: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    trap_id = str(trap.get("id") or "")
    directives = {
        _normalized_text(str(trap.get(field) or ""))
        for field in ("setup", "probe")
        if str(trap.get(field) or "").strip()
    }
    observations = []
    for payload in _m35_event_payloads(evidence, "officer_question_observed"):
        planned = str(payload.get("planned_question") or "")
        actual = str(payload.get("actual_officer_question") or "")
        if (
            payload.get("plan_id") == expected_plan_id
            and payload.get("question_kind") == "trap"
            and _normalized_text(planned) in directives
            and _looks_like_question_or_direct_reask(actual)
            and _m35_question_quotes_claim_values(actual, claims)
        ):
            observations.append(payload)
    if not observations:
        raise HarnessAssertionError(
            f"M3.5 armed trap {trap_id} was not spoken with both current values"
        )
    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    for observation in observations:
        sequence = observation.get("question_turn_sequence")
        actual = str(observation.get("actual_officer_question") or "")
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            continue
        officer_turn = next(
            (
                turn
                for turn in turns
                if isinstance(turn, Mapping)
                and turn.get("sequence") == sequence
                and turn.get("role") == "officer"
            ),
            None,
        )
        if not isinstance(officer_turn, Mapping) or officer_turn.get("interrupted") is True:
            continue
        metadata = officer_turn.get("metadata_json", officer_turn.get("metadata", {}))
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        if isinstance(metadata, Mapping) and metadata.get("playback_status") == "cancelled":
            continue
        spoken = str(officer_turn.get("transcript") or "")
        if _normalized_text(spoken) == _normalized_text(
            actual
        ) and _m35_question_quotes_claim_values(spoken, claims):
            return {
                "trap_id": trap_id,
                "officer_turn_sequence": sequence,
                "spoken_fingerprint": hashlib.sha256(
                    _normalized_text(spoken).encode("utf-8")
                ).hexdigest(),
            }
    raise HarnessAssertionError(f"M3.5 armed trap {trap_id} is not linked to a played officer turn")


def assert_m35_dynamic_plan(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    expected_persona_id: str,
    require_prior_exclusions: bool,
    trap_expectation: str,
) -> dict[str, Any]:
    """Verify one persisted Phase C plan and its spoken security pattern."""

    if trap_expectation not in {"clean", "armed_conflict"}:
        raise ValueError("trap_expectation must be clean or armed_conflict")
    session, plan = _m35_plan_snapshot(evidence, expected_plan_id=expected_plan_id)
    if (
        plan.get("persona_id") != expected_persona_id
        or session.get("persona_id") != expected_persona_id
    ):
        raise HarnessAssertionError("M3.5 plan used the wrong persona")

    strategy = _json_object(plan.get("persona_strategy"), field_name="persona_strategy")
    weights = strategy.get("probe_weights")
    if (
        not isinstance(weights, Mapping)
        or len(weights) < 4
        or any(
            not isinstance(key, str)
            or not key
            or isinstance(value, bool)
            or not isinstance(value, int | float)
            or value <= 0
            for key, value in weights.items()
        )
    ):
        raise HarnessAssertionError("M3.5 persona strategy has invalid probe weights")
    follow_up_target = strategy.get("follow_up_target")
    pacing = strategy.get("pacing")
    if follow_up_target not in {1, 2} or pacing not in {"fast", "medium", "measured"}:
        raise HarnessAssertionError("M3.5 persona strategy is incomplete")
    if expected_persona_id == "strict":
        if float(weights.get("finances", 0)) <= float(weights.get("academics", 0)):
            raise HarnessAssertionError("Strict persona does not emphasize finances over academics")
        if follow_up_target != 2:
            raise HarnessAssertionError("Strict persona does not budget two follow-ups")
    elif expected_persona_id == "neutral":
        if float(weights.get("academics", 0)) <= float(weights.get("finances", 0)):
            raise HarnessAssertionError(
                "Neutral persona does not emphasize academics over finances"
            )
        if follow_up_target != 1:
            raise HarnessAssertionError("Neutral persona does not budget one follow-up")

    exclusions = plan.get("exclusions")
    if not isinstance(exclusions, list) or any(
        not isinstance(question, str) or not question.strip() for question in exclusions
    ):
        raise HarnessAssertionError("M3.5 plan exclusions are malformed")
    if require_prior_exclusions and not exclusions:
        raise HarnessAssertionError("Later M3.5 plan did not persist prior-session exclusions")
    repeated = [
        question
        for question in _m35_unconditional_plan_questions(plan)
        if any(_m35_questions_are_near_duplicates(question, prior) for prior in exclusions)
    ]
    if repeated:
        raise HarnessAssertionError("M3.5 plan repeated a prior-session question")

    areas = plan.get("probe_areas")
    if not isinstance(areas, list):
        raise HarnessAssertionError("M3.5 plan is missing probe areas")
    security_areas = [
        area for area in areas if isinstance(area, Mapping) and area.get("area") == "security_harm"
    ]
    if len(security_areas) != 1:
        raise HarnessAssertionError("M3.5 plan must contain one security_harm probe area")
    security_area = security_areas[0]
    security_questions = security_area.get("questions")
    bank_entry_ids = security_area.get("bank_entry_ids")
    if (
        not isinstance(security_questions, list)
        or len(security_questions) != 2
        or any(
            not isinstance(question, str) or not question.strip() for question in security_questions
        )
        or not isinstance(bank_entry_ids, list)
        or len(bank_entry_ids) != 2
        or len(set(bank_entry_ids)) != 2
        or any(not isinstance(entry_id, str) or not entry_id for entry_id in bank_entry_ids)
    ):
        raise HarnessAssertionError("M3.5 security pattern lacks two sourced questions")
    if any(_m35_is_stub_corpus_id(entry_id) for entry_id in bank_entry_ids):
        raise HarnessAssertionError("M3.5 security evidence still uses stub question IDs")
    if any(_M35_CORPUS_QUESTION_ID_RE.fullmatch(entry_id) is None for entry_id in bank_entry_ids):
        raise HarnessAssertionError("M3.5 security evidence lacks active corpus question IDs")
    observed_security_kinds = {_m35_security_kind(question) for question in security_questions}
    if observed_security_kinds != _M35_REQUIRED_SECURITY_KINDS:
        raise HarnessAssertionError("M3.5 security questions do not cover both current-era kinds")
    for question, entry_id in zip(security_questions, bank_entry_ids, strict=True):
        kind = _m35_security_kind(question)
        if entry_id not in _M35_SECURITY_CORPUS_IDS_BY_KIND.get(str(kind), ()):
            raise HarnessAssertionError(
                "M3.5 security question ID does not match the reported corpus taxonomy"
            )

    spoken_questions = _m35_spoken_questions(evidence)
    remaining_spoken = list(spoken_questions)
    matched_security = 0
    for planned_question in security_questions:
        candidate = max(
            (
                (_semantic_link_score(actual, planned_question), index)
                for index, actual in enumerate(remaining_spoken)
            ),
            default=(0.0, -1),
        )
        if candidate[0] <= 0 or candidate[1] < 0:
            continue
        matched_security += 1
        remaining_spoken.pop(candidate[1])
    if matched_security != 2:
        raise HarnessAssertionError("Both corpus-sourced security questions were not spoken")

    follow_up_branch_count = 0
    for area in areas:
        if not isinstance(area, Mapping):
            raise HarnessAssertionError("M3.5 plan contains a malformed probe area")
        branches = area.get("follow_up_branches")
        if not isinstance(branches, list):
            raise HarnessAssertionError("M3.5 probe area follow-up branches are malformed")
        for branch in branches:
            if not isinstance(branch, Mapping):
                raise HarnessAssertionError("M3.5 plan contains a malformed follow-up branch")
            if (
                not isinstance(branch.get("condition_id"), str)
                or not isinstance(branch.get("question"), str)
                or branch.get("source") not in {"question_bank", "corpus_observed", "planner"}
            ):
                raise HarnessAssertionError("M3.5 follow-up branch lacks sourceable intent")
            follow_up_branch_count += 1
    if follow_up_branch_count < 1:
        raise HarnessAssertionError("M3.5 plan has no answer-conditioned follow-up branches")

    heuristics = plan.get("matched_corpus_heuristics")
    if not isinstance(heuristics, list):
        raise HarnessAssertionError("M3.5 plan is missing corpus heuristic matches")
    for heuristic in heuristics:
        if (
            not isinstance(heuristic, Mapping)
            or not isinstance(heuristic.get("id"), str)
            or heuristic.get("confidence_tier") not in {"high", "medium"}
            or heuristic.get("direction") not in {"raises", "lowers"}
        ):
            raise HarnessAssertionError("M3.5 plan contains an invalid corpus heuristic match")

    traps = plan.get("traps")
    if not isinstance(traps, list):
        raise HarnessAssertionError("M3.5 plan traps are malformed")
    trap_gating_verified = False
    trap_exposure_evidence: list[dict[str, Any]] = []
    trap_spoken_evidence: list[dict[str, Any]] = []
    if trap_expectation == "clean":
        if traps:
            raise HarnessAssertionError("Clean M3.5 case armed a consistency trap")
    else:
        if not traps:
            raise HarnessAssertionError("Conflicted M3.5 case did not arm a consistency trap")
        for trap in traps:
            if not isinstance(trap, Mapping) or trap.get("armed") is not True:
                raise HarnessAssertionError("Conflicted M3.5 plan contains an inert trap")
            arming = _json_object(
                trap.get("arming_evidence"),
                field_name="trap arming_evidence",
            )
            minimum_confidence = arming.get("minimum_claim_confidence")
            confidence_threshold = arming.get("confidence_threshold")
            claim_ids = arming.get("claim_ids")
            conflict_fingerprint = arming.get("conflict_fingerprint")
            if (
                arming.get("conflict_status") != "unresolved"
                or arming.get("user_seen") is not True
                or arming.get("semantic_values_differ") is not True
                or not isinstance(conflict_fingerprint, str)
                or _SHA256_RE.fullmatch(conflict_fingerprint) is None
                or isinstance(minimum_confidence, bool)
                or not isinstance(minimum_confidence, int | float)
                or isinstance(confidence_threshold, bool)
                or not isinstance(confidence_threshold, int | float)
                or minimum_confidence < confidence_threshold
                or not isinstance(claim_ids, list)
                or len(claim_ids) < 2
                or len(set(claim_ids)) != len(claim_ids)
            ):
                raise HarnessAssertionError("M3.5 trap does not satisfy the arming gate")
            claim_values = trap.get("claim_values")
            if not isinstance(claim_values, list) or len(claim_values) < 2:
                raise HarnessAssertionError("M3.5 trap has no competing claim values")
            claims = [claim for claim in claim_values if isinstance(claim, Mapping)]
            semantic_values = {_m35_claim_semantic_key(claim) for claim in claims}
            if len(semantic_values) < 2:
                raise HarnessAssertionError("M3.5 trap claim values are semantically equal")
            plan_claim_ids = {str(claim.get("claim_id") or "") for claim in claims}
            if "" in plan_claim_ids or plan_claim_ids != set(claim_ids):
                raise HarnessAssertionError(
                    "M3.5 trap claim values do not match its arming claim IDs"
                )
            trap_id = str(trap.get("id") or "")
            if not trap_id:
                raise HarnessAssertionError("M3.5 armed trap has no stable ID")
            trap_exposure_evidence.append(
                _assert_m35_armed_trap_exposure(
                    evidence,
                    expected_plan_id=expected_plan_id,
                    session=session,
                    plan=plan,
                    trap_id=trap_id,
                    fingerprint=conflict_fingerprint,
                    claim_ids=tuple(str(value) for value in claim_ids),
                )
            )
            trap_spoken_evidence.append(
                _assert_m35_armed_trap_spoken(
                    evidence,
                    expected_plan_id=expected_plan_id,
                    trap=trap,
                    claims=claims,
                )
            )
        trap_gating_verified = True

    return {
        "m35_dynamic_plan_verified": True,
        "m35_plan_persona_id": expected_persona_id,
        "m35_plan_pacing": pacing,
        "m35_plan_follow_up_target": follow_up_target,
        "m35_plan_exclusion_count": len(exclusions),
        "m35_plan_follow_up_branch_count": follow_up_branch_count,
        "m35_security_questions_spoken": matched_security,
        "m35_security_question_bank_ids": list(bank_entry_ids),
        "m35_matched_corpus_heuristic_count": len(heuristics),
        "m35_clean_case_zero_traps": trap_expectation == "clean",
        "m35_trap_gating_verified": trap_gating_verified,
        "m35_trap_exposure_verified": bool(trap_exposure_evidence),
        "m35_trap_exposure_fingerprints": [item["fingerprint"] for item in trap_exposure_evidence],
        "m35_trap_exposure_case_versions": [
            item["case_file_version"] for item in trap_exposure_evidence
        ],
        "m35_trap_exposure_claim_ids": [item["claim_ids"] for item in trap_exposure_evidence],
        "m35_trap_spoken_verified": bool(trap_spoken_evidence),
        "m35_trap_spoken_ids": [item["trap_id"] for item in trap_spoken_evidence],
        "m35_trap_spoken_question_fingerprints": [
            item["spoken_fingerprint"] for item in trap_spoken_evidence
        ],
        "m35_trap_spoken_officer_turn_sequences": [
            item["officer_turn_sequence"] for item in trap_spoken_evidence
        ],
    }


def assert_m35_ds160_acceptance(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    expectation: str,
) -> dict[str, Any]:
    """Verify clean and mismatched DS-160 planner/judge behavior from persisted truth."""

    if expectation not in {"clean", "mismatch"}:
        raise ValueError("DS-160 expectation must be clean or mismatch")
    session, plan = _m35_plan_snapshot(evidence, expected_plan_id=expected_plan_id)
    case_snapshot = session.get("case_snapshot")
    if not _contains_ds160_material(case_snapshot):
        raise HarnessAssertionError("M3.5-E session snapshot does not contain DS-160 material")
    raw_traps = plan.get("traps")
    if not isinstance(raw_traps, list):
        raise HarnessAssertionError("M3.5-E plan traps are malformed")
    ds160_traps = [trap for trap in raw_traps if isinstance(trap, Mapping) and _is_ds160_trap(trap)]
    if expectation == "clean":
        if raw_traps:
            raise HarnessAssertionError("Consistent DS-160 case armed a discrepancy probe")
        spoken_trap_events = [
            payload
            for payload in _m35_event_payloads(evidence, "officer_question_observed")
            if payload.get("plan_id") == expected_plan_id and payload.get("question_kind") == "trap"
        ]
        if spoken_trap_events:
            raise HarnessAssertionError("Consistent DS-160 case spoke a discrepancy probe")
        if _m35_ds160_trap_artifacts(evidence):
            raise HarnessAssertionError("Consistent DS-160 case persisted discrepancy artifacts")
        exposures = evidence.get("conflict_exposures")
        if not isinstance(exposures, list) or exposures:
            raise HarnessAssertionError("Consistent DS-160 case has conflict exposure evidence")
        report_row = evidence.get("report")
        report = report_row.get("report_json") if isinstance(report_row, Mapping) else None
        report_traps = report.get("traps") if isinstance(report, Mapping) else None
        if not isinstance(report_traps, list) or report_traps:
            raise HarnessAssertionError("Consistent DS-160 judge report contains discrepancy traps")
        return {
            "m35_ds160_material_consumed": True,
            "m35_ds160_clean_zero_probes": True,
            "m35_ds160_mismatch_grounded": False,
            "m35_ds160_probe_count": 0,
            "m35_ds160_probe_event_count": 0,
        }

    if len(raw_traps) != 1 or len(ds160_traps) != 1:
        raise HarnessAssertionError(
            "Mismatched Rohit case must arm exactly one DS-160 discrepancy probe"
        )
    grounded_trap_ids: list[str] = []
    spoken_probe_evidence: list[dict[str, Any]] = []
    persisted_exposure_evidence: list[dict[str, Any]] = []
    for trap in ds160_traps:
        trap_id = trap.get("id")
        probe = trap.get("probe")
        arming = trap.get("arming_evidence")
        claim_values = trap.get("claim_values")
        if (
            not isinstance(trap_id, str)
            or not trap_id
            or not isinstance(probe, str)
            or not probe.strip()
            or not isinstance(arming, Mapping)
            or not isinstance(claim_values, list)
            or len(claim_values) < 2
        ):
            raise HarnessAssertionError("M3.5-E DS-160 trap is malformed")
        fingerprint = arming.get("conflict_fingerprint")
        claim_ids = arming.get("claim_ids")
        if (
            not isinstance(fingerprint, str)
            or _SHA256_RE.fullmatch(fingerprint) is None
            or arming.get("conflict_status") != "unresolved"
            or arming.get("user_seen") is not True
            or arming.get("semantic_values_differ") is not True
            or not isinstance(claim_ids, list)
        ):
            raise HarnessAssertionError("M3.5-E DS-160 trap lacks exact exposure evidence")
        claims = [claim for claim in claim_values if isinstance(claim, Mapping)]
        if {str(claim.get("field_key") or "") for claim in claims} != {"admission.university"}:
            raise HarnessAssertionError(
                "M3.5-E Rohit trap is not the expected university discrepancy"
            )
        if not any(_is_ds160_claim_value(claim) for claim in claims) or not any(
            _is_non_ds160_document_claim_value(claim) for claim in claims
        ):
            raise HarnessAssertionError(
                "M3.5-E mismatch is not between DS-160 and document receipts"
            )
        plan_claim_ids = {str(claim.get("claim_id") or "") for claim in claims}
        if "" in plan_claim_ids or plan_claim_ids != set(claim_ids):
            raise HarnessAssertionError("M3.5-E DS-160 trap claim receipts are incomplete")
        distinct_receipts: dict[tuple[object, object, object], tuple[str, str]] = {}
        for claim in claims:
            display_value = claim.get("display_value")
            receipt_label = claim.get("receipt_label")
            if (
                not isinstance(display_value, str)
                or not display_value.strip()
                or not isinstance(receipt_label, str)
                or not receipt_label.strip()
            ):
                raise HarnessAssertionError("M3.5-E DS-160 claim lacks value or receipt")
            semantic_key = (
                claim.get("normalized_amount"),
                claim.get("currency"),
                claim.get("normalized_value") or _normalized_text(display_value),
            )
            distinct_receipts.setdefault(
                semantic_key,
                (display_value.strip(), receipt_label.strip()),
            )
        if len(distinct_receipts) < 2:
            raise HarnessAssertionError("M3.5-E DS-160 mismatch is not semantically distinct")
        for display_value, receipt_label in distinct_receipts.values():
            if display_value not in probe or receipt_label not in probe:
                raise HarnessAssertionError(
                    "M3.5-E DS-160 probe does not quote both exact values and receipts"
                )

        persisted_exposure_evidence.append(
            _assert_m35_ds160_exposure(
                evidence,
                expected_plan_id=expected_plan_id,
                session=session,
                trap_id=trap_id,
                field_key=str(claims[0].get("field_key") or ""),
                claim_ids=tuple(str(claim.get("claim_id") or "") for claim in claims),
                fingerprint=fingerprint,
            )
        )

        spoken_probe_evidence.append(
            _assert_m35_ds160_probe_spoken(
                evidence,
                expected_plan_id=expected_plan_id,
                trap_id=trap_id,
                probe=probe,
                exact_receipts=tuple(distinct_receipts.values()),
            )
        )

        report_row = evidence.get("report")
        if not isinstance(report_row, Mapping) or report_row.get("status") != "ready":
            raise HarnessAssertionError("M3.5-E judge report is not ready")
        report = report_row.get("report_json") if isinstance(report_row, Mapping) else None
        report_traps = report.get("traps") if isinstance(report, Mapping) else None
        if not isinstance(report_traps, list):
            raise HarnessAssertionError("M3.5-E judge report is missing trap assessments")
        report_trap = next(
            (
                item
                for item in report_traps
                if isinstance(item, Mapping) and item.get("id") == trap_id
            ),
            None,
        )
        if not isinstance(report_trap, Mapping):
            raise HarnessAssertionError("M3.5-E judge omitted the DS-160 trap")
        case_statement = report_trap.get("case_file_statement")
        if not isinstance(case_statement, str):
            raise HarnessAssertionError("M3.5-E judge omitted the DS-160 case statement")
        for display_value, receipt_label in distinct_receipts.values():
            if display_value.casefold() not in case_statement.casefold() or (
                receipt_label.casefold() not in case_statement.casefold()
            ):
                raise HarnessAssertionError(
                    "M3.5-E judge did not preserve exact DS-160 values and receipts"
                )
        grounded_trap_ids.append(trap_id)

    return {
        "m35_ds160_material_consumed": True,
        "m35_ds160_clean_zero_probes": False,
        "m35_ds160_mismatch_grounded": True,
        "m35_ds160_probe_count": len(grounded_trap_ids),
        "m35_ds160_trap_ids": grounded_trap_ids,
        "m35_ds160_probe_spoken_verified": True,
        "m35_ds160_probe_event_count": len(spoken_probe_evidence),
        "m35_ds160_probe_receipt_count": sum(
            int(item["receipt_count"]) for item in spoken_probe_evidence
        ),
        "m35_ds160_probe_spoken_fingerprint": spoken_probe_evidence[0]["spoken_fingerprint"],
        "m35_ds160_probe_officer_turn_sequences": [
            item["officer_turn_sequence"] for item in spoken_probe_evidence
        ],
        "m35_ds160_document_mismatch_verified": True,
        "m35_ds160_exposure_verified": True,
        "m35_ds160_exposure_id": persisted_exposure_evidence[0]["exposure_id"],
        "m35_ds160_exposure_case_file_id": persisted_exposure_evidence[0]["case_file_id"],
        "m35_ds160_exposure_case_version": persisted_exposure_evidence[0]["case_file_version"],
        "m35_ds160_exposure_field_key": persisted_exposure_evidence[0]["field_key"],
        "m35_ds160_exposure_claim_count": persisted_exposure_evidence[0]["claim_count"],
        "m35_ds160_exposure_fingerprint": persisted_exposure_evidence[0]["fingerprint"],
        "m35_ds160_exposure_preceded_plan": True,
    }


def _m35_ds160_trap_artifacts(evidence: Mapping[str, Any]) -> bool:
    for event_type in ("officer_question_observed", "trap_answer_observed"):
        for payload in _m35_event_payloads(evidence, event_type):
            if payload.get("question_kind") == "trap" or payload.get("trap_id"):
                return True
    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    for turn in turns:
        if not isinstance(turn, Mapping):
            continue
        metadata = turn.get("metadata_json", turn.get("metadata", {}))
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        if isinstance(metadata, Mapping) and metadata.get("trap_phases"):
            return True
    return False


def _coerce_datetime(value: object, *, field_name: str) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
    raise HarnessAssertionError(f"M3.5-E {field_name} is not a persisted timestamp")


def _assert_m35_ds160_exposure(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    session: Mapping[str, Any],
    trap_id: str,
    field_key: str,
    claim_ids: Sequence[str],
    fingerprint: str,
) -> dict[str, Any]:
    if evidence.get("m35_exposure_plan_id") != expected_plan_id:
        raise HarnessAssertionError("M3.5-E exposure evidence references the wrong plan")
    exposures = evidence.get("conflict_exposures")
    if not isinstance(exposures, list) or len(exposures) != 1:
        raise HarnessAssertionError(
            "M3.5-E Rohit plan requires one persisted render-time conflict exposure"
        )
    exposure = exposures[0]
    expected_claim_ids = tuple(sorted(claim_ids))
    persisted_claim_ids = exposure.get("claim_ids") if isinstance(exposure, Mapping) else None
    if (
        not isinstance(exposure, Mapping)
        or not isinstance(exposure.get("id"), str)
        or not exposure.get("id")
        or exposure.get("case_file_id") != session.get("case_file_id")
        or exposure.get("case_file_version") != session.get("case_file_version")
        or exposure.get("field_key") != field_key
        or tuple(sorted(persisted_claim_ids or ())) != expected_claim_ids
        or exposure.get("conflict_fingerprint") != fingerprint
    ):
        raise HarnessAssertionError(
            f"M3.5-E persisted exposure does not match DS-160 trap {trap_id}"
        )
    exposed_at = _coerce_datetime(exposure.get("exposed_at"), field_name="exposure time")
    plan_created_at = _coerce_datetime(
        evidence.get("m35_plan_created_at"),
        field_name="plan creation time",
    )
    if exposed_at > plan_created_at:
        raise HarnessAssertionError("M3.5-E conflict exposure occurred after plan creation")
    return {
        "exposure_id": exposure["id"],
        "case_file_id": exposure["case_file_id"],
        "case_file_version": exposure["case_file_version"],
        "field_key": exposure["field_key"],
        "claim_count": len(expected_claim_ids),
        "fingerprint": exposure["conflict_fingerprint"],
    }


def _contains_exact_fragment(text: str, fragment: str) -> bool:
    return " ".join(fragment.casefold().split()) in " ".join(text.casefold().split())


def _assert_exact_receipts(
    text: object,
    exact_receipts: Sequence[tuple[str, str]],
    *,
    field_name: str,
) -> str:
    if not isinstance(text, str) or not text.strip():
        raise HarnessAssertionError(f"M3.5-E {field_name} is missing")
    for display_value, receipt_label in exact_receipts:
        if not _contains_exact_fragment(text, display_value) or not _contains_exact_fragment(
            text,
            receipt_label,
        ):
            raise HarnessAssertionError(
                f"M3.5-E {field_name} does not contain both exact values and receipt labels"
            )
    return text.strip()


def _assert_m35_ds160_probe_spoken(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    trap_id: str,
    probe: str,
    exact_receipts: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    observations = [
        payload
        for payload in _m35_event_payloads(evidence, "officer_question_observed")
        if payload.get("plan_id") == expected_plan_id
        and payload.get("question_kind") == "trap"
        and _normalized_text(str(payload.get("planned_question") or "")) == _normalized_text(probe)
    ]
    if len(observations) != 1:
        raise HarnessAssertionError(
            "M3.5-E DS-160 probe was not observed exactly once as a spoken question"
        )
    observation = observations[0]
    planned_question = _assert_exact_receipts(
        observation.get("planned_question"),
        exact_receipts,
        field_name="persisted probe event plan",
    )
    actual_question = _assert_exact_receipts(
        observation.get("actual_officer_question"),
        exact_receipts,
        field_name="persisted probe event speech",
    )
    if not _looks_like_question_or_direct_reask(actual_question):
        raise HarnessAssertionError("M3.5-E persisted discrepancy speech is not a question")
    officer_turn_sequence = observation.get("question_turn_sequence")
    if not isinstance(officer_turn_sequence, int) or isinstance(officer_turn_sequence, bool):
        raise HarnessAssertionError("M3.5-E spoken probe event has no officer turn link")

    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    officer_turn = next(
        (
            turn
            for turn in turns
            if isinstance(turn, Mapping)
            and turn.get("sequence") == officer_turn_sequence
            and turn.get("role") == "officer"
        ),
        None,
    )
    if not isinstance(officer_turn, Mapping) or officer_turn.get("interrupted") is True:
        raise HarnessAssertionError("M3.5-E spoken probe event does not link to a played turn")
    metadata = officer_turn.get("metadata_json", officer_turn.get("metadata", {}))
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    if isinstance(metadata, Mapping) and metadata.get("playback_status") == "cancelled":
        raise HarnessAssertionError("M3.5-E discrepancy probe was cancelled before playback")
    spoken_turn = _assert_exact_receipts(
        officer_turn.get("transcript"),
        exact_receipts,
        field_name="persisted spoken officer turn",
    )
    if _normalized_text(spoken_turn) != _normalized_text(actual_question):
        raise HarnessAssertionError("M3.5-E spoken probe event differs from its officer turn")

    answer_events = [
        payload
        for payload in _m35_event_payloads(evidence, "trap_answer_observed")
        if payload.get("plan_id") == expected_plan_id
        and payload.get("trap_id") == trap_id
        and payload.get("phase") == "probe"
    ]
    if len(answer_events) != 1:
        raise HarnessAssertionError("M3.5-E spoken probe has no unique persisted answer event")
    answer_event = answer_events[0]
    if (
        answer_event.get("officer_turn_sequence") != officer_turn_sequence
        or answer_event.get("trap_directive_sha256")
        != hashlib.sha256(probe.strip().encode("utf-8")).hexdigest()
    ):
        raise HarnessAssertionError("M3.5-E probe answer event is not linked to its directive")
    _assert_exact_receipts(
        answer_event.get("planned_question"),
        exact_receipts,
        field_name="persisted probe answer event",
    )

    linked_user_turns: list[Mapping[str, Any]] = []
    for turn in turns:
        if not isinstance(turn, Mapping) or turn.get("role") != "user":
            continue
        turn_metadata = turn.get("metadata_json", turn.get("metadata", {}))
        if isinstance(turn_metadata, str):
            turn_metadata = json.loads(turn_metadata)
        if not isinstance(turn_metadata, Mapping):
            continue
        phases = turn_metadata.get("trap_phases")
        if (
            turn_metadata.get("officer_turn_sequence") == officer_turn_sequence
            and isinstance(phases, list)
            and {"trap_id": trap_id, "phase": "probe"} in phases
        ):
            linked_user_turns.append(turn)
    if len(linked_user_turns) != 1:
        raise HarnessAssertionError("M3.5-E probe event lacks one linked persisted answer turn")
    event_answer = answer_event.get("answer")
    if not isinstance(event_answer, str) or _normalized_text(event_answer) != _normalized_text(
        str(linked_user_turns[0].get("transcript") or "")
    ):
        raise HarnessAssertionError("M3.5-E probe answer event differs from its user turn")
    return {
        "receipt_count": len(exact_receipts),
        "officer_turn_sequence": officer_turn_sequence,
        "spoken_fingerprint": hashlib.sha256(
            _normalized_text(spoken_turn).encode("utf-8")
        ).hexdigest(),
        "planned_question": planned_question,
    }


def _contains_ds160_material(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized_key = str(key).casefold()
            if normalized_key == "ds160" or normalized_key.startswith("ds160."):
                return True
            if normalized_key == "source_kind" and str(item).casefold().startswith("ds160_"):
                return True
            if normalized_key == "source_context" and str(item).casefold().startswith("ds160:"):
                return True
            if _contains_ds160_material(item):
                return True
    elif isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return any(_contains_ds160_material(item) for item in value)
    return False


def _is_ds160_trap(trap: Mapping[str, Any]) -> bool:
    if str(trap.get("id") or "").casefold().startswith("ds160_"):
        return True
    claims = trap.get("claim_values")
    if not isinstance(claims, list):
        return False
    return any(
        isinstance(claim, Mapping)
        and (
            str(claim.get("source_kind") or "").casefold().startswith("ds160_")
            or str(claim.get("source_context") or "").casefold().startswith("ds160:")
            or str(claim.get("field_key") or "").casefold().startswith("ds160.")
        )
        for claim in claims
    )


def _is_ds160_claim_value(claim: Mapping[str, Any]) -> bool:
    return (
        str(claim.get("source_kind") or "").casefold().startswith("ds160_")
        or str(claim.get("source_context") or "").casefold().startswith("ds160:")
        or str(claim.get("field_key") or "").casefold().startswith("ds160.")
    )


def _is_non_ds160_document_claim_value(claim: Mapping[str, Any]) -> bool:
    return not _is_ds160_claim_value(claim) and bool(claim.get("document_id"))


def assert_m35_persona_diversity(
    first_evidence: Mapping[str, Any],
    second_evidence: Mapping[str, Any],
    *,
    first_plan_id: str,
    second_plan_id: str,
) -> dict[str, Any]:
    """Prove same-case plans and spoken interviews differ across personas."""

    first_session, first_plan = _m35_plan_snapshot(
        first_evidence,
        expected_plan_id=first_plan_id,
    )
    second_session, second_plan = _m35_plan_snapshot(
        second_evidence,
        expected_plan_id=second_plan_id,
    )
    if first_plan.get("case_file_id") != second_plan.get("case_file_id"):
        raise HarnessAssertionError("M3.5 persona diversity runs did not use the same case")
    if first_plan_id == second_plan_id:
        raise HarnessAssertionError("M3.5 persona diversity runs reused one plan")
    if {first_plan.get("persona_id"), second_plan.get("persona_id")} != {
        "neutral",
        "strict",
    }:
        raise HarnessAssertionError("M3.5 persona diversity runs lack neutral and strict personas")
    if first_session.get("user_id") and first_session.get("user_id") != second_session.get(
        "user_id"
    ):
        raise HarnessAssertionError("M3.5 persona diversity runs used different applicants")

    first_plan_questions = _m35_plan_questions(first_plan)
    second_plan_questions = _m35_plan_questions(second_plan)
    plan_fraction, plan_matches = _m35_diversity_fraction(
        first_plan_questions,
        second_plan_questions,
    )
    if plan_fraction > _M35_MAX_NEAR_DUPLICATE_FRACTION:
        raise HarnessAssertionError("M3.5 plan diversity exceeded the near-duplicate budget")

    first_spoken = _m35_spoken_questions(first_evidence)
    second_spoken = _m35_spoken_questions(second_evidence)
    if len(first_spoken) < 2 or len(second_spoken) < 2:
        raise HarnessAssertionError("M3.5 persona runs lack enough spoken questions")
    spoken_fraction, spoken_matches = _m35_diversity_fraction(first_spoken, second_spoken)
    if spoken_fraction > _M35_MAX_NEAR_DUPLICATE_FRACTION:
        raise HarnessAssertionError("M3.5 spoken-question diversity exceeded the overlap budget")

    exclusions = second_plan.get("exclusions")
    if not isinstance(exclusions, list) or not exclusions:
        raise HarnessAssertionError("Second M3.5 plan did not persist prior questions")
    excluded_prior_questions = sum(
        any(_m35_questions_are_near_duplicates(question, excluded) for excluded in exclusions)
        for question in first_spoken
    )
    if excluded_prior_questions < 2:
        raise HarnessAssertionError("Second M3.5 plan exclusions do not cover the prior interview")
    if any(
        _m35_questions_are_near_duplicates(question, excluded)
        for question in second_spoken
        for excluded in exclusions
    ):
        raise HarnessAssertionError("Second M3.5 interview repeated a prior-session question")

    first_strategy = _json_object(
        first_plan.get("persona_strategy"),
        field_name="first persona_strategy",
    )
    second_strategy = _json_object(
        second_plan.get("persona_strategy"),
        field_name="second persona_strategy",
    )
    if first_strategy == second_strategy:
        raise HarnessAssertionError("M3.5 personas persisted identical probe strategy")
    first_area_order = [
        area.get("area") for area in first_plan.get("probe_areas", []) if isinstance(area, Mapping)
    ]
    second_area_order = [
        area.get("area") for area in second_plan.get("probe_areas", []) if isinstance(area, Mapping)
    ]
    if first_area_order == second_area_order:
        raise HarnessAssertionError("M3.5 personas did not change probe emphasis or order")

    return {
        "m35_persona_diversity_verified": True,
        "m35_same_case_verified": True,
        "m35_plan_near_duplicate_fraction": round(plan_fraction, 4),
        "m35_plan_near_duplicate_count": plan_matches,
        "m35_spoken_near_duplicate_fraction": round(spoken_fraction, 4),
        "m35_spoken_near_duplicate_count": spoken_matches,
        "m35_prior_question_exclusion_count": excluded_prior_questions,
        "m35_probe_emphasis_verified": True,
    }


def assert_m35_contextual_interruption(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
) -> dict[str, Any]:
    """Verify a forced interruption reacts to the actual ramble without re-asking."""

    _m35_plan_snapshot(evidence, expected_plan_id=expected_plan_id)
    events = [
        payload
        for payload in _m35_event_payloads(evidence, "officer_interruption")
        if payload.get("plan_id") == expected_plan_id
    ]
    if len(events) != 1:
        raise HarnessAssertionError("M3.5 ramble run needs one plan-linked interruption")
    payload = events[0]
    excerpt = payload.get("answer_excerpt")
    excerpt_sha256 = payload.get("answer_excerpt_sha256")
    previous_question = payload.get("previous_question")
    if (
        not isinstance(excerpt, str)
        or not excerpt.strip()
        or not isinstance(excerpt_sha256, str)
        or excerpt_sha256 != hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
        or not isinstance(previous_question, str)
        or not previous_question.strip()
        or payload.get("contextual_reaction_required") is not True
        or payload.get("verbatim_reask_forbidden") is not True
    ):
        raise HarnessAssertionError("M3.5 interruption lacks immutable ramble context")
    user_turn_sequence = payload.get("user_turn_sequence")
    prior_officer_sequence = payload.get("officer_turn_sequence")
    if (
        not isinstance(user_turn_sequence, int)
        or isinstance(user_turn_sequence, bool)
        or not isinstance(prior_officer_sequence, int)
        or isinstance(prior_officer_sequence, bool)
        or prior_officer_sequence >= user_turn_sequence
    ):
        raise HarnessAssertionError("M3.5 interruption lacks ordered turn links")

    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    ordered_turns = sorted(
        (
            turn
            for turn in turns
            if isinstance(turn, Mapping) and isinstance(turn.get("sequence"), int)
        ),
        key=lambda turn: int(turn["sequence"]),
    )
    user_turn = next(
        (turn for turn in ordered_turns if turn.get("sequence") == user_turn_sequence),
        None,
    )
    if not isinstance(user_turn, Mapping) or user_turn.get("role") != "user":
        raise HarnessAssertionError("M3.5 interruption does not link to its ramble turn")
    user_transcript = str(user_turn.get("transcript") or "")
    if _normalized_text(excerpt) not in _normalized_text(user_transcript):
        raise HarnessAssertionError("M3.5 interruption excerpt does not match the ramble turn")
    response_turn = next(
        (
            turn
            for turn in ordered_turns
            if int(turn["sequence"]) > user_turn_sequence
            and turn.get("role") == "officer"
            and turn.get("interrupted") is not True
        ),
        None,
    )
    if not isinstance(response_turn, Mapping):
        raise HarnessAssertionError("M3.5 interruption has no played officer reaction")
    actual_question = str(response_turn.get("transcript") or "").strip()
    if not _looks_like_question_or_direct_reask(actual_question):
        raise HarnessAssertionError("M3.5 interruption reaction is not a follow-up question")
    if _m35_questions_are_near_duplicates(actual_question, previous_question):
        raise HarnessAssertionError("M3.5 interruption repeated the previous question")
    reaction_tokens = _semantic_tokens(actual_question) & _semantic_tokens(
        excerpt
    ) - _semantic_tokens(previous_question)
    if not reaction_tokens:
        raise HarnessAssertionError("M3.5 interruption did not reference the actual ramble")
    return {
        "m35_contextual_interruption_verified": True,
        "m35_interruption_reason": payload.get("reason"),
        "m35_interruption_user_turn_sequence": user_turn_sequence,
        "m35_interruption_officer_turn_sequence": response_turn.get("sequence"),
        "m35_interruption_reaction_token_count": len(reaction_tokens),
        "m35_interruption_question_fingerprint": hashlib.sha256(
            _normalized_text(actual_question).encode("utf-8")
        ).hexdigest(),
    }


def assert_m35_contextual_follow_up(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
) -> dict[str, Any]:
    """Verify one persisted answer-conditioned follow-up chain."""

    _m35_plan_snapshot(evidence, expected_plan_id=expected_plan_id)
    delivered = [
        payload
        for payload in _m35_event_payloads(evidence, "contextual_follow_up_delivered")
        if payload.get("plan_id") == expected_plan_id
        and isinstance(payload.get("candidate_branches"), list)
        and bool(payload.get("candidate_branches"))
    ]
    completed = [
        payload
        for payload in _m35_event_payloads(evidence, "contextual_follow_up_completed")
        if payload.get("plan_id") == expected_plan_id
    ]
    if not delivered or not completed:
        raise HarnessAssertionError("M3.5 interview has no completed contextual follow-up chain")

    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    turn_by_sequence = {
        turn.get("sequence"): turn
        for turn in turns
        if isinstance(turn, Mapping) and isinstance(turn.get("sequence"), int)
    }
    verified = 0
    selection_modes: set[str] = set()
    for payload in delivered:
        answer_sequence = payload.get("answer_turn_sequence")
        question_sequence = payload.get("question_turn_sequence")
        follow_up_sequence = payload.get("follow_up_officer_turn_sequence")
        actual_question = payload.get("actual_question")
        actual_follow_up = payload.get("actual_follow_up_question")
        answer_excerpt = payload.get("answer_excerpt")
        if (
            not isinstance(answer_sequence, int)
            or isinstance(answer_sequence, bool)
            or not isinstance(question_sequence, int)
            or isinstance(question_sequence, bool)
            or not isinstance(follow_up_sequence, int)
            or isinstance(follow_up_sequence, bool)
            or not question_sequence < answer_sequence < follow_up_sequence
            or not isinstance(actual_question, str)
            or not isinstance(actual_follow_up, str)
            or not isinstance(answer_excerpt, str)
            or not answer_excerpt.strip()
            or payload.get("verbatim_reask_forbidden") is not True
        ):
            raise HarnessAssertionError("M3.5 contextual follow-up has invalid turn links")
        if (
            payload.get("answer_excerpt_sha256")
            != hashlib.sha256(answer_excerpt.encode("utf-8")).hexdigest()
        ):
            raise HarnessAssertionError("M3.5 contextual follow-up answer excerpt changed")
        if _m35_questions_are_near_duplicates(actual_question, actual_follow_up):
            raise HarnessAssertionError("M3.5 contextual follow-up repeated the prior question")
        if not _looks_like_question_or_direct_reask(actual_follow_up):
            raise HarnessAssertionError("M3.5 contextual follow-up is not a question")

        candidates = payload.get("candidate_branches")
        selection_mode = payload.get("selection_mode")
        if not isinstance(candidates, list) or not candidates:
            raise HarnessAssertionError("M3.5 contextual follow-up has no candidate branches")
        if selection_mode not in {"runtime_signal_match", "officer_model"}:
            raise HarnessAssertionError("M3.5 contextual follow-up has no selection mode")
        selection_modes.add(selection_mode)
        if selection_mode == "runtime_signal_match":
            selected_condition_id = payload.get("selected_condition_id")
            selected = next(
                (
                    branch
                    for branch in candidates
                    if isinstance(branch, Mapping)
                    and branch.get("condition_id") == selected_condition_id
                ),
                None,
            )
            if not isinstance(selected, Mapping):
                raise HarnessAssertionError("M3.5 selected follow-up branch is missing")
            selected_question = str(selected.get("question") or "")
            if _semantic_link_score(actual_follow_up, selected_question) <= 0:
                raise HarnessAssertionError("M3.5 delivered follow-up changed branch intent")
            answer_signals = selected.get("answer_signals")
            if not isinstance(answer_signals, list) or not any(
                _normalized_text(str(signal)) in _normalized_text(answer_excerpt)
                for signal in answer_signals
                if str(signal).strip()
            ):
                raise HarnessAssertionError("M3.5 follow-up branch did not match the answer")
        else:
            reaction_tokens = _semantic_tokens(actual_follow_up) & _semantic_tokens(
                answer_excerpt
            ) - _semantic_tokens(actual_question)
            if not reaction_tokens:
                raise HarnessAssertionError("M3.5 model follow-up did not react to the answer")

        officer_turn = turn_by_sequence.get(follow_up_sequence)
        if (
            not isinstance(officer_turn, Mapping)
            or officer_turn.get("role") != "officer"
            or _normalized_text(str(officer_turn.get("transcript") or ""))
            != _normalized_text(actual_follow_up)
        ):
            raise HarnessAssertionError("M3.5 follow-up event does not match its officer turn")
        matching_completion = next(
            (
                item
                for item in completed
                if item.get("follow_up_officer_turn_sequence") == follow_up_sequence
            ),
            None,
        )
        if not isinstance(matching_completion, Mapping):
            raise HarnessAssertionError("M3.5 follow-up has no persisted answer completion")
        follow_up_answer_sequence = matching_completion.get("follow_up_answer_turn_sequence")
        if (
            not isinstance(follow_up_answer_sequence, int)
            or isinstance(follow_up_answer_sequence, bool)
            or follow_up_answer_sequence <= follow_up_sequence
            or turn_by_sequence.get(follow_up_answer_sequence, {}).get("role") != "user"
        ):
            raise HarnessAssertionError("M3.5 follow-up answer link is invalid")
        verified += 1

    return {
        "m35_contextual_follow_up_verified": True,
        "m35_contextual_follow_up_count": verified,
        "m35_contextual_follow_up_modes": sorted(selection_modes),
    }


def _m35_forbidden_report_keys(value: Any) -> set[str]:
    forbidden: set[str] = set()
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).casefold()
            if normalized in {
                "tip",
                "tips",
                "reddit",
                "source_url",
                "evidence_quote",
                "source_quote",
                "raw_text",
            }:
                forbidden.add(str(key))
            forbidden.update(_m35_forbidden_report_keys(item))
    elif isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        for item in value:
            forbidden.update(_m35_forbidden_report_keys(item))
    return forbidden


def _m35_signal_matches(text: str, signal: str) -> bool:
    return answer_signal_matches(signal, text)


def assert_m35_report_corpus_grounding(
    evidence: Mapping[str, Any],
    *,
    expected_plan_id: str,
    require_grounding: bool = False,
) -> dict[str, Any]:
    """Validate aggregate, anonymized corpus grounding wherever the report emits it."""

    _, plan = _m35_plan_snapshot(evidence, expected_plan_id=expected_plan_id)
    report_row = evidence.get("report")
    if not isinstance(report_row, Mapping) or report_row.get("status") != "ready":
        raise HarnessAssertionError("M3.5 corpus-grounding report is not ready")
    report = report_row.get("report_json")
    if not isinstance(report, Mapping):
        raise HarnessAssertionError("M3.5 corpus-grounding report document is missing")
    forbidden_keys = _m35_forbidden_report_keys(report)
    if forbidden_keys:
        raise HarnessAssertionError("M3.5 report surfaced raw corpus or tips fields")

    raw_heuristics = plan.get("matched_corpus_heuristics")
    if not isinstance(raw_heuristics, list):
        raise HarnessAssertionError("M3.5 plan is missing corpus heuristic matches")
    allowed: dict[str, tuple[object, object]] = {}
    for item in raw_heuristics:
        if not isinstance(item, Mapping) or not item.get("id"):
            raise HarnessAssertionError("M3.5 plan contains a malformed corpus heuristic")
        heuristic_id = str(item["id"])
        if _m35_is_stub_corpus_id(heuristic_id):
            raise HarnessAssertionError("M3.5 report grounding still uses a stub heuristic ID")
        if _M35_ACTIVE_HEURISTIC_ID_RE.fullmatch(heuristic_id) is None:
            raise HarnessAssertionError("M3.5 report grounding lacks an active corpus heuristic ID")
        if item.get("active") is False or item.get("killed") is True:
            raise HarnessAssertionError("M3.5 report grounding cites an inactive corpus heuristic")
        tier = item.get("confidence_tier")
        direction = item.get("direction")
        if tier not in {"high", "medium"} or direction not in {"raises", "lowers"}:
            raise HarnessAssertionError("M3.5 report grounding cites a non-active heuristic tier")
        allowed[heuristic_id] = (tier, direction)
    canonical = evidence.get("canonical_transcript")
    transcript_turns = (
        canonical.get("turns") if isinstance(canonical, Mapping) else evidence.get("turns")
    )
    user_answers = [
        str(turn.get("transcript") or "")
        for turn in transcript_turns or []
        if isinstance(turn, Mapping) and turn.get("role") == "user"
    ]
    triggered_ids: set[str] = set()
    for heuristic in raw_heuristics:
        if not isinstance(heuristic, Mapping) or not heuristic.get("id"):
            continue
        signals = heuristic.get("answer_signals")
        exclusions = heuristic.get("exclusions")
        if not isinstance(signals, list) or not signals:
            continue
        exclusion_values = exclusions if isinstance(exclusions, list) else []
        if any(
            any(_m35_signal_matches(answer, str(signal)) for signal in signals)
            and not any(
                _m35_signal_matches(answer, str(exclusion)) for exclusion in exclusion_values
            )
            for answer in user_answers
        ):
            triggered_ids.add(str(heuristic["id"]))
    grounding_ids: list[str] = []
    dimensions = report.get("dimensions")
    if not isinstance(dimensions, list):
        raise HarnessAssertionError("M3.5 report is missing scored dimensions")
    for dimension in dimensions:
        findings = dimension.get("findings") if isinstance(dimension, Mapping) else None
        if not isinstance(findings, list):
            raise HarnessAssertionError("M3.5 report dimension findings are malformed")
        for finding in findings:
            grounding = finding.get("corpus_grounding") if isinstance(finding, Mapping) else None
            if not isinstance(grounding, list):
                raise HarnessAssertionError("M3.5 report finding lacks corpus grounding metadata")
            for item in grounding:
                if not isinstance(item, Mapping) or set(item) != {
                    "heuristic_id",
                    "corroboration_tier",
                    "direction",
                    "language",
                }:
                    raise HarnessAssertionError("M3.5 report corpus grounding has unsafe fields")
                heuristic_id = item.get("heuristic_id")
                tier = item.get("corroboration_tier")
                direction = item.get("direction")
                if isinstance(heuristic_id, str) and _m35_is_stub_corpus_id(heuristic_id):
                    raise HarnessAssertionError(
                        "M3.5 report grounding still uses a stub heuristic ID"
                    )
                if allowed.get(str(heuristic_id)) != (tier, direction):
                    raise HarnessAssertionError("M3.5 report cites an unavailable corpus heuristic")
                if item.get("language") != _M35_CORPUS_GROUNDING_LANGUAGE.get((tier, direction)):
                    raise HarnessAssertionError("M3.5 report uses dishonest corroboration language")
                if str(heuristic_id) in grounding_ids:
                    raise HarnessAssertionError("M3.5 report repeated a corpus heuristic")
                grounding_ids.append(str(heuristic_id))
    missing_triggered = triggered_ids - set(grounding_ids)
    if missing_triggered:
        raise HarnessAssertionError("M3.5 report omitted a transcript-matched corpus heuristic")
    unexpected_grounding = set(grounding_ids) - triggered_ids
    if unexpected_grounding:
        raise HarnessAssertionError("M3.5 report cited an untriggered corpus heuristic")
    if require_grounding and not grounding_ids:
        raise HarnessAssertionError("M3.5 report did not emit an expected corpus-grounded finding")
    return {
        "m35_report_corpus_grounding_verified": True,
        "m35_report_corpus_grounding_count": len(grounding_ids),
        "m35_report_corpus_heuristic_ids": sorted(set(grounding_ids)),
        "m35_report_active_corpus_heuristic_ids": sorted(set(grounding_ids)),
        "m35_report_positive_corpus_match_verified": bool(grounding_ids),
        "m35_report_triggered_corpus_heuristic_count": len(triggered_ids),
        "m35_report_raw_corpus_absent": True,
    }


def assert_plan_want_cutoff(
    evidence: dict[str, Any],
    *,
    expected_plan_id: str,
) -> dict[str, Any]:
    """Verify a persisted plan-want cutoff against its exact interrupted turn."""

    session = evidence.get("session")
    if not isinstance(session, dict):
        raise HarnessAssertionError("Session evidence is missing the persisted session row")
    plan = _json_object(session.get("plan_snapshot"), field_name="plan_snapshot")
    if session.get("plan_id") != expected_plan_id or plan.get("plan_id") != expected_plan_id:
        raise HarnessAssertionError("Plan-want cutoff evidence references the wrong plan")

    policy = _json_object(
        plan.get("interruption_policy"),
        field_name="plan interruption_policy",
    )
    patience_sec = policy.get("patience_sec")
    if not isinstance(patience_sec, int) or isinstance(patience_sec, bool) or patience_sec <= 0:
        raise HarnessAssertionError("Persisted plan has an invalid interruption patience")
    patience_ms = patience_sec * 1_000

    events = evidence.get("events")
    if not isinstance(events, list):
        raise HarnessAssertionError("Session evidence is missing timeline events")
    matching_events: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") != "officer_interruption":
            continue
        payload = _json_object(
            event.get("payload_json", event.get("payload")),
            field_name="officer_interruption payload",
        )
        if (
            payload.get("reason")
            in {
                "missing_plan_want",
                "patience_budget",
            }
            and payload.get("plan_id") == expected_plan_id
        ):
            matching_events.append(payload)
    if len(matching_events) != 1:
        raise HarnessAssertionError(
            "Persisted session must contain exactly one plan-linked plan-want interruption"
        )
    payload = matching_events[0]
    reason = str(payload["reason"])

    required_want = payload.get("required_want")
    if not isinstance(required_want, str) or not required_want.strip():
        raise HarnessAssertionError("Plan-want interruption is missing the required want")
    required_want = required_want.strip()
    duration_ms = payload.get("user_speech_duration_ms")
    if not isinstance(duration_ms, int) or isinstance(duration_ms, bool) or duration_ms <= 0:
        raise HarnessAssertionError("Plan-want interruption has an invalid speech duration")
    tolerance_ms = 750
    if duration_ms < patience_ms - tolerance_ms:
        raise HarnessAssertionError("Plan-want interruption fired before persisted plan patience")
    if duration_ms > patience_ms + tolerance_ms:
        raise HarnessAssertionError("Plan-want interruption fired beyond persisted plan patience")
    transcript_available_at_trigger = payload.get("transcript_available_at_trigger")
    if not isinstance(transcript_available_at_trigger, bool):
        raise HarnessAssertionError("Plan-want interruption is missing transcript timing evidence")

    probe_area = payload.get("probe_area")
    planned_question = payload.get("planned_question")
    question_context = payload.get("question_context")
    officer_turn_sequence = payload.get("officer_turn_sequence")
    user_turn_sequence = payload.get("user_turn_sequence")
    if not isinstance(probe_area, str) or not probe_area.strip():
        raise HarnessAssertionError("Plan-want interruption is missing its probe area")
    if not isinstance(planned_question, str) or not planned_question.strip():
        raise HarnessAssertionError("Plan-want interruption is missing its planned question")
    if not isinstance(question_context, str) or not question_context.strip():
        raise HarnessAssertionError("Plan-want interruption is missing its question context")
    if not isinstance(officer_turn_sequence, int) or isinstance(officer_turn_sequence, bool):
        raise HarnessAssertionError("Plan-want interruption has no officer-turn link")
    if not isinstance(user_turn_sequence, int) or isinstance(user_turn_sequence, bool):
        raise HarnessAssertionError("Plan-want interruption has no user-turn link")

    probe_areas = plan.get("probe_areas")
    if not isinstance(probe_areas, list):
        raise HarnessAssertionError("Persisted plan is missing probe areas")
    planned_probe = next(
        (area for area in probe_areas if isinstance(area, dict) and area.get("area") == probe_area),
        None,
    )
    if planned_probe is None:
        raise HarnessAssertionError("Plan-want interruption probe area is not in the plan")
    planned_questions = planned_probe.get("questions")
    planned_wants = planned_probe.get("wants")
    if not isinstance(planned_questions, list) or planned_question not in planned_questions:
        raise HarnessAssertionError("Plan-want interruption question is not in its probe area")
    if not isinstance(planned_wants, list) or required_want not in planned_wants:
        raise HarnessAssertionError("Plan-want interruption required want is not in its probe area")

    if (
        payload.get("case_file_id") != plan.get("case_file_id")
        or payload.get("case_file_version") != plan.get("case_file_version")
        or session.get("case_file_id") != plan.get("case_file_id")
        or session.get("case_file_version") != plan.get("case_file_version")
    ):
        raise HarnessAssertionError("Plan-want interruption has inconsistent case-plan context")

    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    ordered_turns = sorted(
        (
            turn
            for turn in turns
            if isinstance(turn, dict) and isinstance(turn.get("sequence"), int)
        ),
        key=lambda turn: turn["sequence"],
    )
    turn_by_sequence = {turn["sequence"]: turn for turn in ordered_turns}
    user_turn = turn_by_sequence.get(user_turn_sequence)
    if not isinstance(user_turn, dict) or user_turn.get("role") != "user":
        raise HarnessAssertionError("Plan-want interruption does not link to a persisted user turn")
    if user_turn.get("interrupted") is not True:
        raise HarnessAssertionError("Plan-want cutoff user turn is not persisted as interrupted")
    user_transcript = user_turn.get("transcript")
    if not isinstance(user_transcript, str):
        raise HarnessAssertionError("Plan-want cutoff user turn has no transcript field")
    final_transcript_available = bool(user_transcript.strip())
    transcript_backed = transcript_available_at_trigger
    if reason == "missing_plan_want" and (not transcript_backed or not final_transcript_available):
        raise HarnessAssertionError("missing_plan_want requires a transcript-backed omitted answer")
    metadata = _json_object(
        user_turn.get("metadata_json", user_turn.get("metadata", {})),
        field_name="plan-want user-turn metadata",
    )
    for field, expected in (
        ("plan_id", expected_plan_id),
        ("probe_area", probe_area),
        ("planned_question", planned_question),
        ("officer_turn_sequence", officer_turn_sequence),
    ):
        if metadata.get(field) != expected:
            raise HarnessAssertionError(
                f"Plan-want interruption user turn has mismatched {field} context"
            )
    interruption_metadata = _json_object(
        metadata.get("officer_interruption"),
        field_name="user-turn officer_interruption metadata",
    )
    expected_interruption_metadata = {
        "reason": reason,
        "required_want": required_want,
        "user_speech_duration_ms": duration_ms,
    }
    if any(
        interruption_metadata.get(field) != expected
        for field, expected in expected_interruption_metadata.items()
    ):
        raise HarnessAssertionError(
            "Plan-want interruption event does not match the interrupted user-turn metadata"
        )

    officer_turn = turn_by_sequence.get(officer_turn_sequence)
    if not isinstance(officer_turn, dict) or officer_turn.get("role") != "officer":
        raise HarnessAssertionError("Plan-want interruption has no linked officer question")
    if officer_turn.get("interrupted") is True:
        raise HarnessAssertionError("Plan-want interruption links to a cancelled officer question")
    officer_transcript = officer_turn.get("transcript")
    if not isinstance(officer_transcript, str) or not officer_transcript.strip():
        raise HarnessAssertionError("Plan-want interruption officer question is empty")
    if _normalized_text(officer_transcript) != _normalized_text(question_context):
        raise HarnessAssertionError(
            "Plan-want interruption question context does not match the officer turn"
        )
    if _semantic_link_score(officer_transcript, planned_question) <= 0.0:
        raise HarnessAssertionError(
            "Plan-want interruption officer question is not linked to the planned question"
        )

    subsequent_officer_turns = [
        turn
        for turn in ordered_turns
        if turn["sequence"] > user_turn_sequence
        and turn.get("role") == "officer"
        and turn.get("interrupted") is False
    ]
    if not subsequent_officer_turns:
        raise HarnessAssertionError(
            "Plan-want cutoff has no subsequent non-interrupted officer re-ask"
        )
    follow_up_turn = subsequent_officer_turns[0]
    follow_up_sequence = follow_up_turn["sequence"]
    if any(
        turn.get("role") == "user" and user_turn_sequence < turn["sequence"] < follow_up_sequence
        for turn in ordered_turns
    ):
        raise HarnessAssertionError("Plan-want re-ask was delayed until after another user turn")
    follow_up_transcript = follow_up_turn.get("transcript")
    if not isinstance(follow_up_transcript, str) or not follow_up_transcript.strip():
        raise HarnessAssertionError("Plan-want re-ask has no persisted transcript")
    direct_requirement_demand = _normalized_text(follow_up_transcript).startswith("i need ")
    if (
        not (
            _looks_like_question_or_direct_reask(follow_up_transcript) or direct_requirement_demand
        )
        or _semantic_link_score(follow_up_transcript, required_want) <= 0.0
    ):
        raise HarnessAssertionError(
            "First delivered officer turn does not re-ask the required plan fact"
        )
    follow_up_fingerprint = hashlib.sha256(
        _normalized_text(follow_up_transcript).encode("utf-8")
    ).hexdigest()

    persona_id = plan.get("persona_id")
    if not isinstance(persona_id, str) or session.get("persona_id") != persona_id:
        raise HarnessAssertionError("Plan-want interruption has inconsistent persona context")
    return {
        "plan_want_cutoff_verified": True,
        "plan_want_cutoff_plan_id": expected_plan_id,
        "plan_want_cutoff_persona_id": persona_id,
        "plan_want_cutoff_reason": reason,
        "plan_want_cutoff_transcript_backed": transcript_backed,
        "plan_want_cutoff_required_want": required_want,
        "plan_want_cutoff_duration_ms": duration_ms,
        "plan_want_cutoff_patience_ms": patience_ms,
        "plan_want_cutoff_probe_area": probe_area,
        "plan_want_cutoff_officer_turn_sequence": officer_turn_sequence,
        "plan_want_cutoff_user_turn_sequence": user_turn_sequence,
        "plan_want_cutoff_follow_up_turn_sequence": follow_up_sequence,
        "plan_want_cutoff_follow_up_question_fingerprint": follow_up_fingerprint,
    }


def assert_immediate_case_contradiction_challenge(
    evidence: dict[str, Any],
    *,
    expected_plan_id: str,
) -> dict[str, Any]:
    """Verify the 40L setup answer immediately received the persisted 38L challenge."""

    session = evidence.get("session")
    if not isinstance(session, dict):
        raise HarnessAssertionError("Session evidence is missing the persisted session row")
    plan = _json_object(session.get("plan_snapshot"), field_name="plan_snapshot")
    if session.get("plan_id") != expected_plan_id or plan.get("plan_id") != expected_plan_id:
        raise HarnessAssertionError("Case contradiction evidence references the wrong plan")
    traps = plan.get("traps")
    if not isinstance(traps, list):
        raise HarnessAssertionError("Arjun plan is missing consistency traps")
    loan_trap = next(
        (
            trap
            for trap in traps
            if isinstance(trap, dict) and trap.get("id") == "loan_amount_conflict"
        ),
        None,
    )
    if loan_trap is None:
        raise HarnessAssertionError("Arjun plan is missing the loan_amount_conflict trap")
    claim_values = loan_trap.get("claim_values")
    if not isinstance(claim_values, list):
        raise HarnessAssertionError("Arjun loan trap is missing claim values")
    claims_by_amount = {
        claim.get("normalized_amount"): claim
        for claim in claim_values
        if isinstance(claim, dict) and isinstance(claim.get("normalized_amount"), int)
    }
    if set(claims_by_amount) != {3_800_000, 4_000_000}:
        raise HarnessAssertionError(
            "Arjun contradiction plan did not preserve exact 38L/40L claims"
        )

    events = evidence.get("events")
    if not isinstance(events, list):
        raise HarnessAssertionError("Session evidence is missing timeline events")
    matching_events: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") != "case_contradiction_challenge":
            continue
        payload = _json_object(
            event.get("payload_json", event.get("payload")),
            field_name="case_contradiction_challenge payload",
        )
        if (
            payload.get("reason") == "high_confidence_case_contradiction"
            and payload.get("trap_id") == "loan_amount_conflict"
            and payload.get("plan_id") == expected_plan_id
        ):
            matching_events.append(payload)
    if len(matching_events) != 1:
        raise HarnessAssertionError(
            "Persisted session must contain exactly one plan-linked case contradiction challenge"
        )
    payload = matching_events[0]
    if payload.get("phase") != "setup":
        raise HarnessAssertionError("Case contradiction challenge was not triggered by setup")
    if payload.get("answered_amount") != 4_000_000:
        raise HarnessAssertionError("Case contradiction challenge did not preserve the 40L answer")
    if payload.get("conflicting_amounts") != [3_800_000]:
        raise HarnessAssertionError(
            "Case contradiction challenge did not preserve the exact 38L conflict"
        )

    answered_claim = _json_object(
        payload.get("answered_claim"),
        field_name="case contradiction answered_claim",
    )
    conflicting_claims = payload.get("conflicting_claims")
    if not isinstance(conflicting_claims, list) or len(conflicting_claims) != 1:
        raise HarnessAssertionError("Case contradiction challenge has invalid conflicting claims")
    conflicting_claim = _json_object(
        conflicting_claims[0],
        field_name="case contradiction conflicting claim",
    )
    for observed, expected, label in (
        (answered_claim, claims_by_amount[4_000_000], "40L answered"),
        (conflicting_claim, claims_by_amount[3_800_000], "38L conflicting"),
    ):
        if any(
            observed.get(field) != expected.get(field)
            for field in (
                "provenance",
                "display_value",
                "normalized_amount",
                "currency",
            )
        ):
            raise HarnessAssertionError(
                f"Case contradiction challenge does not match the exact persisted {label} claim"
            )

    answer = payload.get("answer")
    if not isinstance(answer, str) or _extract_inr_amounts(answer) != {4_000_000}:
        raise HarnessAssertionError(
            "Case contradiction challenge is not linked to a 40L setup answer"
        )
    if (
        payload.get("case_file_id") != plan.get("case_file_id")
        or payload.get("case_file_version") != plan.get("case_file_version")
        or session.get("case_file_id") != plan.get("case_file_id")
        or session.get("case_file_version") != plan.get("case_file_version")
    ):
        raise HarnessAssertionError(
            "Case contradiction challenge has inconsistent case-plan context"
        )

    user_turn_sequence = payload.get("user_turn_sequence")
    setup_officer_sequence = payload.get("officer_turn_sequence")
    if not isinstance(user_turn_sequence, int) or isinstance(user_turn_sequence, bool):
        raise HarnessAssertionError("Case contradiction challenge has no user-turn link")
    if not isinstance(setup_officer_sequence, int) or isinstance(setup_officer_sequence, bool):
        raise HarnessAssertionError("Case contradiction challenge has no setup officer-turn link")
    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    ordered_turns = sorted(
        (
            turn
            for turn in turns
            if isinstance(turn, dict) and isinstance(turn.get("sequence"), int)
        ),
        key=lambda turn: turn["sequence"],
    )
    turn_by_sequence = {turn["sequence"]: turn for turn in ordered_turns}
    user_turn = turn_by_sequence.get(user_turn_sequence)
    if not isinstance(user_turn, dict) or user_turn.get("role") != "user":
        raise HarnessAssertionError("Case contradiction challenge does not link to a user turn")
    if user_turn.get("interrupted") is not False:
        raise HarnessAssertionError(
            "Case contradiction setup answer was not a completed short turn"
        )
    user_transcript = user_turn.get("transcript")
    if (
        not isinstance(user_transcript, str)
        or _normalized_text(user_transcript) != _normalized_text(answer)
        or _extract_inr_amounts(user_transcript) != {4_000_000}
    ):
        raise HarnessAssertionError("Case contradiction event answer does not match its user turn")
    if len(_WORD_RE.findall(user_transcript)) > 36:
        raise HarnessAssertionError(
            "Case contradiction setup answer was not a completed short turn"
        )
    metadata = _json_object(
        user_turn.get("metadata_json", user_turn.get("metadata", {})),
        field_name="case contradiction user-turn metadata",
    )
    for field in ("plan_id", "probe_area", "planned_question", "officer_turn_sequence"):
        expected = expected_plan_id if field == "plan_id" else payload.get(field)
        if metadata.get(field) != expected:
            raise HarnessAssertionError(
                f"Case contradiction user turn has mismatched {field} context"
            )
    trap_phases = metadata.get("trap_phases")
    if not isinstance(trap_phases, list) or not any(
        isinstance(item, dict)
        and item.get("trap_id") == "loan_amount_conflict"
        and item.get("phase") == "setup"
        for item in trap_phases
    ):
        raise HarnessAssertionError("Case contradiction user turn is not the trap setup answer")
    challenge_metadata = _json_object(
        metadata.get("contradiction_challenge"),
        field_name="user-turn contradiction_challenge metadata",
    )
    expected_challenge_metadata = {
        "reason": "high_confidence_case_contradiction",
        "trap_id": "loan_amount_conflict",
        "phase": "setup",
        "answered_amount": 4_000_000,
        "conflicting_amounts": [3_800_000],
    }
    if any(
        challenge_metadata.get(field) != expected
        for field, expected in expected_challenge_metadata.items()
    ):
        raise HarnessAssertionError(
            "Case contradiction event does not match the linked user-turn metadata"
        )
    setup_officer = turn_by_sequence.get(setup_officer_sequence)
    if not isinstance(setup_officer, dict) or setup_officer.get("role") != "officer":
        raise HarnessAssertionError("Case contradiction setup answer has no officer question")
    if setup_officer_sequence >= user_turn_sequence:
        raise HarnessAssertionError(
            "Case contradiction setup officer turn is not before its answer"
        )

    subsequent_officer_turns = [
        turn
        for turn in ordered_turns
        if turn["sequence"] > user_turn_sequence
        and turn.get("role") == "officer"
        and turn.get("interrupted") is False
    ]
    if not subsequent_officer_turns:
        raise HarnessAssertionError("Case contradiction answer has no subsequent officer turn")
    challenge_turn = subsequent_officer_turns[0]
    challenge_sequence = challenge_turn["sequence"]
    if any(
        turn.get("role") == "user" and user_turn_sequence < turn["sequence"] < challenge_sequence
        for turn in ordered_turns
    ):
        raise HarnessAssertionError(
            "Case contradiction challenge was delayed until after another user turn"
        )
    challenge_transcript = challenge_turn.get("transcript")
    if not isinstance(challenge_transcript, str) or not challenge_transcript.strip():
        raise HarnessAssertionError("Immediate case contradiction challenge has no transcript")
    if _extract_inr_amounts(challenge_transcript) != {3_800_000, 4_000_000}:
        raise HarnessAssertionError(
            "Immediate challenge does not state both exact 38L and 40L amounts"
        )
    challenge_words = set(_WORD_RE.findall(challenge_transcript.casefold()))
    directly_demands_reconciliation = bool(
        challenge_words & {"reconcile", "correct", "explain"}
    ) or ("why" in challenge_words and bool(challenge_words & {"different", "differ", "changed"}))
    if (
        not _looks_like_question_or_direct_reask(challenge_transcript)
        or not directly_demands_reconciliation
    ):
        raise HarnessAssertionError(
            "Immediate challenge does not directly ask to reconcile, correct, or explain"
        )

    return {
        "case_contradiction_challenge_verified": True,
        "case_contradiction_challenge_plan_id": expected_plan_id,
        "case_contradiction_challenge_trap_id": "loan_amount_conflict",
        "case_contradiction_answered_amount_inr": 4_000_000,
        "case_contradiction_conflicting_amount_inr": 3_800_000,
        "case_contradiction_user_turn_sequence": user_turn_sequence,
        "case_contradiction_officer_turn_sequence": challenge_sequence,
    }


def assert_arjun_loan_trap(
    evidence: dict[str, Any],
    *,
    expected_plan_id: str,
) -> dict[str, Any]:
    """Verify Arjun's unresolved 38L/40L trap reached setup and probe phases."""

    session = evidence.get("session")
    if not isinstance(session, dict):
        raise HarnessAssertionError("Session evidence is missing the persisted session row")
    plan = _json_object(session.get("plan_snapshot"), field_name="plan_snapshot")
    if plan.get("plan_id") != expected_plan_id:
        raise HarnessAssertionError("Arjun trap evidence references the wrong plan")
    traps = plan.get("traps")
    if not isinstance(traps, list):
        raise HarnessAssertionError("Arjun plan is missing consistency traps")
    loan_trap = next(
        (
            trap
            for trap in traps
            if isinstance(trap, dict) and trap.get("id") == "loan_amount_conflict"
        ),
        None,
    )
    if loan_trap is None:
        raise HarnessAssertionError("Arjun plan is missing the loan_amount_conflict trap")
    claims = loan_trap.get("claim_values")
    if not isinstance(claims, list):
        raise HarnessAssertionError("Arjun loan trap is missing conflicting claim values")
    amounts = sorted(
        claim.get("normalized_amount")
        for claim in claims
        if isinstance(claim, dict) and isinstance(claim.get("normalized_amount"), int)
    )
    if amounts != [3_800_000, 4_000_000]:
        raise HarnessAssertionError("Arjun loan trap did not preserve the INR 38L/40L conflict")

    phase_directives: dict[str, str] = {}
    for phase in ("setup", "probe"):
        directive = loan_trap.get(phase)
        if not isinstance(directive, str) or not directive.strip():
            raise HarnessAssertionError(f"Arjun loan trap is missing its {phase} directive")
        phase_directives[phase] = directive.strip()
    ground_truth = loan_trap.get("ground_truth")
    checks = loan_trap.get("checks")
    if not isinstance(ground_truth, str) or not ground_truth.strip():
        raise HarnessAssertionError("Arjun loan trap is missing case-file ground truth")
    if not isinstance(checks, str) or not checks.strip():
        raise HarnessAssertionError("Arjun loan trap is missing consistency checks")
    if not set(amounts) <= _extract_inr_amounts(ground_truth):
        raise HarnessAssertionError(
            "Arjun loan trap ground truth does not cover both conflicting claim amounts"
        )
    check_tokens = _semantic_tokens(checks)
    if len(check_tokens & {"answer", "claim", "conflict", "consistency", "match", "reconcile"}) < 2:
        raise HarnessAssertionError(
            "Arjun loan trap checks do not require answer-to-ground-truth consistency"
        )
    ground_truth_fingerprint = hashlib.sha256(ground_truth.strip().encode("utf-8")).hexdigest()
    directive_fingerprints = {
        phase: hashlib.sha256(directive.encode("utf-8")).hexdigest()
        for phase, directive in phase_directives.items()
    }
    probe_areas = plan.get("probe_areas")
    if not isinstance(probe_areas, list) or len(probe_areas) < 2:
        raise HarnessAssertionError("Arjun loan trap plan is missing ordered probe areas")
    first_probe_area = probe_areas[0].get("area") if isinstance(probe_areas[0], dict) else None
    final_probe_area = probe_areas[-1].get("area") if isinstance(probe_areas[-1], dict) else None
    if not isinstance(first_probe_area, str) or not isinstance(final_probe_area, str):
        raise HarnessAssertionError("Arjun loan trap plan has invalid probe-area identities")

    events = evidence.get("events")
    if not isinstance(events, list):
        raise HarnessAssertionError("Session evidence is missing timeline events")
    observed: list[tuple[int, dict[str, Any]]] = []
    for index, event in enumerate(events):
        if not isinstance(event, dict) or event.get("event_type") != "trap_answer_observed":
            continue
        payload = _json_object(
            event.get("payload_json", event.get("payload")),
            field_name="trap_answer_observed payload",
        )
        if payload.get("trap_id") != "loan_amount_conflict":
            continue
        sequence = event.get("sequence")
        observed.append((sequence if isinstance(sequence, int) else index, payload))
    observed.sort(key=lambda item: item[0])
    phases = [payload.get("phase") for _, payload in observed]
    if phases != ["setup", "probe"]:
        raise HarnessAssertionError(
            "Arjun loan trap did not persist ordered setup and probe events"
        )

    turns = evidence.get("turns")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing persisted turns")
    ordered_turns = sorted(
        (
            turn
            for turn in turns
            if isinstance(turn, dict) and isinstance(turn.get("sequence"), int)
        ),
        key=lambda turn: turn["sequence"],
    )
    linked_turns: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}
    for phase in ("setup", "probe"):
        matching_users: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        for index, turn in enumerate(ordered_turns):
            if turn.get("role") != "user":
                continue
            metadata = _json_object(
                turn.get("metadata_json", turn.get("metadata", {})),
                field_name="trap user-turn metadata",
            )
            trap_phases = metadata.get("trap_phases")
            if not isinstance(trap_phases, list):
                continue
            if not any(
                isinstance(item, dict)
                and item.get("trap_id") == "loan_amount_conflict"
                and item.get("phase") == phase
                for item in trap_phases
            ):
                continue
            if metadata.get("plan_id") != expected_plan_id:
                raise HarnessAssertionError("Arjun trap user turn references the wrong plan")
            expected_area = first_probe_area if phase == "setup" else final_probe_area
            if metadata.get("probe_area") != expected_area:
                qualifier = "first" if phase == "setup" else "final"
                raise HarnessAssertionError(
                    f"Arjun loan trap {phase} is not linked to the {qualifier} probe area"
                )
            matching_users.append((index, turn, metadata))
        if len(matching_users) != 1:
            raise HarnessAssertionError(
                f"Arjun loan trap does not have exactly one linked {phase} answer turn"
            )
        turn_index, user_turn, metadata = matching_users[0]
        if turn_index == 0 or ordered_turns[turn_index - 1].get("role") != "officer":
            raise HarnessAssertionError(
                f"Arjun loan trap {phase} answer is not preceded by an officer turn"
            )
        officer_turn = ordered_turns[turn_index - 1]
        officer_question = officer_turn.get("transcript")
        if not isinstance(officer_question, str) or not officer_question.strip():
            raise HarnessAssertionError(f"Arjun loan trap {phase} officer turn has no transcript")
        if not _looks_like_question_or_direct_reask(officer_question):
            raise HarnessAssertionError(
                f"Arjun loan trap has no valid spoken trap {phase} question"
            )
        shared_phase_tokens = _semantic_tokens(officer_question) & _semantic_tokens(
            phase_directives[phase]
        )
        if (
            _semantic_link_score(officer_question, phase_directives[phase]) <= 0.0
            or len(shared_phase_tokens) < 2
        ):
            raise HarnessAssertionError(
                f"Arjun loan trap has no semantically linked spoken trap {phase} question"
            )
        event_payload = next(payload for _, payload in observed if payload.get("phase") == phase)
        if event_payload.get("plan_id") != expected_plan_id:
            raise HarnessAssertionError("Arjun loan trap event references the wrong plan")
        officer_sequence = officer_turn["sequence"]
        if (
            metadata.get("officer_turn_sequence") != officer_sequence
            or event_payload.get("officer_turn_sequence") != officer_sequence
        ):
            raise HarnessAssertionError(
                f"Arjun loan trap {phase} has an invalid officer turn sequence link"
            )
        trap_links = metadata.get("trap_links")
        metadata_link = (
            next(
                (
                    item
                    for item in trap_links
                    if isinstance(item, dict)
                    and item.get("trap_id") == "loan_amount_conflict"
                    and item.get("phase") == phase
                ),
                None,
            )
            if isinstance(trap_links, list)
            else None
        )
        if (
            metadata_link is None
            or metadata_link.get("ground_truth_sha256") != ground_truth_fingerprint
            or event_payload.get("ground_truth_sha256") != ground_truth_fingerprint
            or metadata_link.get("trap_directive_sha256") != directive_fingerprints[phase]
            or event_payload.get("trap_directive_sha256") != directive_fingerprints[phase]
        ):
            raise HarnessAssertionError(
                f"Arjun loan trap {phase} is not linked to its immutable ground truth"
            )
        if event_payload.get("probe_area") != metadata.get("probe_area") or event_payload.get(
            "planned_question"
        ) != metadata.get("planned_question"):
            raise HarnessAssertionError(
                f"Arjun loan trap {phase} event is not linked to its persisted answer turn"
            )
        linked_turns[phase] = (officer_turn, user_turn, event_payload)

    setup_officer, setup_user, setup_event = linked_turns["setup"]
    probe_officer, probe_user, probe_event = linked_turns["probe"]
    if int(setup_officer["sequence"]) >= int(probe_officer["sequence"]):
        raise HarnessAssertionError("Arjun loan trap probe was not spoken after its setup")
    if not any(
        turn.get("role") == "officer"
        and int(setup_officer["sequence"]) < int(turn["sequence"]) < int(probe_officer["sequence"])
        for turn in ordered_turns
    ):
        raise HarnessAssertionError(
            "Arjun loan trap probe has no intervening officer turn after setup"
        )
    setup_question = str(setup_officer["transcript"]).strip()
    probe_question = str(probe_officer["transcript"]).strip()
    setup_tokens = _semantic_tokens(setup_question)
    if not (
        bool(setup_tokens & {"amount", "loan"})
        or bool(_extract_inr_amounts(setup_question) & set(amounts))
    ):
        raise HarnessAssertionError("Arjun spoken trap setup does not ask for the loan amount fact")
    probe_tokens = _semantic_tokens(probe_question)
    if not (
        bool(probe_tokens & {"amount", "claim", "figure", "loan"})
        or bool(_extract_inr_amounts(probe_question) & set(amounts))
    ):
        raise HarnessAssertionError("Arjun spoken trap probe does not re-ask the loan amount fact")
    if _normalized_text(setup_question) == _normalized_text(probe_question):
        raise HarnessAssertionError(
            "Arjun spoken trap probe did not re-ask the setup from a different angle"
        )

    # Validate observed answers only after the plan, ground truth, and both
    # semantically linked officer turns have been established.
    observed_answer_amounts: dict[str, list[int]] = {}
    for phase, user_turn, event_payload in (
        ("setup", setup_user, setup_event),
        ("probe", probe_user, probe_event),
    ):
        answer = user_turn.get("transcript")
        if not isinstance(answer, str) or not answer.strip():
            raise HarnessAssertionError(f"Arjun loan trap {phase} answer transcript is empty")
        event_answer = event_payload.get("answer")
        if not isinstance(event_answer, str) or _normalized_text(event_answer) != _normalized_text(
            answer
        ):
            raise HarnessAssertionError(
                f"Arjun loan trap {phase} event answer does not match the persisted turn"
            )
        answer_amounts = sorted(_extract_inr_amounts(answer) & set(amounts))
        if not answer_amounts:
            raise HarnessAssertionError(
                f"Arjun loan trap {phase} answer does not reference a ground-truth claim amount"
            )
        observed_answer_amounts[phase] = answer_amounts

    if observed_answer_amounts != {
        "setup": [4_000_000],
        "probe": [3_800_000],
    }:
        raise HarnessAssertionError(
            "Arjun loan trap must observe the 40L setup answer before the 38L probe answer"
        )

    spoken_question_fingerprint = hashlib.sha256(
        json.dumps(
            [_normalized_text(setup_question), _normalized_text(probe_question)],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "loan_trap_id": "loan_amount_conflict",
        "loan_trap_phases": phases,
        "loan_claim_amounts_inr": amounts,
        "loan_trap_observed_answer_amounts_inr": observed_answer_amounts,
        "loan_trap_ground_truth_fingerprint": ground_truth_fingerprint,
        "loan_trap_spoken_question_fingerprint": spoken_question_fingerprint,
        "loan_trap_spoken_question_samples": [setup_question, probe_question],
        "loan_trap_officer_turn_sequences": [
            setup_officer["sequence"],
            probe_officer["sequence"],
        ],
    }


async def verify_recording_objects(
    evidence: dict[str, Any],
    *,
    object_reader: RecordingObjectReader | None = None,
) -> dict[str, int]:
    """Verify deployed WAV objects and every referenced turn byte slice.

    DB offsets alone only prove arithmetic. This check downloads the immutable
    GCS generations, verifies their checksums and WAV contracts, then resolves
    each persisted turn reference against the downloaded bytes.
    """

    manifest = evidence.get("recording_manifest") or evidence.get("manifest")
    turns = evidence.get("turns")
    if not isinstance(manifest, dict):
        raise HarnessAssertionError("Session evidence is missing recording_manifest")
    tracks = manifest.get("tracks", manifest)
    if not isinstance(tracks, dict):
        raise HarnessAssertionError("Recording manifest tracks must be an object")
    if not isinstance(turns, list):
        raise HarnessAssertionError("Session evidence is missing turns")

    reader = object_reader or _read_gcs_object
    downloaded: dict[str, bytes] = {}
    for track_name, expected_rate in (("caller", 16_000), ("officer", 24_000)):
        track = tracks.get(track_name)
        if not isinstance(track, dict):
            raise HarnessAssertionError(f"Recording manifest is missing {track_name} leg")
        uri = track.get("uri")
        if not isinstance(uri, str) or not uri.startswith("gs://"):
            raise HarnessAssertionError(
                f"Deployed recording {track_name} leg must use an immutable gs:// URI"
            )
        generation = track.get("generation")
        generation_value = str(generation) if generation is not None else None
        if not generation_value:
            raise HarnessAssertionError(
                f"Deployed recording {track_name} leg is missing its immutable generation"
            )
        payload = await reader(uri, generation_value)
        expected_size = track.get("size_bytes")
        if len(payload) != expected_size:
            raise HarnessAssertionError(
                f"Recording {track_name} object size is {len(payload)}, expected {expected_size}"
            )
        expected_checksum = track.get("checksum_sha256") or track.get("sha256")
        observed_checksum = hashlib.sha256(payload).hexdigest()
        if observed_checksum != expected_checksum:
            raise HarnessAssertionError(f"Recording {track_name} object checksum did not match")
        try:
            with wave.open(io.BytesIO(payload), "rb") as wav_file:
                wav_contract = (
                    wav_file.getframerate(),
                    wav_file.getnchannels(),
                    wav_file.getsampwidth(),
                )
        except (EOFError, wave.Error) as exc:
            raise HarnessAssertionError(
                f"Recording {track_name} object is not a playable WAV"
            ) from exc
        expected_contract = (expected_rate, 1, 2)
        if wav_contract != expected_contract:
            raise HarnessAssertionError(
                f"Recording {track_name} WAV contract is {wav_contract}, "
                f"expected {expected_contract}"
            )
        downloaded[track_name] = payload

    playable_slice_count = 0
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        track_name = turn.get("audio_track")
        if track_name not in downloaded:
            continue
        byte_start = turn.get("audio_byte_start")
        byte_end = turn.get("audio_byte_end")
        if not isinstance(byte_start, int) or not isinstance(byte_end, int):
            raise HarnessAssertionError("Turn is missing integer audio byte offsets")
        payload = downloaded[track_name]
        if not 44 <= byte_start < byte_end <= len(payload):
            raise HarnessAssertionError(
                f"Turn byte slice does not resolve inside deployed {track_name} WAV"
            )
        if (byte_end - byte_start) % 2:
            raise HarnessAssertionError("Turn byte slice does not contain complete PCM16 samples")
        playable_slice_count += 1
    if playable_slice_count == 0:
        raise HarnessAssertionError("No deployed recording byte slices were playable")

    return {
        "object_count": len(downloaded),
        "playable_slice_count": playable_slice_count,
    }


async def _read_gcs_object(uri: str, generation: str | None) -> bytes:
    parts = urlsplit(uri)
    bucket_name = parts.netloc
    object_name = unquote(parts.path.lstrip("/"))
    if parts.scheme != "gs" or not bucket_name or not object_name:
        raise HarnessAssertionError(f"Invalid deployed recording URI: {uri!r}")

    def download() -> bytes:
        try:
            from google.cloud import storage
        except ModuleNotFoundError as exc:  # pragma: no cover - image dependency gate
            raise RuntimeError("google-cloud-storage is required for deployed evidence") from exc
        client = storage.Client()
        generation_number = int(generation) if generation is not None else None
        blob = client.bucket(bucket_name).blob(object_name, generation=generation_number)
        kwargs = {"if_generation_match": generation_number} if generation_number else {}
        return blob.download_as_bytes(**kwargs)

    return await asyncio.to_thread(download)
