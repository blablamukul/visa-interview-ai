"""Deterministic aggregation for extracted VisaVoice corpus artifacts.

The pipeline deliberately uses plain mappings at its boundary.  Pydantic
models are accepted through ``model_dump`` so extraction code can evolve
without coupling this module to a particular schema implementation.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_QUESTION_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "are",
        "can",
        "could",
        "did",
        "do",
        "does",
        "have",
        "has",
        "is",
        "me",
        "please",
        "selected",
        "tell",
        "the",
        "this",
        "to",
        "would",
        "you",
        "your",
    }
)
_QUESTION_TOKEN_ALIASES = {
    "applying": "apply",
    "applied": "apply",
    "chosen": "choose",
    "chose": "choose",
    "pick": "choose",
    "picked": "choose",
    "select": "choose",
    "schools": "university",
    "school": "university",
    "universities": "university",
}
_POSITIONS = ("opener", "mid", "closer")
SOURCE_KIND_CREDIBILITY = {
    "officer_stated": 1.0,
    "ama_expert": 0.9,
    "commenter_diagnosis": 0.55,
    "op_self_diagnosis": 0.35,
}
_SOURCE_KIND_RANK = {
    source_kind: rank
    for rank, source_kind in enumerate(reversed(tuple(SOURCE_KIND_CREDIBILITY)), start=1)
}
_CLAIM_STOP_WORDS = frozenset(
    {
        "a",
        "after",
        "an",
        "answer",
        "can",
        "chances",
        "for",
        "hurt",
        "hurts",
        "improve",
        "improves",
        "lower",
        "lowered",
        "lowers",
        "may",
        "my",
        "odds",
        "raise",
        "raises",
        "reduce",
        "reduces",
        "saying",
        "stated",
        "the",
        "their",
        "to",
        "visa",
        "will",
    }
)
_CLAIM_TOKEN_ALIASES = {
    "applicants": "applicant",
    "businesses": "business",
    "entrepreneur": "business",
    "entrepreneurial": "business",
    "entrepreneurship": "business",
    "experience": "experienced",
    "high-experience": "experienced",
    "incomes": "income",
    "knowing": "know",
    "plans": "plan",
    "startup": "business",
    "startups": "business",
    "unclear": "unknown",
    "years": "experienced",
}
_HEURISTIC_TOPIC_ALIASES = {
    "academic_background": "academics",
    "academic_downgrade": "academics",
    "academic_fit": "academics",
    "academic_intent": "academics",
    "academic_progression": "academics",
    "answer_quality": "interview_delivery",
    "career_plans": "post_study_plans",
    "communication": "interview_delivery",
    "economic_ties": "home_ties",
    "family_in_us": "us_relatives",
    "family_ties": "home_ties",
    "financial_capacity": "funding",
    "financial_support": "funding",
    "finances": "funding",
    "funding_proof": "funding",
    "funding_source": "funding",
    "funding_sufficiency": "funding",
    "future_plans": "post_study_plans",
    "home_country_ties": "home_ties",
    "immigration_intent": "immigrant_intent",
    "interview_answers": "interview_delivery",
    "interview_communication": "interview_delivery",
    "nonimmigrant_intent": "immigrant_intent",
    "post_graduation_plans": "post_study_plans",
    "previous_refusal": "refusal_history",
    "prior_refusal": "refusal_history",
    "program_choice": "university_choice",
    "program_fit": "academics",
    "relatives_in_us": "us_relatives",
    "return_intent": "home_ties",
    "return_plans": "post_study_plans",
    "school_choice": "university_choice",
    "sponsorship": "funding",
    "third_country": "third_country_application",
    "third_country_national": "third_country_application",
    "ties_to_home_country": "home_ties",
    "university_ranking": "university_choice",
    "university_reputation": "university_choice",
    "university_selection": "university_choice",
    "us_family": "us_relatives",
    "visa_intent": "immigrant_intent",
}


class AggregationThresholdError(ValueError):
    """Raised when a production aggregation does not meet its configured floor."""


@dataclass(frozen=True, slots=True)
class AggregationConfig:
    """Tunable aggregation policy with production-safe defaults."""

    as_of: date = field(default_factory=date.today)
    minimum_question_archetypes: int = 75
    question_similarity_threshold: float = 0.62
    recency_half_life_days: int = 730
    recency_floor: float = 0.05
    heuristic_similarity_threshold: float = 0.50
    high_tier_min_corroborations: int = 4
    medium_tier_min_corroborations: int = 2
    high_tier_min_consistency: float = 0.8
    medium_tier_min_consistency: float = 0.67

    def __post_init__(self) -> None:
        if self.minimum_question_archetypes < 0:
            raise ValueError("minimum_question_archetypes must be non-negative")
        if not 0 <= self.question_similarity_threshold <= 1:
            raise ValueError("question_similarity_threshold must be between 0 and 1")
        if self.recency_half_life_days <= 0:
            raise ValueError("recency_half_life_days must be positive")
        if not 0 <= self.recency_floor <= 1:
            raise ValueError("recency_floor must be between 0 and 1")
        if not 0 <= self.heuristic_similarity_threshold <= 1:
            raise ValueError("heuristic_similarity_threshold must be between 0 and 1")
        if self.high_tier_min_corroborations < self.medium_tier_min_corroborations:
            raise ValueError("high tier corroboration floor must not be below medium tier")
        if self.medium_tier_min_corroborations < 1:
            raise ValueError("medium tier corroboration floor must be positive")
        if not 0 <= self.high_tier_min_consistency <= 1:
            raise ValueError("high_tier_min_consistency must be between 0 and 1")
        if not 0 <= self.medium_tier_min_consistency <= 1:
            raise ValueError("medium_tier_min_consistency must be between 0 and 1")


def _as_mapping(artifact: Any) -> Mapping[str, Any]:
    if isinstance(artifact, Mapping):
        return artifact
    model_dump = getattr(artifact, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(mode="python")
        if isinstance(dumped, Mapping):
            return dumped
    raise TypeError("corpus artifacts must be mappings or expose model_dump()")


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            raise ValueError("artifact date must not be empty")
        try:
            return date.fromisoformat(normalized[:10])
        except ValueError as error:
            raise ValueError(f"invalid artifact date: {value!r}") from error
    raise ValueError(f"invalid artifact date: {value!r}")


def _stable_id(prefix: str, *parts: str) -> str:
    material = "\x1f".join(parts).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(material).hexdigest()[:24]}"


@dataclass(slots=True)
class _FlowEdge:
    target: int
    reverse_index: int
    capacity: int
    cost: int


def _allocate_prior_aggregate_ids(
    component_member_ids: tuple[tuple[str, ...], ...],
    *,
    prior_assignments: Mapping[str, str] | None,
    prefix: str,
) -> tuple[str | None, ...]:
    """Globally match old aggregate IDs to new components by receipt overlap.

    A raw receipt can move between components after a threshold, topic, prompt,
    or model change.  Independent per-component voting would let every branch
    of a split claim the same aggregate ID.  This sparse max-cost matching
    instead maximizes total overlap, then matched component count, with stable
    component/ID ordering as the final tie-break.
    """

    if not prior_assignments or not component_member_ids:
        return tuple(None for _ in component_member_ids)

    component_keys = tuple(tuple(sorted(set(member_ids))) for member_ids in component_member_ids)
    overlaps: dict[tuple[int, str], int] = {}
    prior_ids: set[str] = set()
    for component_index, member_ids in enumerate(component_keys):
        counts = Counter(
            aggregate_id
            for member_id in member_ids
            if (aggregate_id := _clean_text(prior_assignments.get(member_id)))
            and aggregate_id.startswith(prefix)
        )
        for aggregate_id, count in counts.items():
            overlaps[(component_index, aggregate_id)] = count
            prior_ids.add(aggregate_id)
    if not overlaps:
        return tuple(None for _ in component_member_ids)

    component_order = sorted(range(len(component_keys)), key=lambda index: component_keys[index])
    ordered_prior_ids = sorted(prior_ids)
    component_rank = {component_index: rank for rank, component_index in enumerate(component_order)}
    prior_rank = {aggregate_id: rank for rank, aggregate_id in enumerate(ordered_prior_ids)}

    component_count = len(component_order)
    prior_count = len(ordered_prior_ids)
    max_pairs = max(1, min(component_count, prior_count))
    max_edge_tie = (component_count + 1) * (prior_count + 1)
    max_total_tie = max_pairs * max_edge_tie
    match_scale = max_total_tie + 1
    overlap_scale = (max_pairs * match_scale) + max_total_tie + 1

    source = 0
    component_start = 1
    prior_start = component_start + component_count
    sink = prior_start + prior_count
    graph: list[list[_FlowEdge]] = [[] for _ in range(sink + 1)]

    def add_edge(left: int, right: int, capacity: int, cost: int) -> _FlowEdge:
        forward = _FlowEdge(right, len(graph[right]), capacity, cost)
        backward = _FlowEdge(left, len(graph[left]), 0, -cost)
        graph[left].append(forward)
        graph[right].append(backward)
        return forward

    for rank in range(component_count):
        add_edge(source, component_start + rank, 1, 0)
    for rank in range(prior_count):
        add_edge(prior_start + rank, sink, 1, 0)

    candidate_edges: dict[tuple[int, str], _FlowEdge] = {}
    for component_index in component_order:
        rank = component_rank[component_index]
        for aggregate_id in ordered_prior_ids:
            overlap = overlaps.get((component_index, aggregate_id), 0)
            if overlap <= 0:
                continue
            aggregate_rank = prior_rank[aggregate_id]
            tie_reward = (component_count - rank) * (prior_count - aggregate_rank)
            score = (overlap * overlap_scale) + match_scale + tie_reward
            candidate_edges[(component_index, aggregate_id)] = add_edge(
                component_start + rank,
                prior_start + aggregate_rank,
                1,
                -score,
            )

    # Initial shortest-path potentials are exact because the initial residual
    # network is layered source -> component -> prior ID -> sink.
    potentials = [0] * len(graph)
    for aggregate_id, aggregate_rank in prior_rank.items():
        costs = [
            edge.cost
            for (component_index, candidate_id), edge in candidate_edges.items()
            if candidate_id == aggregate_id and overlaps[(component_index, candidate_id)] > 0
        ]
        potentials[prior_start + aggregate_rank] = min(costs)
    potentials[sink] = min(potentials[prior_start + rank] for rank in range(prior_count))

    infinity = 10**100
    while True:
        distances = [infinity] * len(graph)
        previous: list[tuple[int, int] | None] = [None] * len(graph)
        distances[source] = 0
        queue: list[tuple[int, int]] = [(0, source)]
        while queue:
            distance, node = heapq.heappop(queue)
            if distance != distances[node]:
                continue
            for edge_index, edge in enumerate(graph[node]):
                if edge.capacity <= 0:
                    continue
                reduced_cost = edge.cost + potentials[node] - potentials[edge.target]
                candidate_distance = distance + reduced_cost
                if candidate_distance < distances[edge.target]:
                    distances[edge.target] = candidate_distance
                    previous[edge.target] = (node, edge_index)
                    heapq.heappush(queue, (candidate_distance, edge.target))
        if distances[sink] == infinity:
            break
        path_cost = distances[sink] - potentials[source] + potentials[sink]
        if path_cost >= 0:
            break
        for node, distance in enumerate(distances):
            if distance != infinity:
                potentials[node] += distance
        node = sink
        while node != source:
            predecessor = previous[node]
            if predecessor is None:  # pragma: no cover - guarded by reachable sink
                raise RuntimeError("aggregate identity matching path was incomplete")
            previous_node, edge_index = predecessor
            edge = graph[previous_node][edge_index]
            edge.capacity -= 1
            graph[node][edge.reverse_index].capacity += 1
            node = previous_node

    allocated: list[str | None] = [None] * len(component_member_ids)
    for (component_index, aggregate_id), edge in candidate_edges.items():
        if edge.capacity == 0:
            allocated[component_index] = aggregate_id
    return tuple(allocated)


def _component_aggregate_ids(
    component_member_ids: tuple[tuple[str, ...], ...],
    fallback_ids: tuple[str, ...],
    *,
    prior_assignments: Mapping[str, str] | None,
    prefix: str,
) -> tuple[str, ...]:
    allocated = _allocate_prior_aggregate_ids(
        component_member_ids,
        prior_assignments=prior_assignments,
        prefix=prefix,
    )
    result: list[str | None] = list(allocated)
    used_ids = {aggregate_id for aggregate_id in allocated if aggregate_id is not None}
    component_keys = tuple(tuple(sorted(set(member_ids))) for member_ids in component_member_ids)
    for component_index in sorted(
        range(len(component_keys)),
        key=lambda index: component_keys[index],
    ):
        if result[component_index] is not None:
            continue
        candidate = fallback_ids[component_index]
        if candidate in used_ids:
            component_digest = _stable_id("component", *component_keys[component_index])
            salt = 0
            while candidate in used_ids:
                candidate = _stable_id(
                    prefix,
                    fallback_ids[component_index],
                    component_digest,
                    str(salt),
                )
                salt += 1
        result[component_index] = candidate
        used_ids.add(candidate)
    return tuple(str(aggregate_id) for aggregate_id in result)


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def normalize_question(value: str) -> str:
    """Return a comparison signature that preserves the question's intent."""

    normalized = unicodedata.normalize("NFKC", value).casefold()
    tokens: list[str] = []
    for token in _TOKEN_RE.findall(normalized):
        token = _QUESTION_TOKEN_ALIASES.get(token, token)
        if token in _QUESTION_STOP_WORDS:
            continue
        if token.endswith("s") and len(token) > 4 and token not in {"us", "status"}:
            token = token[:-1]
        tokens.append(token)
    return " ".join(sorted(set(tokens)))


