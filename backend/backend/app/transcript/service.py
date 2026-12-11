from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import time
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Any, Literal, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.realtime.turn_taking.model_files import SILERO_MODEL, ensure_model_files
from backend.app.realtime.turn_taking.silero import CHUNK_SAMPLES, load_silero_model

TRANSCRIPT_MODEL = "gemini-3.6-flash"
TRANSCRIPT_OPERATION = "interactions.create"
TRANSCRIPT_PROMPT_VERSION = "transcript-of-record.v2"
VERDICT_TAIL_PROMPT_VERSION = "transcript-verdict-tail.v2"
CANONICAL_TRANSCRIPT_SCHEMA_VERSION = "canonical_transcript.v1"
TRANSCRIPT_INPUT_USD_PER_MILLION = 1.50
TRANSCRIPT_OUTPUT_USD_PER_MILLION = 7.50
TRANSCRIPT_MAX_OUTPUT_TOKENS = 65_536
VERDICT_TAIL_WINDOW_MS = 15_000
OVERLAP_VAD_THRESHOLD = 0.5
OVERLAP_VAD_FRAME_MS = 32
_DOMAIN_VOCABULARY = (
    "lakh",
    "crore",
    "I-20",
    "DS-160",
    "SEVIS",
    "214(b)",
)
_REFUSAL_VERDICT_RE = re.compile(
    r"\b(?:refus(?:e|ed|al)|cannot\s+approve|can't\s+approve|214\s*\(?b\)?)\b",
    re.IGNORECASE,
)
_APPROVAL_VERDICT_RE = re.compile(
    r"\b(?:"
    r"(?:your\s+)?visa\s+(?:is\s+)?approved|"
    r"approv(?:e|ed|ing)\s+your\s+visa"
    r")\b",
    re.IGNORECASE,
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TranscriptWord(_StrictModel):
    text: str = Field(min_length=1, max_length=200)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def validate_range(self) -> TranscriptWord:
        if self.end_ms <= self.start_ms:
            raise ValueError("transcript word end_ms must be after start_ms")
        return self


class TranscriptSegment(_StrictModel):
    channel: Literal["caller", "officer"]
    text: str = Field(min_length=1, max_length=4_000)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    words: list[TranscriptWord] = Field(default_factory=list, max_length=500)
    quality: Literal["clear", "uncertain", "garbled"] = "clear"

    @model_validator(mode="after")
    def validate_range(self) -> TranscriptSegment:
        if self.end_ms <= self.start_ms:
            raise ValueError("transcript segment end_ms must be after start_ms")
        if any(word.start_ms < self.start_ms or word.end_ms > self.end_ms for word in self.words):
            raise ValueError("transcript words must remain inside their segment")
        return self


class ModelOverlapAnnotation(_StrictModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    caller_text: str = Field(default="", max_length=1_000)
    officer_text: str = Field(default="", max_length=1_000)

    @model_validator(mode="after")
    def validate_range(self) -> ModelOverlapAnnotation:
        if self.end_ms <= self.start_ms:
            raise ValueError("overlap annotation end_ms must be after start_ms")
        return self


class TranscriptModelOutput(_StrictModel):
    segments: list[TranscriptSegment] = Field(min_length=1, max_length=500)
    overlap_annotations: list[ModelOverlapAnnotation] = Field(default_factory=list, max_length=100)
    notes: list[str] = Field(default_factory=list, max_length=50)


@dataclass(frozen=True, slots=True)
class LabeledAudio:
    label: Literal["caller", "officer"]
    data: bytes
    mime_type: str = "audio/wav"


@dataclass(frozen=True, slots=True)
class TranscriptModelResult:
    output: TranscriptModelOutput
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    latency_ms: int = 0


@dataclass(frozen=True, slots=True)
class _VerdictTailRecovery:
    start_ms: int
    end_ms: int
    prompt: str
    result: TranscriptModelResult


class TranscriptModelClient(Protocol):
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        audio_parts: Sequence[LabeledAudio],
    ) -> TranscriptModelResult: ...


class RecordingReader(Protocol):
    async def read_range(self, uri: str, *, start: int, end: int) -> bytes: ...


class GeminiTranscriptModelClient:
    """Use one synchronous, stateless Gemini interaction for both labeled channels."""

    def __init__(self, *, api_key: str, client: Any | None = None) -> None:
        if not api_key.strip() and client is None:
            raise ValueError("Gemini API key is required for transcript generation")
        if client is None:
            from google import genai

            client = genai.Client(api_key=api_key)
        self._client = client

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        audio_parts: Sequence[LabeledAudio],
    ) -> TranscriptModelResult:
        if model != TRANSCRIPT_MODEL:
            raise ValueError(f"transcript model must be {TRANSCRIPT_MODEL}")
        labels = tuple(part.label for part in audio_parts)
        if labels != ("caller", "officer"):
            raise ValueError("transcript request requires caller then officer audio")
        started = time.monotonic()
        output, input_tokens, output_tokens, thought_tokens = await asyncio.to_thread(
            self._generate_sync,
            model,
            prompt,
            tuple(audio_parts),
        )
        return TranscriptModelResult(
            output=output,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            latency_ms=max(0, round((time.monotonic() - started) * 1_000)),
        )

    async def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            await asyncio.to_thread(close)

    def _generate_sync(
        self,
        model: str,
        prompt: str,
        audio_parts: tuple[LabeledAudio, ...],
    ) -> tuple[TranscriptModelOutput, int, int, int]:
        from google.genai import types

        uploaded: list[Any] = []
        try:
            for part in audio_parts:
                uploaded.append(
                    self._client.files.upload(
                        file=io.BytesIO(part.data),
                        config=types.UploadFileConfig(
                            mime_type=part.mime_type,
                            display_name=f"visavoice-{part.label}.wav",
                        ),
                    )
                )
            uploaded = [self._wait_until_active(file) for file in uploaded]
            interaction = self._client.interactions.create(
                model=model,
                store=False,
                input=[
                    {"type": "text", "text": prompt},
                    {
                        "type": "text",
                        "text": "CALLER CHANNEL — applicant microphone only:",
                    },
                    {
                        "type": "audio",
                        "uri": uploaded[0].uri,
                        "mime_type": uploaded[0].mime_type,
                    },
                    {
                        "type": "text",
                        "text": "OFFICER CHANNEL — officer playback only:",
                    },
                    {
                        "type": "audio",
                        "uri": uploaded[1].uri,
                        "mime_type": uploaded[1].mime_type,
                    },
                ],
                response_format=[
                    {
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": _gemini_response_schema(
                            TranscriptModelOutput.model_json_schema()
                        ),
                    }
                ],
                generation_config={
                    "thinking_level": "minimal",
                    "max_output_tokens": TRANSCRIPT_MAX_OUTPUT_TOKENS,
                },
            )
            status = getattr(interaction, "status", None)
            status_value = getattr(status, "value", status)
            if status_value != "completed":
                usage = getattr(interaction, "usage", None)
                output_tokens = int(getattr(usage, "total_output_tokens", 0) or 0)
                raise RuntimeError(
                    "Gemini transcript interaction ended with status "
                    f"{status_value!r} after {max(0, output_tokens)} output tokens"
                )
            raw = json.loads(str(getattr(interaction, "output_text", "") or "{}"))
            output = TranscriptModelOutput.model_validate(
                _normalize_transcript_provider_output(raw)
            )
            usage = getattr(interaction, "usage", None)
            input_tokens = int(getattr(usage, "total_input_tokens", 0) or 0)
            output_tokens = int(getattr(usage, "total_output_tokens", 0) or 0)
            thought_tokens = int(getattr(usage, "total_thought_tokens", 0) or 0)
            return (
                output,
                max(0, input_tokens),
                max(0, output_tokens),
                max(0, thought_tokens),
            )
        finally:
            for file in uploaded:
                name = getattr(file, "name", None)
                if name:
                    try:
                        self._client.files.delete(name=name)
                    except Exception:
                        pass

    def _wait_until_active(self, file: Any) -> Any:
        from google.genai import types

        deadline = time.monotonic() + 20
        current = file
        while getattr(current, "state", None) not in {None, types.FileState.ACTIVE}:
            if getattr(current, "state", None) == types.FileState.FAILED:
                raise RuntimeError("Gemini audio upload processing failed")
            if time.monotonic() >= deadline:
                raise TimeoutError("Gemini audio upload did not become active")
            time.sleep(0.25)
            current = self._client.files.get(name=current.name)
        return current


