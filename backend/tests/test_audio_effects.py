from __future__ import annotations

import array
import math
import random
import time
from dataclasses import replace

from backend.app.audio_config import RealismLevel, audio_config_for_realism
from backend.app.realtime.audio_effects import AmbienceEngine, OfficerAudioPipeline

SAMPLE_RATE = 24_000
FRAME_SAMPLES = 480


def _rms(pcm: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(pcm)
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


def _peak(pcm: bytes) -> int:
    samples = array.array("h")
    samples.frombytes(pcm)
    return max(abs(sample) for sample in samples)


def _subtract(left: bytes, right: bytes) -> bytes:
    left_samples = array.array("h")
    right_samples = array.array("h")
    left_samples.frombytes(left)
    right_samples.frombytes(right)
    return array.array(
        "h",
        (
            max(-32_768, min(32_767, left_value - right_value))
            for left_value, right_value in zip(left_samples, right_samples, strict=True)
        ),
    ).tobytes()


def test_standard_ambience_mixes_the_same_continuous_bed_through_speech_and_silence() -> None:
    config = audio_config_for_realism(RealismLevel.STANDARD).ambience
    engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(7))

    speech_mix = engine.mix_into_speech(b"\x00\x00" * FRAME_SAMPLES)
    silence_mix = engine.silence_frame(FRAME_SAMPLES)

    assert len(speech_mix) == FRAME_SAMPLES * 2
    assert len(silence_mix) == FRAME_SAMPLES * 2
    assert speech_mix != b"\x00\x00" * FRAME_SAMPLES
    assert silence_mix != b"\x00\x00" * FRAME_SAMPLES
    assert speech_mix != silence_mix


def test_ambience_ducks_gradually_under_officer_speech_then_recovers() -> None:
    config = audio_config_for_realism(RealismLevel.STANDARD).ambience
    room_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(11))
    duck_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(11))
    zeros = b"\x00\x00" * FRAME_SAMPLES

    for _ in range(120):
        room_engine.silence_frame(FRAME_SAMPLES)
        duck_engine.silence_frame(FRAME_SAMPLES)

    first_room = room_engine.silence_frame(FRAME_SAMPLES)
    first_speech = duck_engine.mix_into_speech(zeros)
    for _ in range(80):
        quiet_room = room_engine.silence_frame(FRAME_SAMPLES)
        ducked_speech = duck_engine.mix_into_speech(zeros)

    assert _rms(first_speech) / _rms(first_room) > 0.9
    assert _rms(ducked_speech) < _rms(quiet_room) * 0.72

    for _ in range(160):
        quiet_room = room_engine.silence_frame(FRAME_SAMPLES)
        recovered_room = duck_engine.silence_frame(FRAME_SAMPLES)
    assert _rms(recovered_room) / _rms(quiet_room) > 0.9


def test_pre_roll_is_five_seconds_of_hall_with_a_muffled_window_call() -> None:
    config = audio_config_for_realism(RealismLevel.STANDARD).ambience
    pre_roll_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(17))
    bed_only_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(17))

    pre_roll = pre_roll_engine.render_pre_roll()
    bed_only = bed_only_engine.silence_frame(5 * SAMPLE_RATE)

    assert len(pre_roll) == 5 * SAMPLE_RATE * 2
    assert pre_roll[: round(0.1 * SAMPLE_RATE) * 2] == bed_only[: round(0.1 * SAMPLE_RATE) * 2]
    assert _peak(_subtract(pre_roll, bed_only)) > 700


def test_full_consulate_can_trigger_a_subtle_stamp_one_shot() -> None:
    config = audio_config_for_realism(RealismLevel.FULL_CONSULATE).ambience
    event_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(23))
    bed_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(23))

    assert event_engine.trigger_one_shot("stamp") is True
    event_audio = b"".join(event_engine.silence_frame(FRAME_SAMPLES) for _ in range(30))
    bed_audio = b"".join(bed_engine.silence_frame(FRAME_SAMPLES) for _ in range(30))

    assert _peak(_subtract(event_audio, bed_audio)) > 500


