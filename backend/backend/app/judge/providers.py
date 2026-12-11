from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from backend.app.judge.evaluator import (
    DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
    JudgeModelSelection,
    JudgeProviderResult,
)
from backend.app.judge.schemas import JudgeAssessment


class ConfiguredJudgeProviderClient:
    """Call the configured Azure Responses or Gemini structured-output model."""

    def __init__(
        self,
        *,
        azure_endpoint: str,
        azure_api_key: str,
        google_api_key: str,
    ) -> None:
        self._azure_endpoint = azure_endpoint.strip().rstrip("/")
        self._azure_api_key = azure_api_key
        self._google_api_key = google_api_key
        self._azure_client: Any | None = None
        self._gemini_client: Any | None = None

    async def generate(
        self,
        *,
        selection: JudgeModelSelection,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult:
        provider = selection.provider.strip().casefold()
        if provider == "azure":
            return await self._generate_azure(
                selection=selection,
                prompt=prompt,
                payload=payload,
                response_schema=response_schema,
            )
        if provider == "gemini":
            return await self._generate_gemini(
                selection=selection,
                prompt=prompt,
                payload=payload,
                response_schema=response_schema,
            )
        raise ValueError(f"unsupported judge provider: {selection.provider}")

    async def close(self) -> None:
        if self._azure_client is not None:
            await self._azure_client.close()
        if self._gemini_client is not None:
            await self._gemini_client.aio.aclose()

    async def _generate_azure(
        self,
        *,
        selection: JudgeModelSelection,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult:
        if not self._azure_endpoint or not self._azure_api_key:
            raise RuntimeError("Azure judge credentials are not configured")
        if self._azure_client is None:
            from openai import AsyncOpenAI

            self._azure_client = AsyncOpenAI(
                api_key=self._azure_api_key,
                base_url=f"{self._azure_endpoint}/openai/v1/",
                timeout=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
                max_retries=0,
            )
        reasoning_effort = (
            str(
                selection.params.get("reasoning_effort")
                or selection.params.get("thinking_level")
                or "xhigh"
            )
            .strip()
            .casefold()
        )
        if reasoning_effort == "extra-high":
            reasoning_effort = "xhigh"
        request: dict[str, Any] = {
            "model": selection.model_id,
            "instructions": prompt,
            "input": json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str),
            "reasoning": {"effort": reasoning_effort},
            "store": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": JudgeAssessment.__name__,
                    "strict": True,
                    "schema": dict(response_schema),
                }
            },
        }
        max_output_tokens = selection.params.get("max_output_tokens")
        if isinstance(max_output_tokens, int) and max_output_tokens > 0:
            request["max_output_tokens"] = max_output_tokens
        verbosity = str(selection.params.get("verbosity") or "").strip().casefold()
        if verbosity in {"low", "medium", "high"}:
            request["text"]["verbosity"] = verbosity
        response = await self._azure_client.responses.create(**request)
        output = response.output_text or "{}"
        usage = response.usage
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        input_details = getattr(usage, "input_tokens_details", None)
        cached_tokens = int(getattr(input_details, "cached_tokens", 0) or 0)
        return JudgeProviderResult(
            output=output,
            input_tokens=input_tokens,
            cached_input_tokens=cached_tokens,
            output_tokens=output_tokens,
        )

    async def _generate_gemini(
        self,
        *,
        selection: JudgeModelSelection,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult:
        if not self._google_api_key:
            raise RuntimeError("Gemini judge credentials are not configured")
        if self._gemini_client is None:
            from google import genai

            self._gemini_client = genai.Client(api_key=self._google_api_key)
        from google.genai import types

        config_values: dict[str, Any] = {
            "system_instruction": prompt,
            "response_mime_type": "application/json",
            "response_schema": _gemini_response_schema(response_schema),
        }
        for key in ("temperature", "max_output_tokens", "top_p", "top_k"):
            if key in selection.params:
                config_values[key] = selection.params[key]
        thinking_level = selection.params.get("thinking_level")
        if thinking_level is not None:
            config_values["thinking_config"] = {
                "thinking_level": str(thinking_level).strip().upper()
            }
        response = await self._gemini_client.aio.models.generate_content(
            model=selection.model_id,
            contents=json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str),
            config=types.GenerateContentConfig(**config_values),
        )
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, JudgeAssessment):
            output: Mapping[str, Any] | str = parsed.model_dump(mode="json")
        elif isinstance(parsed, Mapping):
            output = dict(parsed)
        else:
            output = response.text or "{}"
        usage = getattr(response, "usage_metadata", None)
        input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0) + int(
            getattr(usage, "thoughts_token_count", 0) or 0
        )
        cached_tokens = int(getattr(usage, "cached_content_token_count", 0) or 0)
        return JudgeProviderResult(
            output=output,
            input_tokens=input_tokens,
            cached_input_tokens=cached_tokens,
            output_tokens=output_tokens,
        )


def _gemini_response_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Keep Gemini's provider schema structural; final validation remains strict."""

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

        sanitized = {
            str(key): sanitize(item) for key, item in value.items() if key not in unsupported
        }
        return sanitized

    return sanitize(schema)