class CanonicalTranscriptService:
    def __init__(
        self,
        *,
        storage: RecordingReader,
        model_client: TranscriptModelClient,
        timeout_seconds: float = 55,
    ) -> None:
        if timeout_seconds <= 0 or timeout_seconds > 60:
            raise ValueError("transcript timeout must be positive and at most 60 seconds")
        self._storage = storage
        self._model_client = model_client
        self._timeout_seconds = timeout_seconds

    async def create(
        self,
        *,
        session_id: str,
        manifest: Mapping[str, Any],
        case_snapshot: Mapping[str, Any],
        events: Sequence[Any],
        live_turns: Sequence[Any] = (),
    ) -> dict[str, Any]:
        caller = _track(manifest, "caller")
        officer = _track(manifest, "officer")
        duration_ms = int(caller["duration_ms"])
        if duration_ms != int(officer["duration_ms"]):
            raise ValueError("canonical transcript requires time-aligned channel durations")
        audio_parts = (
            LabeledAudio(
                label="caller",
                data=await self._storage.read_range(
                    str(caller["uri"]),
                    start=0,
                    end=int(caller["size_bytes"]),
                ),
            ),
            LabeledAudio(
                label="officer",
                data=await self._storage.read_range(
                    str(officer["uri"]),
                    start=0,
                    end=int(officer["size_bytes"]),
                ),
            ),
        )
        prompt = _transcript_prompt(
            case_snapshot,
            duration_ms=duration_ms,
        )
        recovery: _VerdictTailRecovery | None = None
        async with asyncio.timeout(self._timeout_seconds):
            result = await self._model_client.generate(
                model=TRANSCRIPT_MODEL,
                prompt=prompt,
                audio_parts=audio_parts,
            )
            tail_start_ms = max(0, duration_ms - VERDICT_TAIL_WINDOW_MS)
            if not _model_output_announces_verdict(result.output) and _played_live_verdict_turn(
                live_turns,
                start_ms=tail_start_ms,
                end_ms=duration_ms,
            ):
                tail_prompt = _verdict_tail_prompt(
                    case_snapshot,
                    start_ms=tail_start_ms,
                    end_ms=duration_ms,
                )
                tail_result = await self._model_client.generate(
                    model=TRANSCRIPT_MODEL,
                    prompt=tail_prompt,
                    audio_parts=_tail_audio_parts(
                        audio_parts,
                        start_ms=tail_start_ms,
                        end_ms=duration_ms,
                    ),
                )
                _validate_tail_output_window(
                    tail_result.output,
                    start_ms=tail_start_ms,
                    end_ms=duration_ms,
                )
                merged_output = _merge_transcript_outputs(result.output, tail_result.output)
                result = TranscriptModelResult(
                    output=merged_output,
                    input_tokens=result.input_tokens + tail_result.input_tokens,
                    output_tokens=result.output_tokens + tail_result.output_tokens,
                    thought_tokens=result.thought_tokens + tail_result.thought_tokens,
                    latency_ms=result.latency_ms + tail_result.latency_ms,
                )
                recovery = _VerdictTailRecovery(
                    start_ms=tail_start_ms,
                    end_ms=duration_ms,
                    prompt=tail_prompt,
                    result=tail_result,
                )
        if all(part.data.startswith(b"RIFF") for part in audio_parts):
            overlaps = await asyncio.to_thread(
                _derive_audio_overlaps,
                audio_parts,
                events,
            )
            overlap_engine = {
                "source": "separated_audio_vad",
                "model": "silero-vad-v5",
                "frame_ms": OVERLAP_VAD_FRAME_MS,
                "threshold": OVERLAP_VAD_THRESHOLD,
            }
        else:
            overlaps = _derive_overlaps(result.output.segments, events)
            overlap_engine = {"source": "transcript_segments"}
        return _canonical_document(
            session_id=session_id,
            manifest=manifest,
            output=result.output,
            events=events,
            live_turns=live_turns,
            overlaps=overlaps,
            overlap_engine=overlap_engine,
            prompt=prompt,
            result=result,
            recovery=recovery,
        )