def test_scheduled_one_shots_wait_for_their_gap_and_start_only_in_silence() -> None:
    config = audio_config_for_realism(RealismLevel.FULL_CONSULATE).ambience
    lively = replace(config, events=replace(config.events, frequency="lively"))
    bed_only = replace(config, events=replace(config.events, enabled=False))
    event_engine = AmbienceEngine(lively, sample_rate=SAMPLE_RATE, rng=random.Random(29))
    bed_engine = AmbienceEngine(bed_only, sample_rate=SAMPLE_RATE, rng=random.Random(29))

    early_event_audio = b"".join(event_engine.silence_frame(FRAME_SAMPLES) for _ in range(250))
    early_bed_audio = b"".join(bed_engine.silence_frame(FRAME_SAMPLES) for _ in range(250))
    assert _peak(_subtract(early_event_audio, early_bed_audio)) == 0

    late_event_audio = b"".join(event_engine.silence_frame(FRAME_SAMPLES) for _ in range(1_250))
    late_bed_audio = b"".join(bed_engine.silence_frame(FRAME_SAMPLES) for _ in range(1_250))
    assert _peak(_subtract(late_event_audio, late_bed_audio)) > 300


def test_probe_transition_triggers_a_composed_keyboard_sequence() -> None:
    config = audio_config_for_realism(RealismLevel.FULL_CONSULATE).ambience
    typing_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(31))
    bed_engine = AmbienceEngine(config, sample_rate=SAMPLE_RATE, rng=random.Random(31))

    assert typing_engine.trigger_probe_transition_typing() is True
    typing_audio = b"".join(typing_engine.silence_frame(FRAME_SAMPLES) for _ in range(150))
    bed_audio = b"".join(bed_engine.silence_frame(FRAME_SAMPLES) for _ in range(150))

    assert _peak(_subtract(typing_audio, bed_audio)) > 400


def test_clean_officer_audio_pipeline_is_an_exact_passthrough() -> None:
    pipeline = OfficerAudioPipeline(
        audio_config_for_realism(RealismLevel.CLEAN),
        sample_rate=SAMPLE_RATE,
    )
    pcm = bytes(range(256)) * 4

    assert pipeline.process_speech(pcm) == pcm
    assert pipeline.silence_frame(FRAME_SAMPLES) is None
    assert pipeline.render_pre_roll() is None


def test_glass_and_ambience_hot_path_adds_less_than_ten_milliseconds() -> None:
    pipeline = OfficerAudioPipeline(
        audio_config_for_realism(RealismLevel.STANDARD),
        sample_rate=SAMPLE_RATE,
        rng=random.Random(37),
    )
    pcm = (b"\x10\x00\xf0\xff") * (FRAME_SAMPLES // 2)
    for _ in range(20):
        pipeline.process_speech(pcm)

    elapsed_ms: list[float] = []
    for _ in range(100):
        started = time.perf_counter_ns()
        pipeline.process_speech(pcm)
        elapsed_ms.append((time.perf_counter_ns() - started) / 1_000_000.0)

    p95_ms = sorted(elapsed_ms)[94]
    assert p95_ms < 10.0, f"glass DSP + ambience p95 was {p95_ms:.2f} ms"


def test_officer_pipeline_accepts_one_sample_provider_startup_chunk() -> None:
    pipeline = OfficerAudioPipeline(
        audio_config_for_realism(RealismLevel.STANDARD),
        sample_rate=SAMPLE_RATE,
        rng=random.Random(41),
    )
    pipeline.render_pre_roll()

    startup = pipeline.process_speech(b"\x00\x00")
    normal = pipeline.process_speech(b"\x10\x00\xf0\xff" * 1_320)

    assert len(startup) == 2
    assert len(normal) == 5_280