def _question_similarity(left: str, right: str) -> float:
    if left == right:
        return 1.0
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    if not left_tokens or not right_tokens:
        return 0.0
    jaccard = len(left_tokens & right_tokens) / len(left_tokens | right_tokens)
    sequence = SequenceMatcher(None, left, right).ratio()
    return max(jaccard, (0.7 * jaccard) + (0.3 * sequence))


def recency_weight(post_date: date, *, config: AggregationConfig) -> float:
    """Exponential decay with a floor so older material remains context."""

    age_days = max((config.as_of - post_date).days, 0)
    decayed = math.pow(0.5, age_days / config.recency_half_life_days)
    return round(max(config.recency_floor, min(decayed, 1.0)), 8)


def era_label(post_date: date, *, config: AggregationConfig) -> str:
    """Bucket evidence so current patterns remain distinguishable from history."""

    current_start = date(config.as_of.year - 2, 1, 1)
    recent_start = date(config.as_of.year - 5, 1, 1)
    if post_date >= current_start:
        return "current_2y"
    if post_date >= recent_start:
        return "recent_3_to_5y"
    if post_date >= date(2020, 1, 1):
        return "historical_2020_plus"
    return "pre_2020"


@dataclass(frozen=True, slots=True)
class _QuestionRecord:
    raw: Mapping[str, Any]
    question_id: str
    source_post_id: str
    canonical_question: str
    topic: str
    position: str
    sequence_index: int
    post_date: date
    signature: str
    variants: tuple[str, ...]


