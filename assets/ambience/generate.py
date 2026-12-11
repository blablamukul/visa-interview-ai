"""Generate the committed VisaVoice consulate ambience library.

The runtime does not execute this file. It exists so the checked-in 24 kHz
mono PCM16 WAVs are reproducible. On macOS the PA voice is produced with the
system ``say`` voice, converted with ffmpeg, then deliberately band-limited
and softened so it reads as a distant counter announcement rather than clean
TTS.
"""

from __future__ import annotations

import argparse
import array
import math
import random
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

SAMPLE_RATE = 24_000
PCM_LIMIT = 32_767
OUT_DIR = Path(__file__).resolve().parent
RNG_SEED = 0xC05A17E


def _clip(value: float) -> int:
    return max(-32_768, min(PCM_LIMIT, round(value)))


def _write_wav(path: Path, samples: list[float] | array.array[int]) -> None:
    pcm = array.array("h", (_clip(sample) for sample in samples))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm.tobytes())


def _read_wav(path: Path) -> list[float]:
    with wave.open(str(path), "rb") as source:
        if (
            source.getnchannels() != 1
            or source.getsampwidth() != 2
            or source.getframerate() != SAMPLE_RATE
        ):
            raise ValueError(f"{path.name} must be mono PCM16 at {SAMPLE_RATE} Hz")
        pcm = array.array("h")
        pcm.frombytes(source.readframes(source.getnframes()))
    return [float(sample) for sample in pcm]


def _normalize_peak(samples: list[float], peak_dbfs: float) -> list[float]:
    peak = max((abs(sample) for sample in samples), default=0.0)
    if peak == 0.0:
        return samples
    target = PCM_LIMIT * math.pow(10.0, peak_dbfs / 20.0)
    gain = target / peak
    return [sample * gain for sample in samples]


def _normalize_rms(samples: list[float], rms_dbfs: float) -> list[float]:
    if not samples:
        return samples
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    if rms == 0.0:
        return samples
    target = PCM_LIMIT * math.pow(10.0, rms_dbfs / 20.0)
    gain = target / rms
    return [sample * gain for sample in samples]


def _mix(
    destination: list[float], source: list[float], offset_seconds: float, gain_db: float
) -> None:
    offset = round(offset_seconds * SAMPLE_RATE)
    gain = math.pow(10.0, gain_db / 20.0)
    for index, sample in enumerate(source):
        target = offset + index
        if target >= len(destination):
            break
        destination[target] += sample * gain


def _one_pole_bandpass(samples: list[float], low_hz: float, high_hz: float) -> list[float]:
    low_alpha = math.exp(-2.0 * math.pi * low_hz / SAMPLE_RATE)
    high_alpha = math.exp(-2.0 * math.pi * high_hz / SAMPLE_RATE)
    low_state = 0.0
    high_state = 0.0
    result: list[float] = []
    for sample in samples:
        low_state = (1.0 - low_alpha) * sample + low_alpha * low_state
        high_state = (1.0 - high_alpha) * sample + high_alpha * high_state
        result.append(high_state - low_state)
    return result


