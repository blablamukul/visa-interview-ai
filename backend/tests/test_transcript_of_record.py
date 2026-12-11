from __future__ import annotations

import io
import json
import wave
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.transcript import (
    CanonicalTranscriptService,
    GeminiTranscriptModelClient,
    TranscriptModelOutput,
)
from backend.app.transcript.service import (
    LabeledAudio,
    TranscriptModelResult,
    _normalize_transcript_provider_output,
    _overlap_segments_from_masks,
)


class MemoryStorage:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes:
        return self.objects[uri][start:end]


class CapturingModelClient:
    def __init__(
        self,
        output: dict[str, object] | list[dict[str, object]],
        *,
        usage: list[tuple[int, int, int, int]] | None = None,
    ) -> None:
        raw_outputs = output if isinstance(output, list) else [output]
        self.outputs = [TranscriptModelOutput.model_validate(item) for item in raw_outputs]
        self.usage = usage or [(120, 80, 0, 1_230)] * len(self.outputs)
        self.calls: list[tuple[str, str, tuple[LabeledAudio, ...]]] = []

    async def generate(self, *, model: str, prompt: str, audio_parts):
        index = len(self.calls)
        self.calls.append((model, prompt, tuple(audio_parts)))
        input_tokens, output_tokens, thought_tokens, latency_ms = self.usage[index]
        return TranscriptModelResult(
            output=self.outputs[index],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            latency_ms=latency_ms,
        )


@dataclass(frozen=True)
class Event:
    event_type: str
    occurred_ms: int


class FakeFilesApi:
    def __init__(self) -> None:
        self.uploads: list[object] = []
        self.deleted: list[str] = []

    def upload(self, *, file, config):
        uploaded = SimpleNamespace(
            name=f"files/{len(self.uploads) + 1}",
            state=None,
            uri=f"https://files.test/{len(self.uploads) + 1}",
            mime_type=config.mime_type,
            display_name=config.display_name,
        )
        self.uploads.append(uploaded)
        return uploaded

    def get(self, *, name: str):
        return next(item for item in self.uploads if item.name == name)

    def delete(self, *, name: str) -> None:
        self.deleted.append(name)


class FakeInteractionsApi:
    def __init__(
        self,
        *,
        status: str | None = "completed",
        output_text: str | None = None,
        output_tokens: int = 8,
    ) -> None:
        self.calls: list[dict[str, object]] = []
        self.status = status
        self.output_text = output_text
        self.output_tokens = output_tokens

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            status=self.status,
            output_text=self.output_text
            or json.dumps(
                {
                    "provider_debug": "discarded",
                    "segments": [
                        {
                            "channel": "officer",
                            "text": "Pass your passport.",
                            "start_ms": 0,
                            "end_ms": 800,
                            "provider_segment_debug": "discarded",
                        }
                    ],
                }
            ),
            usage=SimpleNamespace(
                total_input_tokens=12,
                total_output_tokens=self.output_tokens,
                total_thought_tokens=3,
            ),
        )


class FakeGeminiClient:
    def __init__(self) -> None:
        self.files = FakeFilesApi()
        self.interactions = FakeInteractionsApi()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def manifest(*, duration_ms: int = 4_000) -> dict[str, object]:
    return {
        "duration_ms": duration_ms,
        "tracks": {
            "caller": {
                "uri": "memory://caller.wav",
                "sample_rate_hz": 16_000,
                "sample_width_bytes": 2,
                "data_offset_bytes": 44,
                "duration_ms": duration_ms,
                "size_bytes": 44 + 16_000 * 2 * duration_ms // 1_000,
            },
            "officer": {
                "uri": "memory://officer.wav",
                "sample_rate_hz": 24_000,
                "sample_width_bytes": 2,
                "data_offset_bytes": 44,
                "duration_ms": duration_ms,
                "size_bytes": 44 + 24_000 * 2 * duration_ms // 1_000,
            },
        },
    }


