from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Mapping
from types import SimpleNamespace

import pytest
from test_judge_schemas import _assessment_payload

from backend.app.judge.evaluator import (
    DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
    DEFAULT_FALLBACK_RESERVE_SECONDS,
    DEFAULT_TOTAL_BUDGET_SECONDS,
    JudgeEvaluator,
    JudgeModelSelection,
    JudgeProviderResult,
    JudgmentDelayed,
    _attempt_timeout_seconds,
    _budget_windows,
    _safe_error_detail,
    normalize_judge_artifact_assessment,
    validate_judge_artifact_safety,
)
from backend.app.judge.providers import ConfiguredJudgeProviderClient
from backend.app.judge.schemas import JudgeAssessment, ReferenceTarget, spoken_sentence_count


class SequencedJudgeClient:
    def __init__(self, outputs: list[object]) -> None:
        self.outputs = list(outputs)
        self.calls: list[tuple[str, str]] = []
        self.payloads: list[Mapping[str, object]] = []

    async def generate(self, *, selection, prompt, payload, response_schema):
        del prompt, response_schema
        self.calls.append((selection.provider, selection.model_id))
        self.payloads.append(payload)
        output = self.outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        return JudgeProviderResult(
            output=output,
            input_tokens=1_000,
            cached_input_tokens=200,
            output_tokens=400,
        )


def test_safe_validation_detail_preserves_actionable_server_constraint() -> None:
    detail = _safe_error_detail(
        ValueError("model answer is not grounded in the supplied case file: consistency"),
        phase="validation",
    )

    assert detail == "ValueError: every model answer must share a concrete case-file fact"


class BlockingPrimaryJudgeClient:
    def __init__(self, *, fallback_delay_seconds: float = 0.0) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fallback_delay_seconds = fallback_delay_seconds

    async def generate(self, *, selection, prompt, payload, response_schema):
        del prompt, payload, response_schema
        self.calls.append((selection.provider, selection.model_id))
        if selection.provider == "azure":
            await asyncio.Event().wait()
        if self.fallback_delay_seconds:
            await asyncio.sleep(self.fallback_delay_seconds)
        return JudgeProviderResult(output=_assessment_payload())


class TimeoutThenFallbackCorrectionClient:
    def __init__(self, *, fallback_outputs: list[object]) -> None:
        self.fallback_outputs = list(fallback_outputs)
        self.calls: list[tuple[str, str]] = []
        self.payloads: list[Mapping[str, object]] = []
        self.response_schemas: list[Mapping[str, object]] = []

    async def generate(self, *, selection, prompt, payload, response_schema):
        del prompt
        self.calls.append((selection.provider, selection.model_id))
        self.payloads.append(payload)
        self.response_schemas.append(response_schema)
        if selection.provider == "azure":
            await asyncio.Event().wait()
        output = self.fallback_outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        return JudgeProviderResult(output=output)


class _RawAzureResponses:
    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs

    async def create(self, **kwargs):
        del kwargs
        return SimpleNamespace(
            output_text=self.outputs.pop(0),
            usage=SimpleNamespace(
                input_tokens=1_000,
                output_tokens=400,
                input_tokens_details=SimpleNamespace(cached_tokens=200),
            ),
        )

    async def parse(self, **kwargs):
        del kwargs
        raise AssertionError("Azure judge output must not be parsed inside the SDK")


class AzureBoundaryThenFallbackClient:
    def __init__(self, azure_outputs: list[str]) -> None:
        self.calls: list[tuple[str, str]] = []
        self.azure = ConfiguredJudgeProviderClient(
            azure_endpoint="https://example.openai.azure.com",
            azure_api_key="configured",
            google_api_key="",
        )
        self.azure._azure_client = SimpleNamespace(responses=_RawAzureResponses(azure_outputs))

    async def generate(self, *, selection, prompt, payload, response_schema):
        self.calls.append((selection.provider, selection.model_id))
        if selection.provider == "azure":
            return await self.azure.generate(
                selection=selection,
                prompt=prompt,
                payload=payload,
                response_schema=response_schema,
            )
        return JudgeProviderResult(output=_assessment_payload())


def _targets() -> dict[str, ReferenceTarget]:
    return {
        f"user-{index}": ReferenceTarget(
            turn_id=f"user-{index}",
            start_ms=500,
            end_ms=2_500,
            playable=True,
        )
        for index in range(1, 6)
    }