def _transcript_prompt(case_snapshot: Mapping[str, Any], *, duration_ms: int) -> str:
    case_terms = json.dumps(case_snapshot, ensure_ascii=False, sort_keys=True, default=str)[:6_000]
    return (
        "Create the canonical transcript of this F1 visa interview from two synchronized, "
        "separated audio channels. Transcribe each labeled channel independently; never move "
        "speech between channels and never invent inaudible words. Return the finest reliable "
        "timestamps as short speaker segments: one natural utterance per segment, splitting long "
        "utterances at pauses so replay anchors remain second-level precise. Leave every words "
        "array empty; per-word JSON is intentionally omitted to keep the synchronous report path "
        "inside its latency and cost limits. Mark uncertain or garbled audio honestly. Also "
        "annotate intervals where "
        "caller and officer speech overlap. Timestamps are integer milliseconds from the shared "
        f"start of both files. Both files start at 0 ms, end at {duration_ms} ms, and are parallel "
        "recordings of the same interval. Timestamp each channel on that shared 0-to-duration "
        "clock; never concatenate the files, offset the second file, or emit a timestamp beyond "
        f"{duration_ms} ms. Preserve domain vocabulary exactly, especially: "
        f"{', '.join(_DOMAIN_VOCABULARY)}. Preserve university names and Indian place names. "
        "The following case snapshot is vocabulary context only, not evidence; do not add words "
        f"that are not audible: {case_terms}"
    )


