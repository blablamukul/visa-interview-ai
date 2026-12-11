from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np
import pytest

from backend.app.realtime.turn_taking import (
    FRAME_BYTES,
    FRAME_MS,
    FRAME_SAMPLES,
    SILERO_MODEL,
    TURN_TAKING_MODE_LOCAL,
    ForcedInterruption,
    LocalTurnEngine,
    ModelIntegrityError,
    SileroStream,
    SmartTurnConfig,
    SmartTurnModel,
    TurnTakingConfig,
    ensure_model_files,
    normalize_turn_taking_config,
)

FRAME = b"\x00" * FRAME_BYTES


class ScriptedVad:
    def __init__(self, probabilities: list[float]) -> None:
        self._probabilities = iter(probabilities)

    def probability(self, frame_pcm16: bytes) -> float:
        assert len(frame_pcm16) == FRAME_BYTES
        return next(self._probabilities, 0.0)


class ScriptedSmartTurn:
    def __init__(self, outcomes: list[float | Exception]) -> None:
        self._outcomes = iter(outcomes)

    def predict(self, audio_pcm16: bytes) -> tuple[float, int]:
        assert audio_pcm16
        outcome = next(self._outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, 1


async def poll_until_event(engine: LocalTurnEngine, kind: str) -> list[object]:
    for _ in range(100):
        await asyncio.sleep(0.001)
        result = await engine.process(b"")
        if any(event.kind == kind for event in result.events):
            return result.events
    raise AssertionError(f"timed out waiting for {kind}")


async def settle_smart_turn(engine: LocalTurnEngine) -> list[object]:
    for _ in range(100):
        await asyncio.sleep(0.001)
        result = await engine.process(b"")
        if engine._smart_turn_task is None:
            return result.events
    raise AssertionError("timed out waiting for Smart Turn inference")


def test_turn_taking_is_local_only() -> None:
    assert TurnTakingConfig().mode == TURN_TAKING_MODE_LOCAL
    assert normalize_turn_taking_config(None).mode == TURN_TAKING_MODE_LOCAL

    with pytest.raises(ValueError, match="local mode is required"):
        normalize_turn_taking_config({"mode": "gemini"})


def test_turn_taking_tuning_is_validated_and_phase_scoped() -> None:
    config = normalize_turn_taking_config(
        {
            "prefix_ms": 320,
            "barge_in": {"confirm_ms_while_speaking": 416},
            "smart_turn": {"complete_threshold": 0.62},
            "phase_overrides": {
                "closing": {"endpoint": {"base_silence_ms": 900}},
            },
        }
    )

    assert config.prefix_ms == 320
    assert config.barge_in.confirm_ms_while_speaking == 416
    assert config.smart_turn.complete_threshold == 0.62
    assert config.endpoint.base_silence_ms == 960
    assert config.for_phase("closing").endpoint.base_silence_ms == 900

    with pytest.raises(ValueError, match=r"endpoint\.base_silence_ms"):
        normalize_turn_taking_config({"endpoint": {"base_silence_ms": 50}})


@pytest.mark.asyncio
async def test_local_engine_preserves_prefix_and_commits_on_audio_time() -> None:
    probabilities = [0.0] * 8 + [0.9] * 3 + [0.0] * 30
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        is_assistant_speaking=lambda: False,
    )

    result = await engine.process(FRAME * len(probabilities))

    event_items = [
        (index, item) for index, (kind, item) in enumerate(result.items) if kind == "event"
    ]
    start_index, start = next(item for item in event_items if item[1].kind == "speech_start")
    end_index, end = next(item for item in event_items if item[1].kind == "speech_end")
    first_audio_index = next(
        index for index, (kind, _) in enumerate(result.items) if kind == "audio"
    )

    assert start_index < first_audio_index < end_index
    assert start.payload["prefix_ms"] == 256
    assert start.payload["while_assistant_speaking"] is False
    assert end.payload["reason"] == "silence_timeout"
    assert 960 <= end.payload["silence_ms"] < 992
    assert engine.state == "idle"


