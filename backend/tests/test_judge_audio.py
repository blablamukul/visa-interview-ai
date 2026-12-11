from __future__ import annotations

import io
import wave

import pytest

from backend.app.judge.audio import AudioTurn, ReportAudioService
from backend.app.judge.schemas import TranscriptReference


class MemoryRangeReader:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes:
        return self.objects[uri][start:end]


def _wav_bytes(*, duration_ms: int, sample_rate_hz: int) -> bytes:
    frames = duration_ms * sample_rate_hz // 1_000
    pcm = b"".join(
        (12_000 if index % 2 else -12_000).to_bytes(2, "little", signed=True)
        for index in range(frames)
    )
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(pcm)
    return output.getvalue()


async def test_report_audio_refs_have_real_peaks_and_render_playable_wav_slices() -> None:
    source = _wav_bytes(duration_ms=1_000, sample_rate_hz=16_000)
    uri = "memory://caller.wav"
    service = ReportAudioService(MemoryRangeReader({uri: source}))
    manifest = {
        "tracks": {
            "caller": {
                "uri": uri,
                "sample_rate_hz": 16_000,
                "sample_width_bytes": 2,
            }
        }
    }
    turn = AudioTurn(
        turn_id="user-1",
        start_ms=0,
        end_ms=1_000,
        track="caller",
        byte_start=44,
        byte_end=len(source),
    )
    reference = TranscriptReference(turn_id="user-1", start_ms=100, end_ms=400)

    refs = await service.build_references(
        session_id="session-1",
        manifest=manifest,
        turns=(turn,),
        references=(reference,),
    )
    audio_ref = next(iter(refs.values()))
    rendered = await service.render_slice(
        manifest=manifest,
        turn=turn,
        start_ms=reference.start_ms,
        end_ms=reference.end_ms,
    )

    assert len(audio_ref.peaks) == 48
    assert max(audio_ref.peaks) > 0
    assert audio_ref.path.endswith(audio_ref.id)
    with wave.open(io.BytesIO(rendered.data), "rb") as wav_file:
        assert wav_file.getframerate() == 16_000
        assert wav_file.getnframes() == 4_800


async def test_full_turn_reference_tolerates_submillisecond_timestamp_rounding() -> None:
    source = _wav_bytes(duration_ms=1_000, sample_rate_hz=16_000)
    uri = "memory://caller-rounded.wav"
    service = ReportAudioService(MemoryRangeReader({uri: source}))
    manifest = {
        "tracks": {
            "caller": {
                "uri": uri,
                "sample_rate_hz": 16_000,
                "sample_width_bytes": 2,
            }
        }
    }
    turn = AudioTurn(
        turn_id="user-rounded",
        start_ms=0,
        end_ms=1_000,
        track="caller",
        byte_start=44,
        byte_end=len(source) - 16,
    )

    rendered = await service.render_slice(
        manifest=manifest,
        turn=turn,
        start_ms=0,
        end_ms=1_000,
    )

    with wave.open(io.BytesIO(rendered.data), "rb") as wav_file:
        assert wav_file.getnframes() == 15_992


async def test_full_turn_reference_rejects_material_timestamp_byte_drift() -> None:
    source = _wav_bytes(duration_ms=1_000, sample_rate_hz=16_000)
    uri = "memory://caller-drifted.wav"
    service = ReportAudioService(MemoryRangeReader({uri: source}))
    manifest = {
        "tracks": {
            "caller": {
                "uri": uri,
                "sample_rate_hz": 16_000,
                "sample_width_bytes": 2,
            }
        }
    }
    turn = AudioTurn(
        turn_id="user-drifted",
        start_ms=0,
        end_ms=1_000,
        track="caller",
        byte_start=44,
        byte_end=len(source) - 64,
    )

    with pytest.raises(ValueError, match="derived audio byte range"):
        await service.render_slice(
            manifest=manifest,
            turn=turn,
            start_ms=0,
            end_ms=1_000,
        )