def wav_bytes(*, sample_rate_hz: int, duration_ms: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(b"\x00\x00" * (sample_rate_hz * duration_ms // 1_000))
    return output.getvalue()


def played_live_verdict(
    *,
    duration_ms: int,
    transcript: str = "The application cannot be approved under 214(b).",
    playback_status: str = "played",
    cancelled: bool = False,
    unplayed_text: bool = False,
    interrupted: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        role="officer",
        transcript=transcript,
        start_ms=duration_ms - 4_000,
        end_ms=duration_ms,
        interrupted=interrupted,
        audio_byte_start=44,
        audio_byte_end=48_044,
        metadata_json={
            "playback_status": playback_status,
            "cancelled": cancelled,
            "unplayed_text": unplayed_text,
        },
    )


def test_audio_vad_overlap_masks_produce_timeline_segments() -> None:
    overlaps = _overlap_segments_from_masks(
        np.array([False, True, True, False], dtype=bool),
        np.array([False, False, True, False], dtype=bool),
        (Event("barge_in", 70),),
    )

    assert overlaps == [
        {
            "start_ms": 64,
            "end_ms": 96,
            "duration_ms": 32,
            "cause": "applicant_barge_in",
        }
    ]


@pytest.mark.asyncio
async def test_gemini_adapter_uses_one_stateless_interaction_for_both_files() -> None:
    client = FakeGeminiClient()
    adapter = GeminiTranscriptModelClient(api_key="", client=client)

    result = await adapter.generate(
        model="gemini-3.6-flash",
        prompt="Transcribe the labeled channels.",
        audio_parts=(
            LabeledAudio(label="caller", data=b"caller"),
            LabeledAudio(label="officer", data=b"officer"),
        ),
    )
    await adapter.close()

    assert len(client.interactions.calls) == 1
    call = client.interactions.calls[0]
    assert call["model"] == "gemini-3.6-flash"
    assert call["store"] is False
    interaction_input = call["input"]
    assert interaction_input[1]["text"] == "CALLER CHANNEL — applicant microphone only:"
    assert interaction_input[3]["text"] == "OFFICER CHANNEL — officer playback only:"
    assert interaction_input[2]["uri"] == "https://files.test/1"
    assert interaction_input[4]["uri"] == "https://files.test/2"
    assert client.files.deleted == ["files/1", "files/2"]
    assert client.closed is True
    assert result.output.segments[0].channel == "officer"
    assert result.thought_tokens == 3
    response_schema = call["response_format"][0]["schema"]
    assert "additionalProperties" not in response_schema
    assert "maxItems" not in response_schema["properties"]["segments"]
    assert call["generation_config"]["thinking_level"] == "minimal"
    assert call["generation_config"]["max_output_tokens"] == 65_536


@pytest.mark.asyncio
async def test_gemini_adapter_rejects_incomplete_interaction_before_json_parsing() -> None:
    client = FakeGeminiClient()
    client.interactions = FakeInteractionsApi(
        status="incomplete",
        output_text='{"segments": [{"channel": "officer"',
        output_tokens=5_983,
    )
    adapter = GeminiTranscriptModelClient(api_key="", client=client)

    with pytest.raises(
        RuntimeError,
        match="status 'incomplete' after 5983 output tokens",
    ):
        await adapter.generate(
            model="gemini-3.6-flash",
            prompt="Transcribe the labeled channels.",
            audio_parts=(
                LabeledAudio(label="caller", data=b"caller"),
                LabeledAudio(label="officer", data=b"officer"),
            ),
        )

    assert client.files.deleted == ["files/1", "files/2"]


def test_provider_output_normalizer_repairs_only_optional_metadata_drift() -> None:
    raw = {
        "provider_debug": "discarded",
        "segments": [
            {
                "channel": "caller",
                "text": "It is seventy-eight lakh rupees.",
                "start_ms": "1000",
                "end_ms": 2_000.0,
                "quality": "uncertain",
                "extra": "discarded",
                "words": [
                    {
                        "text": "seventy-eight",
                        "start_ms": 900,
                        "end_ms": 1_400,
                        "confidence": 1.4,
                        "extra": "discarded",
                    },
                    {
                        "text": "lakh",
                        "start_ms": 1_500,
                        "end_ms": 2_200,
                        "confidence": "-0.2",
                    },
                    {"text": "invalid", "start_ms": 2_100, "end_ms": 2_200},
                ],
            },
            {
                "channel": "assistant",
                "text": "Never relabel this segment.",
                "start_ms": 2_100,
                "end_ms": 2_500,
            },
        ],
        "overlap_annotations": [
            {
                "start_ms": 1_200,
                "end_ms": 1_350,
                "caller_text": "seventy-eight",
                "officer_text": "",
                "extra": "discarded",
            },
            {"start_ms": 1_500, "end_ms": 1_500},
        ],
        "notes": ["segment-level timing", 42],
    }

    normalized = _normalize_transcript_provider_output(raw)
    output = TranscriptModelOutput.model_validate(normalized)

    assert len(output.segments) == 1
    segment = output.segments[0]
    assert segment.channel == "caller"
    assert segment.text == "It is seventy-eight lakh rupees."
    assert [(word.text, word.start_ms, word.end_ms) for word in segment.words] == [
        ("seventy-eight", 1_000, 1_400),
        ("lakh", 1_500, 2_000),
    ]
    assert [word.confidence for word in segment.words] == [1.0, 0.0]
    assert len(output.overlap_annotations) == 1
    assert output.notes == ["segment-level timing"]


def test_provider_output_normalizer_does_not_invent_irreparable_segments() -> None:
    normalized = _normalize_transcript_provider_output(
        {
            "segments": [
                {
                    "channel": "unknown",
                    "text": "Do not guess the channel.",
                    "start_ms": 0,
                    "end_ms": 500,
                },
                {
                    "channel": "officer",
                    "text": "",
                    "start_ms": 500,
                    "end_ms": 900,
                },
                {
                    "channel": "caller",
                    "text": "Invalid range.",
                    "start_ms": 900,
                    "end_ms": 800,
                },
            ]
        }
    )

    with pytest.raises(ValueError, match="at least 1 item"):
        TranscriptModelOutput.model_validate(normalized)


@pytest.mark.asyncio
async def test_post_session_request_contains_both_labeled_channels_and_domain_prompt() -> None:
    model = CapturingModelClient(
        {
            "segments": [
                {
                    "channel": "officer",
                    "text": "How much is your sanctioned loan?",
                    "start_ms": 500,
                    "end_ms": 1_300,
                    "words": [],
                },
                {
                    "channel": "caller",
                    "text": "It is seventy-eight lakh rupees.",
                    "start_ms": 1_500,
                    "end_ms": 2_800,
                    "words": [
                        {"text": "seventy-eight", "start_ms": 1_700, "end_ms": 2_050},
                        {"text": "lakh", "start_ms": 2_060, "end_ms": 2_250},
                    ],
                },
                {
                    "channel": "officer",
                    "text": "Your visa is approved.",
                    "start_ms": 3_000,
                    "end_ms": 3_700,
                    "words": [],
                },
            ]
        }
    )
    source_manifest = manifest()
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-1",
        manifest=source_manifest,
        case_snapshot={"admission": {"university": "Middlebrook State University"}},
        events=(),
    )

    assert len(model.calls) == 1
    called_model, prompt, audio_parts = model.calls[0]
    assert called_model == "gemini-3.6-flash"
    assert [part.label for part in audio_parts] == ["caller", "officer"]
    assert b"c" in audio_parts[0].data and b"o" in audio_parts[1].data
    for term in ("lakh", "crore", "I-20", "DS-160", "SEVIS", "214(b)"):
        assert term in prompt
    assert "Both files start at 0 ms, end at 4000 ms" in prompt
    assert "never concatenate the files" in prompt
    assert "Leave every words array empty" in prompt
    assert "second-level precise" in prompt
    assert "Middlebrook State University" in prompt
    assert document["engine"]["operation"] == "interactions.create"
    assert document["engine"]["store"] is False
    assert document["engine"]["latency_ms"] == 1_230
    assert document["engine"]["estimated_cost_microusd"] == 780
    assert [turn["role"] for turn in document["turns"]] == ["officer", "user", "officer"]
    assert document["turns"][1]["metadata"]["words"][1]["text"] == "lakh"
    assert document["announced_verdict"]["outcome"] == "approved"


@pytest.mark.asyncio
async def test_overlap_is_derived_and_classified_by_runtime_events() -> None:
    model = CapturingModelClient(
        {
            "segments": [
                {
                    "channel": "caller",
                    "text": "I was explaining my funding.",
                    "start_ms": 1_000,
                    "end_ms": 2_500,
                },
                {
                    "channel": "officer",
                    "text": "What is the exact amount?",
                    "start_ms": 2_000,
                    "end_ms": 3_000,
                },
            ],
            "overlap_annotations": [
                {
                    "start_ms": 2_000,
                    "end_ms": 2_500,
                    "caller_text": "my funding",
                    "officer_text": "exact amount",
                }
            ],
        }
    )
    source_manifest = manifest()
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-overlap",
        manifest=source_manifest,
        case_snapshot={},
        events=(Event("officer_interruption", 1_900),),
    )

    assert document["overlap_segments"] == [
        {
            "start_ms": 2_000,
            "end_ms": 2_500,
            "duration_ms": 500,
            "cause": "forced_officer_interruption",
        }
    ]
    assert document["model_overlap_annotations"][0]["caller_text"] == "my funding"


@pytest.mark.asyncio
async def test_unplanned_overlap_remains_explicit_for_harness_gating() -> None:
    model = CapturingModelClient(
        {
            "segments": [
                {"channel": "caller", "text": "Still answering.", "start_ms": 500, "end_ms": 1_500},
                {
                    "channel": "officer",
                    "text": "Next question.",
                    "start_ms": 1_000,
                    "end_ms": 1_800,
                },
            ]
        }
    )
    source_manifest = manifest()
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-unplanned",
        manifest=source_manifest,
        case_snapshot={},
        events=(),
    )

    assert document["overlap_segments"][0]["duration_ms"] == 500
    assert document["overlap_segments"][0]["cause"] == "unplanned"