@pytest.mark.asyncio
async def test_smart_turn_holds_clause_pause_and_commits_the_resumed_answer_once() -> None:
    # Captured while replaying assets/test-audio/arjun_finance_answer.wav in
    # live session m1three0718a: 0.6525 was the clause pause and 0.9885 the end.
    first_speech_frames = 10
    candidate_silence_frames = 7
    resumed_speech_frames = 10
    probabilities = (
        [0.9] * first_speech_frames
        + [0.0] * (candidate_silence_frames + 1)
        + [0.9] * resumed_speech_frames
        + [0.0] * (candidate_silence_frames + 1)
    )
    smart_turn = ScriptedSmartTurn([0.6525, 0.9885])
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )

    await engine.process(FRAME * (first_speech_frames + candidate_silence_frames))
    first_decision_events = await poll_until_event(engine, "smart_turn_decision")
    first_decision = next(
        event for event in first_decision_events if event.kind == "smart_turn_decision"
    )
    assert first_decision.payload["probability"] == 0.6525
    assert first_decision.payload["complete"] is False

    internal_pause = await engine.process(FRAME)
    assert "speech_end" not in [event.kind for event in internal_pause.events]
    assert engine.state == "active"

    resumed = await engine.process(FRAME * resumed_speech_frames)
    assert "speech_start" not in [event.kind for event in resumed.events]
    assert engine.state == "active"

    await engine.process(FRAME * candidate_silence_frames)
    final_decision_events = await poll_until_event(engine, "smart_turn_decision")
    final_decision = next(
        event for event in final_decision_events if event.kind == "smart_turn_decision"
    )
    assert final_decision.payload["probability"] == 0.9885
    assert final_decision.payload["complete"] is True

    completed = await engine.process(FRAME * 23)
    speech_ends = [event for event in completed.events if event.kind == "speech_end"]
    assert len(speech_ends) == 1
    assert speech_ends[0].payload["reason"] == "smart_turn_complete"
    assert speech_ends[0].payload["smart_turn_probability"] == 0.9885
    assert engine.state == "idle"


@pytest.mark.asyncio
async def test_smart_turn_completion_waits_for_stable_silence_before_committing() -> None:
    candidate_silence_frames = 7
    probabilities = [0.9] * 10 + [0.0] * candidate_silence_frames + [0.0]
    smart_turn = ScriptedSmartTurn([0.99])
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )

    await engine.process(FRAME * (10 + candidate_silence_frames))
    decision_events = await poll_until_event(engine, "smart_turn_decision")
    assert (
        next(event for event in decision_events if event.kind == "smart_turn_decision").payload[
            "complete"
        ]
        is True
    )

    too_early = await engine.process(FRAME)

    assert "speech_end" not in [event.kind for event in too_early.events]
    assert engine.state == "active"


@pytest.mark.asyncio
async def test_later_incomplete_smart_turn_decision_revokes_early_completion() -> None:
    candidate_silence_frames = 7
    probabilities = [0.9] * 10 + [0.0] * 18 + [0.9] * 4
    smart_turn = ScriptedSmartTurn([0.9, 0.6])
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )

    await engine.process(FRAME * (10 + candidate_silence_frames))
    first_decision_events = await poll_until_event(engine, "smart_turn_decision")
    assert (
        next(
            event for event in first_decision_events if event.kind == "smart_turn_decision"
        ).payload["complete"]
        is True
    )

    await engine.process(FRAME)
    second_decision_events = await poll_until_event(engine, "smart_turn_decision")
    assert (
        next(
            event for event in second_decision_events if event.kind == "smart_turn_decision"
        ).payload["complete"]
        is False
    )

    internal_pause = await engine.process(FRAME * 10)
    assert "speech_end" not in [event.kind for event in internal_pause.events]
    assert engine.state == "active"

    resumed = await engine.process(FRAME * 4)
    assert "speech_start" not in [event.kind for event in resumed.events]
    assert engine.state == "active"


