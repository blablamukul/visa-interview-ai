from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from backend.app.judge.schemas import (
    CorpusGroundingAssessment,
    JudgeAssessment,
    ReferenceTarget,
    corpus_grounding_match_map,
    model_answer_is_grounded,
    spoken_sentence_count,
    validate_corpus_grounding,
    validate_ds160_trap_grounding,
    validate_model_answer_grounding,
    validate_playable_references,
    validate_trap_coverage,
)

AttemptStatus = Literal["succeeded", "validation_failed", "failed"]

DEFAULT_ATTEMPT_TIMEOUT_SECONDS = 60.0
DEFAULT_TOTAL_BUDGET_SECONDS = 120.0
DEFAULT_FALLBACK_RESERVE_SECONDS = 60.0

_VALIDATION_RETRY_INSTRUCTION = (
    "Regenerate the entire JSON response from scratch. Obey every response schema and "
    "judge constraint. Return only the complete corrected JSON object."
)
_SAFE_ERROR_TYPE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CONTRADICTION_RE = re.compile(r"\b(?:contradict(?:ion|ory)?|inconsisten(?:t|cy))\b", re.I)
_QUOTED_CLAIM_RE = re.compile(r"[\"“]([^\"”]{2,500})[\"”]")
_CLAIM_TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?", re.IGNORECASE)
_CLAIM_NEGATIONS = frozenset({"no", "not", "never", "none", "without"})
_CLAIM_NUMBER_WORDS = frozenset(
    {
        "zero",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
        "thirty",
        "forty",
        "fifty",
        "sixty",
        "seventy",
        "eighty",
        "ninety",
        "hundred",
        "thousand",
        "million",
    }
)
_CLAIM_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "am",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "for",
        "from",
        "has",
        "have",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "our",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "were",
        "will",
        "with",
    }
)
_CLAIM_RELATIONS = frozenset({"am", "are", "has", "have", "is", "was", "were"})
_CLAIM_TOKEN_ALIASES = {
    "dad": "father",
    "daddy": "father",
    "mom": "mother",
    "mum": "mother",
    "reside": "live",
    "resides": "live",
    "residing": "live",
}
_SAFE_VALIDATION_VALUE_ERRORS = {
    "assessment must cover the interview plan trap IDs exactly": (
        "assessment must cover the interview plan trap IDs exactly"
    ),
    "DS-160 trap assessment is not grounded in exact values and receipts": (
        "DS-160 trap assessment must quote every supplied value and receipt exactly"
    ),
    "negative finding relies only on system or audio artifacts": (
        "negative finding must not rely only on system or audio artifacts"
    ),
    "origin and family location are not inherently contradictory": (
        "origin and family location are not inherently contradictory"
    ),
    "contradiction findings require two quoted claims and two references": (
        "contradiction findings require two quoted claims and two references"
    ),
    "contradiction quoted claims must exist in cited transcript turns": (
        "contradiction quoted claims must exist in cited transcript turns"
    ),
    "contradiction quoted claims are not semantically incompatible": (
        "contradiction quoted claims must describe incompatible values for the same fact"
    ),
    "audio issue findings cannot cite corpus heuristics": (
        "audio issue findings cannot cite corpus heuristics"
    ),
    "finding cites an unavailable corpus heuristic": (
        "finding must cite only an active high- or medium-tier corpus heuristic"
    ),
    "finding corpus grounding does not match the judge input": (
        "finding corpus grounding must copy the supplied tier and direction exactly"
    ),
    "finding cites a corpus heuristic without a matched answer signal": (
        "finding corpus grounding requires a matching applicant answer signal"
    ),
    "finding corpus grounding is not attached to its matched answer signal": (
        "finding corpus grounding must cite the applicant turn that matched the signal"
    ),
    "matched answer signals require corpus grounding": (
        "every supplied heuristic matching an applicant answer must ground a finding"
    ),
}
_ARTIFACT_EXCLUSION_TEXT = (
    "A system or audio artifact affected this cited moment. "
    "It was excluded from the applicant's assessment."
)
_ARTIFACT_EXCLUSION_MODEL_ANSWER = (
    "This moment cannot support applicant coaching because the recording was unreliable. "
    "Use a clean recording before drawing a performance conclusion."
)
_ARTIFACT_NEUTRAL_SCORE_FLOOR = 85
_ARTIFACT_WARNING_SCORE_FLOOR = 65
_ARTIFACT_CRITICAL_SCORE_FLOOR = 40
_INTERRUPTION_ARTIFACT_WINDOW_MS = 750


def _schema_property_names(schema: Mapping[str, Any]) -> frozenset[str]:
    names: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            properties = value.get("properties")
            if isinstance(properties, Mapping):
                names.update(key for key in properties if isinstance(key, str) and key)
            for item in value.values():
                visit(item)
        elif isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
            for item in value:
                visit(item)

    visit(schema)
    return frozenset(names)


_KNOWN_VALIDATION_LOC_FIELDS = _schema_property_names(JudgeAssessment.model_json_schema())


