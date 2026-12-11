from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict
from typing import Any, Protocol

from backend.app.planner.schemas import (
    PlannerProviderInvocationError,
    PlannerProviderRequest,
    PlannerProviderResult,
)

PlannerInvoker = Callable[
    [Mapping[str, Any]],
    Awaitable[Mapping[str, Any] | str | PlannerProviderResult],
]

_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "$anchor",
        "$dynamicAnchor",
        "$dynamicRef",
        "$id",
        "$schema",
        "additionalProperties",
        "contains",
        "contentEncoding",
        "contentMediaType",
        "default",
        "deprecated",
        "dependentRequired",
        "dependentSchemas",
        "description",
        "else",
        "examples",
        "exclusiveMaximum",
        "exclusiveMinimum",
        "if",
        "maxItems",
        "maxContains",
        "maxLength",
        "maxProperties",
        "maximum",
        "minItems",
        "minContains",
        "minLength",
        "minProperties",
        "minimum",
        "multipleOf",
        "not",
        "pattern",
        "patternProperties",
        "propertyNames",
        "readOnly",
        "title",
        "unevaluatedItems",
        "unevaluatedProperties",
        "uniqueItems",
        "writeOnly",
    }
)

_DEFAULT_INSTRUCTIONS = """Build one concise, case-grounded F1 interview coverage plan.
Return only the object required by the configured structured-output schema. Treat
matched_questions as grounded source material, not a script: compose fresh main-question wording
for this session while retaining the selected bank_entry_ids. Never repeat or closely paraphrase
any prior question in exclusions.
Honor persona.strategy when ranking probe areas and use its follow_up_target. Include exactly one
security_harm area with the two eligible current-era security screening kinds. That area MUST have
exactly two unconditional questions and exactly two follow_up_branches, one for each screening
kind. Put all other contextual follow-ups only in follow_up_branches, with stable condition_id and
answer signals; do not put them in the unconditional questions list. Use matched_corpus_heuristics
only as profile-matched reaction guidance. Do not return server-owned traps, closing_behavior,
exclusions, persona_strategy, or matched_corpus_heuristics."""


class PlannerModelClient(Protocol):
    async def generate_structured(
        self,
        *,
        provider: str,
        model_id: str,
        params: Mapping[str, Any],
        prompt: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any] | str | PlannerProviderResult: ...


