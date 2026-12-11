"""Streaming officer-audio treatment for the consulate window speaker.

The processor is deliberately dependency-free so it can stay on the realtime
hot path. One instance belongs to one interview session because filter and
slap-back state must continue across provider audio chunks.
"""

from __future__ import annotations

import array
import math
from dataclasses import dataclass

from backend.app.audio_config import GlassDspConfig


@dataclass
class _Biquad:
    b0: float
    b1: float
    b2: float
    a1: float
    a2: float
    x1: float = 0.0
    x2: float = 0.0
    y1: float = 0.0
    y2: float = 0.0

    def process(self, sample: float) -> float:
        output = (
            self.b0 * sample
            + self.b1 * self.x1
            + self.b2 * self.x2
            - self.a1 * self.y1
            - self.a2 * self.y2
        )
        self.x2, self.x1 = self.x1, sample
        self.y2, self.y1 = self.y1, output
        return output


def _butterworth_section(
    filter_type: str,
    cutoff_hz: float,
    sample_rate: int,
    quality: float,
) -> _Biquad:
    omega = 2.0 * math.pi * cutoff_hz / sample_rate
    cosine = math.cos(omega)
    alpha = math.sin(omega) / (2.0 * quality)

    if filter_type == "highpass":
        b0 = (1.0 + cosine) / 2.0
        b1 = -(1.0 + cosine)
        b2 = b0
    elif filter_type == "lowpass":
        b0 = (1.0 - cosine) / 2.0
        b1 = 1.0 - cosine
        b2 = b0
    else:  # pragma: no cover - construction is internal and constant
        raise ValueError(f"unsupported biquad type: {filter_type}")

    a0 = 1.0 + alpha
    return _Biquad(
        b0=b0 / a0,
        b1=b1 / a0,
        b2=b2 / a0,
        a1=(-2.0 * cosine) / a0,
        a2=(1.0 - alpha) / a0,
    )


class GlassWindowDsp:
    """Apply band limiting, gentle saturation/compression, and slap-back."""

    _BUTTERWORTH_Q = (0.541196100146197, 1.306562964876377)

    def __init__(self, config: GlassDspConfig, *, sample_rate: int = 24_000):
        if sample_rate <= 0:
            raise ValueError("sample_rate must be positive")
        nyquist = sample_rate / 2.0
        if not 0.0 < config.highpass_hz < config.lowpass_hz < nyquist:
            raise ValueError("glass DSP cutoffs must be ordered below Nyquist")

        self._config = config
        self._filters = [
            *(
                _butterworth_section("highpass", config.highpass_hz, sample_rate, quality)
                for quality in self._BUTTERWORTH_Q
            ),
            *(
                _butterworth_section("lowpass", config.lowpass_hz, sample_rate, quality)
                for quality in self._BUTTERWORTH_Q
            ),
        ]
        self._drive = max(0.01, config.saturation_drive)
        self._saturation_normalizer = math.tanh(self._drive)
        self._output_gain = math.pow(10.0, config.output_gain_db / 20.0)
        self._slapback_gain = math.pow(10.0, config.slapback_gain_db / 20.0)
        delay_samples = max(1, round(sample_rate * config.slapback_delay_ms / 1_000.0))
        self._delay_line = [0.0] * delay_samples
        self._delay_position = 0

    def process(self, pcm16_mono: bytes) -> bytes:
        """Process one little-endian mono PCM16 chunk, preserving its length."""
        if not self._config.enabled or len(pcm16_mono) < 2:
            return pcm16_mono

        even_length = len(pcm16_mono) - (len(pcm16_mono) % 2)
        source = array.array("h")
        source.frombytes(pcm16_mono[:even_length])
        output = array.array("h")

        threshold = min(0.99, max(0.01, self._config.compression_threshold))
        ratio = max(1.0, self._config.compression_ratio)
        for integer_sample in source:
            sample = integer_sample / 32_768.0
            for biquad in self._filters:
                sample = biquad.process(sample)

            saturated = math.tanh(self._drive * sample) / self._saturation_normalizer
            sample = (0.65 * sample) + (0.35 * saturated)
            magnitude = abs(sample)
            if magnitude > threshold:
                magnitude = threshold + (magnitude - threshold) / ratio
                sample = math.copysign(magnitude, sample)

            delayed = self._delay_line[self._delay_position]
            self._delay_line[self._delay_position] = sample
            self._delay_position = (self._delay_position + 1) % len(self._delay_line)
            sample = (sample + delayed * self._slapback_gain) * self._output_gain
            output.append(max(-32_768, min(32_767, round(sample * 32_767.0))))

        return output.tobytes() + pcm16_mono[even_length:]