def _verdict_tail_prompt(
    case_snapshot: Mapping[str, Any],
    *,
    start_ms: int,
    end_ms: int,
) -> str:
    case_terms = json.dumps(case_snapshot, ensure_ascii=False, sort_keys=True, default=str)[:6_000]
    return (
        "Transcribe these two synchronized, labeled tail clips independently and exactly. "
        "They are excerpts from the original F1 visa interview timeline, not new recordings. "
        f"Both clips cover the original global interval from {start_ms} ms through {end_ms} ms. "
        "Return absolute integer millisecond timestamps inside that original interval; never use "
        "clip-relative timestamps starting at zero and never offset or concatenate the channels. "
        "Return the finest reliable timestamps as short speaker segments, splitting long "
        "utterances at pauses so replay anchors remain second-level precise. Leave every words "
        "array empty. Never move speech between channels or invent inaudible words. Mark uncertain "
        "or garbled audio honestly. Preserve domain vocabulary exactly, "
        f"especially: {', '.join(_DOMAIN_VOCABULARY)}. Preserve university names and Indian place "
        "names. The following case snapshot is vocabulary context only, not evidence; do not add "
        f"words that are not audible: {case_terms}"
    )


def _canonical_document(
    *,
    session_id: str,
    manifest: Mapping[str, Any],
    output: TranscriptModelOutput,
    events: Sequence[Any],
    live_turns: Sequence[Any],
    overlaps: list[dict[str, Any]],
    overlap_engine: Mapping[str, Any],
    prompt: str,
    result: TranscriptModelResult,
    recovery: _VerdictTailRecovery | None,
) -> dict[str, Any]:
    duration_ms = int(manifest.get("duration_ms") or 0)
    if duration_ms <= 0:
        raise ValueError("recording manifest duration is invalid")
    turns: list[dict[str, Any]] = []
    for segment in sorted(output.segments, key=lambda item: (item.start_ms, item.channel)):
        if segment.end_ms > duration_ms:
            raise ValueError("transcript segment exceeds recording duration")
        track = _track(manifest, segment.channel)
        byte_start, byte_end = _audio_offsets(track, segment.start_ms, segment.end_ms)
        seed = f"{session_id}:{segment.channel}:{segment.start_ms}:{segment.end_ms}:{segment.text}"
        turns.append(
            {
                "id": f"tx_{hashlib.sha256(seed.encode()).hexdigest()[:24]}",
                "sequence": 0,
                "role": "user" if segment.channel == "caller" else "officer",
                "transcript": " ".join(segment.text.split()),
                "start_ms": segment.start_ms,
                "end_ms": segment.end_ms,
                "interrupted": False,
                "audio_track": segment.channel,
                "audio_byte_start": byte_start,
                "audio_byte_end": byte_end,
                "metadata": {
                    "transcript_source": TRANSCRIPT_MODEL,
                    "quality": segment.quality,
                    "words": [word.model_dump(mode="json") for word in segment.words],
                },
            }
        )
    for sequence, turn in enumerate(turns, start=1):
        turn["sequence"] = sequence
    del events, live_turns
    announced_verdict = _announced_verdict(turns)
    engine: dict[str, Any] = {
        "provider": "gemini",
        "model": TRANSCRIPT_MODEL,
        "operation": TRANSCRIPT_OPERATION,
        "store": False,
        "prompt_version": TRANSCRIPT_PROMPT_VERSION,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "request_count": 2 if recovery is not None else 1,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "thought_tokens": result.thought_tokens,
        "pricing_usd_per_million_tokens": {
            "input": TRANSCRIPT_INPUT_USD_PER_MILLION,
            "output": TRANSCRIPT_OUTPUT_USD_PER_MILLION,
        },
        "estimated_cost_microusd": _estimated_cost_microusd(result),
        "latency_ms": result.latency_ms,
    }
    if recovery is not None:
        engine["verdict_tail_recovery"] = {
            "start_ms": recovery.start_ms,
            "end_ms": recovery.end_ms,
            "prompt_version": VERDICT_TAIL_PROMPT_VERSION,
            "prompt_sha256": hashlib.sha256(recovery.prompt.encode()).hexdigest(),
            "input_tokens": recovery.result.input_tokens,
            "output_tokens": recovery.result.output_tokens,
            "thought_tokens": recovery.result.thought_tokens,
            "estimated_cost_microusd": _estimated_cost_microusd(recovery.result),
            "latency_ms": recovery.result.latency_ms,
        }
    return {
        "schema_version": CANONICAL_TRANSCRIPT_SCHEMA_VERSION,
        "session_id": session_id,
        "engine": engine,
        "turns": turns,
        "announced_verdict": announced_verdict,
        "overlap_segments": overlaps,
        "overlap_engine": dict(overlap_engine),
        "model_overlap_annotations": [
            item.model_dump(mode="json") for item in output.overlap_annotations
        ],
        "notes": output.notes,
    }


