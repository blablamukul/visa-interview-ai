"""Process-wide loading and caching for consulate ambience assets."""

from __future__ import annotations

import audioop
import io
import math
import os
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

ASSET_RATE = 24_000
PCM_WIDTH = 2
BED_REFERENCE_DBFS = -30.0

EVENT_KIND_ASSETS = {
    "keyboard": "keyboard",
    "paper": "paper_shuffle",
    "passport": "passport_counter",
    "stamp": "stamp_thunk",
}
PROBE_TRANSITION_ASSET = "keyboard"
PRE_ROLL_WINDOW_CALL_ASSET = "window_call"

_MAX_VARIANTS = 9
_cache_lock = threading.Lock()
_bed_cache: dict[tuple[str, int], LevelledPcm] = {}
_event_cache: dict[tuple[str, int], tuple[LevelledPcm, ...]] = {}


def _default_assets_dir() -> Path:
    # Source checkout: <repo>/backend/backend/app/realtime/this_file.py.
    # Container contract: Docker copies root assets to /app/assets, which is
    # the same relative location from /app/backend/backend/app/realtime.
    return Path(__file__).resolve().parents[4] / "assets" / "ambience"


ASSETS_DIR = Path(os.environ.get("VISAVOICE_AMBIENCE_ASSETS_DIR", _default_assets_dir()))


@dataclass(frozen=True)
class LevelledPcm:
    pcm: bytes
    rms_dbfs: float
    peak_dbfs: float


def _measure(pcm: bytes) -> LevelledPcm:
    rms = audioop.rms(pcm, PCM_WIDTH)
    peak = audioop.max(pcm, PCM_WIDTH)
    return LevelledPcm(
        pcm=pcm,
        rms_dbfs=20.0 * math.log10(rms / 32_768.0) if rms else -120.0,
        peak_dbfs=20.0 * math.log10(peak / 32_768.0) if peak else -120.0,
    )


def _read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        if (
            source.getnchannels() != 1
            or source.getsampwidth() != PCM_WIDTH
            or source.getframerate() != ASSET_RATE
            or source.getcomptype() != "NONE"
        ):
            raise ValueError(f"{path.name}: expected {ASSET_RATE} Hz mono PCM16 WAV")
        return source.readframes(source.getnframes())


def _resample(pcm: bytes, sample_rate: int) -> bytes:
    if sample_rate == ASSET_RATE:
        return pcm
    converted, _ = audioop.ratecv(pcm, PCM_WIDTH, 1, ASSET_RATE, sample_rate, None)
    return converted


def load_bed(profile: str, sample_rate: int) -> LevelledPcm:
    key = (profile, sample_rate)
    with _cache_lock:
        cached = _bed_cache.get(key)
        if cached is not None:
            return cached

    measured = _measure(_resample(_read_wav(ASSETS_DIR / f"bed_{profile}.wav"), sample_rate))
    levelled = LevelledPcm(
        pcm=measured.pcm,
        rms_dbfs=BED_REFERENCE_DBFS,
        peak_dbfs=measured.peak_dbfs,
    )
    with _cache_lock:
        return _bed_cache.setdefault(key, levelled)


def load_event_variants(asset_name: str, sample_rate: int) -> tuple[LevelledPcm, ...]:
    key = (asset_name, sample_rate)
    with _cache_lock:
        cached = _event_cache.get(key)
        if cached is not None:
            return cached

    variants: list[LevelledPcm] = []
    for variant_number in range(1, _MAX_VARIANTS + 1):
        path = ASSETS_DIR / f"event_{asset_name}_{variant_number}.wav"
        if not path.exists():
            break
        variants.append(_measure(_resample(_read_wav(path), sample_rate)))

    result = tuple(variants)
    with _cache_lock:
        return _event_cache.setdefault(key, result)


def preload(sample_rates: tuple[int, ...] = (24_000,)) -> None:
    """Decode and cache every runtime asset before accepting sessions."""
    for path in sorted(ASSETS_DIR.glob("bed_*.wav")):
        profile = path.stem.removeprefix("bed_")
        for sample_rate in sample_rates:
            load_bed(profile, sample_rate)
    event_assets = {
        *EVENT_KIND_ASSETS.values(),
        PROBE_TRANSITION_ASSET,
        PRE_ROLL_WINDOW_CALL_ASSET,
    }
    for sample_rate in sample_rates:
        for asset_name in sorted(event_assets):
            load_event_variants(asset_name, sample_rate)


def preview_wav_bytes(asset_key: str, *, seconds: float = 12.0) -> bytes | None:
    """Return a short browser-playable WAV for future admin previews."""
    if asset_key == "consulate_hall":
        pcm = load_bed(asset_key, ASSET_RATE).pcm[: round(seconds * ASSET_RATE) * PCM_WIDTH]
    else:
        asset_name = EVENT_KIND_ASSETS.get(asset_key, asset_key)
        variants = load_event_variants(asset_name, ASSET_RATE)
        if not variants:
            return None
        pcm = variants[0].pcm

    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(PCM_WIDTH)
        wav_file.setframerate(ASSET_RATE)
        wav_file.writeframes(pcm)
    return output.getvalue()


def clear_cache() -> None:
    """Clear process caches; intended for tests and controlled reloads."""
    with _cache_lock:
        _bed_cache.clear()
        _event_cache.clear()