@pytest.mark.asyncio
async def test_open_question_reply_class_holds_a_700ms_internal_pause() -> None:
    speech_frames = 10
    pause_frames = 22
    engine = LocalTurnEngine(
        TurnTakingConfig(smart_turn=SmartTurnConfig(enabled=False)),
        ScriptedVad([0.9] * speech_frames + [0.0] * 38),
        is_assistant_speaking=lambda: False,
    )
    engine.set_reply_class("open")

    internal_pause = await engine.process(FRAME * (speech_frames + pause_frames))

    assert "speech_end" not in [event.kind for event in internal_pause.events]
    assert engine.state == "active"

    completed = await engine.process(FRAME * 16)
    end = next(event for event in completed.events if event.kind == "speech_end")
    assert end.payload["target_silence_ms"] == 1216
    assert end.payload["silence_ms"] >= 1216


@pytest.mark.asyncio
async def test_closed_question_smart_turn_holds_priya_family_internal_pause() -> None:
    # assets/test-audio/priya_family_answer.wav contains a 710 ms pause after
    # its first clause. The deployed 384 ms closed-answer floor committed at
    # 3.5 seconds and let the officer speak over the remaining 6.6 seconds.
    speech_frames = 95
    candidate_silence_frames = 7
    internal_pause_frames = 22
    resumed_speech_frames = 12
    smart_turn = ScriptedSmartTurn([0.94])
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(
            [0.9] * speech_frames + [0.0] * internal_pause_frames + [0.9] * resumed_speech_frames
        ),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )
    engine.set_reply_class("closed")

    await engine.process(FRAME * (speech_frames + candidate_silence_frames))
    decision_events = await poll_until_event(engine, "smart_turn_decision")
    decision = next(event for event in decision_events if event.kind == "smart_turn_decision")
    assert decision.payload["complete"] is True

    internal_pause = await engine.process(
        FRAME * (internal_pause_frames - candidate_silence_frames)
    )
    assert "speech_end" not in [event.kind for event in internal_pause.events]
    assert engine.state == "active"

    resumed = await engine.process(FRAME * resumed_speech_frames)
    assert "speech_end" not in [event.kind for event in resumed.events]
    assert "speech_start" not in [event.kind for event in resumed.events]
    assert engine.state == "active"


@pytest.mark.asyncio
async def test_speech_resuming_after_smart_turn_candidate_does_not_split_the_answer() -> None:
    candidate_silence_frames = 7
    resumed_speech_frames = 8
    probabilities = (
        [0.9] * 10 + [0.0] * candidate_silence_frames + [0.9] * resumed_speech_frames + [0.0] * 18
    )
    smart_turn = ScriptedSmartTurn([0.99, 0.99])
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )

    await engine.process(FRAME * (10 + candidate_silence_frames))
    await poll_until_event(engine, "smart_turn_decision")

    resumed = await engine.process(FRAME * resumed_speech_frames)

    assert "speech_end" not in [event.kind for event in resumed.events]
    assert "speech_start" not in [event.kind for event in resumed.events]
    assert engine.state == "active"


@pytest.mark.asyncio
async def test_smart_turn_failure_count_resets_after_successful_inference() -> None:
    speech_frames = 10
    candidate_silence_frames = 7
    retry_silence_frames = 13
    smart_turn = ScriptedSmartTurn(
        [
            RuntimeError("first failure"),
            0.4,
            RuntimeError("failure after success"),
            RuntimeError("consecutive failure"),
        ]
    )
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(
            [0.9] * speech_frames
            + [0.0] * (candidate_silence_frames + 1 + retry_silence_frames + 1)
        ),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )

    await engine.process(FRAME * (speech_frames + candidate_silence_frames))
    first_failure = await settle_smart_turn(engine)
    assert "smart_turn_disabled" not in [event.kind for event in first_failure]

    await engine.process(FRAME)
    success = await settle_smart_turn(engine)
    decision = next(event for event in success if event.kind == "smart_turn_decision")
    assert decision.payload["complete"] is False

    await engine.process(FRAME * retry_silence_frames)
    failure_after_success = await settle_smart_turn(engine)
    assert "smart_turn_disabled" not in [event.kind for event in failure_after_success]

    await engine.process(FRAME)
    consecutive_failure = await settle_smart_turn(engine)
    assert [event.kind for event in consecutive_failure] == ["smart_turn_disabled"]