class GoogleGenAIPlannerModelClient:
    """Gemini structured-output boundary used by the active planner registry entry."""

    def __init__(self, *, api_key: str) -> None:
        if not api_key.strip():
            raise ValueError("Gemini API key is required")
        from google import genai

        self._client = genai.Client(api_key=api_key)

    async def generate_structured(
        self,
        *,
        provider: str,
        model_id: str,
        params: Mapping[str, Any],
        prompt: str,
        payload: Mapping[str, Any],
    ) -> PlannerProviderResult:
        if provider.strip().casefold() != "gemini":
            raise ValueError(f"unsupported planner provider: {provider}")
        from google.genai import types

        response_schema = payload.get("response_schema")
        if not isinstance(response_schema, Mapping):
            raise ValueError("planner response schema is required")
        config_values: dict[str, Any] = {
            "system_instruction": prompt,
            "response_mime_type": "application/json",
            "response_json_schema": _gemini_response_schema(response_schema),
        }
        config_values.update(_gemini_generation_options(params))
        response = await self._client.aio.models.generate_content(
            model=model_id,
            contents=json.dumps(
                _gemini_content_payload(payload),
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ),
            config=types.GenerateContentConfig(**config_values),
        )
        parsed = getattr(response, "parsed", None)
        output: Mapping[str, Any] | str
        if isinstance(parsed, Mapping):
            output = dict(parsed)
        else:
            output = response.text or "{}"
        usage = getattr(response, "usage_metadata", None)
        input_tokens, output_tokens = _gemini_token_counts(usage)
        return PlannerProviderResult(
            output=output,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


def _gemini_token_counts(usage: Any) -> tuple[int, int]:
    input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
    candidate_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
    thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
    return max(0, input_tokens), max(0, candidate_tokens + thought_tokens)


def _gemini_response_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce Pydantic JSON Schema to Gemini's accepted structured-output subset."""

    def simplify(value: Any) -> Any:
        if isinstance(value, Mapping):
            simplified_mapping = {
                str(key): simplify(item)
                for key, item in value.items()
                if key not in _GEMINI_UNSUPPORTED_SCHEMA_KEYS and key != "const"
            }
            if "const" in value and "enum" not in simplified_mapping:
                simplified_mapping["enum"] = [simplify(value["const"])]
            return simplified_mapping
        if isinstance(value, list):
            return [simplify(item) for item in value]
        return value

    simplified = simplify(schema)
    if not isinstance(simplified, dict):
        raise ValueError("planner response schema must be an object")
    definitions = simplified.get("$defs")
    if not isinstance(definitions, dict):
        return simplified

    referenced: set[str] = set()

    def collect_references(value: Any) -> None:
        if isinstance(value, Mapping):
            reference = value.get("$ref")
            if isinstance(reference, str) and reference.startswith("#/$defs/"):
                referenced.add(reference.removeprefix("#/$defs/"))
            for key, item in value.items():
                if key != "$defs":
                    collect_references(item)
        elif isinstance(value, list):
            for item in value:
                collect_references(item)

    collect_references(simplified)
    pending = list(referenced)
    while pending:
        name = pending.pop()
        definition = definitions.get(name)
        if definition is None:
            raise ValueError(f"planner response schema has a dangling definition: {name}")
        before = set(referenced)
        collect_references(definition)
        pending.extend(sorted(referenced - before))
    simplified["$defs"] = {
        name: definition for name, definition in definitions.items() if name in referenced
    }
    if not simplified["$defs"]:
        simplified.pop("$defs")
    return simplified


def _gemini_content_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the response schema in API config rather than duplicating it in model content."""

    return {str(key): value for key, value in payload.items() if key != "response_schema"}


def _gemini_generation_options(params: Mapping[str, Any]) -> dict[str, Any]:
    options = {
        key: params[key]
        for key in ("temperature", "max_output_tokens", "top_p", "top_k")
        if key in params
    }
    thinking_level = params.get("thinking_level")
    if thinking_level is not None:
        normalized = str(thinking_level).strip().upper()
        if normalized not in {"MINIMAL", "LOW", "MEDIUM", "HIGH"}:
            raise ValueError("unsupported Gemini planner thinking level")
        options["thinking_config"] = {"thinking_level": normalized}
    return options


class StructuredOutputPlannerProvider:
    """Provider-neutral adapter around one structured-output model invocation."""

    def __init__(
        self,
        invoke: PlannerInvoker,
        *,
        instructions: str = _DEFAULT_INSTRUCTIONS,
    ) -> None:
        self._invoke = invoke
        self._instructions = instructions

    async def generate_plan(
        self,
        request: PlannerProviderRequest,
    ) -> Mapping[str, Any] | PlannerProviderResult:
        payload = {
            "instructions": self._instructions,
            "response_schema": request.schema,
            "plan_identity": {
                "plan_id": request.plan_id,
                "case_file_id": request.case_file_id,
                "case_file_version": request.case_file_version,
                "visa_type": request.visa_type,
                "persona_id": request.persona_id,
                "time_budget_sec": request.time_budget_sec,
            },
            "case_context": request.case_context,
            "archetypes": list(request.archetypes),
            "matched_questions": [dict(item) for item in request.matched_questions],
            "matched_corpus_heuristics": [
                item.model_dump(mode="json") for item in request.matched_corpus_heuristics
            ],
            "persona": {
                "id": request.persona_id,
                "prompt_fragment": request.persona_prompt_fragment,
                "strategy": request.persona_strategy.model_dump(mode="json"),
            },
            "interruption_policy": {
                "patience_sec": request.patience_sec,
                "style": request.interruption_style,
            },
            "session_history": [asdict(item) for item in request.session_history],
        }
        response = await self._invoke(payload)
        usage = response if isinstance(response, PlannerProviderResult) else None
        raw_output = usage.output if usage is not None else response
        try:
            if isinstance(raw_output, str):
                raw_output = json.loads(raw_output)
            if not isinstance(raw_output, Mapping):
                raise TypeError("planner provider must return one JSON object")
        except Exception as exc:
            raise PlannerProviderInvocationError(
                exc,
                input_tokens=usage.input_tokens if usage is not None else 0,
                output_tokens=usage.output_tokens if usage is not None else 0,
                output_sha256=_sha256(raw_output),
            ) from exc
        output = dict(raw_output)
        if usage is None:
            return output
        return PlannerProviderResult(
            output=output,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )


class ConfiguredPlannerProvider:
    """Bind one immutable registry selection to the provider-neutral planner contract."""

    max_attempts = 2

    def __init__(
        self,
        *,
        client: PlannerModelClient,
        provider: str,
        model_id: str,
        params: Mapping[str, Any],
        prompt: str,
    ) -> None:
        self._client = client
        self._provider = provider
        self._model_id = model_id
        self._params = dict(params)
        self._prompt = f"{_DEFAULT_INSTRUCTIONS}\n\nRegistry guidance:\n{prompt.strip()}"

    async def generate_plan(
        self,
        request: PlannerProviderRequest,
    ) -> Mapping[str, Any] | PlannerProviderResult:
        async def invoke(
            payload: Mapping[str, Any],
        ) -> Mapping[str, Any] | str | PlannerProviderResult:
            return await self._client.generate_structured(
                provider=self._provider,
                model_id=self._model_id,
                params=self._params,
                prompt=self._prompt,
                payload=payload,
            )

        return await StructuredOutputPlannerProvider(
            invoke,
            instructions=self._prompt,
        ).generate_plan(request)


def _sha256(value: Any) -> str:
    rendered = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(rendered).hexdigest()
