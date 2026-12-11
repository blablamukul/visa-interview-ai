from __future__ import annotations

from backend.app.judge.metrics import MetricEvent, MetricTurn, compute_derived_metrics


def test_delivery_metrics_are_derived_from_turns_and_runtime_events() -> None:
    turns = (
        MetricTurn(
            turn_id="officer-1",
            sequence=1,
            role="officer",
            transcript="Why this university?",
            start_ms=1_000,
            end_ms=2_000,
        ),
        MetricTurn(
            turn_id="user-1",
            sequence=2,
            role="user",
            transcript=(
                "Um, I chose Middlebrook State because the distributed systems lab "
                "matches my backend engineering work."
            ),
            start_ms=3_200,
            end_ms=9_200,
        ),
        MetricTurn(
            turn_id="officer-2",
            sequence=3,
            role="officer",
            transcript="Who is paying for your studies?",
            start_ms=9_800,
            end_ms=10_800,
        ),
        MetricTurn(
            turn_id="user-2",
            sequence=4,
            role="user",
            transcript="My father and an education loan. You know, the loan is forty lakh.",
            start_ms=14_000,
            end_ms=20_000,
            interrupted=True,
        ),
    )
    events = (
        MetricEvent(
            event_type="officer_playback_end",
            occurred_ms=2_000,
            payload={"turn_sequence": 1},
        ),
        MetricEvent(
            event_type="vad_speech_start",
            occurred_ms=3_300,
            payload={"onset_ms": 100, "prefix_ms": 0},
        ),
        MetricEvent(
            event_type="officer_playback_end",
            occurred_ms=10_800,
            payload={"turn_sequence": 3},
        ),
        MetricEvent(
            event_type="vad_speech_start",
            occurred_ms=14_200,
            payload={"onset_ms": 200, "prefix_ms": 0},
        ),
        MetricEvent(
            event_type="officer_interruption",
            occurred_ms=19_000,
            payload={"reason": "patience_budget"},
        ),
        MetricEvent(
            event_type="barge_in",
            occurred_ms=19_500,
            payload={},
        ),
    )

    metrics = compute_derived_metrics(turns, events)

    assert [item.latency_ms for item in metrics.response_latencies] == [1_200, 3_200]
    assert [item.duration_ms for item in metrics.answers] == [6_000, 6_000]
    assert metrics.filler_count == 2
    assert metrics.interruptions_received == 1
    assert metrics.barge_ins == 1
    assert metrics.longest_monologue_ms == 6_000
    assert metrics.dead_air_count == 1
    assert metrics.avg_response_latency_ms == 2_200
    assert metrics.wpm == 140


def test_canonical_stt_segments_are_counted_as_one_logical_answer() -> None:
    turns = (
        MetricTurn(
            turn_id="officer-1",
            sequence=1,
            role="officer",
            transcript="Why this university?",
            start_ms=0,
            end_ms=1_000,
            metadata={"transcript_source": "gemini-3.6-flash"},
        ),
        MetricTurn(
            turn_id="tx-user-1a",
            sequence=2,
            role="user",
            transcript="Um, I chose Middlebrook State",
            start_ms=1_500,
            end_ms=2_500,
            metadata={"transcript_source": "gemini-3.6-flash"},
        ),
        MetricTurn(
            turn_id="tx-user-1b",
            sequence=3,
            role="user",
            transcript="because its distributed systems lab matches my work.",
            start_ms=2_700,
            end_ms=4_500,
            metadata={"transcript_source": "gemini-3.6-flash"},
        ),
        MetricTurn(
            turn_id="officer-2",
            sequence=4,
            role="officer",
            transcript="Who is paying?",
            start_ms=5_000,
            end_ms=6_000,
            metadata={"transcript_source": "gemini-3.6-flash"},
        ),
        MetricTurn(
            turn_id="tx-user-2",
            sequence=5,
            role="user",
            transcript="My father and an INR 38 lakh education loan.",
            start_ms=7_000,
            end_ms=9_000,
            metadata={"transcript_source": "gemini-3.6-flash"},
        ),
    )

    metrics = compute_derived_metrics(turns, ())

    assert [answer.turn_id for answer in metrics.answers] == ["tx-user-1a", "tx-user-2"]
    assert [answer.duration_ms for answer in metrics.answers] == [3_000, 2_000]
    assert [latency.latency_ms for latency in metrics.response_latencies] == [500, 1_000]
    assert metrics.avg_answer_duration_ms == 2_500
    assert metrics.longest_monologue_ms == 3_000
    assert metrics.filler_count == 1
