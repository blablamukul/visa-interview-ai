"""Structured Gemini extraction for author-free corpus posts.

This module deliberately stops at validated, accounting-rich results. Database
persistence belongs to the corpus orchestrator so retries and transactions stay
at one layer.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from pydantic import ValidationError

try:
    from backend.app.judge.evaluator import JudgeModelSelection, JudgeProviderResult
    from backend.app.judge.providers import ConfiguredJudgeProviderClient
except ModuleNotFoundError:  # Supports direct imports from the repository root.
    from backend.backend.app.judge.evaluator import (  # type: ignore[no-redef]
        JudgeModelSelection,
        JudgeProviderResult,
    )
    from backend.backend.app.judge.providers import (  # type: ignore[no-redef]
        ConfiguredJudgeProviderClient,
    )

from .filtering import classify_primary_visa_scope
from .prompts import (
    CORPUS_EXTRACTION_PROMPT_KEY,
    CORPUS_EXTRACTION_PROMPT_VERSION,
    render_extraction_prompt,
    render_repair_prompt,
)
from .schemas import (
    CORPUS_EXTRACTION_SCHEMA_VERSION,
    CorpusExtractionEnvelope,
    CorpusSourcePost,
    ExtractedHeuristic,
    ExtractedOutcome,
    ExtractedQuestion,
    ExtractedTip,
    HeuristicSourceKind,
    PostType,
    PrimaryVisaClass,
    detect_security_question_kind,
)

DEFAULT_CORPUS_MODEL = "gemini-3.6-flash"
DEFAULT_EXTRACTION_CONCURRENCY = 32
DEFAULT_ATTEMPT_TIMEOUT_SECONDS = 60.0
DEFAULT_EXPLICIT_CACHE_TTL_SECONDS = 86_400

AttemptStatus = Literal["succeeded", "validation_failed", "failed"]
ExtractionOperation = Literal["extract", "repair"]
ValidationSubcode = Literal[
    "classification_evidence_quote_not_in_source",
    "question_evidence_quote_not_in_source",
    "heuristic_evidence_quote_not_in_source",
    "tip_evidence_quote_not_in_source",
    "outcome_evidence_quote_not_in_source",
    "question_phrasing_variant_not_in_source",
    "security_question_evidence_missing",
    "security_question_kind_unsupported",
    "heuristic_source_kind_evidence_mismatch",
    "trusted_provenance_missing",
    "trusted_provenance_mismatch",
]

_SAFE_ERROR_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,127}$")
_EXPLICIT_F1_RECEIPT_MARKER = re.compile(
    r"\bf\s*[-\u2010\u2011\u2012\u2013\u2014]?\s*1(?:\s+visa)?\b",
    re.IGNORECASE,
)
_MAX_HOST_CLASSIFICATION_RECEIPT_LENGTH = 320


class CorpusStructuredClient(Protocol):
    """Deterministic injection seam used by production and fake clients."""

    @property
    def selection(self) -> JudgeModelSelection: ...

    async def generate(
        self,
        *,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult | CorpusGeminiProviderResult: ...


class ExtractionAttemptRecorder(Protocol):
    async def record(self, attempt: ExtractionAttempt) -> None: ...


class NullExtractionAttemptRecorder:
    async def record(self, attempt: ExtractionAttempt) -> None:
        del attempt


@dataclass(frozen=True, slots=True)
class ExtractionAttempt:
    """Persistence-neutral data for one eventual ``ai_invocations`` row."""

    source_post_id: str
    attempt_number: int
    operation: ExtractionOperation
    status: AttemptStatus
    provider: str
    model_id: str
    model_registry_version: int | None
    params_json: Mapping[str, Any]
    prompt_key: str
    prompt_version: int
    prompt_snapshot_sha256: str
    schema_version: str
    input_sha256: str
    output_sha256: str | None
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    cost_microusd: int
    latency_ms: int
    error_code: str | None = None
    error_detail: str | None = None
    validation_subcode: str | None = None

    def as_ai_invocation_values(
        self,
        *,
        registered_prompt: tuple[str, int] | None = None,
    ) -> dict[str, Any]:
        """Return columns shared with the application's AI invocation ledger.

        Prompt registry columns default to null because this standalone corpus
        prompt is not seeded by the main application. A caller that has seeded
        it can provide the registered key/version pair explicitly.
        """

        if registered_prompt is not None and (
            not registered_prompt[0].strip() or registered_prompt[1] < 1
        ):
            raise ValueError("registered prompt key/version must be valid")
        prompt_key, prompt_version = registered_prompt or (None, None)

        corpus_metadata: dict[str, Any] = {
            "source_post_id": self.source_post_id,
            "attempt_number": self.attempt_number,
            "operation": self.operation,
            "prompt_key": self.prompt_key,
            "prompt_version": self.prompt_version,
            "schema_version": self.schema_version,
            "cached_input_tokens": self.cached_input_tokens,
        }
        if self.validation_subcode is not None:
            corpus_metadata["validation_subcode"] = self.validation_subcode

        return {
            "role": "extractor",
            "operation": f"corpus_{self.operation}",
            "provider": self.provider,
            "model_id": self.model_id,
            "model_registry_version": self.model_registry_version,
            "params_json": {
                **dict(self.params_json),
                "corpus_extraction": corpus_metadata,
            },
            "prompt_key": prompt_key,
            "prompt_version": prompt_version,
            "prompt_snapshot_sha256": self.prompt_snapshot_sha256,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_microusd": self.cost_microusd,
            "latency_ms": self.latency_ms,
            "status": self.status,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
        }


@dataclass(frozen=True, slots=True)
class CorpusExtractionResult:
    extraction: CorpusExtractionEnvelope
    attempts: tuple[ExtractionAttempt, ...]

    @property
    def input_tokens(self) -> int:
        return sum(attempt.input_tokens for attempt in self.attempts)

    @property
    def cached_input_tokens(self) -> int:
        return sum(attempt.cached_input_tokens for attempt in self.attempts)

    @property
    def output_tokens(self) -> int:
        return sum(attempt.output_tokens for attempt in self.attempts)

    @property
    def cost_microusd(self) -> int:
        return sum(attempt.cost_microusd for attempt in self.attempts)


@dataclass(frozen=True, slots=True)
class CorpusGeminiProviderResult:
    """Gemini response plus explicit-cache telemetry for invocation persistence."""

    output: Mapping[str, Any] | str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    explicit_cache_name: str | None = None
    explicit_cache_event: Literal["created", "reused"] | None = None
    explicit_cache_total_tokens: int = 0
    explicit_cache_ttl_seconds: int = 0
    explicit_cache_storage_cost_microusd: int = 0


class CorpusExtractionFailed(RuntimeError):
    """Raised after a provider failure or the single allowed repair fails."""

    def __init__(self, attempts: Sequence[ExtractionAttempt], *, fatal: bool = False) -> None:
        self.attempts = tuple(attempts)
        self.fatal = fatal
        super().__init__("corpus extraction did not produce valid structured output")


class CorpusExtractionValidationError(ValueError):
    """Structured output was valid JSON but lacked trustworthy provenance."""

    def __init__(self, subcode: ValidationSubcode) -> None:
        self.subcode = subcode
        super().__init__(subcode)


class CorpusExplicitCacheError(RuntimeError):
    """Run-fatal explicit-cache failure with optional billed response usage."""

    def __init__(
        self,
        message: str,
        *,
        result: CorpusGeminiProviderResult | None = None,
    ) -> None:
        self.result = result
        super().__init__(message)


class GeminiFlashStructuredClient:
    """Gemini structured-output adapter with one reusable explicit context cache."""

    def __init__(
        self,
        *,
        google_api_key: str = "",
        model_id: str = DEFAULT_CORPUS_MODEL,
        params: Mapping[str, Any] | None = None,
        pricing: Mapping[str, Any] | None = None,
        registry_version: int | None = None,
        provider_client: ConfiguredJudgeProviderClient | None = None,
        genai_client: Any | None = None,
        cached_content_name: str | None = None,
        explicit_cache_ttl_seconds: int = DEFAULT_EXPLICIT_CACHE_TTL_SECONDS,
        require_explicit_cache_hit: bool = True,
    ) -> None:
        if not model_id.strip():
            raise ValueError("corpus extraction model_id is required")
        if provider_client is None and genai_client is None and not google_api_key.strip():
            raise ValueError("Gemini API key is required")
        if explicit_cache_ttl_seconds <= 0:
            raise ValueError("explicit cache TTL must be positive")
        self._provider_client = provider_client
        self._google_api_key = google_api_key.strip()
        self._genai_client = genai_client
        self._cache_lock = asyncio.Lock()
        self._cache_event_lock = asyncio.Lock()
        self._cache_name = (cached_content_name or "").strip() or None
        self._cache_was_supplied = self._cache_name is not None
        self._cache_total_tokens = 0
        self._cache_display_name: str | None = None
        self._cache_expire_time: datetime | None = None
        self._cache_create_time: datetime | None = None
        self._cache_initialized = False
        self._cache_creation_event_pending = False
        self._cache_initialization_error: CorpusExplicitCacheError | None = None
        self._cache_ttl_seconds = explicit_cache_ttl_seconds
        self._cache_effective_ttl_seconds = explicit_cache_ttl_seconds
        self._require_explicit_cache_hit = require_explicit_cache_hit
        self._selection = JudgeModelSelection(
            provider="gemini",
            model_id=model_id.strip(),
            params=dict(
                params
                or {
                    "temperature": 0,
                    "max_output_tokens": 12_000,
                    "thinking_level": "LOW",
                }
            ),
            pricing=dict(pricing or {}),
            registry_version=registry_version,
        )

    @property
    def selection(self) -> JudgeModelSelection:
        return self._selection

    @property
    def explicit_cache_metadata(self) -> Mapping[str, Any]:
        return {
            "name": self._cache_name,
            "display_name": self._cache_display_name,
            "total_tokens": self._cache_total_tokens,
            "ttl_seconds": self._cache_effective_ttl_seconds,
        }

    async def generate(
        self,
        *,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult | CorpusGeminiProviderResult:
        if self._provider_client is not None:
            return await self._provider_client.generate(
                selection=self._selection,
                prompt=prompt,
                payload=payload,
                response_schema=response_schema,
            )
        return await self._generate_with_explicit_cache(
            prompt=prompt,
            payload=payload,
            response_schema=response_schema,
        )

    async def _generate_with_explicit_cache(
        self,
        *,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> CorpusGeminiProviderResult:
        from google.genai import types

        client = self._require_genai_client()
        sanitized_schema = _gemini_response_schema(response_schema)
        cache_name, cache_total_tokens = await self._ensure_explicit_cache(
            prompt=prompt,
            response_schema=sanitized_schema,
        )
        config_values: dict[str, Any] = {
            "cached_content": cache_name,
            "response_mime_type": "application/json",
            "response_schema": sanitized_schema,
        }
        for key in ("temperature", "max_output_tokens", "top_p", "top_k"):
            if key in self._selection.params:
                config_values[key] = self._selection.params[key]
        thinking_level = self._selection.params.get("thinking_level")
        if thinking_level is not None:
            config_values["thinking_config"] = {
                "thinking_level": str(thinking_level).strip().upper()
            }
        response = await client.aio.models.generate_content(
            model=self._selection.model_id,
            contents=json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str),
            config=types.GenerateContentConfig(**config_values),
        )
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, Mapping):
            output: Mapping[str, Any] | str = dict(parsed)
        else:
            output = response.text or "{}"
        usage = getattr(response, "usage_metadata", None)
        input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        cached_tokens = int(getattr(usage, "cached_content_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0) + int(
            getattr(usage, "thoughts_token_count", 0) or 0
        )
        cache_event = await self._claim_cache_event()
        result = CorpusGeminiProviderResult(
            output=output,
            input_tokens=input_tokens,
            cached_input_tokens=cached_tokens,
            output_tokens=output_tokens,
            explicit_cache_name=cache_name,
            explicit_cache_event=cache_event,
            explicit_cache_total_tokens=cache_total_tokens,
            explicit_cache_ttl_seconds=self._cache_effective_ttl_seconds,
            explicit_cache_storage_cost_microusd=(
                self._explicit_cache_storage_cost_microusd(cache_total_tokens)
                if cache_event == "created"
                else 0
            ),
        )
        if self._require_explicit_cache_hit and cached_tokens <= 0:
            raise CorpusExplicitCacheError(
                "Gemini explicit cache smoke check returned zero cached tokens",
                result=result,
            )
        return result

    async def _ensure_explicit_cache(
        self,
        *,
        prompt: str,
        response_schema: Mapping[str, Any],
    ) -> tuple[str, int]:
        from google.genai import types

        fingerprint = canonical_json_sha256(
            {
                "model": self._selection.model_id,
                "prompt": prompt,
                "response_schema": response_schema,
            }
        )
        expected_display_name = f"visavoice-corpus-{fingerprint[:24]}"
        async with self._cache_lock:
            if self._cache_initialization_error is not None:
                raise self._cache_initialization_error
            client = self._require_genai_client()
            try:
                if self._cache_name is not None:
                    if not self._cache_initialized:
                        cached = await client.aio.caches.get(name=self._cache_name)
                        returned_name = str(getattr(cached, "name", "") or "").strip()
                        if returned_name != self._cache_name:
                            raise CorpusExplicitCacheError(
                                "Configured Gemini cache identity does not match "
                                "the requested cache"
                            )
                        display_name = str(getattr(cached, "display_name", "") or "")
                        if display_name != expected_display_name:
                            raise CorpusExplicitCacheError(
                                "Configured Gemini cache identity does not match this corpus prompt"
                            )
                        cached_model = str(getattr(cached, "model", "") or "").strip()
                        cached_model_id = cached_model.rstrip("/").rsplit("/", 1)[-1]
                        selected_model_id = self._selection.model_id.rstrip("/").rsplit("/", 1)[-1]
                        if not cached_model or cached_model_id != selected_model_id:
                            raise CorpusExplicitCacheError(
                                "Configured Gemini cache model does not match the extraction model"
                            )
                        expire_time = getattr(cached, "expire_time", None)
                        if not isinstance(expire_time, datetime):
                            raise CorpusExplicitCacheError(
                                "Configured Gemini cache expiration metadata is missing"
                            )
                        if expire_time.tzinfo is None:
                            expire_time = expire_time.replace(tzinfo=UTC)
                        self._cache_expire_time = expire_time
                        create_time = getattr(cached, "create_time", None)
                        if isinstance(create_time, datetime):
                            if create_time.tzinfo is None:
                                create_time = create_time.replace(tzinfo=UTC)
                            self._cache_create_time = create_time
                            observed_ttl_seconds = int((expire_time - create_time).total_seconds())
                            if observed_ttl_seconds <= 0:
                                raise CorpusExplicitCacheError(
                                    "Configured Gemini cache TTL metadata is invalid"
                                )
                            self._cache_effective_ttl_seconds = observed_ttl_seconds
                        else:
                            remaining_ttl_seconds = int(
                                (expire_time - datetime.now(UTC)).total_seconds()
                            )
                            if remaining_ttl_seconds <= 0:
                                raise CorpusExplicitCacheError(
                                    "Configured Gemini cache has expired"
                                )
                            self._cache_effective_ttl_seconds = remaining_ttl_seconds
                        self._cache_display_name = display_name
                        usage = getattr(cached, "usage_metadata", None)
                        self._cache_total_tokens = int(getattr(usage, "total_token_count", 0) or 0)
                        if self._cache_total_tokens <= 0:
                            raise CorpusExplicitCacheError(
                                "Configured Gemini cache token metadata is missing"
                            )
                        self._cache_initialized = True
                    elif self._cache_display_name != expected_display_name:
                        raise CorpusExplicitCacheError(
                            "Configured Gemini cache identity does not match this corpus prompt"
                        )
                    if self._cache_expire_time is None or self._cache_expire_time <= datetime.now(
                        UTC
                    ):
                        raise CorpusExplicitCacheError("Configured Gemini cache has expired")
                    if self._cache_was_supplied and self._cache_create_time is None:
                        self._cache_effective_ttl_seconds = max(
                            1,
                            int((self._cache_expire_time - datetime.now(UTC)).total_seconds()),
                        )
                    return self._cache_name, self._cache_total_tokens

                static_schema_reference = (
                    "Static structured-output schema reference. The dynamic source post is "
                    "supplied separately for every request.\n"
                    + json.dumps(response_schema, sort_keys=True, separators=(",", ":"))
                )
                cached = await client.aio.caches.create(
                    model=self._selection.model_id,
                    config=types.CreateCachedContentConfig(
                        display_name=expected_display_name,
                        system_instruction=prompt,
                        contents=static_schema_reference,
                        ttl=f"{self._cache_ttl_seconds}s",
                    ),
                )
                cache_name = str(getattr(cached, "name", "") or "").strip()
                if not cache_name:
                    raise RuntimeError("Gemini cache creation returned no cache name")
                self._cache_name = cache_name
                self._cache_display_name = expected_display_name
                expire_time = getattr(cached, "expire_time", None)
                if not isinstance(expire_time, datetime):
                    raise RuntimeError("Gemini cache creation returned no expiration metadata")
                if expire_time.tzinfo is None:
                    expire_time = expire_time.replace(tzinfo=UTC)
                self._cache_expire_time = expire_time
                create_time = getattr(cached, "create_time", None)
                if isinstance(create_time, datetime):
                    if create_time.tzinfo is None:
                        create_time = create_time.replace(tzinfo=UTC)
                    self._cache_create_time = create_time
                    observed_ttl_seconds = int((expire_time - create_time).total_seconds())
                    if observed_ttl_seconds <= 0:
                        raise RuntimeError("Gemini cache creation returned invalid TTL metadata")
                    self._cache_effective_ttl_seconds = observed_ttl_seconds
                else:
                    self._cache_effective_ttl_seconds = self._cache_ttl_seconds
                usage = getattr(cached, "usage_metadata", None)
                self._cache_total_tokens = int(getattr(usage, "total_token_count", 0) or 0)
                if self._cache_total_tokens <= 0:
                    raise RuntimeError("Gemini cache creation returned no token metadata")
                self._cache_initialized = True
                self._cache_creation_event_pending = True
                return cache_name, self._cache_total_tokens
            except CorpusExplicitCacheError as exc:
                self._cache_initialization_error = exc
                raise
            except Exception:
                self._cache_initialization_error = CorpusExplicitCacheError(
                    "Gemini explicit cache initialization failed"
                )
                raise self._cache_initialization_error from None

    async def _claim_cache_event(self) -> Literal["created", "reused"]:
        async with self._cache_event_lock:
            if self._cache_creation_event_pending:
                self._cache_creation_event_pending = False
                return "created"
            return "reused"

    def _require_genai_client(self) -> Any:
        if self._genai_client is None:
            from google import genai

            self._genai_client = genai.Client(api_key=self._google_api_key)
        return self._genai_client

    def _explicit_cache_storage_cost_microusd(self, total_tokens: int) -> int:
        rate = _pricing_rate(
            self._selection.pricing,
            "cache_storage",
            default=Decimal("0"),
        )
        hours = Decimal(self._cache_effective_ttl_seconds) / Decimal(3_600)
        return max(
            0,
            int((Decimal(max(0, total_tokens)) * hours * rate).quantize(Decimal("1"))),
        )

    async def close(self) -> None:
        if self._provider_client is not None:
            await self._provider_client.close()
        if self._genai_client is not None:
            await self._genai_client.aio.aclose()


class CorpusExtractor:
    """Run one strict extraction plus at most one validation repair."""

    def __init__(
        self,
        client: CorpusStructuredClient,
        *,
        attempt_recorder: ExtractionAttemptRecorder | None = None,
        attempt_timeout_seconds: float = DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
    ) -> None:
        if attempt_timeout_seconds <= 0:
            raise ValueError("corpus extraction timeout must be positive")
        self._client = client
        self._attempt_recorder = attempt_recorder or NullExtractionAttemptRecorder()
        self._attempt_timeout_seconds = attempt_timeout_seconds

    async def extract(
        self,
        source_post: CorpusSourcePost | Mapping[str, Any],
    ) -> CorpusExtractionResult:
        post = (
            source_post
            if isinstance(source_post, CorpusSourcePost)
            else CorpusSourcePost.model_validate(source_post)
        )
        source_payload = post.model_payload()
        attempts: list[ExtractionAttempt] = []
        validation_detail: str | None = None
        validation_subcode: str | None = None

        for attempt_number, operation in ((1, "extract"), (2, "repair")):
            prompt = render_extraction_prompt()
            payload: Mapping[str, Any] = source_payload
            if operation == "repair":
                repair_instruction = render_repair_prompt(
                    validation_detail or "structured output invalid",
                    validation_subcode=validation_subcode,
                )
                payload = {
                    **source_payload,
                    "validation_retry": {
                        "attempt": 1,
                        "failure": validation_detail or "structured output invalid",
                        "subcode": validation_subcode or "structured_output_invalid",
                        "instruction": repair_instruction,
                    },
                }
            input_sha256 = canonical_json_sha256(payload)
            prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            started = time.monotonic()
            result: JudgeProviderResult | CorpusGeminiProviderResult | None = None
            try:
                async with asyncio.timeout(self._attempt_timeout_seconds):
                    result = await self._client.generate(
                        prompt=prompt,
                        payload=payload,
                        response_schema=CorpusExtractionEnvelope.model_json_schema(),
                    )
            except Exception as exc:
                if isinstance(exc, CorpusExplicitCacheError):
                    result = exc.result
                attempt = self._build_attempt(
                    post=post,
                    attempt_number=attempt_number,
                    operation=operation,
                    status="failed",
                    input_sha256=input_sha256,
                    prompt_sha256=prompt_sha256,
                    result=result,
                    started=started,
                    error=exc,
                    phase="provider",
                )
                await self._record_attempt(attempts, attempt)
                raise CorpusExtractionFailed(
                    attempts,
                    fatal=isinstance(exc, CorpusExplicitCacheError),
                ) from None

            try:
                extraction = _parse_extraction(result.output, post=post)
                extraction = _make_non_f1_inert(extraction)
                extraction = _validate_provenance(extraction, post)
                extraction = _apply_security_detection(extraction, post)
            except Exception as exc:
                validation_subcode = safe_validation_subcode(exc)
                validation_detail = safe_error_detail(exc, phase="validation")
                attempt = self._build_attempt(
                    post=post,
                    attempt_number=attempt_number,
                    operation=operation,
                    status="validation_failed",
                    input_sha256=input_sha256,
                    prompt_sha256=prompt_sha256,
                    result=result,
                    started=started,
                    error=exc,
                    phase="validation",
                )
                await self._record_attempt(attempts, attempt)
                if attempt_number == 1:
                    continue
                raise CorpusExtractionFailed(attempts) from None

            attempt = self._build_attempt(
                post=post,
                attempt_number=attempt_number,
                operation=operation,
                status="succeeded",
                input_sha256=input_sha256,
                prompt_sha256=prompt_sha256,
                result=result,
                started=started,
            )
            await self._record_attempt(attempts, attempt)
            return CorpusExtractionResult(extraction=extraction, attempts=tuple(attempts))

        raise AssertionError("unreachable corpus extraction state")

    async def extract_many(
        self,
        posts: Iterable[CorpusSourcePost | Mapping[str, Any]],
        *,
        concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY,
    ) -> list[CorpusExtractionResult]:
        return await map_bounded(posts, self.extract, concurrency=concurrency)

    def _build_attempt(
        self,
        *,
        post: CorpusSourcePost,
        attempt_number: int,
        operation: ExtractionOperation,
        status: AttemptStatus,
        input_sha256: str,
        prompt_sha256: str,
        result: JudgeProviderResult | CorpusGeminiProviderResult | None,
        started: float,
        error: BaseException | None = None,
        phase: Literal["provider", "validation"] = "provider",
    ) -> ExtractionAttempt:
        selection = self._client.selection
        input_tokens = max(0, result.input_tokens) if result is not None else 0
        cached_input_tokens = max(0, result.cached_input_tokens) if result is not None else 0
        output_tokens = max(0, result.output_tokens) if result is not None else 0
        cache_storage_cost_microusd = int(
            getattr(result, "explicit_cache_storage_cost_microusd", 0) or 0
        )
        params_json: dict[str, Any] = {
            "model_params": dict(selection.params),
            "pricing": dict(selection.pricing),
            "schema_version": CORPUS_EXTRACTION_SCHEMA_VERSION,
        }
        cache_name = str(getattr(result, "explicit_cache_name", "") or "").strip()
        if cache_name:
            params_json["explicit_cache"] = {
                "name": cache_name,
                "event": getattr(result, "explicit_cache_event", None),
                "total_tokens": int(getattr(result, "explicit_cache_total_tokens", 0) or 0),
                "cached_content_token_count": cached_input_tokens,
                "ttl_seconds": int(getattr(result, "explicit_cache_ttl_seconds", 0) or 0),
                "storage_cost_microusd": cache_storage_cost_microusd,
            }
        return ExtractionAttempt(
            source_post_id=post.id,
            attempt_number=attempt_number,
            operation=operation,
            status=status,
            provider=selection.provider,
            model_id=selection.model_id,
            model_registry_version=selection.registry_version,
            params_json=params_json,
            prompt_key=CORPUS_EXTRACTION_PROMPT_KEY,
            prompt_version=CORPUS_EXTRACTION_PROMPT_VERSION,
            prompt_snapshot_sha256=prompt_sha256,
            schema_version=CORPUS_EXTRACTION_SCHEMA_VERSION,
            input_sha256=input_sha256,
            output_sha256=(canonical_output_sha256(result.output) if result is not None else None),
            input_tokens=input_tokens,
            cached_input_tokens=min(input_tokens, cached_input_tokens),
            output_tokens=output_tokens,
            cost_microusd=(
                compute_cost_microusd(selection, result) + cache_storage_cost_microusd
                if result is not None
                else 0
            ),
            latency_ms=max(0, round((time.monotonic() - started) * 1_000)),
            error_code=safe_error_code(error) if error is not None else None,
            error_detail=(safe_error_detail(error, phase=phase) if error is not None else None),
            validation_subcode=(
                safe_validation_subcode(error)
                if error is not None and phase == "validation"
                else None
            ),
        )

    async def _record_attempt(
        self,
        attempts: list[ExtractionAttempt],
        attempt: ExtractionAttempt,
    ) -> None:
        attempts.append(attempt)
        await self._attempt_recorder.record(attempt)


async def map_bounded[ItemT, ResultT](
    items: Iterable[ItemT],
    worker: Callable[[ItemT], Awaitable[ResultT]],
    *,
    concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY,
) -> list[ResultT]:
    """Map async work in input order while bounding active provider calls."""

    if concurrency < 1:
        raise ValueError("concurrency must be positive")
    values = list(items)
    semaphore = asyncio.Semaphore(concurrency)

    async def run_one(value: ItemT) -> ResultT:
        async with semaphore:
            return await worker(value)

    tasks = [asyncio.create_task(run_one(value)) for value in values]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _parse_extraction(
    output: Mapping[str, Any] | str,
    *,
    post: CorpusSourcePost,
) -> CorpusExtractionEnvelope:
    raw: Any = output
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, Mapping):
        raise TypeError("structured output must be a JSON object")
    prepared = _prepare_model_output(raw, post=post)
    return CorpusExtractionEnvelope.model_validate(prepared)


def _prepare_model_output(
    output: Mapping[str, Any],
    *,
    post: CorpusSourcePost,
) -> dict[str, Any]:
    """Normalize known provider quirks and stamp host-owned provenance.

    The returned mapping is detached from the provider result so neither
    normalization nor off-scope suppression mutates retained transport data.
    """

    prepared = dict(output)
    classification_value = prepared.get("classification")
    if isinstance(classification_value, Mapping):
        classification = dict(classification_value)
        confidence = classification.get("confidence")
        classification["confidence"] = _normalize_percentage_confidence(confidence)
        if (
            classify_primary_visa_scope(
                post.title,
                post.sanitized_text,
                subreddit=post.subreddit or "",
            )
            == "other"
        ):
            classification["primary_visa_class"] = PrimaryVisaClass.OTHER.value
        classification["source_url"] = post.source_url
        classification["post_date"] = post.post_date.isoformat()
        prepared["classification"] = classification
    else:
        classification = None

    for field in ("questions", "heuristics", "tips"):
        value = prepared.get(field)
        if not isinstance(value, list):
            continue
        stamped: list[Any] = []
        for artifact_value in value:
            if isinstance(artifact_value, Mapping):
                artifact = dict(artifact_value)
                artifact["source_url"] = post.source_url
                artifact["post_date"] = post.post_date.isoformat()
                stamped.append(artifact)
            else:
                stamped.append(artifact_value)
        prepared[field] = stamped

    outcome_value = prepared.get("outcome")
    if isinstance(outcome_value, Mapping):
        outcome = dict(outcome_value)
        if outcome.get("outcome") == "approved":
            outcome["refusal_reason_stated"] = None
        outcome["source_url"] = post.source_url
        outcome["post_date"] = post.post_date.isoformat()
        prepared["outcome"] = outcome

    if classification is not None and classification.get("primary_visa_class") in {
        PrimaryVisaClass.OTHER.value,
        PrimaryVisaClass.UNCLEAR.value,
    }:
        classification["usable"] = False
        classification["experience_bearing"] = False
        prepared["questions"] = []
        prepared["heuristics"] = []
        prepared["tips"] = []
        prepared["outcome"] = None

    return prepared


def _normalize_percentage_confidence(value: Any) -> Any:
    """Convert an accidental 1..100 percentage to the canonical 0..1 scale."""

    if isinstance(value, bool) or value is None:
        return value
    try:
        confidence = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return value
    if not confidence.is_finite():
        return value
    if Decimal("1") < confidence <= Decimal("100"):
        return float(confidence / Decimal("100"))
    return value


def _make_non_f1_inert(
    extraction: CorpusExtractionEnvelope,
) -> CorpusExtractionEnvelope:
    """Defense in depth: only confirmed F-1 evidence may feed corpus artifacts."""

    if extraction.classification.primary_visa_class is PrimaryVisaClass.F1:
        return extraction
    classification = extraction.classification.model_copy(
        update={"usable": False, "experience_bearing": False}
    )
    return extraction.model_copy(
        update={
            "classification": classification,
            "questions": [],
            "heuristics": [],
            "tips": [],
            "outcome": None,
        }
    )


def _validate_provenance(
    extraction: CorpusExtractionEnvelope,
    post: CorpusSourcePost,
) -> CorpusExtractionEnvelope:
    expected_provenance = (post.source_url, post.post_date)
    classification_provenance = (
        extraction.classification.source_url,
        extraction.classification.post_date,
    )
    if None in classification_provenance:
        raise CorpusExtractionValidationError("trusted_provenance_missing")
    if classification_provenance != expected_provenance:
        raise CorpusExtractionValidationError("trusted_provenance_mismatch")

    post_segments = tuple(
        segment for segment in (post.title, post.sanitized_text) if segment.strip()
    )
    submitter_segments = tuple(
        comment.body for comment in post.top_comments if comment.is_submitter
    )
    commenter_segments = tuple(
        comment.body for comment in post.top_comments if not comment.is_submitter
    )
    applicant_report_segments = (*post_segments, *submitter_segments)
    all_segments = (*applicant_report_segments, *commenter_segments)
    classification_quote = _matched_source_quote(
        extraction.classification.evidence_quote,
        post_segments,
    )
    if classification_quote is None:
        classification_quote = _host_f1_classification_receipt(extraction, post)
    if classification_quote is None:
        raise CorpusExtractionValidationError("classification_evidence_quote_not_in_source")

    questions: list[ExtractedQuestion] = []
    for question in extraction.questions:
        _validate_artifact_provenance(question, expected_provenance)
        evidence_quote = _matched_source_quote(
            question.evidence_quote,
            applicant_report_segments,
        )
        variants = [
            matched
            for variant in question.phrasing_variants
            if (matched := _matched_source_quote(variant, applicant_report_segments)) is not None
        ]
        if evidence_quote is None and variants:
            evidence_quote = variants[0]
        if evidence_quote is None:
            continue
        if not variants:
            variants = [evidence_quote]
        questions.append(
            question.model_copy(
                update={
                    "evidence_quote": evidence_quote,
                    "phrasing_variants": list(dict.fromkeys(variants)),
                }
            )
        )

    retained_question_refs = {question.question_ref for question in questions}
    questions = [
        question.model_copy(
            update={
                "sequence_index": index,
                "followup_of": (
                    question.followup_of if question.followup_of in retained_question_refs else None
                ),
            }
        )
        for index, question in enumerate(sorted(questions, key=lambda item: item.sequence_index))
    ]

    heuristics: list[ExtractedHeuristic] = []
    for heuristic in extraction.heuristics:
        _validate_artifact_provenance(heuristic, expected_provenance)
        if heuristic.source_kind is HeuristicSourceKind.COMMENTER_DIAGNOSIS:
            allowed_segments = commenter_segments
        elif heuristic.source_kind is HeuristicSourceKind.AMA_EXPERT:
            if post.post_type is not PostType.OFFICER_AMA:
                raise CorpusExtractionValidationError("heuristic_source_kind_evidence_mismatch")
            allowed_segments = applicant_report_segments
        else:
            allowed_segments = applicant_report_segments
        evidence_quotes = [
            matched
            for quote in heuristic.evidence_quotes
            if (matched := _matched_source_quote(quote, allowed_segments)) is not None
        ]
        if evidence_quotes:
            heuristics.append(
                heuristic.model_copy(
                    update={"evidence_quotes": list(dict.fromkeys(evidence_quotes))}
                )
            )

    tips: list[ExtractedTip] = []
    for tip in extraction.tips:
        _validate_artifact_provenance(tip, expected_provenance)
        evidence_quotes = [
            matched
            for quote in tip.evidence_quotes
            if (matched := _matched_source_quote(quote, all_segments)) is not None
        ]
        if evidence_quotes:
            tips.append(
                tip.model_copy(update={"evidence_quotes": list(dict.fromkeys(evidence_quotes))})
            )

    outcome = extraction.outcome
    if outcome is not None:
        _validate_artifact_provenance(outcome, expected_provenance)
        evidence_quote = _matched_source_quote(
            outcome.evidence_quote,
            applicant_report_segments,
        )
        outcome = (
            outcome.model_copy(update={"evidence_quote": evidence_quote})
            if evidence_quote is not None
            else None
        )

    has_artifacts = bool(questions or heuristics or tips or outcome is not None)
    has_interview_artifact = bool(questions or outcome is not None)
    classification = extraction.classification.model_copy(
        update={
            "evidence_quote": classification_quote,
            "usable": extraction.classification.usable and has_artifacts,
            "experience_bearing": (
                extraction.classification.experience_bearing and has_interview_artifact
            ),
        }
    )
    filtered = extraction.model_copy(
        update={
            "classification": classification,
            "questions": questions,
            "heuristics": heuristics,
            "tips": tips,
            "outcome": outcome,
        }
    )
    return CorpusExtractionEnvelope.model_validate(filtered.model_dump(mode="json"))


def _validate_artifact_provenance(
    artifact: ExtractedQuestion | ExtractedHeuristic | ExtractedTip | ExtractedOutcome,
    expected: tuple[str, Any],
) -> None:
    provenance = (artifact.source_url, artifact.post_date)
    if None in provenance:
        raise CorpusExtractionValidationError("trusted_provenance_missing")
    if provenance != expected:
        raise CorpusExtractionValidationError("trusted_provenance_mismatch")


def _host_f1_classification_receipt(
    extraction: CorpusExtractionEnvelope,
    post: CorpusSourcePost,
) -> str | None:
    """Return a bounded exact F-1 scope receipt from host-owned source text."""

    if extraction.classification.primary_visa_class is not PrimaryVisaClass.F1:
        return None
    if (
        classify_primary_visa_scope(
            post.title,
            post.sanitized_text,
            subreddit="",
        )
        != "f1"
    ):
        return None
    for source_text in (post.title, post.sanitized_text):
        receipt = _short_exact_f1_segment(source_text)
        if receipt is not None:
            return receipt
    return None


def _short_exact_f1_segment(source_text: str) -> str | None:
    for raw_line in source_text.splitlines():
        line = raw_line.strip()
        marker = _EXPLICIT_F1_RECEIPT_MARKER.search(line)
        if marker is None:
            continue

        sentence_start = 0
        for boundary in (". ", "? ", "! "):
            index = line.rfind(boundary, 0, marker.start())
            sentence_start = max(sentence_start, index + len(boundary) if index >= 0 else 0)
        sentence_end = len(line)
        for boundary in (".", "?", "!"):
            index = line.find(boundary, marker.end())
            if index >= 0:
                sentence_end = min(sentence_end, index + 1)
        segment = line[sentence_start:sentence_end].strip()
        if len(segment) <= _MAX_HOST_CLASSIFICATION_RECEIPT_LENGTH:
            return segment

        marker = _EXPLICIT_F1_RECEIPT_MARKER.search(segment)
        if marker is None:
            return None
        start = max(0, marker.start() - (_MAX_HOST_CLASSIFICATION_RECEIPT_LENGTH // 3))
        end = min(len(segment), start + _MAX_HOST_CLASSIFICATION_RECEIPT_LENGTH)
        if end - start < _MAX_HOST_CLASSIFICATION_RECEIPT_LENGTH:
            start = max(0, end - _MAX_HOST_CLASSIFICATION_RECEIPT_LENGTH)
        if start > 0:
            next_space = segment.find(" ", start)
            if 0 <= next_space < marker.start():
                start = next_space + 1
        if end < len(segment):
            previous_space = segment.rfind(" ", marker.end(), end)
            if previous_space > marker.end():
                end = previous_space
        bounded = segment[start:end].strip()
        if _EXPLICIT_F1_RECEIPT_MARKER.search(bounded) is not None:
            return bounded
    return None


def _matched_source_quote(quote: str, source_segments: Sequence[str]) -> str | None:
    normalized_quote = _normalized_evidence(quote)
    if not normalized_quote:
        return None
    for raw_segment in source_segments:
        source_segment = _normalized_evidence(raw_segment)
        index = source_segment.find(normalized_quote)
        if index >= 0:
            return source_segment[index : index + len(normalized_quote)]
        folded_index = source_segment.casefold().find(normalized_quote.casefold())
        if folded_index >= 0:
            return source_segment[folded_index : folded_index + len(normalized_quote)]
    return None


def _normalized_evidence(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _apply_security_detection(
    extraction: CorpusExtractionEnvelope,
    post: CorpusSourcePost,
) -> CorpusExtractionEnvelope:
    questions: list[ExtractedQuestion] = []
    for question in extraction.questions:
        detection_text = "\n".join(
            (
                question.canonical_question,
                *question.phrasing_variants,
                question.evidence_quote,
            )
        )
        detected_kind = detect_security_question_kind(detection_text)
        if detected_kind is None:
            question = question.model_copy(
                update={"is_security_question": False, "security_question_kind": None}
            )
        elif (
            not question.is_security_question
            or question.security_question_kind is not detected_kind
        ):
            question = question.model_copy(
                update={
                    "is_security_question": True,
                    "security_question_kind": detected_kind,
                }
            )
        questions.append(question)

    outcome = extraction.outcome
    if outcome is not None:
        security_observed = any(question.is_security_question for question in questions)
        if outcome.security_questions_present is not security_observed:
            outcome = outcome.model_copy(update={"security_questions_present": security_observed})

    return extraction.model_copy(update={"questions": questions, "outcome": outcome})


def canonical_json_sha256(value: Any) -> str:
    serialized = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _gemini_response_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Strip schema keywords unsupported by Gemini structured output."""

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