def _payload() -> dict[str, object]:
    return {
        "session_id": "session-1",
        "case_file": {
            "finances": {
                "education_loan": "INR 38 lakh",
                "co_signer": "father",
            }
        },
    }


def _selection(provider: str, model_id: str) -> JudgeModelSelection:
    return JudgeModelSelection(
        provider=provider,
        model_id=model_id,
        params={"reasoning_effort": "xhigh"},
        pricing={
            "input_per_million": 5.0,
            "cached_input_per_million": 0.5,
            "output_per_million": 30.0,
        },
        registry_version=2,
    )


def _expected_trap_ids() -> tuple[str, ...]:
    return ("loan-conflict",)


def _payload_sha256(payload: Mapping[str, object]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def test_default_budget_preserves_transport_and_primary_validation_branches() -> None:
    assert DEFAULT_TOTAL_BUDGET_SECONDS == 120.0
    assert DEFAULT_ATTEMPT_TIMEOUT_SECONDS == 60.0
    assert DEFAULT_FALLBACK_RESERVE_SECONDS == 60.0
    windows = _budget_windows(
        total_budget_seconds=DEFAULT_TOTAL_BUDGET_SECONDS,
        fallback_reserve_seconds=DEFAULT_FALLBACK_RESERVE_SECONDS,
    )
    assert windows.primary_initial_seconds == 60.0
    assert windows.primary_correction_seconds == 30.0
    assert windows.final_fallback_seconds == 30.0

    # Transport failure skips the primary retry and gives the frontier fallback
    # its normal 60-second provider ceiling. A response that returns in 26 seconds
    # still leaves 34 seconds for a strict validation correction.
    assert (
        _attempt_timeout_seconds(
            attempt_limit_seconds=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
            remaining_seconds=60.0,
            reserved_seconds=0.0,
        )
        == 60.0
    )
    assert (
        _attempt_timeout_seconds(
            attempt_limit_seconds=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
            remaining_seconds=34.0,
            reserved_seconds=0.0,
        )
        == 34.0
    )

    # A primary validation failure retains the mandatory Azure correction and
    # still leaves a single 30-second Gemini fallback in the worst case.
    assert (
        _attempt_timeout_seconds(
            attempt_limit_seconds=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
            remaining_seconds=60.0,
            reserved_seconds=windows.final_fallback_seconds,
        )
        == 30.0
    )
    assert (
        _attempt_timeout_seconds(
            attempt_limit_seconds=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
            remaining_seconds=windows.final_fallback_seconds,
            reserved_seconds=0.0,
        )
        == 30.0
    )


def test_system_artifact_only_finding_is_neutralized_instead_of_scored() -> None:
    raw = _assessment_payload()
    raw["dimensions"][0]["score"] = 42
    raw["dimensions"][0]["findings"][0]["refs"] = [
        {"turn_id": "user-1", "start_ms": 1_000, "end_ms": 2_000}
    ]
    raw["dimensions"][0]["findings"][0]["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-1",
            "corroboration_tier": "medium",
            "direction": "lowers",
        }
    ]
    assessment = JudgeAssessment.model_validate(raw)
    payload = {
        "transcript": [
            {
                "turn_id": "user-1",
                "metadata": {"quality": "garbled"},
            }
        ],
        "transcript_of_record": {"overlap_segments": []},
    }

    normalized = normalize_judge_artifact_assessment(assessment, payload)

    finding = normalized.dimensions[0].findings[0]
    assert finding.severity == "audio_issue"
    assert finding.text == (
        "A system or audio artifact affected this cited moment. "
        "It was excluded from the applicant's assessment."
    )
    assert finding.drill_category == "audio_quality"
    assert finding.corpus_grounding == []
    assert normalized.dimensions[0].score == 85
    validate_judge_artifact_safety(normalized, payload)