@pytest.mark.asyncio
async def test_failed_smart_turn_holds_640ms_default_pause_and_rearms_next_turn() -> None:
    speech_frames = 10
    candidate_silence_frames = 7
    mid_answer_pause_frames = 20
    resumed_speech_frames = 4
    final_silence_frames = 30
    smart_turn = ScriptedSmartTurn(
        [RuntimeError("first failure"), RuntimeError("second failure"), 0.95]
    )
    probabilities = (
        [0.9] * speech_frames
        + [0.0] * mid_answer_pause_frames
        + [0.9] * resumed_speech_frames
        + [0.0] * final_silence_frames
        + [0.9] * speech_frames
        + [0.0] * candidate_silence_frames
    )
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )
    assert int(mid_answer_pause_frames * FRAME_MS) == 640

    await engine.process(FRAME * (speech_frames + candidate_silence_frames))
    await settle_smart_turn(engine)
    await engine.process(FRAME)
    disabled = await settle_smart_turn(engine)
    assert [event.kind for event in disabled] == ["smart_turn_disabled"]

    remaining_pause = mid_answer_pause_frames - candidate_silence_frames - 1
    internal_pause = await engine.process(FRAME * remaining_pause)
    assert "speech_end" not in [event.kind for event in internal_pause.events]
    assert engine.state == "active"

    resumed = await engine.process(FRAME * resumed_speech_frames)
    assert "speech_end" not in [event.kind for event in resumed.events]
    assert "speech_start" not in [event.kind for event in resumed.events]

    completed = await engine.process(FRAME * final_silence_frames)
    speech_ends = [event for event in completed.events if event.kind == "speech_end"]
    assert len(speech_ends) == 1
    assert speech_ends[0].payload["reason"] == "silence_timeout"
    assert speech_ends[0].payload["silence_ms"] == 960
    assert speech_ends[0].payload["target_silence_ms"] == 960
    assert engine.state == "idle"

    await engine.process(FRAME * (speech_frames + candidate_silence_frames))
    rearmed = await poll_until_event(engine, "smart_turn_decision")
    decision = next(event for event in rearmed if event.kind == "smart_turn_decision")
    assert decision.payload["complete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply_class", "target_silence_ms"),
    [("closed", 960), ("open", 1216)],
)
async def test_failed_smart_turn_preserves_explicit_reply_class_silence(
    reply_class: str,
    target_silence_ms: int,
) -> None:
    speech_frames = 10
    candidate_silence_frames = 7
    second_attempt_frame = 1
    target_silence_frames = int(target_silence_ms / FRAME_MS)
    smart_turn = ScriptedSmartTurn([RuntimeError("first failure"), RuntimeError("second failure")])
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad([0.9] * speech_frames + [0.0] * target_silence_frames),
        smart_turn.predict,
        is_assistant_speaking=lambda: False,
    )
    engine.set_reply_class(reply_class)

    await engine.process(FRAME * (speech_frames + candidate_silence_frames))
    await settle_smart_turn(engine)
    await engine.process(FRAME * second_attempt_frame)
    await settle_smart_turn(engine)

    remaining_silence_frames = (
        target_silence_frames - candidate_silence_frames - second_attempt_frame
    )
    completed = await engine.process(FRAME * remaining_silence_frames)

    end = next(event for event in completed.events if event.kind == "speech_end")
    assert end.payload["silence_ms"] == target_silence_ms
    assert end.payload["target_silence_ms"] == target_silence_ms


