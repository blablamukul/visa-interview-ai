"""Programmatic spectral verification for the glass-window audio treatment."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class SpectralProfile:
    in_band_energy: float
    out_of_band_energy: float

    @property
    def out_to_in_ratio(self) -> float:
        return self.out_of_band_energy / max(self.in_band_energy, 1e-12)


def spectral_profile(
    pcm16: bytes,
    *,
    sample_rate_hz: int,
    low_hz: float = 300.0,
    high_hz: float = 3_400.0,
    stop_low_hz: float | None = None,
    stop_high_hz: float | None = None,
) -> SpectralProfile:
    stop_low_hz = low_hz if stop_low_hz is None else stop_low_hz
    stop_high_hz = high_hz if stop_high_hz is None else stop_high_hz
    if not 0 <= stop_low_hz <= low_hz < high_hz <= stop_high_hz <= sample_rate_hz / 2:
        raise ValueError("Spectral passband and stopband edges are invalid")
    samples = np.frombuffer(pcm16, dtype="<i2").astype(np.float64)
    if samples.size < 256:
        raise ValueError("At least 256 PCM samples are required for spectral verification")
    samples -= float(np.mean(samples))
    window_size = min(4096, 2 ** math.floor(math.log2(samples.size)))
    hop = max(window_size // 2, 1)
    window = np.hanning(window_size)
    aggregate = np.zeros(window_size // 2 + 1, dtype=np.float64)
    segments = 0
    for start in range(0, samples.size - window_size + 1, hop):
        spectrum = np.fft.rfft(samples[start : start + window_size] * window)
        aggregate += np.square(np.abs(spectrum))
        segments += 1
    if segments == 0:
        spectrum = np.fft.rfft(samples[:window_size] * window)
        aggregate += np.square(np.abs(spectrum))
        segments = 1
    aggregate /= segments
    frequencies = np.fft.rfftfreq(window_size, d=1 / sample_rate_hz)
    in_band = (frequencies >= low_hz) & (frequencies <= high_hz)
    out_of_band = (frequencies < stop_low_hz) | (frequencies > stop_high_hz)
    return SpectralProfile(
        in_band_energy=float(np.sum(aggregate[in_band])),
        out_of_band_energy=float(np.sum(aggregate[out_of_band])),
    )


def glass_attenuation_db(
    clean_pcm16: bytes,
    processed_pcm16: bytes,
    *,
    sample_rate_hz: int = 24_000,
    low_hz: float = 300.0,
    high_hz: float = 3_400.0,
    stop_low_hz: float | None = None,
    stop_high_hz: float | None = None,
) -> float:
    profile_args = {
        "sample_rate_hz": sample_rate_hz,
        "low_hz": low_hz,
        "high_hz": high_hz,
        "stop_low_hz": stop_low_hz,
        "stop_high_hz": stop_high_hz,
    }
    clean = spectral_profile(clean_pcm16, **profile_args)
    processed = spectral_profile(processed_pcm16, **profile_args)
    ratio = processed.out_to_in_ratio / max(clean.out_to_in_ratio, 1e-12)
    return 10 * math.log10(max(ratio, 1e-12))


def assert_glass_spectral_attenuation(
    clean_pcm16: bytes,
    processed_pcm16: bytes,
    *,
    sample_rate_hz: int = 24_000,
    minimum_attenuation_db: float = 10.0,
    low_hz: float = 300.0,
    high_hz: float = 3_400.0,
    stop_low_hz: float | None = None,
    stop_high_hz: float | None = None,
) -> float:
    attenuation_db = glass_attenuation_db(
        clean_pcm16,
        processed_pcm16,
        sample_rate_hz=sample_rate_hz,
        low_hz=low_hz,
        high_hz=high_hz,
        stop_low_hz=stop_low_hz,
        stop_high_hz=stop_high_hz,
    )
    if attenuation_db > -minimum_attenuation_db:
        raise AssertionError(
            "Glass DSP did not sufficiently attenuate out-of-band energy: "
            f"observed {attenuation_db:.2f}dB, required <= {-minimum_attenuation_db:.2f}dB"
        )
    return attenuation_db


def assert_production_glass_spectral_attenuation(
    clean_pcm16: bytes,
    *,
    sample_rate_hz: int = 24_000,
    minimum_attenuation_db: float = 10.0,
) -> float:
    """Verify the production glass DSP against the exact same live PCM source."""

    backend_root = Path(__file__).resolve().parents[2] / "backend"
    if not (backend_root / "backend" / "app" / "realtime" / "glass_dsp.py").is_file():
        raise RuntimeError("The production GlassWindowDsp module is not available to the harness")
    backend_path = str(backend_root)
    if backend_path not in sys.path:
        sys.path.insert(0, backend_path)

    from backend.app.audio_config import RealismLevel, audio_config_for_realism
    from backend.app.realtime.glass_dsp import GlassWindowDsp

    glass_config = audio_config_for_realism(RealismLevel.STANDARD).glass
    processed_pcm16 = GlassWindowDsp(glass_config, sample_rate=sample_rate_hz).process(clean_pcm16)
    transition_guard_ratio = 2 ** (1 / 3)
    return assert_glass_spectral_attenuation(
        clean_pcm16,
        processed_pcm16,
        sample_rate_hz=sample_rate_hz,
        minimum_attenuation_db=minimum_attenuation_db,
        low_hz=glass_config.highpass_hz,
        high_hz=glass_config.lowpass_hz,
        stop_low_hz=glass_config.highpass_hz / transition_guard_ratio,
        stop_high_hz=glass_config.lowpass_hz * transition_guard_ratio,
    )
