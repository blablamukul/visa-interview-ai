from __future__ import annotations

import array
import math

from backend.app.audio_config import GlassDspConfig
from backend.app.realtime.glass_dsp import GlassWindowDsp

SAMPLE_RATE = 24_000


def _tone(frequency_hz: float, *, seconds: float = 1.0, amplitude: float = 0.12) -> bytes:
    samples = array.array(
        "h",
        (
            int(32_767 * amplitude * math.sin(2.0 * math.pi * frequency_hz * i / SAMPLE_RATE))
            for i in range(int(SAMPLE_RATE * seconds))
        ),
    )
    return samples.tobytes()


def _rms(pcm: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(pcm)
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


def _settled_gain(frequency_hz: float) -> float:
    source = _tone(frequency_hz)
    processed = GlassWindowDsp(GlassDspConfig(), sample_rate=SAMPLE_RATE).process(source)
    settled_offset = SAMPLE_RATE * 2 // 2
    return _rms(processed[settled_offset:]) / _rms(source[settled_offset:])


def test_glass_dsp_attenuates_energy_outside_the_window_speaker_band() -> None:
    passband_gain = _settled_gain(1_000.0)

    assert passband_gain > 0.7
    assert _settled_gain(100.0) < passband_gain * 0.15
    assert _settled_gain(6_000.0) < passband_gain * 0.25
