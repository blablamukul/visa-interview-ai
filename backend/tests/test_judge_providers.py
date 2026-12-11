from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from google.genai._transformers import t_schema
from test_judge_schemas import _assessment_payload

from backend.app.judge.evaluator import JudgeModelSelection
from backend.app.judge.providers import ConfiguredJudgeProviderClient
from backend.app.judge.schemas import JudgeAssessment


def _selection(provider: str, model_id: str) -> JudgeModelSelection:
    return JudgeModelSelection(
        provider=provider,
        model_id=model_id,
        params={"thinking_level": "high"},
        pricing={},
    )


class _GeminiModels:
    def __init__(self, assessment: JudgeAssessment) -> None:
        self.assessment = assessment
        self.calls: list[dict[str, object]] = []

    async def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            parsed=None,
            text=json.dumps(self.assessment.model_dump(mode="json")),
            usage_metadata=SimpleNamespace(
                prompt_token_count=1_000,
                candidates_token_count=400,
                thoughts_token_count=200,
                cached_content_token_count=100,
            ),
        )


class _GeminiClient:
    def __init__(self, assessment: JudgeAssessment) -> None:
        self.models = _GeminiModels(assessment)
        self.aio = SimpleNamespace(models=self.models)


class _AzureResponses:
    def __init__(self, output: str, *, forbid_parse: bool = False) -> None:
        self.output = output
        self.forbid_parse = forbid_parse
        self.calls: list[dict[str, object]] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            output_text=self.output,
            usage=SimpleNamespace(
                input_tokens=1_000,
                output_tokens=400,
                input_tokens_details=SimpleNamespace(cached_tokens=100),
            ),
        )

    async def parse(self, **kwargs):
        del kwargs
        if self.forbid_parse:
            raise AssertionError("Azure judge output must not be parsed inside the SDK")
        raise AssertionError("unexpected responses.parse call")


class _AzureClient:
    def __init__(self, output: str, *, forbid_parse: bool = False) -> None:
        self.responses = _AzureResponses(output, forbid_parse=forbid_parse)


async def test_gemini_uses_sdk_compatible_report_schema_and_returns_json() -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    gemini = _GeminiClient(assessment)
    client = ConfiguredJudgeProviderClient(
        azure_endpoint="",
        azure_api_key="",
        google_api_key="configured",
    )
    client._gemini_client = gemini

    result = await client.generate(
        selection=_selection("gemini", "gemini-3.1-pro-preview"),
        prompt="Judge against rubric f1.v1.",
        payload={"session_id": "session-1"},
        response_schema=JudgeAssessment.model_json_schema(),
    )

    config = gemini.models.calls[0]["config"]
    assert t_schema(None, config.response_schema) is not None
    assert "exclusiveMinimum" not in json.dumps(config.response_schema)
    assert "additionalProperties" not in json.dumps(config.response_schema)
    assert "minLength" not in json.dumps(config.response_schema)
    assert "maxItems" not in json.dumps(config.response_schema)
    assert config.response_json_schema is None
    assert JudgeAssessment.model_validate_json(result.output) == assessment


async def test_azure_transport_timeout_matches_the_judge_attempt_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assessment = JudgeAssessment.model_validate(_assessment_payload())
    constructor_kwargs: dict[str, object] = {}

    def build_client(**kwargs):
        constructor_kwargs.update(kwargs)
        return _AzureClient(json.dumps(assessment.model_dump(mode="json")))

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(AsyncOpenAI=build_client))
    client = ConfiguredJudgeProviderClient(
        azure_endpoint="https://example.openai.azure.com",
        azure_api_key="configured",
        google_api_key="",
    )

    await client.generate(
        selection=_selection("azure", "gpt-5.6-sol"),
        prompt="Judge against rubric f1.v1.",
        payload={"session_id": "session-1"},
        response_schema=JudgeAssessment.model_json_schema(),
    )

    assert constructor_kwargs["timeout"] == 60.0
    assert constructor_kwargs["max_retries"] == 0


async def test_azure_returns_raw_invalid_json_and_usage_without_sdk_validation() -> None:
    raw_output = json.dumps({"api_key": "provider-secret", "not": "a judge report"})
    azure = _AzureClient(raw_output, forbid_parse=True)
    client = ConfiguredJudgeProviderClient(
        azure_endpoint="https://example.openai.azure.com",
        azure_api_key="configured",
        google_api_key="",
    )
    client._azure_client = azure

    result = await client.generate(
        selection=JudgeModelSelection(
            provider="azure",
            model_id="gpt-5.6-sol",
            params={"reasoning_effort": "xhigh", "verbosity": "high"},
            pricing={},
        ),
        prompt="Judge against rubric f1.v1.",
        payload={"session_id": "session-1"},
        response_schema=JudgeAssessment.model_json_schema(),
    )

    assert result.output == raw_output
    assert result.input_tokens == 1_000
    assert result.cached_input_tokens == 100
    assert result.output_tokens == 400
    request = azure.responses.calls[0]
    assert request["reasoning"] == {"effort": "xhigh"}
    assert request["text"] == {
        "format": {
            "type": "json_schema",
            "name": "JudgeAssessment",
            "strict": True,
            "schema": JudgeAssessment.model_json_schema(),
        },
        "verbosity": "high",
    }