def test_persisted_interruption_artifact_is_removed_even_with_another_warning() -> None:
    raw = _assessment_payload()
    dimension = raw["dimensions"][0]
    dimension["score"] = 25
    artifact_finding = dimension["findings"][0]
    artifact_finding["refs"] = [{"turn_id": "user-1", "start_ms": 1_000, "end_ms": 2_000}]
    genuine_warning = dict(artifact_finding)
    genuine_warning.update(
        {
            "text": "The return-plan answer lacked a concrete job target.",
            "refs": [{"turn_id": "user-2", "start_ms": 3_000, "end_ms": 4_000}],
        }
    )
    dimension["findings"].append(genuine_warning)
    assessment = JudgeAssessment.model_validate(raw)
    payload = {
        "transcript": [
            {
                "turn_id": "user-1",
                "transcript": "The audio cut out here.",
                "metadata": {"quality": "clear"},
            },
            {
                "turn_id": "user-2",
                "transcript": "I will return after graduation.",
                "metadata": {"quality": "clear"},
            },
        ],
        "events": [
            {
                "type": "officer_interruption",
                "occurred_ms": 2_000,
                "source": "runtime",
                "payload": {"start_ms": 900, "end_ms": 2_100},
            }
        ],
        "transcript_of_record": {"overlap_segments": []},
    }

    normalized = normalize_judge_artifact_assessment(assessment, payload)

    assert normalized.dimensions[0].findings[0].severity == "audio_issue"
    assert normalized.dimensions[0].findings[1].severity == "warning"
    assert normalized.dimensions[0].score == 65
    assert normalized.dimensions[0].summary.endswith(
        "System and audio artifact regions were excluded from this score."
    )
    validate_judge_artifact_safety(normalized, payload)


async def test_evaluator_accepts_artifact_exclusion_without_a_paid_retry() -> None:
    raw = _assessment_payload()
    raw["dimensions"][0]["score"] = 42
    client = SequencedJudgeClient([raw])
    evaluator = JudgeEvaluator(client)
    payload = {
        **_payload(),
        "transcript": [
            {
                "turn_id": "user-1",
                "metadata": {"quality": "clear"},
            }
        ],
        "transcript_of_record": {
            "overlap_segments": [
                {
                    "start_ms": 900,
                    "end_ms": 2_100,
                    "cause": "unplanned",
                }
            ]
        },
    }

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("gemini", "gemini-3.6-flash"),
        fallbacks=(),
        prompt="Judge against rubric f1.v1.",
        payload=payload,
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert client.calls == [("gemini", "gemini-3.6-flash")]
    assert [attempt.status for attempt in attempts] == ["succeeded"]
    assert assessment.dimensions[0].score == 85
    assert assessment.dimensions[0].findings[0].severity == "audio_issue"


async def test_evaluator_repairs_model_answer_shape_and_grounding_without_a_paid_retry() -> None:
    raw = _assessment_payload()
    finding = raw["dimensions"][4]["findings"][0]
    finding["model_answer"] = "Keep the answer concise"
    finding["refs"] = [{"turn_id": "user-5", "start_ms": 1_000, "end_ms": 2_000} for _ in range(7)]
    client = SequencedJudgeClient([raw])
    evaluator = JudgeEvaluator(client)

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("gemini", "gemini-3.6-flash"),
        fallbacks=(),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    repaired = assessment.dimensions[4].findings[0]
    assert client.calls == [("gemini", "gemini-3.6-flash")]
    assert [attempt.status for attempt in attempts] == ["succeeded"]
    assert len(repaired.refs) == 1
    assert repaired.model_answer.count(".") == 2
    assert "38 lakh" in repaired.model_answer


async def test_evaluator_repairs_sentence_count_and_untriggered_grounding_in_one_call() -> None:
    raw = _assessment_payload()
    finding = raw["dimensions"][1]["findings"][0]
    finding["model_answer"] = "My father earns INR 38.5 lakh annually."
    finding["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-intent-1",
            "corroboration_tier": "anecdotal",
            "direction": "unknown",
        },
        {
            "heuristic_id": "unknown-heuristic",
            "corroboration_tier": "high",
            "direction": "raises",
        },
    ]
    client = SequencedJudgeClient([raw])
    evaluator = JudgeEvaluator(client)
    payload = {
        **_payload(),
        "transcript": [
            {
                "turn_id": "user-2",
                "role": "user",
                "transcript": "My education loan is INR 38 lakh.",
            }
        ],
        "corpus_heuristics": [
            {
                "heuristic_id": "heuristic-intent-1",
                "corroboration_tier": "medium",
                "direction": "lowers",
                "answer_signals": ["launch my company"],
                "exclusions": [],
            }
        ],
    }

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("gemini", "gemini-3.6-flash"),
        fallbacks=(),
        prompt="Judge against rubric f1.v1.",
        payload=payload,
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    repaired = assessment.dimensions[1].findings[0]
    assert client.calls == [("gemini", "gemini-3.6-flash")]
    assert [attempt.status for attempt in attempts] == ["succeeded"]
    assert "38 lakh" in repaired.model_answer
    assert spoken_sentence_count(repaired.model_answer) == 2
    assert repaired.corpus_grounding == []