@pytest.mark.asyncio
async def test_external_policy_can_force_a_provider_neutral_interruption() -> None:
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad([0.9] * 20),
        is_assistant_speaking=lambda: False,
    )
    await engine.process(FRAME * 12)
    assert engine.state == "active"
    assert engine.active_speech_ms >= 384

    result = engine.force_interruption(
        ForcedInterruption(
            reason="patience_budget",
            context={"question_id": "question-7", "budget_ms": 10_000},
        )
    )

    assert [event.kind for event in result.events] == ["speech_end"]
    event = result.events[0]
    assert event.payload["reason"] == "forced_interruption"
    assert event.payload["forced_interruption"] == {
        "reason": "patience_budget",
        "context": {"question_id": "question-7", "budget_ms": 10_000},
    }
    assert event.payload["utterance_ms"] >= 384
    assert engine.state == "draining"
    assert engine.force_interruption(ForcedInterruption(reason="duplicate")).items == []


@pytest.mark.asyncio
async def test_forced_interruption_suppresses_continuing_ramble_until_real_silence() -> None:
    initial_speech = 12
    ramble_tail = 20
    release_silence = 30
    next_answer = 4
    probabilities = (
        [0.9] * initial_speech + [0.9] * ramble_tail + [0.0] * release_silence + [0.9] * next_answer
    )
    engine = LocalTurnEngine(
        TurnTakingConfig(),
        ScriptedVad(probabilities),
        is_assistant_speaking=lambda: False,
    )
    await engine.process(FRAME * initial_speech)
    engine.force_interruption(ForcedInterruption(reason="patience_budget"))

    suppressed = await engine.process(FRAME * (ramble_tail + release_silence - 1))

    assert suppressed.audio_to_send == []
    assert "speech_start" not in [event.kind for event in suppressed.events]
    assert engine.state == "draining"

    released = await engine.process(FRAME)
    assert [event.kind for event in released.events] == ["forced_interruption_tail_end"]
    assert released.events[0].payload["suppressed_tail_ms"] >= ramble_tail * 32
    assert engine.state == "idle"

    rearmed = await engine.process(FRAME * next_answer)
    assert [event.kind for event in rearmed.events] == ["speech_start"]


def test_silero_streams_share_session_but_not_recurrent_state() -> None:
    class RecordingModel:
        def __init__(self) -> None:
            self.states: list[np.ndarray] = []

        def run(
            self,
            audio_with_context: np.ndarray,
            state: np.ndarray,
        ) -> tuple[float, np.ndarray]:
            assert audio_with_context.shape == (1, FRAME_SAMPLES + 64)
            self.states.append(state.copy())
            return 0.75, state + 1

    model = RecordingModel()
    stream_a = SileroStream(model)
    stream_b = SileroStream(model)

    assert stream_a.probability(FRAME) == 0.75
    assert stream_a.probability(FRAME) == 0.75
    assert stream_b.probability(FRAME) == 0.75

    assert np.all(model.states[0] == 0)
    assert np.all(model.states[1] == 1)
    assert np.all(model.states[2] == 0)


def test_smart_turn_builds_the_pinned_models_expected_log_mel_shape() -> None:
    class RecordingSession:
        def __init__(self) -> None:
            self.features: np.ndarray | None = None

        def run(self, output_names: object, inputs: dict[str, np.ndarray]) -> list[np.ndarray]:
            assert output_names is None
            self.features = inputs["input_features"]
            return [np.array([[0.81]], dtype=np.float32)]

    session = RecordingSession()
    model = SmartTurnModel.__new__(SmartTurnModel)
    model._session = session

    probability, inference_ms = model.predict(FRAME * 20)

    assert probability == pytest.approx(0.81)
    assert inference_ms >= 0
    assert session.features is not None
    assert session.features.shape == (1, 80, 800)
    assert session.features.dtype == np.float32
    assert np.isfinite(session.features).all()


def test_model_files_are_revision_and_checksum_pinned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "/76e3dc408eb2a5c655c34e230d2d5459b4439daa/" in SILERO_MODEL.url
    assert SILERO_MODEL.sha256 == "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3"
    monkeypatch.setenv("TURN_TAKING_MODEL_DIR", str(tmp_path))
    (tmp_path / SILERO_MODEL.filename).write_bytes(b"\x00" * SILERO_MODEL.size_bytes)

    with pytest.raises(ModelIntegrityError, match="SHA-256"):
        ensure_model_files(include_smart_turn=False, allow_download=False)
