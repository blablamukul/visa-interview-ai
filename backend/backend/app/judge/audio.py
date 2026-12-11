from __future__ import annotations

import hashlib
import io
import math
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from backend.app.judge.schemas import AudioReference, TranscriptReference


class RecordingRangeReader(Protocol):
    async def read_range(self, uri: str, *, start: int, end: int) -> bytes: ...


@dataclass(frozen=True, slots=True)
class AudioTurn:
    turn_id: str
    start_ms: int
    end_ms: int
    track: str | None
    byte_start: int | None
    byte_end: int | None


@dataclass(frozen=True, slots=True)
class AudioSlice:
    data: bytes
    sample_rate_hz: int
    duration_ms: int


class ReportAudioService:
    def __init__(self, storage: RecordingRangeReader, *, peak_count: int = 48) -> None:
        if not 8 <= peak_count <= 96:
            raise ValueError("report waveform peak count must be between 8 and 96")
        self._storage = storage
        self._peak_count = peak_count

    async def build_references(
        self,
        *,
        session_id: str,
        manifest: Mapping[str, Any],
        turns: Sequence[AudioTurn],
        references: Sequence[TranscriptReference],
    ) -> dict[str, AudioReference]:
        turns_by_id = {turn.turn_id: turn for turn in turns}
        built: dict[str, AudioReference] = {}
        for reference in references:
            ref_id = audio_reference_id(session_id, reference)
            if ref_id in built:
                continue
            turn = turns_by_id.get(reference.turn_id)
            if turn is None:
                raise ValueError(f"audio reference turn is missing: {reference.turn_id}")
            pcm, _sample_rate_hz = await self._read_pcm(
                manifest=manifest,
                turn=turn,
                start_ms=reference.start_ms,
                end_ms=reference.end_ms,
            )
            built[ref_id] = AudioReference(
                id=ref_id,
                turn_id=reference.turn_id,
                track=_audio_track(turn),
                start_ms=reference.start_ms,
                end_ms=reference.end_ms,
                peaks=_waveform_peaks(pcm, count=self._peak_count),
                path=f"/api/reports/{session_id}/audio/{ref_id}",
            )
        return built

    async def render_slice(
        self,
        *,
        manifest: Mapping[str, Any],
        turn: AudioTurn,
        start_ms: int,
        end_ms: int,
    ) -> AudioSlice:
        pcm, sample_rate_hz = await self._read_pcm(
            manifest=manifest,
            turn=turn,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        return AudioSlice(
            data=_encode_wav(pcm, sample_rate_hz=sample_rate_hz),
            sample_rate_hz=sample_rate_hz,
            duration_ms=max(0, end_ms - start_ms),
        )

    async def _read_pcm(
        self,
        *,
        manifest: Mapping[str, Any],
        turn: AudioTurn,
        start_ms: int,
        end_ms: int,
    ) -> tuple[bytes, int]:
        if start_ms < turn.start_ms or end_ms > turn.end_ms or end_ms <= start_ms:
            raise ValueError("audio reference is outside the persisted turn")
        if turn.byte_start is None or turn.byte_end is None:
            raise ValueError("audio reference turn has no persisted byte range")
        track_name = _audio_track(turn)
        tracks = manifest.get("tracks")
        track = tracks.get(track_name) if isinstance(tracks, Mapping) else None
        if not isinstance(track, Mapping):
            raise ValueError("recording manifest is missing the referenced track")
        uri = track.get("uri")
        sample_rate_hz = _positive_int(track.get("sample_rate_hz"), "sample rate")
        sample_width = _positive_int(track.get("sample_width_bytes"), "sample width")
        if not isinstance(uri, str) or not uri:
            raise ValueError("recording manifest track URI is missing")
        start_frames = round((start_ms - turn.start_ms) * sample_rate_hz / 1_000)
        end_frames = round((end_ms - turn.start_ms) * sample_rate_hz / 1_000)
        available_bytes = turn.byte_end - turn.byte_start
        if available_bytes <= 0 or available_bytes % sample_width:
            raise ValueError("audio reference turn has an invalid persisted byte range")
        available_frames = available_bytes // sample_width
        tolerance_frames = math.ceil(sample_rate_hz / 1_000)
        if end_frames > available_frames:
            if end_frames - available_frames > tolerance_frames:
                raise ValueError("derived audio byte range is outside the persisted turn")
            end_frames = available_frames
        byte_start = turn.byte_start + start_frames * sample_width
        byte_end = turn.byte_start + end_frames * sample_width
        if byte_start < turn.byte_start or byte_end > turn.byte_end or byte_end <= byte_start:
            raise ValueError("derived audio byte range is outside the persisted turn")
        pcm = await self._storage.read_range(uri, start=byte_start, end=byte_end)
        if len(pcm) != byte_end - byte_start:
            raise ValueError("recording storage returned an incomplete audio slice")
        return pcm, sample_rate_hz


def audio_reference_id(session_id: str, reference: TranscriptReference) -> str:
    seed = f"{session_id}:{reference.turn_id}:{reference.start_ms}:{reference.end_ms}"
    return f"audio_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:24]}"


def _audio_track(turn: AudioTurn) -> str:
    if turn.track not in {"caller", "officer"}:
        raise ValueError("audio reference turn has no supported track")
    return turn.track


def _waveform_peaks(pcm16: bytes, *, count: int) -> list[int]:
    samples = np.frombuffer(pcm16, dtype="<i2")
    if samples.size == 0:
        return [0] * count
    chunks = np.array_split(samples.astype(np.int32, copy=False), count)
    return [
        min(100, round(float(np.max(np.abs(chunk))) * 100 / 32_768)) if chunk.size else 0
        for chunk in chunks
    ]


def _encode_wav(pcm16: bytes, *, sample_rate_hz: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(pcm16)
    return output.getvalue()


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"recording manifest {label} is invalid")
    return round(value)