def _question_record(artifact: Any) -> _QuestionRecord:
    raw = _as_mapping(artifact)
    canonical = _clean_text(raw.get("canonical_question") or raw.get("question_text"))
    if not canonical:
        raise ValueError("question artifact is missing canonical_question")
    signature = normalize_question(canonical)
    if not signature:
        raise ValueError("question artifact has no comparable content")
    topic = _clean_text(raw.get("topic") or raw.get("category") or "general").casefold()
    position = _clean_text(raw.get("typical_position") or "mid").casefold()
    if position not in _POSITIONS:
        raise ValueError(f"invalid question position: {position!r}")
    try:
        sequence_index = int(raw.get("sequence_index") or 0)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("question sequence_index must be an integer") from error
    if sequence_index < 0:
        raise ValueError("question sequence_index must be non-negative")
    source_post_id = _clean_text(
        raw.get("source_post_id") or raw.get("source_post") or raw.get("source_url")
    )
    if not source_post_id:
        raise ValueError("question artifact is missing source post provenance")
    question_id = _clean_text(raw.get("id") or raw.get("question_ref"))
    if not question_id:
        question_id = _stable_id("question", source_post_id, signature)
    raw_variants = raw.get("phrasing_variants") or ()
    if isinstance(raw_variants, str) or not isinstance(raw_variants, Iterable):
        raise ValueError("phrasing_variants must be an iterable of strings")
    variants = tuple(
        sorted(
            {
                cleaned
                for value in raw_variants
                if (cleaned := _clean_text(value)) and cleaned != canonical
            },
            key=lambda item: (item.casefold(), item),
        )
    )
    return _QuestionRecord(
        raw=raw,
        question_id=question_id,
        source_post_id=source_post_id,
        canonical_question=canonical,
        topic=topic,
        position=position,
        sequence_index=sequence_index,
        post_date=_as_date(raw.get("post_date")),
        signature=signature,
        variants=variants,
    )