def _fade_edges(samples: list[float], seconds: float = 0.04) -> list[float]:
    result = samples[:]
    count = min(len(result) // 2, round(seconds * SAMPLE_RATE))
    for index in range(count):
        gain = math.sin((index + 1) / count * math.pi / 2.0) ** 2
        result[index] *= gain
        result[-index - 1] *= gain
    return result


def _pa_chime() -> list[float]:
    duration = 0.72
    samples: list[float] = []
    for index in range(round(duration * SAMPLE_RATE)):
        time = index / SAMPLE_RATE
        first = math.sin(2.0 * math.pi * 784.0 * time) * math.exp(-8.0 * time)
        second_time = max(0.0, time - 0.24)
        second = (
            math.sin(2.0 * math.pi * 988.0 * second_time) * math.exp(-8.0 * second_time)
            if time >= 0.24
            else 0.0
        )
        samples.append((first + second) * 7_500.0)
    return samples


def _build_window_call() -> list[float]:
    if shutil.which("say") is None or shutil.which("ffmpeg") is None:
        raise RuntimeError("regenerating the spoken PA call requires macOS say and ffmpeg")

    with tempfile.TemporaryDirectory() as directory:
        aiff = Path(directory) / "window-call.aiff"
        wav = Path(directory) / "window-call.wav"
        subprocess.run(
            [
                "say",
                "-r",
                "172",
                "-o",
                str(aiff),
                "Token A one seven four. Please proceed to window seven.",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(aiff),
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                str(wav),
            ],
            check=True,
        )
        voice = _read_wav(wav)

    voice = _one_pole_bandpass(voice, 330.0, 2_700.0)
    # A short, quiet reflection turns clean TTS into a distant ceiling PA.
    reflected = voice[:]
    delay = round(0.055 * SAMPLE_RATE)
    for index in range(delay, len(reflected)):
        reflected[index] += voice[index - delay] * 0.16
    call = _pa_chime() + [0.0] * round(0.22 * SAMPLE_RATE) + reflected
    return _normalize_peak(_fade_edges(call), -9.0)


def _build_hall_bed(window_call: list[float]) -> list[float]:
    rng = random.Random(RNG_SEED)
    seconds = 36.0
    count = round(seconds * SAMPLE_RATE)
    noise = [rng.uniform(-1.0, 1.0) for _ in range(count)]

    # Broad crowd murmur, kept low enough that it never competes with speech.
    murmur = _one_pole_bandpass(noise, 180.0, 2_200.0)
    hall: list[float] = [0.0] * count
    slow = 0.0
    hvac = 0.0
    for index, sample in enumerate(noise):
        slow = 0.9996 * slow + 0.0004 * sample
        hvac = 0.997 * hvac + 0.003 * sample
        wave = math.sin(2.0 * math.pi * 0.071 * index / SAMPLE_RATE)
        activity = 0.58 + 0.18 * wave + 0.12 * slow
        hall[index] = murmur[index] * 2_600.0 * activity + hvac * 900.0

    # Distant counter exchanges: voiced but intentionally unintelligible.
    for start, duration, pitch in ((4.8, 1.7, 122.0), (11.6, 2.2, 147.0), (28.3, 1.5, 108.0)):
        burst: list[float] = []
        for index in range(round(duration * SAMPLE_RATE)):
            time = index / SAMPLE_RATE
            envelope = math.sin(math.pi * min(1.0, time / 0.18))
            envelope *= math.sin(math.pi * min(1.0, (duration - time) / 0.22))
            syllable = 0.55 + 0.45 * math.sin(2.0 * math.pi * 3.4 * time) ** 2
            voiced = (
                math.sin(2.0 * math.pi * pitch * time)
                + 0.42 * math.sin(2.0 * math.pi * pitch * 2.0 * time)
                + 0.18 * math.sin(2.0 * math.pi * pitch * 3.0 * time)
            )
            burst.append(voiced * envelope * syllable * 1_250.0)
        _mix(hall, _one_pole_bandpass(burst, 300.0, 2_500.0), start, -8.0)

    # One distant token/window announcement in the long loop makes the room
    # specific without turning it into a themed sound effect.
    _mix(hall, window_call, 19.2, -22.0)

    # Crossfade the tail into the head so the runtime can loop continuously.
    fade = round(0.75 * SAMPLE_RATE)
    for index in range(fade):
        phase = index / fade
        out_gain = math.cos(phase * math.pi / 2.0)
        in_gain = math.sin(phase * math.pi / 2.0)
        hall[-fade + index] = hall[-fade + index] * out_gain + hall[index] * in_gain
    hall = hall[fade:]
    return _normalize_rms(hall, -30.0)


def _keyboard_variant(seed: int) -> list[float]:
    rng = random.Random(seed)
    duration = rng.uniform(0.72, 1.18)
    samples = [0.0] * round(duration * SAMPLE_RATE)
    cursor = 0.04
    while cursor < duration - 0.04:
        cursor += rng.uniform(0.045, 0.12)
        start = round(cursor * SAMPLE_RATE)
        key_duration = round(rng.uniform(0.008, 0.018) * SAMPLE_RATE)
        for index in range(key_duration):
            decay = math.exp(-12.0 * index / max(1, key_duration))
            tone = rng.uniform(-1.0, 1.0) + 0.35 * math.sin(
                2.0 * math.pi * 1_900 * index / SAMPLE_RATE
            )
            if start + index < len(samples):
                samples[start + index] += tone * decay * 9_000.0
    return _normalize_peak(_fade_edges(samples), -6.0)


def _paper_variant(seed: int) -> list[float]:
    rng = random.Random(seed)
    duration = rng.uniform(0.62, 0.98)
    count = round(duration * SAMPLE_RATE)
    raw: list[float] = []
    for index in range(count):
        time = index / SAMPLE_RATE
        envelope = math.sin(math.pi * time / duration) ** 1.8
        flutter = 0.55 + 0.45 * math.sin(2.0 * math.pi * 8.5 * time + 0.7) ** 2
        raw.append(rng.uniform(-1.0, 1.0) * envelope * flutter * 14_000.0)
    return _normalize_peak(_one_pole_bandpass(raw, 520.0, 7_200.0), -6.0)


def _passport_variant(seed: int) -> list[float]:
    rng = random.Random(seed)
    duration = 0.54
    samples = [0.0] * round(duration * SAMPLE_RATE)
    impact = round(rng.uniform(0.12, 0.18) * SAMPLE_RATE)
    for index in range(len(samples)):
        delta = index - impact
        if delta >= 0:
            time = delta / SAMPLE_RATE
            samples[index] += (
                math.sin(2.0 * math.pi * 145.0 * time) * math.exp(-18.0 * time) * 16_000.0
            )
            samples[index] += rng.uniform(-1.0, 1.0) * math.exp(-32.0 * time) * 7_000.0
        scrape_start = impact + round(0.07 * SAMPLE_RATE)
        if scrape_start <= index < scrape_start + round(0.19 * SAMPLE_RATE):
            scrape_time = (index - scrape_start) / SAMPLE_RATE
            samples[index] += (
                rng.uniform(-1.0, 1.0) * math.sin(math.pi * scrape_time / 0.19) * 2_500.0
            )
    return _normalize_peak(_fade_edges(samples), -6.0)


def _stamp_variant(seed: int) -> list[float]:
    rng = random.Random(seed)
    duration = 0.42
    samples = [0.0] * round(duration * SAMPLE_RATE)
    impact = round(rng.uniform(0.11, 0.15) * SAMPLE_RATE)
    for index in range(impact, len(samples)):
        time = (index - impact) / SAMPLE_RATE
        wood = math.sin(2.0 * math.pi * 92.0 * time) * math.exp(-24.0 * time)
        click = rng.uniform(-1.0, 1.0) * math.exp(-58.0 * time)
        samples[index] = wood * 19_000.0 + click * 10_000.0
    return _normalize_peak(_fade_edges(samples), -5.5)


def generate() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    window_call = _build_window_call()
    assets = {
        "bed_consulate_hall.wav": _build_hall_bed(window_call),
        "event_window_call_1.wav": window_call,
        "event_keyboard_1.wav": _keyboard_variant(RNG_SEED + 1),
        "event_keyboard_2.wav": _keyboard_variant(RNG_SEED + 2),
        "event_paper_shuffle_1.wav": _paper_variant(RNG_SEED + 3),
        "event_paper_shuffle_2.wav": _paper_variant(RNG_SEED + 4),
        "event_passport_counter_1.wav": _passport_variant(RNG_SEED + 5),
        "event_passport_counter_2.wav": _passport_variant(RNG_SEED + 6),
        "event_stamp_thunk_1.wav": _stamp_variant(RNG_SEED + 7),
        "event_stamp_thunk_2.wav": _stamp_variant(RNG_SEED + 8),
    }
    for name, samples in assets.items():
        _write_wav(OUT_DIR / name, samples)
        print(f"wrote {name}: {len(samples) / SAMPLE_RATE:.2f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.parse_args()
    generate()
