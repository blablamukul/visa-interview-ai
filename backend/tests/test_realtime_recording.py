from __future__ import annotations

import asyncio
import json
import wave
from pathlib import Path

import pytest

from backend.app.realtime.recording import (
    FilesystemRecordingStorage,
    GCSRecordingStorage,
    SessionRecorder,
)


def _pcm16_silence(*, duration_ms: int, sample_rate_hz: int) -> bytes:
    frame_count = duration_ms * sample_rate_hz // 1_000
    return b"\x00\x00" * frame_count


@pytest.mark.asyncio
async def test_session_recording_keeps_both_tracks_on_one_timeline(tmp_path: Path) -> None:
    recorder = SessionRecorder(
        session_id="session-1",
        storage=FilesystemRecordingStorage(tmp_path),
    )

    caller_span = recorder.append(
        "caller",
        _pcm16_silence(duration_ms=100, sample_rate_hz=16_000),
        start_ms=100,
    )
    officer_span = recorder.append(
        "officer",
        _pcm16_silence(duration_ms=200, sample_rate_hz=24_000),
        start_ms=250,
    )
    manifest = await recorder.finalize()

    assert (caller_span.start_ms, caller_span.end_ms) == (100, 200)
    assert (officer_span.start_ms, officer_span.end_ms) == (250, 450)
    assert manifest.duration_ms == 450

    caller = manifest.tracks["caller"]
    officer = manifest.tracks["officer"]
    assert caller.duration_ms == officer.duration_ms == 450
    assert caller.sample_rate_hz == 16_000
    assert officer.sample_rate_hz == 24_000

    caller_path = Path(caller.uri.removeprefix("file://"))
    officer_path = Path(officer.uri.removeprefix("file://"))
    with wave.open(str(caller_path), "rb") as caller_wav:
        assert caller_wav.getnframes() == 7_200
    with wave.open(str(officer_path), "rb") as officer_wav:
        assert officer_wav.getnframes() == 10_800

    manifest_path = Path(manifest.uri.removeprefix("file://"))
    persisted = json.loads(await asyncio.to_thread(manifest_path.read_text, encoding="utf-8"))
    assert persisted["session_id"] == "session-1"
    assert persisted["tracks"]["caller"]["uri"] == caller.uri


@pytest.mark.asyncio
async def test_audio_reference_resolves_timeline_to_playable_wav_byte_range(tmp_path: Path) -> None:
    recorder = SessionRecorder(
        session_id="session-2",
        storage=FilesystemRecordingStorage(tmp_path),
    )
    recorder.append(
        "caller",
        _pcm16_silence(duration_ms=500, sample_rate_hz=16_000),
    )

    reference = recorder.reference("caller", start_ms=100, end_ms=250)
    manifest = await recorder.finalize()

    assert reference.pcm_byte_start == 3_200
    assert reference.pcm_byte_end == 8_000
    assert reference.wav_byte_start == 3_244
    assert reference.wav_byte_end == 8_044
    assert manifest.tracks["caller"].data_offset_bytes == 44


class _Blob:
    generation = 7

    def __init__(self) -> None:
        self.upload: tuple[bytes, str] | None = None

    def upload_from_string(self, data: bytes, *, content_type: str) -> None:
        self.upload = (data, content_type)

    def reload(self) -> None:
        return None


class _Bucket:
    name = "session-audio"

    def __init__(self) -> None:
        self.objects: dict[str, _Blob] = {}

    def blob(self, object_name: str) -> _Blob:
        return self.objects.setdefault(object_name, _Blob())


@pytest.mark.asyncio
async def test_gcs_storage_keeps_credentials_outside_the_recording_contract() -> None:
    bucket = _Bucket()
    storage = GCSRecordingStorage(bucket)

    stored = await storage.put("sessions/s1/caller.wav", b"wav", content_type="audio/wav")

    assert stored.uri == "gs://session-audio/sessions/s1/caller.wav"
    assert stored.generation == "7"
    assert bucket.objects["sessions/s1/caller.wav"].upload == (b"wav", "audio/wav")