async def test_evaluator_canonicalizes_corpus_tier_without_paid_retry() -> None:
    invalid = _assessment_payload()
    invalid["dimensions"][0]["findings"][0]["corpus_grounding"] = [
        {
            "heuristic_id": "heuristic-intent-1",
            "corroboration_tier": "medium",
            "direction": "lowers",
        }
    ]
    client = SequencedJudgeClient([invalid])
    evaluator = JudgeEvaluator(client)
    payload = {
        **_payload(),
        "transcript": [
            {
                "turn_id": "user-1",
                "role": "user",
                "transcript": "I will return to India after graduation.",
            }
        ],
        "corpus_heuristics": [
            {
                "heuristic_id": "heuristic-intent-1",
                "corroboration_tier": "high",
                "direction": "lowers",
                "answer_signals": ["return to India"],
                "exclusions": [],
            }
        ],
    }

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("gemini", "gemini-3.6-flash"),
        fallbacks=(),
        prompt="Judge against rubric f1.v1.",
        payload=payload,
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert client.calls == [("gemini", "gemini-3.6-flash")]
    assert [attempt.status for attempt in attempts] == ["succeeded"]
    assert assessment.dimensions[0].findings[0].corpus_grounding[0].corroboration_tier == ("high")


def test_patna_origin_and_delhi_family_location_cannot_be_validated_as_contradiction() -> None:
    raw = _assessment_payload()
    consistency = next(
        dimension for dimension in raw["dimensions"] if dimension["key"] == "consistency"
    )
    consistency["findings"][0].update(
        {
            "text": (
                'The statements "I am from Patna, Bihar" and '
                '"my family is based in Delhi NCR" are inconsistent.'
            ),
            "refs": [
                {"turn_id": "user-1", "start_ms": 1_000, "end_ms": 2_000},
                {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
            ],
        }
    )
    assessment = JudgeAssessment.model_validate(raw)

    with pytest.raises(ValueError, match="not inherently contradictory"):
        validate_judge_artifact_safety(assessment, {})


def test_contradiction_quotes_must_exist_in_their_cited_canonical_turns() -> None:
    raw = _assessment_payload()
    consistency = next(
        dimension for dimension in raw["dimensions"] if dimension["key"] == "consistency"
    )
    consistency["findings"][0].update(
        {
            "text": (
                'The statements "My education loan is INR 38 lakh" and '
                '"My education loan is INR 52 lakh" are contradictory.'
            ),
            "refs": [
                {"turn_id": "user-1", "start_ms": 1_000, "end_ms": 2_000},
                {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
            ],
        }
    )
    assessment = JudgeAssessment.model_validate(raw)
    payload = {
        "transcript": [
            {
                "turn_id": "user-1",
                "transcript": "My education loan is INR 38 lakh.",
                "metadata": {"quality": "clear"},
            },
            {
                "turn_id": "user-2",
                "transcript": "My father is the co-signer.",
                "metadata": {"quality": "clear"},
            },
        ]
    }

    with pytest.raises(ValueError, match="must exist in cited transcript turns"):
        validate_judge_artifact_safety(assessment, payload)


def test_synonym_labels_cannot_turn_compatible_location_claims_into_a_contradiction() -> None:
    raw = _assessment_payload()
    consistency = next(
        dimension for dimension in raw["dimensions"] if dimension["key"] == "consistency"
    )
    consistency["findings"][0].update(
        {
            "text": (
                'The birthplace and residence claims "I grew up in Patna, Bihar" and '
                '"my parents reside in Delhi NCR" are inconsistent.'
            ),
            "refs": [
                {"turn_id": "user-1", "start_ms": 1_000, "end_ms": 2_000},
                {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
            ],
        }
    )
    assessment = JudgeAssessment.model_validate(raw)
    payload = {
        "transcript": [
            {
                "turn_id": "user-1",
                "transcript": "I grew up in Patna, Bihar.",
                "metadata": {"quality": "clear"},
            },
            {
                "turn_id": "user-2",
                "transcript": "My parents reside in Delhi NCR.",
                "metadata": {"quality": "clear"},
            },
        ]
    }

    with pytest.raises(ValueError, match="not semantically incompatible"):
        validate_judge_artifact_safety(assessment, payload)


def test_same_fact_numeric_claims_are_accepted_as_contradiction_evidence() -> None:
    raw = _assessment_payload()
    consistency = next(
        dimension for dimension in raw["dimensions"] if dimension["key"] == "consistency"
    )
    consistency["findings"][0].update(
        {
            "text": (
                'The statements "My education loan is INR 38 lakh" and '
                '"My education loan is INR 52 lakh" are contradictory.'
            ),
            "refs": [
                {"turn_id": "user-1", "start_ms": 1_000, "end_ms": 2_000},
                {"turn_id": "user-2", "start_ms": 1_000, "end_ms": 2_000},
            ],
        }
    )
    assessment = JudgeAssessment.model_validate(raw)
    payload = {
        "transcript": [
            {
                "turn_id": "user-1",
                "transcript": "My education loan is INR 38 lakh.",
                "metadata": {"quality": "clear"},
            },
            {
                "turn_id": "user-2",
                "transcript": "My education loan is INR 52 lakh.",
                "metadata": {"quality": "clear"},
            },
        ]
    }

    validate_judge_artifact_safety(assessment, payload)


async def test_azure_timeout_then_invalid_fallback_retries_with_safe_hint() -> None:
    secret = "prior-output-must-not-be-replayed"
    client = TimeoutThenFallbackCorrectionClient(
        fallback_outputs=[{"invalid": secret}, _assessment_payload()]
    )
    evaluator = JudgeEvaluator(
        client,
        attempt_timeout_seconds=0.02,
        total_budget_seconds=0.07,
        fallback_reserve_seconds=0.045,
    )
    original_payload = _payload()

    assessment, attempts = await asyncio.wait_for(
        evaluator.evaluate(
            primary=_selection("azure", "gpt-5.6-sol"),
            fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
            prompt="Judge against rubric f1.v1.",
            payload=original_payload,
            reference_targets=_targets(),
            expected_trap_ids=_expected_trap_ids(),
        ),
        timeout=0.2,
    )

    assert assessment.verdict.outcome == "refused_214b"
    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in attempts] == [
        "failed",
        "validation_failed",
        "succeeded",
    ]
    assert "validation_retry" not in client.payloads[0]
    assert "validation_retry" not in client.payloads[1]
    retry = client.payloads[2]["validation_retry"]
    assert retry == {
        "prior_attempt": {
            "status": "validation_failed",
            "error_code": "ValidationError",
            "error_detail": attempts[1].error_detail,
        },
        "instruction": (
            "Regenerate the entire JSON response from scratch. Obey every response "
            "schema and judge constraint. Return only the complete corrected JSON object."
        ),
    }
    assert secret not in json.dumps(retry)
    assert original_payload == _payload()
    assert client.response_schemas[1] == client.response_schemas[2]
    assert [attempt.input_sha256 for attempt in attempts] == [
        _payload_sha256(client.payloads[0]),
        _payload_sha256(client.payloads[1]),
        _payload_sha256(client.payloads[2]),
    ]
    assert attempts[1].input_sha256 != attempts[2].input_sha256


async def test_adversarial_extra_key_is_sanitized_before_persistence_and_retry() -> None:
    secret = "api-key-secret-in-extra-field"
    invalid = _assessment_payload()
    invalid["dimensions"][0]["findings"][0][secret] = "attacker-controlled"
    client = SequencedJudgeClient([invalid, _assessment_payload()])
    evaluator = JudgeEvaluator(client)

    _, attempts = await evaluator.evaluate(
        primary=_selection("azure", "gpt-5.6-sol"),
        fallbacks=(),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert [attempt.status for attempt in attempts] == [
        "validation_failed",
        "succeeded",
    ]
    assert attempts[0].error_detail is not None
    assert "dimensions.0.findings.0.<unknown-field>:extra_forbidden" in (attempts[0].error_detail)
    assert secret not in attempts[0].error_detail
    assert secret not in json.dumps(client.payloads[1])
    assert attempts[0].input_sha256 == _payload_sha256(client.payloads[0])
    assert attempts[1].input_sha256 == _payload_sha256(client.payloads[1])
    assert attempts[0].input_sha256 != attempts[1].input_sha256


async def test_exhausted_fallback_validation_retry_surfaces_delayed_report() -> None:
    client = SequencedJudgeClient(
        [TimeoutError("azure timed out"), {"invalid": 1}, {"still_invalid": 2}]
    )
    evaluator = JudgeEvaluator(client)

    with pytest.raises(JudgmentDelayed) as delayed:
        await evaluator.evaluate(
            primary=_selection("azure", "gpt-5.6-sol"),
            fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
            prompt="Judge against rubric f1.v1.",
            payload=_payload(),
            reference_targets=_targets(),
            expected_trap_ids=_expected_trap_ids(),
        )

    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in delayed.value.attempts] == [
        "failed",
        "validation_failed",
        "validation_failed",
    ]
    assert "validation_retry" not in client.payloads[1]
    assert client.payloads[2]["validation_retry"]["prior_attempt"]["status"] == (
        "validation_failed"
    )


async def test_primary_validation_branch_retries_primary_then_uses_one_fallback() -> None:
    client = SequencedJudgeClient(
        [
            {"primary": "invalid"},
            {"primary_retry": "invalid"},
            {"fallback": "invalid"},
            _assessment_payload(),
        ]
    )
    evaluator = JudgeEvaluator(client)

    with pytest.raises(JudgmentDelayed) as delayed:
        await evaluator.evaluate(
            primary=_selection("azure", "gpt-5.6-sol"),
            fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
            prompt="Judge against rubric f1.v1.",
            payload=_payload(),
            reference_targets=_targets(),
            expected_trap_ids=_expected_trap_ids(),
        )

    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in delayed.value.attempts] == [
        "validation_failed",
        "validation_failed",
        "validation_failed",
    ]
    assert len(client.outputs) == 1


async def test_primary_validation_failure_retries_then_uses_fallback() -> None:
    client = SequencedJudgeClient(
        [
            {"not": "a report"},
            json.dumps({"still": "invalid"}),
            _assessment_payload(),
        ]
    )
    evaluator = JudgeEvaluator(client)

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("azure", "gpt-5.6-sol"),
        fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert assessment.verdict.outcome == "refused_214b"
    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in attempts] == [
        "validation_failed",
        "validation_failed",
        "succeeded",
    ]
    assert attempts[-1].cost_microusd == 16_100


