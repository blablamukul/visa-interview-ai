from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from statistics import mean
from typing import Any, Literal

_WORD_PATTERN = re.compile(r"\b[\w']+\b", re.UNICODE)
_FILLER_PATTERNS = (
    re.compile(r"\byou\s+know\b", re.IGNORECASE),
    re.compile(r"\bbasically\b", re.IGNORECASE),
    re.compile(r"\bactually\b", re.IGNORECASE),
    re.compile(r"\blike\b", re.IGNORECASE),
    re.compile(r"\bum+\b", re.IGNORECASE),
    re.compile(r"\buh+\b", re.IGNORECASE),
)

# Three seconds is long enough to feel conspicuous at a consular window while
# avoiding false positives for ordinary turn-taking latency.
DEAD_AIR_THRESHOLD_MS = 3_000


@dataclass(frozen=True, slots=True)
class MetricTurn:
    turn_id: str
    sequence: int
    role: Literal["officer", "user"]
    transcript: str
    start_ms: int
    end_ms: int
    interrupted: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MetricEvent:
    event_type: str
    occurred_ms: int
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AnswerMetric:
    turn_id: str
    duration_ms: int
    word_count: int
    filler_count: int
    wpm: int
    interrupted: bool


@dataclass(frozen=True, slots=True)
class ResponseLatencyMetric:
    officer_turn_sequence: int | None
    user_turn_id: str
    latency_ms: int
    source: Literal["runtime_events", "recording_timeline"]


@dataclass(frozen=True, slots=True)
class DerivedMetrics:
    answers: tuple[AnswerMetric, ...]
    response_latencies: tuple[ResponseLatencyMetric, ...]
    avg_response_latency_ms: int
    longest_response_latency_ms: int
    avg_answer_duration_ms: int
    filler_count: int
    interruptions_received: int
    barge_ins: int
    longest_monologue_ms: int
    dead_air_count: int
    wpm: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_derived_metrics(
    turns: Sequence[MetricTurn],
    events: Sequence[MetricEvent],
) -> DerivedMetrics:
    ordered_turns = _logical_turns(
        sorted(turns, key=lambda item: (item.sequence, item.start_ms, item.turn_id))
    )
    user_turns = tuple(item for item in ordered_turns if item.role == "user")
    officer_turns = tuple(item for item in ordered_turns if item.role == "officer")

    answers = tuple(_answer_metric(turn) for turn in user_turns)
    response_latencies = _response_latencies(user_turns, officer_turns, events)
    latency_values = [item.latency_ms for item in response_latencies]
    answer_durations = [item.duration_ms for item in answers]
    total_words = sum(item.word_count for item in answers)
    total_duration_ms = sum(answer_durations)

    return DerivedMetrics(
        answers=answers,
        response_latencies=response_latencies,
        avg_response_latency_ms=_rounded_mean(latency_values),
        longest_response_latency_ms=max(latency_values, default=0),
        avg_answer_duration_ms=_rounded_mean(answer_durations),
        filler_count=sum(item.filler_count for item in answers),
        interruptions_received=sum(
            1 for item in events if item.event_type == "officer_interruption"
        ),
        barge_ins=sum(1 for item in events if item.event_type == "barge_in"),
        longest_monologue_ms=max(answer_durations, default=0),
        dead_air_count=sum(1 for value in latency_values if value >= DEAD_AIR_THRESHOLD_MS),
        wpm=_wpm(total_words, total_duration_ms),
    )


