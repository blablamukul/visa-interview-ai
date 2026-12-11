"""Project corpus question archetypes into versioned question-bank rows."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .pii import contains_direct_identifier, redact_text

_SAFE_STATISTIC_FIELDS = ("count", "weighted_count", "share", "weighted_share")


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(mode="python")
        if isinstance(dumped, Mapping):
            return dumped
    raise TypeError("question archetypes must be mappings or expose model_dump()")


def _clean_text(value: Any) -> str:
    return " ".join(redact_text(str(value or "")).split()).strip()


def _category(value: Any) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(value or "general").casefold()).strip("_")
    return (normalized or "general")[:64]


def _stable_archetype_id(archetype: Mapping[str, Any], question_text: str) -> str:
    supplied = str(archetype.get("id") or "").strip()
    if supplied:
        if len(supplied) > 64:
            raise ValueError("corpus archetype ID exceeds the question-bank limit")
        return supplied
    material = f"{_category(archetype.get('topic'))}\x1f{question_text.casefold()}"
    return f"cqa_{hashlib.sha256(material.encode('utf-8')).hexdigest()[:24]}"


def _number(value: Any, *, integer: bool = False) -> int | float:
    if integer:
        try:
            return max(int(value or 0), 0)
        except (TypeError, ValueError, OverflowError):
            return 0
    try:
        result = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(result):
        return 0.0
    return round(max(result, 0.0), 6)


def _aggregate_distribution(value: Any) -> dict[str, dict[str, int | float]]:
    if not isinstance(value, Mapping):
        return {}
    output: dict[str, dict[str, int | float]] = {}
    for raw_label, raw_statistics in sorted(value.items(), key=lambda item: str(item[0])):
        if not isinstance(raw_statistics, Mapping):
            continue
        statistics: dict[str, int | float] = {}
        for field in _SAFE_STATISTIC_FIELDS:
            if field not in raw_statistics:
                continue
            statistics[field] = _number(raw_statistics[field], integer=field == "count")
        if statistics:
            output[str(raw_label)] = statistics
    return output


def _followup_statistics(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {"total_count": 0, "weighted_count": 0.0, "targets": []}
    targets = value.get("targets") or ()
    if isinstance(targets, (str, bytes)) or not isinstance(targets, Sequence):
        targets = ()
    aggregate_targets: list[dict[str, int | float | str]] = []
    for raw_target in targets:
        if not isinstance(raw_target, Mapping):
            continue
        target_id = str(raw_target.get("archetype_id") or "").strip()
        if not target_id:
            continue
        aggregate_targets.append(
            {
                "archetype_id": target_id[:64],
                "count": _number(raw_target.get("count"), integer=True),
                "weighted_count": _number(raw_target.get("weighted_count")),
                "probability": _number(raw_target.get("probability")),
                "weighted_probability": _number(raw_target.get("weighted_probability")),
            }
        )
    aggregate_targets.sort(
        key=lambda item: (
            -float(item["weighted_count"]),
            -int(item["count"]),
            str(item["archetype_id"]),
        )
    )
    return {
        "total_count": _number(value.get("total_count"), integer=True),
        "weighted_count": _number(value.get("weighted_count")),
        "targets": aggregate_targets,
    }


def _source_notes(archetype: Mapping[str, Any], *, archetype_id: str) -> str:
    document = {
        "schema_version": 2,
        "source": "corpus_aggregate",
        "archetype_id": archetype_id,
        "frequency_count": _number(archetype.get("frequency_count"), integer=True),
        "source_post_count": _number(archetype.get("source_post_count"), integer=True),
        "weighted_frequency": _number(archetype.get("weighted_frequency")),
        "phrasing_variant_count": len(archetype.get("phrasing_variants") or ()),
        "position_distribution": _aggregate_distribution(archetype.get("position_distribution")),
        "era_distribution": _aggregate_distribution(archetype.get("era_distribution")),
        "followup_statistics": _followup_statistics(archetype.get("followup_distribution")),
    }
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _follow_up_chains(archetype: Mapping[str, Any], *, question_text: str) -> list[dict[str, str]]:
    raw_distribution = archetype.get("followup_distribution") or {}
    raw_targets = (
        raw_distribution.get("targets", ()) if isinstance(raw_distribution, Mapping) else ()
    )
    if isinstance(raw_targets, (str, bytes)) or not isinstance(raw_targets, Sequence):
        raw_targets = ()
    chains: list[dict[str, str]] = []
    seen_questions: set[str] = set()
    for raw_target in raw_targets:
        if not isinstance(raw_target, Mapping):
            continue
        followup = _clean_text(raw_target.get("canonical_question"))
        normalized = followup.casefold()
        if not followup or normalized == question_text.casefold() or normalized in seen_questions:
            continue
        seen_questions.add(normalized)
        chains.append(
            {
                "when": "answer_warrants_observed_follow_up",
                "question": followup,
            }
        )
        if len(chains) == 4:
            break
    if not chains:
        chains.append(
            {
                "when": "answer_is_vague_or_incomplete",
                "question": "What specific facts support your answer?",
            }
        )
    return chains


def _intent(category: str) -> str:
    readable = category.replace("_", " ")
    return f"Assess the applicant's {readable} using an aggregated real-interview pattern."


def _assert_private_projection(entry: Mapping[str, Any]) -> None:
    rendered = json.dumps(entry, ensure_ascii=False, sort_keys=True)
    if contains_direct_identifier(rendered):
        raise ValueError("question-bank projection contains a direct identifier")
    notes = json.loads(str(entry["source_notes"]))
    forbidden = {
        "author",
        "evidence_quote",
        "evidence_quotes",
        "permalink",
        "phrasing_variants",
        "raw_quote",
        "source_url",
        "username",
    }
    if forbidden.intersection(notes):
        raise ValueError("source_notes must contain aggregate metadata only")


def project_question_bank_entries(
    archetypes: Iterable[Any],
    *,
    version: int = 2,
    visa_type: str = "F1",
) -> tuple[dict[str, Any], ...]:
    """Return deterministic rows compatible with ``QuestionBankEntry``.

    Only aggregate counters and distributions enter ``source_notes``.  Source
    URLs, evidence quotes, usernames, and raw extraction payloads are ignored.
    """

    if version < 2:
        raise ValueError("corpus question-bank projection requires version 2 or newer")
    entries: list[dict[str, Any]] = []
    for raw_archetype in archetypes:
        archetype = _as_mapping(raw_archetype)
        question_text = _clean_text(
            archetype.get("canonical_question") or archetype.get("question_text")
        )
        if not question_text:
            raise ValueError("question archetype is missing canonical_question")
        archetype_id = _stable_archetype_id(archetype, question_text)
        category = _category(archetype.get("topic") or archetype.get("category"))
        entry = {
            "id": archetype_id,
            "corpus_archetype_id": archetype_id,
            "version": version,
            "visa_type": _clean_text(visa_type) or "F1",
            "category": category,
            "question_text": question_text,
            "intent": _intent(category),
            "follow_up_chains": _follow_up_chains(archetype, question_text=question_text),
            "trigger_conditions": {
                "all": [],
                "any": [],
                "archetypes": ["all_applicants"],
            },
            "red_flag_mappings": {},
            "difficulty": 2,
            "active": bool(archetype.get("active", True)),
            "source_notes": _source_notes(archetype, archetype_id=archetype_id),
        }
        _assert_private_projection(entry)
        entries.append(entry)
    entries.sort(key=lambda item: (str(item["id"]), int(item["version"])))
    return tuple(entries)