async def test_raw_azure_validation_failures_retry_once_with_usage_then_fallback() -> None:
    secret = "completed-response-secret"
    unsafe_output = _assessment_payload()
    unsafe_output["verdict"]["officer_note"] = (
        f"This is legal advice and contains api_key={secret}. "
        "The simulated decision should not contain either claim."
    )
    unknown_reference_output = _assessment_payload()
    unknown_reference_output["verdict"]["turning_point_ref"]["turn_id"] = secret
    client = AzureBoundaryThenFallbackClient(
        [
            json.dumps(unsafe_output),
            json.dumps(unknown_reference_output),
        ]
    )
    evaluator = JudgeEvaluator(client)

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("azure", "gpt-5.6-sol"),
        fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert assessment.verdict.outcome == "refused_214b"
    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in attempts] == [
        "validation_failed",
        "validation_failed",
        "succeeded",
    ]
    assert [attempt.cost_microusd for attempt in attempts[:2]] == [16_100, 16_100]
    assert [attempt.input_tokens for attempt in attempts[:2]] == [1_000, 1_000]
    assert [attempt.cached_input_tokens for attempt in attempts[:2]] == [200, 200]
    assert [attempt.output_tokens for attempt in attempts[:2]] == [400, 400]
    assert [attempt.error_code for attempt in attempts[:2]] == ["ValidationError", "ValueError"]
    assert all(secret not in (attempt.error_detail or "") for attempt in attempts)
    assert "root:value_error" in (attempts[0].error_detail or "")