@pytest.mark.asyncio
async def test_overlap_uses_audio_speech_timestamps_not_live_turn_envelopes() -> None:
    model = CapturingModelClient(
        {
            "segments": [
                {
                    "channel": "caller",
                    "text": "The applicant answer.",
                    "start_ms": 1_000,
                    "end_ms": 1_400,
                },
                {
                    "channel": "officer",
                    "text": "The next question.",
                    "start_ms": 1_500,
                    "end_ms": 2_200,
                },
            ]
        }
    )
    source_manifest = manifest()
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )
    live_turns = (
        SimpleNamespace(
            role="user",
            start_ms=500,
            end_ms=1_800,
            audio_byte_start=44,
            audio_byte_end=100,
        ),
        SimpleNamespace(
            role="officer",
            start_ms=1_500,
            end_ms=2_200,
            audio_byte_start=44,
            audio_byte_end=100,
        ),
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-played-overlap",
        manifest=source_manifest,
        case_snapshot={},
        events=(),
        live_turns=live_turns,
    )

    assert document["overlap_segments"] == []


@pytest.mark.asyncio
async def test_spoken_approval_paraphrase_is_structurally_captured() -> None:
    model = CapturingModelClient(
        {
            "segments": [
                {
                    "channel": "officer",
                    "text": "I am approving your visa. Have a good trip.",
                    "start_ms": 2_000,
                    "end_ms": 3_000,
                }
            ]
        }
    )
    source_manifest = manifest()
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-approval-paraphrase",
        manifest=source_manifest,
        case_snapshot={},
        events=(),
    )

    assert document["announced_verdict"]["outcome"] == "approved"