def _announced_verdict(turns: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    for turn in reversed(turns):
        if turn.get("role") != "officer":
            continue
        transcript = str(turn.get("transcript") or "")
        outcome = _verdict_outcome(transcript)
        if outcome is not None:
            return {
                "outcome": outcome,
                "turn_id": turn["id"],
                "start_ms": turn["start_ms"],
                "end_ms": turn["end_ms"],
                "transcript": transcript,
            }
    return None


def _verdict_outcome(text: str) -> Literal["approved", "refused_214b"] | None:
    if _REFUSAL_VERDICT_RE.search(text):
        return "refused_214b"
    if _APPROVAL_VERDICT_RE.search(text):
        return "approved"
    return None


def _model_output_announces_verdict(output: TranscriptModelOutput) -> bool:
    return any(
        segment.channel == "officer" and _verdict_outcome(segment.text) is not None
        for segment in output.segments
    )


def _played_live_verdict_turn(
    live_turns: Sequence[Any],
    *,
    start_ms: int,
    end_ms: int,
) -> bool:
    officer_turns = [
        turn for turn in live_turns if str(_mapping_or_attribute(turn, "role") or "") == "officer"
    ]
    if not officer_turns:
        return False
    turn = officer_turns[-1]
    metadata = _mapping_or_attribute(turn, "metadata_json")
    if not isinstance(metadata, Mapping):
        metadata = _mapping_or_attribute(turn, "metadata")
    if not isinstance(metadata, Mapping) or metadata.get("playback_status") != "played":
        return False
    if metadata.get("cancelled") is True or metadata.get("unplayed_text") is True:
        return False
    if _mapping_or_attribute(turn, "interrupted") is True:
        return False
    turn_start_ms = _mapping_or_attribute(turn, "start_ms")
    turn_end_ms = _mapping_or_attribute(turn, "end_ms")
    audio_byte_start = _mapping_or_attribute(turn, "audio_byte_start")
    audio_byte_end = _mapping_or_attribute(turn, "audio_byte_end")
    if (
        not isinstance(turn_start_ms, int)
        or not isinstance(turn_end_ms, int)
        or turn_end_ms <= max(start_ms, turn_start_ms)
        or turn_start_ms >= end_ms
        or not isinstance(audio_byte_start, int)
        or not isinstance(audio_byte_end, int)
        or audio_byte_end <= audio_byte_start
    ):
        return False
    transcript = str(_mapping_or_attribute(turn, "transcript") or "")
    return _verdict_outcome(transcript) is not None


def _tail_audio_parts(
    audio_parts: Sequence[LabeledAudio],
    *,
    start_ms: int,
    end_ms: int,
) -> tuple[LabeledAudio, ...]:
    return tuple(
        LabeledAudio(
            label=part.label,
            data=_slice_wav_window(part.data, start_ms=start_ms, end_ms=end_ms),
            mime_type=part.mime_type,
        )
        for part in audio_parts
    )


def _slice_wav_window(wav_bytes: bytes, *, start_ms: int, end_ms: int) -> bytes:
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("transcript tail window is invalid")
    with wave.open(io.BytesIO(wav_bytes), "rb") as source:
        sample_rate = source.getframerate()
        start_frame = round(start_ms * sample_rate / 1_000)
        end_frame = round(end_ms * sample_rate / 1_000)
        if start_frame < 0 or end_frame > source.getnframes() or end_frame <= start_frame:
            raise ValueError("transcript tail window exceeds the recording")
        source.setpos(start_frame)
        frames = source.readframes(end_frame - start_frame)
        output = io.BytesIO()
        with wave.open(output, "wb") as target:
            target.setnchannels(source.getnchannels())
            target.setsampwidth(source.getsampwidth())
            target.setframerate(sample_rate)
            target.setcomptype(source.getcomptype(), source.getcompname())
            target.writeframes(frames)
    return output.getvalue()


def _validate_tail_output_window(
    output: TranscriptModelOutput,
    *,
    start_ms: int,
    end_ms: int,
) -> None:
    if any(
        segment.start_ms < start_ms or segment.end_ms > end_ms for segment in output.segments
    ) or any(
        overlap.start_ms < start_ms or overlap.end_ms > end_ms
        for overlap in output.overlap_annotations
    ):
        raise ValueError("transcript tail recovery returned relative or out-of-range timestamps")
    if not _model_output_announces_verdict(output):
        raise ValueError("transcript tail recovery did not find an audible verdict")


def _merge_transcript_outputs(
    primary: TranscriptModelOutput,
    tail: TranscriptModelOutput,
) -> TranscriptModelOutput:
    segments = list(primary.segments)
    for candidate in tail.segments:
        if candidate.channel != "officer" or _verdict_outcome(candidate.text) is None:
            continue
        if any(_same_transcript_segment(existing, candidate) for existing in segments):
            continue
        segments.append(candidate)
    return TranscriptModelOutput(
        segments=segments,
        overlap_annotations=primary.overlap_annotations,
        notes=primary.notes,
    )


def _same_transcript_segment(left: TranscriptSegment, right: TranscriptSegment) -> bool:
    left_text = re.sub(r"[^\w]+", " ", left.text.casefold()).strip()
    right_text = re.sub(r"[^\w]+", " ", right.text.casefold()).strip()
    return (
        left.channel == right.channel
        and left_text == right_text
        and max(left.start_ms, right.start_ms) < min(left.end_ms, right.end_ms)
    )


def _estimated_cost_microusd(result: TranscriptModelResult) -> int:
    return round(
        result.input_tokens * TRANSCRIPT_INPUT_USD_PER_MILLION
        + (result.output_tokens + result.thought_tokens) * TRANSCRIPT_OUTPUT_USD_PER_MILLION
    )


def _derive_overlaps(
    segments: Sequence[TranscriptSegment],
    events: Sequence[Any],
    *,
    live_turns: Sequence[Any] = (),
) -> list[dict[str, Any]]:
    # Session turns describe transport/playback envelopes and can include leading
    # or trailing silence. Overlap of record must come from speech detected in the
    # separated audio channels, so live turn envelopes are intentionally ignored.
    del live_turns
    caller = [segment for segment in segments if segment.channel == "caller"]
    officer = [segment for segment in segments if segment.channel == "officer"]
    raw: list[tuple[int, int]] = []
    for caller_segment in caller:
        for officer_segment in officer:
            start_ms = max(
                int(_mapping_or_attribute(caller_segment, "start_ms")),
                int(_mapping_or_attribute(officer_segment, "start_ms")),
            )
            end_ms = min(
                int(_mapping_or_attribute(caller_segment, "end_ms")),
                int(_mapping_or_attribute(officer_segment, "end_ms")),
            )
            if end_ms > start_ms:
                raw.append((start_ms, end_ms))
    merged: list[list[int]] = []
    for start_ms, end_ms in sorted(raw):
        if merged and start_ms <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end_ms)
        else:
            merged.append([start_ms, end_ms])
    return [
        {
            "start_ms": start_ms,
            "end_ms": end_ms,
            "duration_ms": end_ms - start_ms,
            "cause": _overlap_cause(start_ms, end_ms, events),
        }
        for start_ms, end_ms in merged
    ]