async def test_transport_failure_error_detail_never_echoes_provider_secrets() -> None:
    secret = "transport-secret-123"
    client = SequencedJudgeClient(
        [
            RuntimeError(f"Azure request failed api_key={secret} Authorization=Bearer {secret}"),
            _assessment_payload(),
        ]
    )
    evaluator = JudgeEvaluator(client)

    _, attempts = await evaluator.evaluate(
        primary=_selection("azure", "gpt-5.6-sol"),
        fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert attempts[0].status == "failed"
    assert attempts[0].error_code == "RuntimeError"
    assert secret not in (attempts[0].error_detail or "")


async def test_primary_transport_failure_falls_back_without_retrying_primary() -> None:
    client = SequencedJudgeClient([RuntimeError("primary unavailable"), _assessment_payload()])
    evaluator = JudgeEvaluator(client)

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("azure", "gpt-5.6-sol"),
        fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert assessment.verdict.outcome == "refused_214b"
    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in attempts] == ["failed", "succeeded"]


async def test_hung_primary_gives_fallback_full_attempt_ceiling_within_budget() -> None:
    client = BlockingPrimaryJudgeClient(fallback_delay_seconds=0.05)
    evaluator = JudgeEvaluator(
        client,
        attempt_timeout_seconds=0.06,
        total_budget_seconds=0.10,
        fallback_reserve_seconds=0.07,
    )

    assessment, attempts = await asyncio.wait_for(
        evaluator.evaluate(
            primary=_selection("azure", "gpt-5.6-sol"),
            fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
            prompt="Judge against rubric f1.v1.",
            payload=_payload(),
            reference_targets=_targets(),
            expected_trap_ids=_expected_trap_ids(),
        ),
        timeout=0.5,
    )

    assert assessment.verdict.outcome == "refused_214b"
    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert [attempt.status for attempt in attempts] == ["failed", "succeeded"]
    assert attempts[0].error_code == "TimeoutError"