@pytest.mark.asyncio
async def test_missing_full_pass_verdict_is_recovered_from_audio_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duration_ms = 20_000
    model = CapturingModelClient(
        [
            {
                "segments": [
                    {
                        "channel": "officer",
                        "text": "Please answer yes or no.",
                        "start_ms": 6_000,
                        "end_ms": 7_500,
                    }
                ]
            },
            {
                "segments": [
                    {
                        "channel": "officer",
                        "text": "Please answer yes or no.",
                        "start_ms": 6_000,
                        "end_ms": 7_500,
                    },
                    {
                        "channel": "officer",
                        "text": "I cannot approve your visa under section 214(b).",
                        "start_ms": 17_000,
                        "end_ms": 19_500,
                    },
                ]
            },
        ],
        usage=[(120, 80, 10, 1_230), (30, 20, 4, 400)],
    )
    source_manifest = manifest(duration_ms=duration_ms)
    storage = MemoryStorage(
        {
            "memory://caller.wav": wav_bytes(
                sample_rate_hz=16_000,
                duration_ms=duration_ms,
            ),
            "memory://officer.wav": wav_bytes(
                sample_rate_hz=24_000,
                duration_ms=duration_ms,
            ),
        }
    )
    monkeypatch.setattr(
        "backend.app.transcript.service._derive_audio_overlaps",
        lambda _audio_parts, _events: [],
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-tail-recovery",
        manifest=source_manifest,
        case_snapshot={},
        events=(),
        live_turns=(
            played_live_verdict(
                duration_ms=duration_ms,
                transcript="Your visa is approved.",
            ),
        ),
    )

    assert len(model.calls) == 2
    _, tail_prompt, tail_audio = model.calls[1]
    assert [part.label for part in tail_audio] == ["caller", "officer"]
    assert "from 5000 ms through 20000 ms" in tail_prompt
    assert "never use clip-relative timestamps" in tail_prompt
    for part in tail_audio:
        with wave.open(io.BytesIO(part.data), "rb") as wav_file:
            assert wav_file.getnframes() / wav_file.getframerate() == 15

    assert document["announced_verdict"]["outcome"] == "refused_214b"
    transcripts = [turn["transcript"] for turn in document["turns"]]
    assert "I cannot approve your visa under section 214(b)." in transcripts
    assert "Your visa is approved." not in transcripts
    assert transcripts.count("Please answer yes or no.") == 1
    assert document["engine"]["request_count"] == 2
    assert document["engine"]["input_tokens"] == 150
    assert document["engine"]["output_tokens"] == 100
    assert document["engine"]["thought_tokens"] == 14
    assert document["engine"]["latency_ms"] == 1_630
    assert document["engine"]["estimated_cost_microusd"] == 1_080
    recovery = document["engine"]["verdict_tail_recovery"]
    assert recovery["input_tokens"] == 30
    assert recovery["output_tokens"] == 20
    assert recovery["thought_tokens"] == 4
    assert recovery["latency_ms"] == 400
    assert recovery["estimated_cost_microusd"] == 225


