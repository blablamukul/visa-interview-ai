"""PCM/WAV helpers shared by the voice harness and its assertions."""

from __future__ import annotations

import hashlib
import json
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PcmFixture:
    path: Path
    pcm: bytes
    sample_rate_hz: int
    channels: int
    sample_width_bytes: int

    @property
    def duration_ms(self) -> int:
        bytes_per_second = self.sample_rate_hz * self.channels * self.sample_width_bytes
        return round(len(self.pcm) * 1000 / bytes_per_second)

    def frames(self, frame_ms: int = 20) -> tuple[bytes, ...]:
        if frame_ms <= 0:
            raise ValueError("frame_ms must be positive")
        frame_bytes = round(
            self.sample_rate_hz * self.channels * self.sample_width_bytes * frame_ms / 1000
        )
        frame_bytes -= frame_bytes % self.sample_width_bytes
        if frame_bytes <= 0:
            raise ValueError("frame_ms is too small for the fixture sample rate")
        return tuple(
            self.pcm[offset : offset + frame_bytes]
            for offset in range(0, len(self.pcm), frame_bytes)
        )


def load_pcm16_wav(
    path: str | Path,
    *,
    expected_sample_rate_hz: int | None = 16_000,
) -> PcmFixture:
    resolved = Path(path).resolve()
    with wave.open(str(resolved), "rb") as wav:
        channels = wav.getnchannels()
        sample_width_bytes = wav.getsampwidth()
        sample_rate_hz = wav.getframerate()
        compression = wav.getcomptype()
        pcm = wav.readframes(wav.getnframes())
    if channels != 1:
        raise ValueError(f"Voice fixture must be mono: {resolved}")
    if sample_width_bytes != 2:
        raise ValueError(f"Voice fixture must be PCM16: {resolved}")
    if compression != "NONE":
        raise ValueError(f"Voice fixture must be uncompressed PCM: {resolved}")
    if expected_sample_rate_hz is not None and sample_rate_hz != expected_sample_rate_hz:
        raise ValueError(
            f"Voice fixture must be {expected_sample_rate_hz} Hz, got {sample_rate_hz}: {resolved}"
        )
    return PcmFixture(
        path=resolved,
        pcm=pcm,
        sample_rate_hz=sample_rate_hz,
        channels=channels,
        sample_width_bytes=sample_width_bytes,
    )


def write_pcm16_wav(path: str | Path, pcm: bytes, *, sample_rate_hz: int) -> Path:
    destination = Path(path).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(destination), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate_hz)
        wav.writeframes(pcm)
    return destination


def validate_fixture_library(path: str | Path) -> dict[str, PcmFixture]:
    """Validate the committed fixture manifest and return its decoded WAVs."""
    fixture_dir = Path(path).resolve()
    manifest_path = fixture_dir / "manifest.json"
    manifest: Any = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("Voice fixture manifest must use schema version 1")
    entries = manifest.get("fixtures")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Voice fixture manifest must contain fixtures")

    decoded: dict[str, PcmFixture] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Voice fixture manifest entries must be objects")
        filename = entry.get("filename")
        if not isinstance(filename, str) or not filename.endswith(".wav"):
            raise ValueError("Voice fixture manifest entry has an invalid filename")
        if filename in decoded:
            raise ValueError(f"Voice fixture manifest contains duplicate filename: {filename}")
        fixture_path = fixture_dir / filename
        fixture = load_pcm16_wav(fixture_path)
        expected_checksum = entry.get("sha256")
        actual_checksum = hashlib.sha256(fixture_path.read_bytes()).hexdigest()
        if expected_checksum != actual_checksum:
            raise ValueError(f"Voice fixture checksum mismatch: {filename}")
        expected_contract = (
            entry.get("sample_rate_hz"),
            entry.get("channels"),
            entry.get("sample_width_bits"),
            entry.get("duration_ms"),
        )
        actual_contract = (
            fixture.sample_rate_hz,
            fixture.channels,
            fixture.sample_width_bytes * 8,
            fixture.duration_ms,
        )
        if expected_contract != actual_contract:
            raise ValueError(f"Voice fixture metadata mismatch: {filename}")
        decoded[filename] = fixture

    wav_names = {candidate.name for candidate in fixture_dir.glob("*.wav")}
    if wav_names != set(decoded):
        raise ValueError("Voice fixture manifest and WAV files do not match")
    return decoded