async def test_absolute_deadline_bounds_primary_and_fallback_calls() -> None:
    client = BlockingPrimaryJudgeClient(fallback_delay_seconds=1.0)
    evaluator = JudgeEvaluator(
        client,
        attempt_timeout_seconds=1.0,
        total_budget_seconds=1.0,
        fallback_reserve_seconds=0.5,
    )
    started = time.monotonic()

    with pytest.raises(JudgmentDelayed) as delayed:
        await evaluator.evaluate(
            primary=_selection("azure", "gpt-5.6-sol"),
            fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
            prompt="Judge against rubric f1.v1.",
            payload=_payload(),
            reference_targets=_targets(),
            expected_trap_ids=_expected_trap_ids(),
            deadline_monotonic=started + 0.05,
        )

    assert time.monotonic() - started < 0.10
    assert client.calls == [
        ("azure", "gpt-5.6-sol"),
        ("gemini", "gemini-3.1-pro-preview"),
    ]
    assert delayed.value.attempts[-1].error_code in {
        "TimeoutError",
        "JudgmentBudgetExceeded",
    }


async def test_exhausted_primary_and_fallback_surface_delayed_report() -> None:
    client = SequencedJudgeClient(
        [RuntimeError("primary unavailable"), RuntimeError("fallback down")]
    )
    evaluator = JudgeEvaluator(client)

    with pytest.raises(JudgmentDelayed) as delayed:
        await evaluator.evaluate(
            primary=_selection("azure", "gpt-5.6-sol"),
            fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
            prompt="Judge against rubric f1.v1.",
            payload=_payload(),
            reference_targets=_targets(),
            expected_trap_ids=_expected_trap_ids(),
        )

    assert len(delayed.value.attempts) == 2
    assert delayed.value.attempts[0].status == "failed"


async def test_plan_traps_require_exact_ids_and_allow_explicit_not_observed() -> None:
    missing = _assessment_payload()
    missing["traps"] = []
    wrong = _assessment_payload()
    wrong["traps"][0]["id"] = "invented-trap"
    not_observed = _assessment_payload()
    not_observed["traps"][0].update(
        outcome="not_observed",
        detail="The interview ended before this trap was reached.",
        applicant_statement="No applicant answer was observed.",
        refs=[],
    )
    client = SequencedJudgeClient([missing, wrong, not_observed])
    evaluator = JudgeEvaluator(client)

    assessment, attempts = await evaluator.evaluate(
        primary=_selection("azure", "gpt-5.6-sol"),
        fallbacks=(_selection("gemini", "gemini-3.1-pro-preview"),),
        prompt="Judge against rubric f1.v1.",
        payload=_payload(),
        reference_targets=_targets(),
        expected_trap_ids=_expected_trap_ids(),
    )

    assert assessment.traps[0].id == "loan-conflict"
    assert assessment.traps[0].outcome == "not_observed"
    assert assessment.traps[0].refs == []
    assert [attempt.status for attempt in attempts] == [
        "validation_failed",
        "validation_failed",
        "succeeded",
    ]