def _derive_audio_overlaps(
    audio_parts: Sequence[LabeledAudio],
    events: Sequence[Any],
) -> list[dict[str, Any]]:
    by_label = {part.label: part.data for part in audio_parts}
    if set(by_label) != {"caller", "officer"}:
        raise ValueError("audio overlap requires caller and officer tracks")
    caller = _speech_mask_for_wav(by_label["caller"])
    officer = _speech_mask_for_wav(by_label["officer"])
    return _overlap_segments_from_masks(caller, officer, events)


def _speech_mask_for_wav(wav_bytes: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
        if wav_file.getnchannels() != 1 or wav_file.getsampwidth() != 2:
            raise ValueError("overlap VAD requires mono PCM16 WAV audio")
        sample_rate = wav_file.getframerate()
        samples = np.frombuffer(
            wav_file.readframes(wav_file.getnframes()),
            dtype="<i2",
        )
    if sample_rate <= 0:
        raise ValueError("overlap VAD sample rate is invalid")
    if sample_rate != 16_000:
        output_count = round(samples.size * 16_000 / sample_rate)
        if output_count <= 0:
            return np.zeros(0, dtype=bool)
        samples = np.interp(
            np.linspace(0, max(0, samples.size - 1), output_count),
            np.arange(samples.size),
            samples,
        ).astype("<i2")
    padding = (-samples.size) % CHUNK_SAMPLES
    if padding:
        samples = np.pad(samples, (0, padding))
    model_path = ensure_model_files(include_smart_turn=False)[SILERO_MODEL.filename]
    stream = load_silero_model(model_path).new_stream()
    mask = np.array(
        [
            stream.probability(samples[index : index + CHUNK_SAMPLES].tobytes())
            >= OVERLAP_VAD_THRESHOLD
            for index in range(0, samples.size, CHUNK_SAMPLES)
        ],
        dtype=bool,
    )
    if mask.size:
        original = mask.copy()
        for offset in (1, 2):
            mask[offset:] |= original[:-offset]
            mask[:-offset] |= original[offset:]
    return mask


def _overlap_segments_from_masks(
    caller: np.ndarray,
    officer: np.ndarray,
    events: Sequence[Any],
) -> list[dict[str, Any]]:
    frame_count = min(caller.size, officer.size)
    overlap = caller[:frame_count] & officer[:frame_count]
    segments: list[dict[str, Any]] = []
    start_frame: int | None = None
    for frame, active in enumerate(overlap):
        if active and start_frame is None:
            start_frame = frame
        elif not active and start_frame is not None:
            segments.append(_vad_overlap_segment(start_frame, frame, events))
            start_frame = None
    if start_frame is not None:
        segments.append(_vad_overlap_segment(start_frame, frame_count, events))
    return segments


def _vad_overlap_segment(
    start_frame: int,
    end_frame: int,
    events: Sequence[Any],
) -> dict[str, Any]:
    start_ms = start_frame * OVERLAP_VAD_FRAME_MS
    end_ms = end_frame * OVERLAP_VAD_FRAME_MS
    return {
        "start_ms": start_ms,
        "end_ms": end_ms,
        "duration_ms": end_ms - start_ms,
        "cause": _overlap_cause(start_ms, end_ms, events),
    }


def _overlap_cause(start_ms: int, end_ms: int, events: Sequence[Any]) -> str:
    for event in events:
        event_type = str(getattr(event, "event_type", "") or _mapping_value(event, "event_type"))
        occurred_ms = getattr(event, "occurred_ms", None)
        if occurred_ms is None:
            occurred_ms = _mapping_value(event, "occurred_ms")
        if not isinstance(occurred_ms, int):
            continue
        if start_ms - 2_000 <= occurred_ms <= end_ms:
            if event_type == "officer_interruption":
                return "forced_officer_interruption"
            if event_type == "barge_in":
                return "applicant_barge_in"
    return "unplanned"


def _track(manifest: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    tracks = manifest.get("tracks")
    track = tracks.get(name) if isinstance(tracks, Mapping) else None
    if not isinstance(track, Mapping):
        raise ValueError(f"recording manifest is missing {name} track")
    required = ("uri", "sample_rate_hz", "sample_width_bytes", "duration_ms", "size_bytes")
    if any(track.get(key) in {None, ""} for key in required):
        raise ValueError(f"recording manifest {name} track is incomplete")
    return track


def _audio_offsets(track: Mapping[str, Any], start_ms: int, end_ms: int) -> tuple[int, int]:
    sample_rate = int(track["sample_rate_hz"])
    sample_width = int(track["sample_width_bytes"])
    data_offset = int(track.get("data_offset_bytes") or 44)
    byte_start = data_offset + round(start_ms * sample_rate / 1_000) * sample_width
    byte_end = data_offset + round(end_ms * sample_rate / 1_000) * sample_width
    size_bytes = int(track["size_bytes"])
    if byte_start < data_offset or byte_end > size_bytes or byte_end <= byte_start:
        raise ValueError("transcript audio offsets exceed the recording track")
    return byte_start, byte_end


def _mapping_value(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, Mapping) else None


def _mapping_or_attribute(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, Mapping) else getattr(value, key, None)


def _gemini_response_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Keep Gemini's provider schema structural; Pydantic remains the strict boundary."""

    unsupported = {
        "additionalProperties",
        "exclusiveMinimum",
        "maxItems",
        "maxLength",
        "maximum",
        "minItems",
        "minLength",
        "minimum",
        "title",
    }

    def sanitize(value: Any) -> Any:
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if not isinstance(value, Mapping):
            return value
        return {str(key): sanitize(item) for key, item in value.items() if key not in unsupported}

    return sanitize(schema)


def _normalize_transcript_provider_output(raw: Any) -> Any:
    """Repair narrow Gemini JSON metadata drift before strict validation.

    Text and channel labels are never rewritten. Invalid segments remain invalid by
    being discarded, while optional word/overlap metadata may be clipped or dropped.
    The strict Pydantic models remain the final acceptance boundary.
    """

    if not isinstance(raw, Mapping):
        return raw

    normalized_segments: list[dict[str, Any]] = []
    for item in _provider_list(raw.get("segments")):
        if not isinstance(item, Mapping):
            continue
        channel = item.get("channel")
        text = item.get("text")
        start_ms = _provider_timestamp(item.get("start_ms"))
        end_ms = _provider_timestamp(item.get("end_ms"))
        if (
            channel not in {"caller", "officer"}
            or not isinstance(text, str)
            or not text.strip()
            or start_ms is None
            or end_ms is None
            or start_ms < 0
            or end_ms <= start_ms
        ):
            continue

        segment: dict[str, Any] = {
            "channel": channel,
            "text": text,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "words": _normalize_transcript_words(
                item.get("words"),
                segment_start_ms=start_ms,
                segment_end_ms=end_ms,
            ),
        }
        quality = item.get("quality")
        if quality in {"clear", "uncertain", "garbled"}:
            segment["quality"] = quality
        normalized_segments.append(segment)

    normalized_overlaps: list[dict[str, Any]] = []
    for item in _provider_list(raw.get("overlap_annotations")):
        if not isinstance(item, Mapping):
            continue
        start_ms = _provider_timestamp(item.get("start_ms"))
        end_ms = _provider_timestamp(item.get("end_ms"))
        if start_ms is None or end_ms is None or start_ms < 0 or end_ms <= start_ms:
            continue
        overlap: dict[str, Any] = {"start_ms": start_ms, "end_ms": end_ms}
        for field in ("caller_text", "officer_text"):
            value = item.get(field)
            if isinstance(value, str):
                overlap[field] = value
        normalized_overlaps.append(overlap)

    notes = [item for item in _provider_list(raw.get("notes")) if isinstance(item, str)]
    return {
        "segments": normalized_segments,
        "overlap_annotations": normalized_overlaps,
        "notes": notes,
    }


def _normalize_transcript_words(
    raw: Any,
    *,
    segment_start_ms: int,
    segment_end_ms: int,
) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    for item in _provider_list(raw):
        if not isinstance(item, Mapping):
            continue
        text = item.get("text")
        start_ms = _provider_timestamp(item.get("start_ms"))
        end_ms = _provider_timestamp(item.get("end_ms"))
        if not isinstance(text, str) or not text.strip() or start_ms is None or end_ms is None:
            continue
        start_ms = max(segment_start_ms, start_ms)
        end_ms = min(segment_end_ms, end_ms)
        if end_ms <= start_ms:
            continue
        word: dict[str, Any] = {
            "text": text,
            "start_ms": start_ms,
            "end_ms": end_ms,
        }
        confidence = _provider_confidence(item.get("confidence"))
        if confidence is not None:
            word["confidence"] = confidence
        words.append(word)
    return words


def _provider_list(value: Any) -> Sequence[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _provider_timestamp(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value)
    return None


def _provider_confidence(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(confidence):
        return None
    return min(1.0, max(0.0, confidence))