def _question_components(
    records: tuple[_QuestionRecord, ...], *, config: AggregationConfig
) -> tuple[tuple[int, ...], ...]:
    parents = list(range(len(records)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root == right_root:
            return
        parents[max(left_root, right_root)] = min(left_root, right_root)

    for left_index, left in enumerate(records):
        for right_index in range(left_index + 1, len(records)):
            right = records[right_index]
            if left.topic != right.topic:
                continue
            if (
                _question_similarity(left.signature, right.signature)
                >= config.question_similarity_threshold
            ):
                union(left_index, right_index)

    grouped: dict[int, list[int]] = defaultdict(list)
    for index in range(len(records)):
        grouped[find(index)].append(index)
    return tuple(tuple(indexes) for _, indexes in sorted(grouped.items()))


def _representative_question(
    members: tuple[_QuestionRecord, ...], *, config: AggregationConfig
) -> _QuestionRecord:
    support = Counter(member.canonical_question for member in members)
    return min(
        members,
        key=lambda member: (
            -support[member.canonical_question],
            -recency_weight(member.post_date, config=config),
            -len(member.signature.split()),
            member.canonical_question.casefold(),
            member.canonical_question,
        ),
    )


def _distribution(
    members: tuple[_QuestionRecord, ...],
    *,
    key: str,
    config: AggregationConfig,
) -> dict[str, dict[str, float | int]]:
    if key == "position":
        labels = _POSITIONS
    elif key == "era":
        labels = tuple(sorted({era_label(member.post_date, config=config) for member in members}))
    else:
        raise ValueError(f"unsupported distribution key: {key}")
    total_weight = sum(recency_weight(member.post_date, config=config) for member in members)
    result: dict[str, dict[str, float | int]] = {}
    for label in labels:
        selected = [
            member
            for member in members
            if (
                member.position if key == "position" else era_label(member.post_date, config=config)
            )
            == label
        ]
        count = len(selected)
        weighted_count = sum(recency_weight(member.post_date, config=config) for member in selected)
        result[label] = {
            "count": count,
            "weighted_count": round(weighted_count, 6),
            "share": round(count / len(members), 6),
            "weighted_share": round(weighted_count / total_weight, 6) if total_weight else 0.0,
        }
    return result


def _aggregate_questions_with_assignments(
    artifacts: Iterable[Any],
    *,
    config: AggregationConfig | None = None,
    prior_assignments: Mapping[str, str] | None = None,
) -> tuple[tuple[dict[str, Any], ...], dict[str, str]]:
    """Cluster extracted questions into deterministic corpus archetypes."""

    policy = config or AggregationConfig()
    records = tuple(
        sorted(
            (_question_record(artifact) for artifact in artifacts),
            key=lambda item: (
                item.topic,
                item.signature,
                item.source_post_id,
                item.sequence_index,
                item.post_date,
                item.question_id,
            ),
        )
    )
    components = _question_components(records, config=policy)
    component_members = tuple(
        tuple(records[index] for index in component) for component in components
    )
    representatives = tuple(
        _representative_question(members, config=policy) for members in component_members
    )
    stable_signatures = tuple(
        min(
            (member.signature for member in members),
            key=lambda item: (-len(item.split()), item),
        )
        for members in component_members
    )
    archetype_ids = _component_aggregate_ids(
        tuple(tuple(member.question_id for member in members) for members in component_members),
        tuple(
            _stable_id("cqa", representative.topic, stable_signature)
            for representative, stable_signature in zip(
                representatives,
                stable_signatures,
                strict=True,
            )
        ),
        prior_assignments=prior_assignments,
        prefix="cqa",
    )
    aggregate_rows: list[dict[str, Any]] = []
    record_to_archetype: dict[str, str] = {}
    reference_to_archetype: dict[tuple[str, str], str] = {}

    for members, representative, archetype_id in zip(
        component_members,
        representatives,
        archetype_ids,
        strict=True,
    ):
        variants = sorted(
            {
                value
                for member in members
                for value in (member.canonical_question, *member.variants)
                if value != representative.canonical_question
            },
            key=lambda item: (item.casefold(), item),
        )
        weighted_frequency = sum(
            recency_weight(member.post_date, config=policy) for member in members
        )
        row = {
            "id": archetype_id,
            "visa_type": "F1",
            "version": 2,
            "canonical_question": representative.canonical_question,
            "topic": representative.topic,
            "phrasing_variants": variants,
            "frequency_count": len(members),
            "source_post_count": len({member.source_post_id for member in members}),
            "weighted_frequency": round(weighted_frequency, 6),
            "position_distribution": _distribution(members, key="position", config=policy),
            "followup_distribution": {
                "total_count": 0,
                "weighted_count": 0.0,
                "targets": [],
            },
            "era_distribution": _distribution(members, key="era", config=policy),
            "active": True,
        }
        aggregate_rows.append(row)
        for member in members:
            record_to_archetype[member.question_id] = archetype_id
            references = {
                member.question_id,
                member.canonical_question,
                member.signature,
                _clean_text(member.raw.get("question_ref")),
            }
            for reference in references:
                if reference:
                    reference_to_archetype[(member.source_post_id, reference)] = archetype_id

    by_archetype = {row["id"]: row for row in aggregate_rows}
    followups: dict[str, dict[str, list[_QuestionRecord]]] = defaultdict(lambda: defaultdict(list))
    for record in records:
        parent_reference = _clean_text(
            record.raw.get("followup_of_ref") or record.raw.get("followup_of")
        )
        if not parent_reference:
            continue
        parent_id = reference_to_archetype.get((record.source_post_id, parent_reference))
        if parent_id is None:
            parent_id = reference_to_archetype.get(
                (record.source_post_id, normalize_question(parent_reference))
            )
        if parent_id is None:
            preceding = [
                candidate
                for candidate in records
                if candidate.source_post_id == record.source_post_id
                and candidate.sequence_index < record.sequence_index
            ]
            if preceding:
                inferred_parent = max(
                    preceding,
                    key=lambda candidate: (candidate.sequence_index, candidate.question_id),
                )
                parent_id = record_to_archetype[inferred_parent.question_id]
        child_id = record_to_archetype[record.question_id]
        if parent_id is not None and child_id != parent_id:
            followups[parent_id][child_id].append(record)

    for parent_id, targets in followups.items():
        total_count = sum(len(records_for_target) for records_for_target in targets.values())
        total_weight = sum(
            recency_weight(record.post_date, config=policy)
            for records_for_target in targets.values()
            for record in records_for_target
        )
        target_rows: list[dict[str, Any]] = []
        for child_id, child_records in targets.items():
            child_weight = sum(
                recency_weight(record.post_date, config=policy) for record in child_records
            )
            child = by_archetype[child_id]
            target_rows.append(
                {
                    "archetype_id": child_id,
                    "canonical_question": child["canonical_question"],
                    "count": len(child_records),
                    "weighted_count": round(child_weight, 6),
                    "probability": round(len(child_records) / total_count, 6),
                    "weighted_probability": (
                        round(child_weight / total_weight, 6) if total_weight else 0.0
                    ),
                }
            )
        target_rows.sort(
            key=lambda item: (
                -float(item["weighted_count"]),
                -int(item["count"]),
                str(item["archetype_id"]),
            )
        )
        by_archetype[parent_id]["followup_distribution"] = {
            "total_count": total_count,
            "weighted_count": round(total_weight, 6),
            "targets": target_rows,
        }

    aggregate_rows.sort(
        key=lambda item: (
            str(item["topic"]),
            str(item["canonical_question"]).casefold(),
            str(item["id"]),
        )
    )
    if len(aggregate_rows) < policy.minimum_question_archetypes:
        raise AggregationThresholdError(
            "question aggregation produced "
            f"{len(aggregate_rows)} archetypes; configured minimum is "
            f"{policy.minimum_question_archetypes}"
        )
    return tuple(aggregate_rows), dict(sorted(record_to_archetype.items()))


def aggregate_questions(
    artifacts: Iterable[Any],
    *,
    config: AggregationConfig | None = None,
    prior_assignments: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Cluster extracted questions into deterministic corpus archetypes."""

    aggregates, _ = _aggregate_questions_with_assignments(
        artifacts,
        config=config,
        prior_assignments=prior_assignments,
    )
    return aggregates


def normalize_heuristic_claim(value: str) -> str:
    """Normalize claim wording while deliberately excluding its direction."""

    normalized = unicodedata.normalize("NFKC", value).casefold().replace("-", " ")
    tokens: list[str] = []
    for token in _TOKEN_RE.findall(normalized):
        token = _CLAIM_TOKEN_ALIASES.get(token, token)
        if token in _CLAIM_STOP_WORDS:
            continue
        if token.endswith("s") and len(token) > 4 and token not in {"business", "status"}:
            token = token[:-1]
        tokens.append(token)
    return " ".join(sorted(set(tokens)))


def normalize_heuristic_topic(value: str) -> str:
    """Collapse provider topic synonyms without erasing claim-level distinctions."""

    normalized = re.sub(r"[^a-z0-9]+", "_", _clean_text(value).casefold()).strip("_")
    return _HEURISTIC_TOPIC_ALIASES.get(normalized, normalized or "general")


def _canonical_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_json_value(item)
            for key, item in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        normalized = [_canonical_json_value(item) for item in value]
        return sorted(
            normalized,
            key=lambda item: json.dumps(
                item,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ),
        )
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        _canonical_json_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


@dataclass(frozen=True, slots=True)
class _HeuristicRecord:
    raw: Mapping[str, Any]
    heuristic_id: str
    claim: str
    signature: str
    direction: str
    topic: str
    profile_conditions: Mapping[str, Any]
    trigger_pattern: Mapping[str, Any]
    profile_signature: str
    trigger_signature: str
    source_kind: str
    source_post_id: str
    post_date: date


def _mapping_field(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be a mapping")
    return {str(field): item for field, item in value.items()}


def _heuristic_record(artifact: Any) -> _HeuristicRecord:
    raw = _as_mapping(artifact)
    claim = _clean_text(raw.get("claim"))
    if not claim:
        raise ValueError("heuristic artifact is missing claim")
    signature = normalize_heuristic_claim(claim)
    if not signature:
        raise ValueError("heuristic artifact has no comparable claim content")
    direction = _clean_text(raw.get("direction")).casefold()
    if direction not in {"raises", "lowers"}:
        raise ValueError(f"invalid heuristic direction: {direction!r}")
    source_kind = _clean_text(raw.get("source_kind")).casefold()
    if source_kind not in SOURCE_KIND_CREDIBILITY:
        raise ValueError(f"invalid heuristic source kind: {source_kind!r}")
    source_post_id = _clean_text(
        raw.get("source_post_id") or raw.get("source_post") or raw.get("source_url")
    )
    if not source_post_id:
        raise ValueError("heuristic artifact is missing source post provenance")
    profile_conditions = _mapping_field(raw, "profile_conditions")
    trigger_pattern = _mapping_field(raw, "trigger_pattern")
    heuristic_id = _clean_text(raw.get("id") or raw.get("heuristic_ref"))
    if not heuristic_id:
        heuristic_id = _stable_id("heuristic", source_post_id, signature, direction)
    return _HeuristicRecord(
        raw=raw,
        heuristic_id=heuristic_id,
        claim=claim,
        signature=signature,
        direction=direction,
        topic=normalize_heuristic_topic(str(raw.get("topic") or "general")),
        profile_conditions=profile_conditions,
        trigger_pattern=trigger_pattern,
        profile_signature=_canonical_json(profile_conditions),
        trigger_signature=_canonical_json(trigger_pattern),
        source_kind=source_kind,
        source_post_id=source_post_id,
        post_date=_as_date(raw.get("post_date")),
    )


def _heuristic_similarity(left: _HeuristicRecord, right: _HeuristicRecord) -> float:
    if left.topic != right.topic:
        return 0.0
    claim_similarity = _question_similarity(left.signature, right.signature)
    if claim_similarity < 0.25:
        return 0.0
    profile_similarity = 1.0 if left.profile_signature == right.profile_signature else 0.0
    trigger_similarity = 1.0 if left.trigger_signature == right.trigger_signature else 0.0
    return (0.7 * claim_similarity) + (0.15 * profile_similarity) + (0.15 * trigger_similarity)


def _heuristic_components(
    records: tuple[_HeuristicRecord, ...], *, config: AggregationConfig
) -> tuple[tuple[int, ...], ...]:
    parents = list(range(len(records)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parents[max(left_root, right_root)] = min(left_root, right_root)

    for left_index, left in enumerate(records):
        for right_index in range(left_index + 1, len(records)):
            if (
                _heuristic_similarity(left, records[right_index])
                >= config.heuristic_similarity_threshold
            ):
                union(left_index, right_index)
    grouped: dict[int, list[int]] = defaultdict(list)
    for index in range(len(records)):
        grouped[find(index)].append(index)
    return tuple(tuple(indexes) for _, indexes in sorted(grouped.items()))


def _heuristic_evidence_weight(record: _HeuristicRecord, *, config: AggregationConfig) -> float:
    return SOURCE_KIND_CREDIBILITY[record.source_kind] * recency_weight(
        record.post_date, config=config
    )


def _representative_heuristic(
    members: tuple[_HeuristicRecord, ...], *, config: AggregationConfig
) -> _HeuristicRecord:
    return min(
        members,
        key=lambda member: (
            -_SOURCE_KIND_RANK[member.source_kind],
            -_heuristic_evidence_weight(member, config=config),
            member.claim.casefold(),
            member.claim,
        ),
    )


def _independent_heuristic_evidence(
    members: tuple[_HeuristicRecord, ...], *, config: AggregationConfig
) -> tuple[_HeuristicRecord, ...]:
    """Collapse repeated claims from one post into one corroborating receipt."""

    by_post: dict[str, list[_HeuristicRecord]] = defaultdict(list)
    for member in members:
        by_post[member.source_post_id].append(member)
    independent: list[_HeuristicRecord] = []
    for source_post_id in sorted(by_post):
        independent.append(
            min(
                by_post[source_post_id],
                key=lambda member: (
                    -_SOURCE_KIND_RANK[member.source_kind],
                    -_heuristic_evidence_weight(member, config=config),
                    member.direction,
                    member.claim.casefold(),
                    member.heuristic_id,
                ),
            )
        )
    return tuple(independent)


def _heuristic_era_distribution(
    members: tuple[_HeuristicRecord, ...], *, config: AggregationConfig
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    labels = sorted({era_label(member.post_date, config=config) for member in members})
    for label in labels:
        selected = [
            member for member in members if era_label(member.post_date, config=config) == label
        ]
        direction_counts = Counter(member.direction for member in selected)
        result[label] = {
            "count": len(selected),
            "weighted_count": round(
                sum(_heuristic_evidence_weight(member, config=config) for member in selected),
                6,
            ),
            "direction_counts": {
                direction: direction_counts.get(direction, 0) for direction in ("raises", "lowers")
            },
        }
    return result


def _confidence_tier(
    *,
    corroboration_count: int,
    direction_consistency: float,
    source_kind_counts: Mapping[str, int],
    config: AggregationConfig,
) -> str:
    has_expert_source = any(
        source_kind_counts.get(source_kind, 0) > 0
        for source_kind in ("officer_stated", "ama_expert")
    )
    if (
        corroboration_count >= config.high_tier_min_corroborations
        and direction_consistency >= config.high_tier_min_consistency
        and has_expert_source
    ):
        return "high"
    if (
        corroboration_count >= config.medium_tier_min_corroborations
        and direction_consistency >= config.medium_tier_min_consistency
    ):
        return "medium"
    return "low"


def _aggregate_heuristics_with_assignments(
    artifacts: Iterable[Any],
    *,
    config: AggregationConfig | None = None,
    prior_assignments: Mapping[str, str] | None = None,
) -> tuple[tuple[dict[str, Any], ...], dict[str, str]]:
    """Aggregate near-identical claims and assign behavior-safe confidence tiers."""

    policy = config or AggregationConfig()
    records = tuple(
        sorted(
            (_heuristic_record(artifact) for artifact in artifacts),
            key=lambda item: (
                item.topic,
                item.signature,
                item.profile_signature,
                item.trigger_signature,
                item.source_post_id,
                item.source_kind,
                item.heuristic_id,
            ),
        )
    )
    component_members = tuple(
        tuple(records[index] for index in component)
        for component in _heuristic_components(records, config=policy)
    )
    representatives = tuple(
        _representative_heuristic(members, config=policy) for members in component_members
    )
    heuristic_ids = _component_aggregate_ids(
        tuple(tuple(member.heuristic_id for member in members) for members in component_members),
        tuple(
            _stable_id(
                "ch",
                representative.topic,
                representative.signature,
                representative.profile_signature,
                representative.trigger_signature,
            )
            for representative in representatives
        ),
        prior_assignments=prior_assignments,
        prefix="ch",
    )
    rows: list[dict[str, Any]] = []
    assignments: dict[str, str] = {}
    for members, representative, heuristic_id in zip(
        component_members,
        representatives,
        heuristic_ids,
        strict=True,
    ):
        independent_members = _independent_heuristic_evidence(members, config=policy)
        direction_weights = {
            direction: sum(
                _heuristic_evidence_weight(member, config=policy)
                for member in independent_members
                if member.direction == direction
            )
            for direction in ("raises", "lowers")
        }
        direction = min(
            direction_weights,
            key=lambda candidate: (-direction_weights[candidate], candidate),
        )
        total_direction_weight = sum(direction_weights.values())
        direction_consistency = (
            direction_weights[direction] / total_direction_weight if total_direction_weight else 0.0
        )
        source_kind_counts = {
            source_kind: sum(
                1 for member in independent_members if member.source_kind == source_kind
            )
            for source_kind in SOURCE_KIND_CREDIBILITY
        }
        corroboration_count = len(independent_members)
        tier = _confidence_tier(
            corroboration_count=corroboration_count,
            direction_consistency=direction_consistency,
            source_kind_counts=source_kind_counts,
            config=policy,
        )
        for member in members:
            assignments[member.heuristic_id] = heuristic_id
        rows.append(
            {
                "id": heuristic_id,
                "claim": representative.claim,
                "direction": direction,
                "topic": representative.topic,
                "profile_conditions": dict(representative.profile_conditions),
                "trigger_pattern": dict(representative.trigger_pattern),
                "corroboration_count": corroboration_count,
                "source_post_count": corroboration_count,
                "direction_consistency": round(direction_consistency, 4),
                "source_kind_counts": source_kind_counts,
                "era_distribution": _heuristic_era_distribution(independent_members, config=policy),
                "automated_confidence_tier": tier,
                "manual_tier_override": None,
                "confidence_tier": tier,
                "killed": False,
                "active": tier in {"high", "medium"},
            }
        )
    rows.sort(key=lambda item: (str(item["topic"]), str(item["id"])))
    return tuple(rows), dict(sorted(assignments.items()))


def aggregate_heuristics(
    artifacts: Iterable[Any],
    *,
    config: AggregationConfig | None = None,
    prior_assignments: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Aggregate near-identical claims and assign behavior-safe confidence tiers."""

    aggregates, _ = _aggregate_heuristics_with_assignments(
        artifacts,
        config=config,
        prior_assignments=prior_assignments,
    )
    return aggregates


_OUTCOMES = ("approved", "refused_214b", "refused_other", "ap")


def _era_period(label: str, *, config: AggregationConfig) -> tuple[date, date]:
    if label == "current_2y":
        return date(config.as_of.year - 2, 1, 1), config.as_of
    if label == "recent_3_to_5y":
        return date(config.as_of.year - 5, 1, 1), date(config.as_of.year - 3, 12, 31)
    if label == "historical_2020_plus":
        return date(2020, 1, 1), date(config.as_of.year - 6, 12, 31)
    if label == "pre_2020":
        return date(2005, 1, 1), date(2019, 12, 31)
    raise ValueError(f"unsupported era label: {label!r}")


def _metric_row(
    *,
    pipeline_run_id: str,
    metric_type: str,
    label: str,
    dimensions: Mapping[str, Any],
    sample_count: int,
    raw_value: float,
    weighted_value: float,
    config: AggregationConfig,
) -> dict[str, Any]:
    dimensions_document = {str(key): value for key, value in dimensions.items()}
    dimensions_sha256 = hashlib.sha256(
        _canonical_json(dimensions_document).encode("utf-8")
    ).hexdigest()
    period_start, period_end = _era_period(label, config=config)
    return {
        "id": _stable_id("cem", metric_type, label, dimensions_sha256),
        "pipeline_run_id": pipeline_run_id,
        "metric_type": metric_type,
        "era_label": label,
        "period_start": period_start,
        "period_end": period_end,
        "dimensions": dimensions_document,
        "dimensions_sha256": dimensions_sha256,
        "sample_count": sample_count,
        "raw_value": round(raw_value, 6),
        "weighted_value": round(weighted_value, 6),
    }


@dataclass(frozen=True, slots=True)
class _OutcomeRecord:
    outcome: str
    interview_date: date


def _outcome_record(artifact: Any) -> _OutcomeRecord:
    raw = _as_mapping(artifact)
    outcome = _clean_text(raw.get("outcome")).casefold()
    if outcome not in _OUTCOMES:
        raise ValueError(f"invalid corpus outcome: {outcome!r}")
    interview_value = raw.get("interview_month") or raw.get("post_date")
    return _OutcomeRecord(outcome=outcome, interview_date=_as_date(interview_value))


def compute_era_metrics(
    *,
    questions: Iterable[Any],
    outcomes: Iterable[Any],
    pipeline_run_id: str,
    config: AggregationConfig | None = None,
    prior_question_assignments: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Build DB-ready per-era outcome rates and question frequency shares."""

    policy = config or AggregationConfig()
    run_id = _clean_text(pipeline_run_id)
    if not run_id:
        raise ValueError("pipeline_run_id must not be empty")
    rows: list[dict[str, Any]] = []

    outcome_records = tuple(_outcome_record(artifact) for artifact in outcomes)
    outcome_eras = sorted(
        {era_label(record.interview_date, config=policy) for record in outcome_records}
    )
    for label in outcome_eras:
        era_records = tuple(
            record
            for record in outcome_records
            if era_label(record.interview_date, config=policy) == label
        )
        total_weight = sum(
            recency_weight(record.interview_date, config=policy) for record in era_records
        )
        for outcome in _OUTCOMES:
            selected = tuple(record for record in era_records if record.outcome == outcome)
            selected_weight = sum(
                recency_weight(record.interview_date, config=policy) for record in selected
            )
            rows.append(
                _metric_row(
                    pipeline_run_id=run_id,
                    metric_type="outcome_rate",
                    label=label,
                    dimensions={"outcome": outcome},
                    sample_count=len(era_records),
                    raw_value=len(selected) / len(era_records),
                    weighted_value=(selected_weight / total_weight if total_weight else 0.0),
                    config=policy,
                )
            )

    archetypes = aggregate_questions(
        questions,
        config=policy,
        prior_assignments=prior_question_assignments,
    )
    question_totals: dict[str, dict[str, float]] = defaultdict(
        lambda: {"count": 0.0, "weighted_count": 0.0}
    )
    for archetype in archetypes:
        era_distribution = archetype.get("era_distribution") or {}
        if not isinstance(era_distribution, Mapping):
            continue
        for label, statistics in era_distribution.items():
            if not isinstance(statistics, Mapping):
                continue
            question_totals[str(label)]["count"] += float(statistics.get("count") or 0)
            question_totals[str(label)]["weighted_count"] += float(
                statistics.get("weighted_count") or 0
            )

    for archetype in archetypes:
        era_distribution = archetype.get("era_distribution") or {}
        if not isinstance(era_distribution, Mapping):
            continue
        for label, statistics in era_distribution.items():
            if not isinstance(statistics, Mapping):
                continue
            count = int(statistics.get("count") or 0)
            weighted_count = float(statistics.get("weighted_count") or 0)
            totals = question_totals[str(label)]
            if count <= 0 or totals["count"] <= 0:
                continue
            rows.append(
                _metric_row(
                    pipeline_run_id=run_id,
                    metric_type="question_frequency",
                    label=str(label),
                    dimensions={
                        "archetype_id": str(archetype["id"]),
                        "topic": str(archetype["topic"]),
                    },
                    sample_count=count,
                    raw_value=count / totals["count"],
                    weighted_value=(
                        weighted_count / totals["weighted_count"]
                        if totals["weighted_count"]
                        else 0.0
                    ),
                    config=policy,
                )
            )

    rows.sort(
        key=lambda item: (
            str(item["metric_type"]),
            str(item["era_label"]),
            str(item["dimensions_sha256"]),
        )
    )
    return tuple(rows)


def aggregate_corpus(
    *,
    questions: Iterable[Any],
    heuristics: Iterable[Any],
    outcomes: Iterable[Any],
    pipeline_run_id: str,
    config: AggregationConfig | None = None,
    prior_question_assignments: Mapping[str, str] | None = None,
    prior_heuristic_assignments: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Aggregate all behavior-driving corpus projections in one deterministic call."""

    policy = config or AggregationConfig()
    question_items = tuple(questions)
    heuristic_items = tuple(heuristics)
    outcome_items = tuple(outcomes)
    question_archetypes, question_assignments = _aggregate_questions_with_assignments(
        question_items,
        config=policy,
        prior_assignments=prior_question_assignments,
    )
    heuristic_aggregates, heuristic_assignments = _aggregate_heuristics_with_assignments(
        heuristic_items,
        config=policy,
        prior_assignments=prior_heuristic_assignments,
    )
    metrics = compute_era_metrics(
        questions=question_items,
        outcomes=outcome_items,
        pipeline_run_id=pipeline_run_id,
        config=policy,
        prior_question_assignments=prior_question_assignments,
    )
    return {
        "question_archetypes": question_archetypes,
        "heuristic_aggregates": heuristic_aggregates,
        "era_metrics": metrics,
        "question_assignments": question_assignments,
        "heuristic_assignments": heuristic_assignments,
    }