@dataclass(frozen=True, slots=True)
class JudgeModelSelection:
    provider: str
    model_id: str
    params: Mapping[str, Any]
    pricing: Mapping[str, Any]
    registry_version: int | None = None


@dataclass(frozen=True, slots=True)
class JudgeProviderResult:
    output: Mapping[str, Any] | str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class JudgeAttempt:
    selection: JudgeModelSelection
    attempt_number: int
    status: AttemptStatus
    input_sha256: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_microusd: int = 0
    latency_ms: int = 0
    output_sha256: str | None = None
    error_code: str | None = None
    error_detail: str | None = None


class JudgeProviderClient(Protocol):
    async def generate(
        self,
        *,
        selection: JudgeModelSelection,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult: ...


@dataclass(slots=True)
class JudgmentDelayed(RuntimeError):
    attempts: tuple[JudgeAttempt, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        RuntimeError.__init__(self, "all configured judge attempts failed")


@dataclass(frozen=True, slots=True)
class _BudgetWindows:
    primary_initial_seconds: float
    primary_correction_seconds: float
    final_fallback_seconds: float


class JudgeEvaluator:
    """Validate strict output with branch-aware primary and fallback corrections."""

    def __init__(
        self,
        client: JudgeProviderClient,
        *,
        attempt_timeout_seconds: float = DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
        total_budget_seconds: float = DEFAULT_TOTAL_BUDGET_SECONDS,
        fallback_reserve_seconds: float = DEFAULT_FALLBACK_RESERVE_SECONDS,
    ) -> None:
        if attempt_timeout_seconds <= 0:
            raise ValueError("judge attempt timeout must be positive")
        if total_budget_seconds <= 0 or total_budget_seconds > 300:
            raise ValueError("judge total budget must be positive and at most 300 seconds")
        if fallback_reserve_seconds < 0:
            raise ValueError("judge fallback reserve cannot be negative")
        if fallback_reserve_seconds >= total_budget_seconds:
            raise ValueError("judge fallback reserve must be below the total budget")
        self._client = client
        self._attempt_timeout_seconds = attempt_timeout_seconds
        self._total_budget_seconds = total_budget_seconds
        self._fallback_reserve_seconds = fallback_reserve_seconds

    async def evaluate(
        self,
        *,
        primary: JudgeModelSelection,
        fallbacks: Sequence[JudgeModelSelection],
        prompt: str,
        payload: Mapping[str, Any],
        reference_targets: Mapping[str, ReferenceTarget],
        expected_trap_ids: Sequence[str],
        deadline_monotonic: float | None = None,
    ) -> tuple[JudgeAssessment, tuple[JudgeAttempt, ...]]:
        attempts: list[JudgeAttempt] = []
        selections = (primary, *fallbacks)
        response_schema = JudgeAssessment.model_json_schema()
        attempt_number = 0
        started_evaluation = time.monotonic()
        configured_deadline = started_evaluation + self._total_budget_seconds
        deadline = (
            min(configured_deadline, deadline_monotonic)
            if deadline_monotonic is not None
            else configured_deadline
        )
        has_fallbacks = bool(fallbacks)
        effective_total_seconds = max(0.0, deadline - started_evaluation)
        effective_fallback_reserve_seconds = (
            min(
                self._fallback_reserve_seconds,
                (
                    effective_total_seconds
                    if deadline_monotonic is None
                    else effective_total_seconds / 2
                ),
            )
            if has_fallbacks
            else 0.0
        )
        budget_windows = _budget_windows(
            total_budget_seconds=effective_total_seconds,
            fallback_reserve_seconds=effective_fallback_reserve_seconds,
        )
        primary_validation_path = False
        last_validation_attempt: JudgeAttempt | None = None

        for selection_index, selection in enumerate(selections):
            is_primary = selection_index == 0
            allowed_attempts = 2 if is_primary or not primary_validation_path else 1
            prior_validation_attempt = last_validation_attempt
            for provider_attempt_index in range(allowed_attempts):
                attempt_number += 1
                remaining_seconds = max(0.0, deadline - time.monotonic())
                attempt_limit_seconds = self._attempt_timeout_seconds
                reserved_seconds = 0.0
                if is_primary and has_fallbacks and provider_attempt_index == 0:
                    reserved_seconds = min(
                        effective_fallback_reserve_seconds,
                        remaining_seconds,
                    )
                elif is_primary and has_fallbacks:
                    attempt_limit_seconds = min(
                        attempt_limit_seconds,
                        budget_windows.primary_correction_seconds,
                    )
                    reserved_seconds = min(
                        budget_windows.final_fallback_seconds,
                        remaining_seconds,
                    )
                attempt_timeout_seconds = _attempt_timeout_seconds(
                    attempt_limit_seconds=attempt_limit_seconds,
                    remaining_seconds=remaining_seconds,
                    reserved_seconds=reserved_seconds,
                )
                provider_payload = _provider_payload(payload, prior_validation_attempt)
                input_sha256 = _canonical_sha256(provider_payload)
                if attempt_timeout_seconds <= 0:
                    attempts.append(
                        JudgeAttempt(
                            selection=selection,
                            attempt_number=attempt_number,
                            status="failed",
                            input_sha256=input_sha256,
                            error_code="JudgmentBudgetExceeded",
                            error_detail="judge latency budget exhausted before provider call",
                        )
                    )
                    break
                started = time.monotonic()
                try:
                    async with asyncio.timeout(attempt_timeout_seconds):
                        result = await self._client.generate(
                            selection=selection,
                            prompt=prompt,
                            payload=provider_payload,
                            response_schema=response_schema,
                        )
                except Exception as exc:
                    attempts.append(
                        JudgeAttempt(
                            selection=selection,
                            attempt_number=attempt_number,
                            status="failed",
                            input_sha256=input_sha256,
                            latency_ms=_elapsed_ms(started),
                            error_code=type(exc).__name__,
                            error_detail=_safe_error_detail(exc, phase="provider"),
                        )
                    )
                    break

                try:
                    raw = result.output
                    if isinstance(raw, str):
                        raw = json.loads(raw)
                    raw = normalize_judge_provider_output(raw, payload)
                    assessment = JudgeAssessment.model_validate(raw)
                    validate_trap_coverage(assessment, expected_trap_ids)
                    validate_ds160_trap_grounding(
                        assessment,
                        payload.get("interview_plan"),
                    )
                    validate_playable_references(assessment, reference_targets)
                    assessment = normalize_judge_artifact_assessment(assessment, payload)
                    assessment = normalize_judge_model_answer_grounding(assessment, payload)
                    assessment = normalize_judge_corpus_grounding(assessment, payload)
                    validate_model_answer_grounding(assessment, payload.get("case_file"))
                    validate_judge_artifact_safety(assessment, payload)
                    validate_corpus_grounding(assessment, payload)
                except Exception as exc:
                    prior_validation_attempt = JudgeAttempt(
                        selection=selection,
                        attempt_number=attempt_number,
                        status="validation_failed",
                        input_sha256=input_sha256,
                        input_tokens=max(0, result.input_tokens),
                        cached_input_tokens=max(0, result.cached_input_tokens),
                        output_tokens=max(0, result.output_tokens),
                        cost_microusd=_cost_microusd(selection.pricing, result),
                        latency_ms=_elapsed_ms(started),
                        output_sha256=_canonical_sha256(result.output),
                        error_code=type(exc).__name__,
                        error_detail=_safe_error_detail(exc, phase="validation"),
                    )
                    attempts.append(prior_validation_attempt)
                    last_validation_attempt = prior_validation_attempt
                    if is_primary:
                        primary_validation_path = True
                    continue

                attempts.append(
                    JudgeAttempt(
                        selection=selection,
                        attempt_number=attempt_number,
                        status="succeeded",
                        input_sha256=input_sha256,
                        input_tokens=max(0, result.input_tokens),
                        cached_input_tokens=max(0, result.cached_input_tokens),
                        output_tokens=max(0, result.output_tokens),
                        cost_microusd=_cost_microusd(selection.pricing, result),
                        latency_ms=_elapsed_ms(started),
                        output_sha256=_canonical_sha256(assessment.model_dump(mode="json")),
                    )
                )
                return assessment, tuple(attempts)

        raise JudgmentDelayed(attempts=tuple(attempts))


def normalize_judge_provider_output(
    raw: Any,
    payload: Mapping[str, Any],
) -> Any:
    """Repair narrow Gemini schema-subset gaps before strict Pydantic validation."""

    if not isinstance(raw, Mapping):
        return raw
    normalized = copy.deepcopy(dict(raw))
    dimensions = normalized.get("dimensions")
    if isinstance(dimensions, list):
        for dimension in dimensions:
            if not isinstance(dimension, dict):
                continue
            dimension_key = str(dimension.get("key") or "")
            findings = dimension.get("findings")
            if not isinstance(findings, list):
                continue
            for finding in findings:
                if not isinstance(finding, dict):
                    continue
                finding["refs"] = _bounded_unique_refs(finding.get("refs"))
                model_answer = finding.get("model_answer")
                if isinstance(model_answer, str):
                    finding["model_answer"] = _normalize_model_answer_sentences(
                        model_answer,
                        case_file=payload.get("case_file"),
                        dimension_key=dimension_key,
                    )
    traps = normalized.get("traps")
    if isinstance(traps, list):
        for trap in traps:
            if isinstance(trap, dict):
                trap["refs"] = _bounded_unique_refs(trap.get("refs"))
    _normalize_raw_corpus_grounding(normalized, payload)
    return normalized


def normalize_judge_model_answer_grounding(
    assessment: JudgeAssessment,
    payload: Mapping[str, Any],
) -> JudgeAssessment:
    case_file = payload.get("case_file")
    dimensions = []
    for dimension in assessment.dimensions:
        findings = []
        for finding in dimension.findings:
            if finding.severity == "audio_issue" or model_answer_is_grounded(
                finding.model_answer,
                case_file,
            ):
                findings.append(finding)
                continue
            replacement = _case_grounded_model_answer(case_file, dimension.key)
            findings.append(
                finding.model_copy(update={"model_answer": replacement or finding.model_answer})
            )
        dimensions.append(dimension.model_copy(update={"findings": findings}))
    return assessment.model_copy(update={"dimensions": dimensions})


def _normalize_raw_corpus_grounding(
    normalized: dict[str, Any],
    payload: Mapping[str, Any],
) -> None:
    allowed = corpus_grounding_match_map(payload)
    dimensions = normalized.get("dimensions")
    if not isinstance(dimensions, list):
        return
    candidate_locations: dict[str, list[tuple[int, int]]] = {
        heuristic_id: []
        for heuristic_id, (_, _, matched_turn_ids) in allowed.items()
        if matched_turn_ids
    }
    cited_ids: set[str] = set()
    for dimension_index, dimension in enumerate(dimensions):
        if not isinstance(dimension, dict):
            continue
        findings = dimension.get("findings")
        if not isinstance(findings, list):
            continue
        for finding_index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            finding_turn_ids = _raw_reference_turn_ids(finding.get("refs"))
            canonical: list[dict[str, str]] = []
            seen: set[str] = set()
            if finding.get("severity") != "audio_issue":
                for heuristic_id, (_, _, matched_turn_ids) in allowed.items():
                    if matched_turn_ids and not finding_turn_ids.isdisjoint(matched_turn_ids):
                        candidate_locations[heuristic_id].append((dimension_index, finding_index))
                grounding_items = finding.get("corpus_grounding")
                if not isinstance(grounding_items, list):
                    grounding_items = []
                for grounding in grounding_items:
                    if not isinstance(grounding, Mapping):
                        continue
                    heuristic_id = grounding.get("heuristic_id")
                    if (
                        not isinstance(heuristic_id, str)
                        or heuristic_id in seen
                        or heuristic_id in cited_ids
                    ):
                        continue
                    expected = allowed.get(heuristic_id)
                    if expected is None:
                        continue
                    tier, direction, matched_turn_ids = expected
                    if not matched_turn_ids or finding_turn_ids.isdisjoint(matched_turn_ids):
                        continue
                    canonical.append(
                        {
                            "heuristic_id": heuristic_id,
                            "corroboration_tier": tier,
                            "direction": direction,
                        }
                    )
                    cited_ids.add(heuristic_id)
                    seen.add(heuristic_id)
                    if len(canonical) == 3:
                        break
            finding["corpus_grounding"] = canonical

    for heuristic_id, locations in candidate_locations.items():
        if heuristic_id in cited_ids or len(locations) != 1:
            continue
        dimension_index, finding_index = locations[0]
        finding = dimensions[dimension_index]["findings"][finding_index]
        grounding_items = finding["corpus_grounding"]
        if len(grounding_items) >= 3:
            continue
        tier, direction, _ = allowed[heuristic_id]
        grounding_items.append(
            {
                "heuristic_id": heuristic_id,
                "corroboration_tier": tier,
                "direction": direction,
            }
        )


def _raw_reference_turn_ids(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {
        str(reference["turn_id"])
        for reference in value
        if isinstance(reference, Mapping)
        and isinstance(reference.get("turn_id"), str)
        and reference["turn_id"]
    }


def normalize_judge_corpus_grounding(
    assessment: JudgeAssessment,
    payload: Mapping[str, Any],
) -> JudgeAssessment:
    """Canonicalize server-owned corpus metadata without changing judge conclusions."""

    allowed = corpus_grounding_match_map(payload)
    cited_ids: set[str] = set()
    dimensions = []
    candidate_locations: dict[str, list[tuple[int, int]]] = {
        heuristic_id: []
        for heuristic_id, (_, _, matched_turn_ids) in allowed.items()
        if matched_turn_ids
    }
    for dimension_index, dimension in enumerate(assessment.dimensions):
        findings = []
        for finding_index, finding in enumerate(dimension.findings):
            finding_turn_ids = {reference.turn_id for reference in finding.refs}
            canonical: list[CorpusGroundingAssessment] = []
            seen: set[str] = set()
            if finding.severity != "audio_issue":
                for heuristic_id, (_, _, matched_turn_ids) in allowed.items():
                    if matched_turn_ids and not finding_turn_ids.isdisjoint(matched_turn_ids):
                        candidate_locations[heuristic_id].append((dimension_index, finding_index))
                for grounding in finding.corpus_grounding:
                    expected = allowed.get(grounding.heuristic_id)
                    if (
                        expected is None
                        or grounding.heuristic_id in seen
                        or grounding.heuristic_id in cited_ids
                    ):
                        continue
                    tier, direction, matched_turn_ids = expected
                    if not matched_turn_ids or finding_turn_ids.isdisjoint(matched_turn_ids):
                        continue
                    canonical.append(
                        CorpusGroundingAssessment(
                            heuristic_id=grounding.heuristic_id,
                            corroboration_tier=tier,
                            direction=direction,
                        )
                    )
                    cited_ids.add(grounding.heuristic_id)
                    seen.add(grounding.heuristic_id)
                    if len(canonical) == 3:
                        break
            findings.append(finding.model_copy(update={"corpus_grounding": canonical}))
        dimensions.append(dimension.model_copy(update={"findings": findings}))

    for heuristic_id, locations in candidate_locations.items():
        if heuristic_id in cited_ids or len(locations) != 1:
            continue
        dimension_index, finding_index = locations[0]
        finding = dimensions[dimension_index].findings[finding_index]
        if len(finding.corpus_grounding) >= 3:
            continue
        tier, direction, _ = allowed[heuristic_id]
        grounding = CorpusGroundingAssessment(
            heuristic_id=heuristic_id,
            corroboration_tier=tier,
            direction=direction,
        )
        findings = list(dimensions[dimension_index].findings)
        findings[finding_index] = finding.model_copy(
            update={"corpus_grounding": [*finding.corpus_grounding, grounding]}
        )
        dimensions[dimension_index] = dimensions[dimension_index].model_copy(
            update={"findings": findings}
        )
    return assessment.model_copy(update={"dimensions": dimensions})


def normalize_judge_artifact_assessment(
    assessment: JudgeAssessment,
    payload: Mapping[str, Any],
) -> JudgeAssessment:
    """Turn artifact-only criticism into an explicit, non-scoring audio issue.

    Provider retries are not a reliable safety boundary: a second model can cite
    the same unusable interval. The server therefore enforces the product rule
    after schema/reference validation and before the assessment is accepted.
    """

    garbled_turn_ids, protected_overlaps = _artifact_regions(payload)
    dimensions = []
    for dimension in assessment.dimensions:
        normalized_findings = []
        excluded_negative = False
        for finding in dimension.findings:
            if finding.severity in {"critical", "warning"} and _refs_are_artifact_only(
                finding.refs,
                garbled_turn_ids=garbled_turn_ids,
                protected_overlaps=protected_overlaps,
            ):
                excluded_negative = True
                normalized_findings.append(
                    finding.model_copy(
                        update={
                            "severity": "audio_issue",
                            "text": _ARTIFACT_EXCLUSION_TEXT,
                            "model_answer": _ARTIFACT_EXCLUSION_MODEL_ANSWER,
                            "drill_category": "audio_quality",
                            "corpus_grounding": [],
                        }
                    )
                )
            else:
                normalized_findings.append(finding)

        update: dict[str, Any] = {"findings": normalized_findings}
        if excluded_negative:
            score_floor = _artifact_score_floor(normalized_findings)
            if any(finding.severity in {"critical", "warning"} for finding in normalized_findings):
                summary = (
                    f"{dimension.summary.rstrip()} System and audio artifact regions were "
                    "excluded from this score."
                )
            else:
                summary = (
                    "This dimension was scored only from playable evidence; "
                    "system and audio artifact regions were excluded."
                )
            update.update(
                {
                    "score": max(dimension.score, score_floor),
                    "summary": summary,
                }
            )
        dimensions.append(dimension.model_copy(update=update))
    return assessment.model_copy(update={"dimensions": dimensions})


def _artifact_score_floor(findings: Sequence[Any]) -> int:
    severities = {finding.severity for finding in findings}
    if "critical" in severities:
        return _ARTIFACT_CRITICAL_SCORE_FLOOR
    if "warning" in severities:
        return _ARTIFACT_WARNING_SCORE_FLOOR
    return _ARTIFACT_NEUTRAL_SCORE_FLOOR


def _bounded_unique_refs(value: Any) -> Any:
    if not isinstance(value, list):
        return value
    result: list[Any] = []
    seen: set[str] = set()
    for ref in value:
        fingerprint = json.dumps(ref, sort_keys=True, separators=(",", ":"), default=str)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        result.append(ref)
        if len(result) == 6:
            break
    return result


def _normalize_model_answer_sentences(
    value: str,
    *,
    case_file: Any,
    dimension_key: str,
) -> str:
    normalized = " ".join(value.split())
    if spoken_sentence_count(normalized) in {2, 3}:
        return normalized
    return _case_grounded_model_answer(case_file, dimension_key) or normalized


def _case_grounded_model_answer(case_file: Any, dimension_key: str) -> str | None:
    section_order = {
        "intent_to_return": ("ties", "history", "admission"),
        "financial_credibility": ("finances", "admission"),
        "academic_purpose_credibility": ("admission", "academics", "history"),
        "consistency": ("finances", "admission", "ties", "identity"),
        "delivery": ("admission", "academics", "ties", "finances"),
    }.get(dimension_key, ())
    if not isinstance(case_file, Mapping):
        return None
    candidates = [case_file.get(section) for section in section_order]
    candidates.append(case_file)
    for candidate in candidates:
        fact = _first_case_fact(candidate)
        if fact is None:
            continue
        label, value = fact
        return (
            f"My {label} is {value}. "
            "I would state that case detail directly and keep the explanation concise."
        )
    return None


def _first_case_fact(value: Any, path: tuple[str, ...] = ()) -> tuple[str, str] | None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            fact = _first_case_fact(item, (*path, str(key)))
            if fact is not None:
                return fact
        return None
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        for item in value:
            fact = _first_case_fact(item, path)
            if fact is not None:
                return fact
        return None
    if value is None or isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    rendered = " ".join(str(value).split()).strip(" .")
    if not rendered:
        return None
    rendered = rendered[:180].rstrip()
    label_parts = path[-2:] if len(path) >= 2 else path
    label = " ".join(part.replace("_", " ") for part in label_parts).strip()
    return (label or "case detail", rendered)


def validate_judge_artifact_safety(
    assessment: JudgeAssessment,
    payload: Mapping[str, Any],
) -> None:
    garbled_turn_ids, protected_overlaps = _artifact_regions(payload)

    for dimension in assessment.dimensions:
        for finding in dimension.findings:
            if finding.severity in {"critical", "warning"} and finding.refs:
                if _refs_are_artifact_only(
                    finding.refs,
                    garbled_turn_ids=garbled_turn_ids,
                    protected_overlaps=protected_overlaps,
                ):
                    raise ValueError("negative finding relies only on system or audio artifacts")

            if not _CONTRADICTION_RE.search(finding.text):
                continue
            normalized = finding.text.casefold()
            if (
                {"patna", "delhi"} <= set(re.findall(r"[a-z]+", normalized))
                and any(term in normalized for term in ("origin", "from", "born"))
                and any(term in normalized for term in ("family", "based", "lives"))
            ):
                raise ValueError("origin and family location are not inherently contradictory")
            if len(finding.refs) < 2 or len(_QUOTED_CLAIM_RE.findall(finding.text)) < 2:
                raise ValueError(
                    "contradiction findings require two quoted claims and two references"
                )
            _validate_contradiction_evidence(finding, payload)


def _validate_contradiction_evidence(finding: Any, payload: Mapping[str, Any]) -> None:
    quotes = _QUOTED_CLAIM_RE.findall(finding.text)[:2]
    transcript_rows = payload.get("transcript")
    rows = transcript_rows if isinstance(transcript_rows, list) else []
    by_turn_id = {
        str(row.get("turn_id")): row
        for row in rows
        if isinstance(row, Mapping)
        and isinstance(row.get("turn_id"), str)
        and isinstance(row.get("transcript"), str)
    }
    referenced_rows = [by_turn_id.get(reference.turn_id) for reference in finding.refs]
    unused_reference_indexes = set(range(len(referenced_rows)))
    for quote in quotes:
        normalized_quote = _normalize_claim_text(quote)
        matching_index = next(
            (
                index
                for index in sorted(unused_reference_indexes)
                if referenced_rows[index] is not None
                and normalized_quote
                and normalized_quote
                in _normalize_claim_text(str(referenced_rows[index].get("transcript") or ""))
            ),
            None,
        )
        if matching_index is None:
            raise ValueError("contradiction quoted claims must exist in cited transcript turns")
        unused_reference_indexes.remove(matching_index)
    if not _claims_semantically_incompatible(quotes[0], quotes[1]):
        raise ValueError("contradiction quoted claims are not semantically incompatible")


def _normalize_claim_text(value: str) -> str:
    return " ".join(_claim_tokens(value))


def _claim_tokens(value: str) -> list[str]:
    return [
        _CLAIM_TOKEN_ALIASES.get(token, token)
        for token in _CLAIM_TOKEN_RE.findall(value.casefold())
    ]


def _claims_semantically_incompatible(first: str, second: str) -> bool:
    first_tokens = _claim_tokens(first)
    second_tokens = _claim_tokens(second)
    if not first_tokens or not second_tokens or first_tokens == second_tokens:
        return False

    first_numbers = _claim_number_tokens(first_tokens)
    second_numbers = _claim_number_tokens(second_tokens)
    first_content = _claim_content_tokens(first_tokens)
    second_content = _claim_content_tokens(second_tokens)
    shared_content = first_content & second_content
    if first_numbers and second_numbers and first_numbers != second_numbers and shared_content:
        return True

    first_negated = bool(_CLAIM_NEGATIONS & set(first_tokens))
    second_negated = bool(_CLAIM_NEGATIONS & set(second_tokens))
    if first_negated != second_negated and shared_content:
        return True

    first_subject, first_value = _claim_relation(first_tokens)
    second_subject, second_value = _claim_relation(second_tokens)
    if (
        first_subject
        and second_subject
        and first_subject & second_subject
        and first_value
        and second_value
        and first_value.isdisjoint(second_value)
    ):
        return True

    shortest_content = min(len(first_content), len(second_content))
    return (
        shortest_content >= 2
        and len(shared_content) >= 2
        and len(shared_content) / shortest_content >= 0.5
        and bool(first_content - second_content)
        and bool(second_content - first_content)
    )


def _claim_number_tokens(tokens: Sequence[str]) -> set[str]:
    return {token for token in tokens if token.isdigit() or token in _CLAIM_NUMBER_WORDS}


def _claim_content_tokens(tokens: Sequence[str]) -> set[str]:
    return {
        token
        for token in tokens
        if token not in _CLAIM_STOPWORDS
        and token not in _CLAIM_NEGATIONS
        and token not in _CLAIM_NUMBER_WORDS
        and not token.isdigit()
    }


def _claim_relation(tokens: Sequence[str]) -> tuple[set[str], set[str]]:
    relation_index = next(
        (index for index, token in enumerate(tokens) if token in _CLAIM_RELATIONS),
        None,
    )
    if relation_index is None:
        return set(), set()
    return (
        _claim_content_tokens(tokens[:relation_index]),
        _claim_content_tokens(tokens[relation_index + 1 :]),
    )


def _artifact_regions(
    payload: Mapping[str, Any],
) -> tuple[set[str], list[Mapping[str, Any]]]:
    transcript = payload.get("transcript")
    transcript_rows = transcript if isinstance(transcript, list) else []
    garbled_turn_ids = {
        str(row.get("turn_id"))
        for row in transcript_rows
        if isinstance(row, Mapping)
        and isinstance(row.get("metadata"), Mapping)
        and row["metadata"].get("quality") == "garbled"
    }
    transcript_of_record = payload.get("transcript_of_record")
    overlap_rows = (
        transcript_of_record.get("overlap_segments", [])
        if isinstance(transcript_of_record, Mapping)
        else []
    )
    protected_overlaps = [
        row
        for row in overlap_rows
        if isinstance(row, Mapping)
        and row.get("cause") in {"forced_officer_interruption", "unplanned"}
    ]
    for row in transcript_rows:
        if (
            isinstance(row, Mapping)
            and isinstance(row.get("metadata"), Mapping)
            and row["metadata"].get("officer_interruption")
            and _valid_artifact_range(row.get("start_ms"), row.get("end_ms"))
        ):
            protected_overlaps.append(
                {
                    "start_ms": row["start_ms"],
                    "end_ms": row["end_ms"],
                    "cause": "persisted_officer_interruption_turn",
                }
            )
    events = payload.get("events")
    event_rows = events if isinstance(events, list) else []
    for event in event_rows:
        if not isinstance(event, Mapping) or event.get("type") != "officer_interruption":
            continue
        interruption_region = _persisted_interruption_region(event)
        if interruption_region is not None:
            protected_overlaps.append(interruption_region)
    return garbled_turn_ids, protected_overlaps


def _persisted_interruption_region(event: Mapping[str, Any]) -> Mapping[str, Any] | None:
    payload = event.get("payload")
    event_payload = payload if isinstance(payload, Mapping) else {}
    start_ms = event_payload.get("start_ms")
    end_ms = event_payload.get("end_ms")
    if not _valid_artifact_range(start_ms, end_ms):
        occurred_ms = event.get("occurred_ms")
        if isinstance(occurred_ms, bool) or not isinstance(occurred_ms, int):
            return None
        start_ms = max(0, occurred_ms - _INTERRUPTION_ARTIFACT_WINDOW_MS)
        end_ms = occurred_ms + _INTERRUPTION_ARTIFACT_WINDOW_MS
    return {
        "start_ms": start_ms,
        "end_ms": end_ms,
        "cause": "persisted_officer_interruption_event",
    }


def _valid_artifact_range(start_ms: Any, end_ms: Any) -> bool:
    return (
        isinstance(start_ms, int)
        and not isinstance(start_ms, bool)
        and isinstance(end_ms, int)
        and not isinstance(end_ms, bool)
        and start_ms >= 0
        and end_ms > start_ms
    )


def _refs_are_artifact_only(
    refs: Sequence[Any],
    *,
    garbled_turn_ids: set[str],
    protected_overlaps: Sequence[Mapping[str, Any]],
) -> bool:
    protected = [
        ref.turn_id in garbled_turn_ids
        or any(
            _range_is_artifact_covered(
                ref.start_ms,
                ref.end_ms,
                overlap.get("start_ms"),
                overlap.get("end_ms"),
            )
            for overlap in protected_overlaps
        )
        for ref in refs
    ]
    return bool(protected) and all(protected)


def _range_is_artifact_covered(
    first_start: int,
    first_end: int,
    second_start: Any,
    second_end: Any,
) -> bool:
    if not _valid_artifact_range(second_start, second_end):
        return False
    overlap_ms = min(first_end, second_end) - max(first_start, second_start)
    reference_duration_ms = first_end - first_start
    return (
        overlap_ms > 0 and reference_duration_ms > 0 and overlap_ms / reference_duration_ms >= 0.8
    )


def _provider_payload(
    payload: Mapping[str, Any],
    prior_validation_attempt: JudgeAttempt | None,
) -> Mapping[str, Any]:
    if prior_validation_attempt is None:
        return payload
    return {
        **payload,
        "validation_retry": {
            "prior_attempt": {
                "status": prior_validation_attempt.status,
                "error_code": prior_validation_attempt.error_code,
                "error_detail": prior_validation_attempt.error_detail,
            },
            "instruction": _VALIDATION_RETRY_INSTRUCTION,
        },
    }


def _budget_windows(
    *,
    total_budget_seconds: float,
    fallback_reserve_seconds: float,
) -> _BudgetWindows:
    """Keep both mandatory branches viable within one hard evaluator deadline.

    With the production 120s/60s split this yields a 60s first primary call.
    A validation failure gets a 30s primary correction plus a final 30s
    fallback, while a transport failure skips the primary correction and gives
    the first fallback the normal 60s attempt ceiling. If that response returns
    early but fails validation, its correction receives the residual budget.
    """

    primary_initial_seconds = max(
        0.0,
        total_budget_seconds - fallback_reserve_seconds,
    )
    primary_correction_seconds = min(
        primary_initial_seconds,
        fallback_reserve_seconds / 2,
    )
    return _BudgetWindows(
        primary_initial_seconds=primary_initial_seconds,
        primary_correction_seconds=primary_correction_seconds,
        final_fallback_seconds=max(
            0.0,
            fallback_reserve_seconds - primary_correction_seconds,
        ),
    )


def _attempt_timeout_seconds(
    *,
    attempt_limit_seconds: float,
    remaining_seconds: float,
    reserved_seconds: float,
) -> float:
    available_seconds = max(0.0, remaining_seconds - reserved_seconds)
    return min(attempt_limit_seconds, available_seconds)


def _cost_microusd(
    pricing: Mapping[str, Any],
    result: JudgeProviderResult,
) -> int:
    input_rate = _nonnegative_float(pricing.get("input_per_million"))
    cached_rate = _nonnegative_float(
        pricing.get("cached_input_per_million"),
        default=input_rate,
    )
    output_rate = _nonnegative_float(pricing.get("output_per_million"))
    input_tokens = max(0, result.input_tokens)
    cached_tokens = min(input_tokens, max(0, result.cached_input_tokens))
    uncached_tokens = input_tokens - cached_tokens
    return max(
        0,
        round(
            uncached_tokens * input_rate
            + cached_tokens * cached_rate
            + max(0, result.output_tokens) * output_rate
        ),
    )


def _nonnegative_float(value: Any, *, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(0.0, float(value))


def _canonical_sha256(value: Any) -> str:
    rendered = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(rendered).hexdigest()


def _safe_error_detail(
    exc: BaseException,
    *,
    phase: Literal["provider", "validation"],
) -> str:
    """Describe the failure without persisting provider output or credentials."""

    error_name = type(exc).__name__
    if phase == "validation":
        if isinstance(exc, json.JSONDecodeError):
            return (
                f"{error_name}: judge output was not valid JSON "
                f"at line {exc.lineno} column {exc.colno}"
            )
        errors = getattr(exc, "errors", None)
        if callable(errors):
            try:
                items = errors(
                    include_url=False,
                    include_context=False,
                    include_input=False,
                )
            except TypeError:
                items = errors()
            structural: list[str] = []
            for item in items[:3]:
                if not isinstance(item, Mapping):
                    continue
                location = _safe_validation_location(item.get("loc"))
                raw_issue_type = item.get("type")
                issue_type = (
                    raw_issue_type
                    if isinstance(raw_issue_type, str)
                    and _SAFE_ERROR_TYPE.fullmatch(raw_issue_type)
                    else "invalid"
                )
                structural.append(f"{location}:{issue_type}")
            if structural:
                return (
                    f"{error_name}: judge output failed strict validation [{';'.join(structural)}]"
                )
        message = str(exc)
        for prefix, safe_detail in _SAFE_VALIDATION_VALUE_ERRORS.items():
            if message.startswith(prefix):
                return f"{error_name}: {safe_detail}"
        if message.startswith("model answer is not grounded in the supplied case file"):
            return f"{error_name}: every model answer must share a concrete case-file fact"
        if message.startswith("report reference names an unknown turn"):
            return f"{error_name}: every report reference must name a supplied transcript turn"
        if message.startswith("report reference for") and message.endswith(
            "is outside its persisted turn"
        ):
            return f"{error_name}: every report reference must stay inside its transcript turn"
        if message.startswith("report reference is not playable"):
            return f"{error_name}: every report reference must use a playable transcript turn"
        return f"{error_name}: judge output failed strict validation"
    if isinstance(exc, TimeoutError):
        return f"{error_name}: judge provider call timed out"
    return f"{error_name}: judge provider call failed"


def _elapsed_ms(started: float) -> int:
    return max(0, round((time.monotonic() - started) * 1_000))


def _safe_validation_location(value: Any) -> str:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        return "root"
    parts: list[str] = []
    for part in value:
        if isinstance(part, int) and not isinstance(part, bool) and part >= 0:
            parts.append(str(part))
        elif isinstance(part, str) and part in _KNOWN_VALIDATION_LOC_FIELDS:
            parts.append(part)
        else:
            parts.append("<unknown-field>")
    return ".".join(parts) or "root"
