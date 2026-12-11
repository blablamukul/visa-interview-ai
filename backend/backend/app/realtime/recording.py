from __future__ import annotations

import asyncio
import hashlib
import io
import json
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import unquote, urlsplit

AudioTrackName = Literal["caller", "officer"]

_SAMPLE_WIDTH_BYTES = 2
_WAV_DATA_OFFSET_BYTES = 44
_TRACK_SAMPLE_RATES: dict[AudioTrackName, int] = {
    "caller": 16_000,
    "officer": 24_000,
}


@dataclass(frozen=True, slots=True)
class StoredObject:
    uri: str
    size_bytes: int
    generation: str | None = None


class RecordingStorage(Protocol):
    async def put(self, object_name: str, data: bytes, *, content_type: str) -> StoredObject: ...

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes: ...


class FilesystemRecordingStorage:
    """Local recording store with the same object-name contract as GCS."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    async def put(self, object_name: str, data: bytes, *, content_type: str) -> StoredObject:
        del content_type
        path = (self._root / object_name).resolve()
        if not path.is_relative_to(self._root):
            raise ValueError("recording object name escapes storage root")

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(_write)
        return StoredObject(uri=path.as_uri(), size_bytes=len(data))

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes:
        if start < 0 or end <= start:
            raise ValueError("recording byte range requires 0 <= start < end")
        parsed = urlsplit(uri)
        if parsed.scheme != "file":
            raise ValueError("local recording URI must use file://")

        def _read() -> bytes:
            path = Path(unquote(parsed.path)).resolve()
            if not path.is_relative_to(self._root):
                raise ValueError("recording URI escapes storage root")
            with path.open("rb") as source:
                source.seek(start)
                return source.read(end - start)

        return await asyncio.to_thread(_read)


class GCSRecordingStorage:
    """Adapter around a ``google.cloud.storage.Bucket``-compatible object.

    The concrete Google client is injected so the realtime module does not own
    credentials or import provider SDKs at module import time.
    """

    def __init__(self, bucket: Any, *, bucket_name: str | None = None) -> None:
        self._bucket = bucket
        self._bucket_name = bucket_name or str(bucket.name)

    async def put(self, object_name: str, data: bytes, *, content_type: str) -> StoredObject:
        def _upload() -> StoredObject:
            blob = self._bucket.blob(object_name)
            blob.upload_from_string(data, content_type=content_type)
            blob.reload()
            return StoredObject(
                uri=f"gs://{self._bucket_name}/{object_name}",
                size_bytes=len(data),
                generation=str(blob.generation) if blob.generation is not None else None,
            )

        return await asyncio.to_thread(_upload)

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes:
        if start < 0 or end <= start:
            raise ValueError("recording byte range requires 0 <= start < end")
        parsed = urlsplit(uri)
        if parsed.scheme != "gs" or parsed.netloc != self._bucket_name:
            raise ValueError("recording URI does not belong to the configured bucket")
        object_name = unquote(parsed.path.lstrip("/"))
        if not object_name:
            raise ValueError("recording URI is missing an object name")

        def _download() -> bytes:
            blob = self._bucket.blob(object_name)
            return bytes(blob.download_as_bytes(start=start, end=end - 1))

        return await asyncio.to_thread(_download)


@dataclass(frozen=True, slots=True)
class AudioSpan:
    track: AudioTrackName
    start_ms: int
    end_ms: int
    pcm_byte_start: int
    pcm_byte_end: int
    wav_byte_start: int
    wav_byte_end: int


@dataclass(frozen=True, slots=True)
class RecordingTrack:
    uri: str
    sample_rate_hz: int
    channels: int
    sample_width_bytes: int
    duration_ms: int
    size_bytes: int
    checksum_sha256: str
    data_offset_bytes: int = _WAV_DATA_OFFSET_BYTES
    generation: str | None = None


@dataclass(frozen=True, slots=True)
class RecordingManifest:
    session_id: str
    duration_ms: int
    tracks: dict[AudioTrackName, RecordingTrack]
    uri: str
    schema_version: int = 1

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "duration_ms": self.duration_ms,
            "tracks": {name: asdict(track) for name, track in self.tracks.items()},
        }


@dataclass(slots=True)
class _TrackBuffer:
    sample_rate_hz: int
    pcm: bytearray

    @property
    def frames(self) -> int:
        return len(self.pcm) // _SAMPLE_WIDTH_BYTES

    @property
    def duration_ms(self) -> int:
        return round(self.frames * 1_000 / self.sample_rate_hz)


class SessionRecorder:
    """Build synchronized, independently playable caller and officer WAVs."""

    def __init__(self, *, session_id: str, storage: RecordingStorage) -> None:
        if not session_id.strip():
            raise ValueError("session_id must not be empty")
        self._session_id = session_id
        self._storage = storage
        self._tracks = {
            name: _TrackBuffer(sample_rate_hz=rate, pcm=bytearray())
            for name, rate in _TRACK_SAMPLE_RATES.items()
        }
        self._sealed = False
        self._finalized: RecordingManifest | None = None

    def append(
        self,
        track: AudioTrackName,
        pcm16: bytes,
        *,
        start_ms: int | None = None,
    ) -> AudioSpan:
        if self._sealed:
            raise RuntimeError("recording is sealed for finalization")
        if track not in self._tracks:
            raise ValueError(f"unsupported recording track: {track}")
        if len(pcm16) % _SAMPLE_WIDTH_BYTES:
            raise ValueError("PCM16 audio must contain complete 16-bit samples")

        name = cast(AudioTrackName, track)
        state = self._tracks[name]
        start_frame = (
            state.frames if start_ms is None else _ms_to_frames(start_ms, state.sample_rate_hz)
        )
        if start_frame < state.frames:
            raise ValueError("recording chunks must not overlap or move backward")
        if start_frame > state.frames:
            state.pcm.extend(b"\x00" * ((start_frame - state.frames) * _SAMPLE_WIDTH_BYTES))

        pcm_byte_start = len(state.pcm)
        state.pcm.extend(pcm16)
        pcm_byte_end = len(state.pcm)
        end_frame = state.frames
        return AudioSpan(
            track=name,
            start_ms=round(start_frame * 1_000 / state.sample_rate_hz),
            end_ms=round(end_frame * 1_000 / state.sample_rate_hz),
            pcm_byte_start=pcm_byte_start,
            pcm_byte_end=pcm_byte_end,
            wav_byte_start=_WAV_DATA_OFFSET_BYTES + pcm_byte_start,
            wav_byte_end=_WAV_DATA_OFFSET_BYTES + pcm_byte_end,
        )

    def reference(self, track: AudioTrackName, *, start_ms: int, end_ms: int) -> AudioSpan:
        if track not in self._tracks:
            raise ValueError(f"unsupported recording track: {track}")
        if start_ms < 0 or end_ms <= start_ms:
            raise ValueError("audio reference requires 0 <= start_ms < end_ms")
        state = self._tracks[track]
        start_frame = _ms_to_frames(start_ms, state.sample_rate_hz)
        end_frame = _ms_to_frames(end_ms, state.sample_rate_hz)
        if end_frame > state.frames:
            raise ValueError("audio reference extends beyond recorded audio")
        pcm_start = start_frame * _SAMPLE_WIDTH_BYTES
        pcm_end = end_frame * _SAMPLE_WIDTH_BYTES
        return AudioSpan(
            track=track,
            start_ms=start_ms,
            end_ms=end_ms,
            pcm_byte_start=pcm_start,
            pcm_byte_end=pcm_end,
            wav_byte_start=_WAV_DATA_OFFSET_BYTES + pcm_start,
            wav_byte_end=_WAV_DATA_OFFSET_BYTES + pcm_end,
        )

    async def finalize(self) -> RecordingManifest:
        if self._finalized is not None:
            return self._finalized
        self._sealed = True

        duration_ms = max(state.duration_ms for state in self._tracks.values())
        track_artifacts: dict[AudioTrackName, RecordingTrack] = {}
        prefix = f"sessions/{self._session_id}"
        for name, state in self._tracks.items():
            target_frames = _ms_to_frames(duration_ms, state.sample_rate_hz)
            if target_frames > state.frames:
                state.pcm.extend(b"\x00" * ((target_frames - state.frames) * _SAMPLE_WIDTH_BYTES))
            wav_bytes = _encode_wav(bytes(state.pcm), sample_rate_hz=state.sample_rate_hz)
            stored = await self._storage.put(
                f"{prefix}/{name}.wav",
                wav_bytes,
                content_type="audio/wav",
            )
            track_artifacts[name] = RecordingTrack(
                uri=stored.uri,
                sample_rate_hz=state.sample_rate_hz,
                channels=1,
                sample_width_bytes=_SAMPLE_WIDTH_BYTES,
                duration_ms=duration_ms,
                size_bytes=stored.size_bytes,
                checksum_sha256=hashlib.sha256(wav_bytes).hexdigest(),
                generation=stored.generation,
            )

        provisional = RecordingManifest(
            session_id=self._session_id,
            duration_ms=duration_ms,
            tracks=track_artifacts,
            uri="",
        )
        manifest_bytes = json.dumps(
            provisional.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        stored_manifest = await self._storage.put(
            f"{prefix}/manifest.json",
            manifest_bytes,
            content_type="application/json",
        )
        self._finalized = RecordingManifest(
            session_id=self._session_id,
            duration_ms=duration_ms,
            tracks=track_artifacts,
            uri=stored_manifest.uri,
        )
        return self._finalized


def _ms_to_frames(duration_ms: int, sample_rate_hz: int) -> int:
    if duration_ms < 0:
        raise ValueError("audio timeline offsets must be non-negative")
    return round(duration_ms * sample_rate_hz / 1_000)


def _encode_wav(pcm16: bytes, *, sample_rate_hz: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(_SAMPLE_WIDTH_BYTES)
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(pcm16)
    return output.getvalue()