def canonical_output_sha256(output: Mapping[str, Any] | str) -> str:
    if isinstance(output, str):
        try:
            return canonical_json_sha256(json.loads(output))
        except json.JSONDecodeError:
            return hashlib.sha256(output.encode("utf-8")).hexdigest()
    return canonical_json_sha256(output)


def compute_cost_microusd(
    selection: JudgeModelSelection,
    result: JudgeProviderResult | CorpusGeminiProviderResult,
) -> int:
    """Price tokens using USD-per-million rates, whose product is micro-USD."""

    pricing = selection.pricing
    input_rate = _pricing_rate(pricing, "input")
    cached_rate = _pricing_rate(pricing, "cached_input", default=input_rate)
    output_rate = _pricing_rate(pricing, "output")
    input_tokens = max(0, result.input_tokens)
    cached_tokens = min(input_tokens, max(0, result.cached_input_tokens))
    total = (
        Decimal(input_tokens - cached_tokens) * input_rate
        + Decimal(cached_tokens) * cached_rate
        + Decimal(max(0, result.output_tokens)) * output_rate
    )
    return max(0, int(total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _pricing_rate(
    pricing: Mapping[str, Any],
    direction: str,
    *,
    default: Decimal = Decimal("0"),
) -> Decimal:
    candidates = (
        f"{direction}_per_million",
        f"{direction}_usd_per_million_tokens",
        f"{direction}_usd_per_million_tokens_hour",
        f"{direction}_usd_per_1m_tokens",
        f"{direction}_per_million_usd",
    )
    for key in candidates:
        value = pricing.get(key)
        if value is None:
            continue
        try:
            rate = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return default
        if not rate.is_finite():
            return default
        return max(Decimal("0"), rate)
    return default


def safe_error_code(error: BaseException) -> str:
    if isinstance(error, CorpusExtractionValidationError):
        return error.subcode
    if isinstance(error, json.JSONDecodeError):
        return "invalid_json"
    if isinstance(error, ValidationError):
        return "schema_validation"
    name = type(error).__name__
    return name if _SAFE_ERROR_TYPE.fullmatch(name) else "ExtractionError"


def safe_validation_subcode(error: BaseException) -> str:
    """Return an allowlisted, source-free repair target for a validation failure."""

    if isinstance(error, CorpusExtractionValidationError):
        return error.subcode
    if isinstance(error, json.JSONDecodeError):
        return "invalid_json"
    if isinstance(error, ValidationError):
        errors = error.errors(
            include_url=False,
            include_context=False,
            include_input=False,
        )
        if not errors:
            return "schema_validation"
        item = errors[0]
        location = _safe_validation_location(item.get("loc"))
        raw_issue_type = item.get("type")
        issue_type = (
            raw_issue_type
            if isinstance(raw_issue_type, str) and _SAFE_ERROR_TYPE.fullmatch(raw_issue_type)
            else "invalid"
        )
        raw_subcode = f"schema_{location}_{issue_type}"
        subcode = re.sub(
            r"_+",
            "_",
            re.sub(r"[^A-Za-z0-9_]+", "_", raw_subcode),
        ).strip("_")[:128]
        return subcode or "schema_validation"
    if isinstance(error, TypeError):
        return "structured_output_not_object"
    return "strict_validation_failed"


def safe_error_detail(
    error: BaseException,
    *,
    phase: Literal["provider", "validation"],
) -> str:
    """Describe failures without retaining source text, model output, or credentials."""

    name = safe_error_code(error)
    if phase == "provider":
        if isinstance(error, TimeoutError):
            return f"{name}: corpus provider call timed out"
        return f"{name}: corpus provider call failed"

    if isinstance(error, json.JSONDecodeError):
        return (
            f"{name}: corpus output was not valid JSON at line {error.lineno} column {error.colno}"
        )
    if isinstance(error, CorpusExtractionValidationError):
        return f"{name}: corpus output failed evidence validation [{error.subcode}]"
    if isinstance(error, ValidationError):
        structural: list[str] = []
        for item in error.errors(
            include_url=False,
            include_context=False,
            include_input=False,
        )[:4]:
            location = _safe_validation_location(item.get("loc"))
            raw_issue_type = item.get("type")
            issue_type = (
                raw_issue_type
                if isinstance(raw_issue_type, str) and _SAFE_ERROR_TYPE.fullmatch(raw_issue_type)
                else "invalid"
            )
            structural.append(f"{location}:{issue_type}")
        suffix = f" [{';'.join(structural)}]" if structural else ""
        return f"{name}: corpus output failed strict validation{suffix}"
    return f"{name}: corpus output failed strict validation"


def _schema_property_names(schema: Mapping[str, Any]) -> frozenset[str]:
    names: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            properties = value.get("properties")
            if isinstance(properties, Mapping):
                names.update(str(key) for key in properties)
            for item in value.values():
                visit(item)
        elif isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
            for item in value:
                visit(item)

    visit(schema)
    return frozenset(names)


_KNOWN_SCHEMA_FIELDS = _schema_property_names(CorpusExtractionEnvelope.model_json_schema())


def _safe_validation_location(value: Any) -> str:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        return "root"
    parts: list[str] = []
    for part in value:
        if isinstance(part, int) and not isinstance(part, bool) and part >= 0:
            parts.append(str(part))
        elif isinstance(part, str) and part in _KNOWN_SCHEMA_FIELDS:
            parts.append(part)
        else:
            parts.append("<unknown-field>")
    return ".".join(parts) or "root"
