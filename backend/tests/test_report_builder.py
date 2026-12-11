from __future__ import annotations

import io
import wave

from test_judge_schemas import _assessment_payload

from backend.app.judge.audio import ReportAudioService
from backend.app.judge.evaluator import JudgeAttempt, JudgeModelSelection
from backend.app.judge.metrics import DerivedMetrics
from backend.app.judge.report_builder import (
    ReportBuilder,
    ReportRegistryMeta,
    ReportTurn,
)
from backend.app.judge.schemas import JudgeAssessment, ReportDocument


class MemoryReader:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read_range(self, uri: str, *, start: int, end: int) -> bytes:
        assert uri == "memory://caller.wav"
        return self.data[start:end]


def _source_wav() -> bytes:
    pcm = b"\x00\x20" * (16_000 * 3)
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(pcm)
    return output.getvalue()


async def test_report_builder_pins_every_judgment_to_audio_and_code_metrics() -> None:
    source = _source_wav()
    turns = tuple(
        ReportTurn(
            turn_id=f"user-{index}",
            sequence=index,
            role="user",
            transcript=f"Applicant answer {index}.",
            start_ms=500,
            end_ms=2_500,
            interrupted=False,
            audio_track="caller",
            audio_byte_start=44 + 16_000,
            audio_byte_end=44 + 80_000,
        )
        for index in range(1, 6)
    )
    metrics = DerivedMetrics(
        answers=(),
        response_latencies=(),
        avg_response_latency_ms=2_200,
        longest_response_latency_ms=3_200,
        avg_answer_duration_ms=6_000,
        filler_count=2,
        interruptions_received=1,
        barge_ins=0,
        longest_monologue_ms=6_000,
        dead_air_count=1,
        wpm=140,
    )
    selection = JudgeModelSelection(
        provider="azure",
        model_id="gpt-5.6-sol",
        params={"reasoning_effort": "xhigh"},
        pricing={},
        registry_version=2,
    )
    attempt = JudgeAttempt(
        selection=selection,
        attempt_number=1,
        status="succeeded",
        input_sha256="a" * 64,
        input_tokens=1_000,
        output_tokens=500,
        cost_microusd=20_000,
        latency_ms=12_000,
    )
    builder = ReportBuilder(ReportAudioService(MemoryReader(source)))
    assessment_payload = _assessment_payload()
    assessment_payload["dimensions"][0]["findings"][0]["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-finance-1",
            "corroboration_tier": "high",
            "direction": "lowers",
        }
    ]

    report = await builder.build(
        session_id="session-1",
        assessment=JudgeAssessment.model_validate(assessment_payload),
        metrics=metrics,
        turns=turns,
        manifest={
            "tracks": {
                "caller": {
                    "uri": "memory://caller.wav",
                    "sample_rate_hz": 16_000,
                    "sample_width_bytes": 2,
                }
            }
        },
        attempts=(attempt,),
        registry=ReportRegistryMeta(
            prompt_key="judge.f1",
            prompt_version=2,
            rubric_key="f1",
            rubric_version=1,
            rubric_definition={
                "dimensions": [
                    {"key": "intent_to_return", "weight": 0.10},
                    {"key": "financial_credibility", "weight": 0.10},
                    {"key": "academic_purpose_credibility", "weight": 0.10},
                    {"key": "consistency", "weight": 0.10},
                    {"key": "delivery", "weight": 0.60},
                ]
            },
        ),
    )

    assert report.readiness_score == 70
    assert {dimension.key: dimension.weight for dimension in report.dimensions} == {
        "intent_to_return": 0.10,
        "financial_credibility": 0.10,
        "academic_purpose_credibility": 0.10,
        "consistency": 0.10,
        "delivery": 0.60,
    }
    assert report.delivery_metrics.filler_count == 2
    assert len(report.audio_refs) == 5
    assert all(reference.peaks for reference in report.audio_refs.values())
    assert report.verdict.turning_point_ref.audio_ref_id in report.audio_refs
    assert report.verdict.outcome == "refused_214b"
    assert report.verdict.framing == (
        "In this simulation, this officer would have refused under 214(b)."
    )
    assert report.disclaimer.startswith("This is a practice simulation")
    assert report.dimensions[0].findings[0].corpus_grounding[0].model_dump() == {
        "heuristic_id": "heuristic-finance-1",
        "corroboration_tier": "high",
        "direction": "lowers",
        "language": "Widely reported refusal trigger.",
    }
    assert "claim" not in report.dimensions[0].findings[0].corpus_grounding[0].model_dump()

    legacy_report_v1 = report.model_dump(mode="json")
    for dimension in legacy_report_v1["dimensions"]:
        for finding in dimension["findings"]:
            finding.pop("corpus_grounding")

    parsed_legacy = ReportDocument.model_validate(legacy_report_v1)

    assert parsed_legacy.schema_version == "report.v1"
    assert all(
        finding.corpus_grounding == []
        for dimension in parsed_legacy.dimensions
        for finding in dimension.findings
    )