@pytest.mark.asyncio
async def test_existing_full_pass_verdict_skips_tail_recovery() -> None:
    model = CapturingModelClient(
        [
            {
                "segments": [
                    {
                        "channel": "officer",
                        "text": "Your visa is approved.",
                        "start_ms": 16_000,
                        "end_ms": 18_000,
                    }
                ]
            },
            {
                "segments": [
                    {
                        "channel": "officer",
                        "text": "This response must never be requested.",
                        "start_ms": 18_000,
                        "end_ms": 19_000,
                    }
                ]
            },
        ]
    )
    source_manifest = manifest(duration_ms=20_000)
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-no-tail-recovery",
        manifest=source_manifest,
        case_snapshot={},
        events=(),
        live_turns=(played_live_verdict(duration_ms=20_000),),
    )

    assert len(model.calls) == 1
    assert document["engine"]["request_count"] == 1
    assert "verdict_tail_recovery" not in document["engine"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start_ms", "end_ms"),
    [(0, 1_000), (19_000, 21_000)],
)
async def test_tail_recovery_rejects_relative_or_out_of_range_timestamps(
    monkeypatch: pytest.MonkeyPatch,
    start_ms: int,
    end_ms: int,
) -> None:
    duration_ms = 20_000
    model = CapturingModelClient(
        [
            {
                "segments": [
                    {
                        "channel": "officer",
                        "text": "The interview is ending.",
                        "start_ms": 10_000,
                        "end_ms": 12_000,
                    }
                ]
            },
            {
                "segments": [
                    {
                        "channel": "officer",
                        "text": "I cannot approve your visa under section 214(b).",
                        "start_ms": start_ms,
                        "end_ms": end_ms,
                    }
                ]
            },
        ]
    )
    source_manifest = manifest(duration_ms=duration_ms)
    storage = MemoryStorage(
        {
            "memory://caller.wav": wav_bytes(
                sample_rate_hz=16_000,
                duration_ms=duration_ms,
            ),
            "memory://officer.wav": wav_bytes(
                sample_rate_hz=24_000,
                duration_ms=duration_ms,
            ),
        }
    )
    monkeypatch.setattr(
        "backend.app.transcript.service._derive_audio_overlaps",
        lambda _audio_parts, _events: [],
    )

    with pytest.raises(ValueError, match="relative or out-of-range"):
        await CanonicalTranscriptService(
            storage=storage,
            model_client=model,
        ).create(
            session_id="session-invalid-tail-timestamps",
            manifest=source_manifest,
            case_snapshot={},
            events=(),
            live_turns=(played_live_verdict(duration_ms=duration_ms),),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "live_turn",
    [
        played_live_verdict(
            duration_ms=20_000,
            playback_status="cancelled",
            cancelled=True,
        ),
        played_live_verdict(duration_ms=20_000, unplayed_text=True),
        played_live_verdict(duration_ms=20_000, interrupted=True),
    ],
)
async def test_cancelled_or_unplayed_live_verdict_cannot_trigger_tail_recovery(
    live_turn: SimpleNamespace,
) -> None:
    model = CapturingModelClient(
        {
            "segments": [
                {
                    "channel": "officer",
                    "text": "The interview is ending.",
                    "start_ms": 10_000,
                    "end_ms": 12_000,
                }
            ]
        }
    )
    source_manifest = manifest(duration_ms=20_000)
    storage = MemoryStorage(
        {
            "memory://caller.wav": b"c" * int(source_manifest["tracks"]["caller"]["size_bytes"]),
            "memory://officer.wav": b"o" * int(source_manifest["tracks"]["officer"]["size_bytes"]),
        }
    )

    document = await CanonicalTranscriptService(
        storage=storage,
        model_client=model,
    ).create(
        session_id="session-no-live-trigger",
        manifest=source_manifest,
        case_snapshot={},
        events=(),
        live_turns=(live_turn,),
    )

    assert len(model.calls) == 1
    assert document["announced_verdict"] is None