def _logical_turns(turns: Sequence[MetricTurn]) -> tuple[MetricTurn, ...]:
    """Coalesce fine-grained canonical STT segments into conversational turns.

    Gemini is intentionally asked for its finest timestamps, so one applicant
    answer can arrive as several consecutive canonical segments. Those segments
    remain the transcript/replay source of truth, but delivery metrics must count
    the answer once. A speaker change is the deterministic conversational
    boundary; overlap-driven officer speech therefore still ends the applicant
    answer at the point where the officer actually enters.
    """

    logical: list[MetricTurn] = []
    for turn in turns:
        if not logical or logical[-1].role != turn.role:
            logical.append(turn)
            continue
        prior = logical[-1]
        metadata = dict(prior.metadata)
        segment_ids = metadata.get("canonical_segment_turn_ids")
        if not isinstance(segment_ids, list):
            segment_ids = [prior.turn_id]
        metadata["canonical_segment_turn_ids"] = [*segment_ids, turn.turn_id]
        logical[-1] = MetricTurn(
            turn_id=prior.turn_id,
            sequence=min(prior.sequence, turn.sequence),
            role=prior.role,
            transcript=" ".join(
                value for value in (prior.transcript.strip(), turn.transcript.strip()) if value
            ),
            start_ms=min(prior.start_ms, turn.start_ms),
            end_ms=max(prior.end_ms, turn.end_ms),
            interrupted=prior.interrupted or turn.interrupted,
            metadata=metadata,
        )
    return tuple(logical)


def _answer_metric(turn: MetricTurn) -> AnswerMetric:
    duration_ms = max(0, turn.end_ms - turn.start_ms)
    word_count = len(_WORD_PATTERN.findall(turn.transcript))
    return AnswerMetric(
        turn_id=turn.turn_id,
        duration_ms=duration_ms,
        word_count=word_count,
        filler_count=_filler_count(turn.transcript),
        wpm=_wpm(word_count, duration_ms),
        interrupted=turn.interrupted,
    )


def _response_latencies(
    user_turns: Sequence[MetricTurn],
    officer_turns: Sequence[MetricTurn],
    events: Sequence[MetricEvent],
) -> tuple[ResponseLatencyMetric, ...]:
    speech_starts = [
        max(
            0,
            event.occurred_ms
            - _nonnegative_int(event.payload.get("onset_ms"))
            - _nonnegative_int(event.payload.get("prefix_ms")),
        )
        for event in sorted(events, key=lambda item: item.occurred_ms)
        if event.event_type == "vad_speech_start"
    ]
    playback_ends = {
        sequence: event.occurred_ms
        for event in events
        if event.event_type == "officer_playback_end"
        and (sequence := _optional_nonnegative_int(event.payload.get("turn_sequence"))) is not None
    }
    officers_by_sequence = {turn.sequence: turn for turn in officer_turns}
    metrics: list[ResponseLatencyMetric] = []

    for index, user_turn in enumerate(user_turns):
        officer_sequence = _optional_nonnegative_int(
            user_turn.metadata.get("officer_turn_sequence")
        )
        if officer_sequence is None:
            officer_sequence = max(
                (turn.sequence for turn in officer_turns if turn.sequence < user_turn.sequence),
                default=None,
            )
        speech_start = speech_starts[index] if index < len(speech_starts) else user_turn.start_ms
        playback_end = playback_ends.get(officer_sequence) if officer_sequence is not None else None
        if playback_end is not None:
            source: Literal["runtime_events", "recording_timeline"] = "runtime_events"
        else:
            source = "recording_timeline"
            officer = (
                officers_by_sequence.get(officer_sequence) if officer_sequence is not None else None
            )
            playback_end = officer.end_ms if officer is not None else speech_start
        metrics.append(
            ResponseLatencyMetric(
                officer_turn_sequence=officer_sequence,
                user_turn_id=user_turn.turn_id,
                latency_ms=max(0, speech_start - playback_end),
                source=source,
            )
        )
    return tuple(metrics)


def _filler_count(transcript: str) -> int:
    remaining = transcript
    count = 0
    for pattern in _FILLER_PATTERNS:
        matches = tuple(pattern.finditer(remaining))
        count += len(matches)
        if matches:
            remaining = pattern.sub(" ", remaining)
    return count


def _wpm(word_count: int, duration_ms: int) -> int:
    if word_count <= 0 or duration_ms <= 0:
        return 0
    return max(0, round(word_count * 60_000 / duration_ms))


def _rounded_mean(values: Sequence[int]) -> int:
    return max(0, round(mean(values))) if values else 0


def _nonnegative_int(value: Any) -> int:
    parsed = _optional_nonnegative_int(value)
    return parsed if parsed is not None else 0


def _optional_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, round(value))
