from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from tools.corpus.extraction import (
    CorpusExplicitCacheError,
    CorpusExtractionFailed,
    CorpusExtractor,
    CorpusGeminiProviderResult,
    ExtractionAttempt,
    GeminiFlashStructuredClient,
    JudgeModelSelection,
    JudgeProviderResult,
    canonical_json_sha256,
    compute_cost_microusd,
    map_bounded,
    safe_error_detail,
    safe_validation_subcode,
)
from tools.corpus.prompts import (
    CORPUS_EXTRACTION_PROMPT_VERSION,
    render_extraction_prompt,
)
from tools.corpus.schemas import (
    CORPUS_EXTRACTION_SCHEMA_VERSION,
    CorpusExtractionEnvelope,
    CorpusSourcePost,
    HeuristicSourceKind,
    PrimaryVisaClass,
    SecurityQuestionKind,
    detect_security_question_kind,
    detect_security_question_kinds,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "extraction" / "security_approved.json"


def _fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return payload["post"], payload["response"]


class ScriptedClient:
    def __init__(
        self,
        script: list[JudgeProviderResult | CorpusGeminiProviderResult | BaseException],
        *,
        pricing: Mapping[str, Any] | None = None,
    ) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []
        self._selection = JudgeModelSelection(
            provider="gemini",
            model_id="gemini-test-flash",
            params={"temperature": 0},
            pricing=dict(pricing or {}),
            registry_version=7,
        )

    @property
    def selection(self) -> JudgeModelSelection:
        return self._selection

    async def generate(
        self,
        *,
        prompt: str,
        payload: Mapping[str, Any],
        response_schema: Mapping[str, Any],
    ) -> JudgeProviderResult:
        self.calls.append(
            {
                "prompt": prompt,
                "payload": copy.deepcopy(dict(payload)),
                "response_schema": response_schema,
            }
        )
        result = self._script.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class RecordingAttemptRecorder:
    def __init__(self) -> None:
        self.attempts: list[ExtractionAttempt] = []

    async def record(self, attempt: ExtractionAttempt) -> None:
        self.attempts.append(attempt)


def test_v2_schema_is_strict_while_model_provenance_is_optional() -> None:
    _, response = _fixture()
    extra = copy.deepcopy(response)
    extra["classification"]["api_key"] = "provider-secret"
    with pytest.raises(ValidationError):
        CorpusExtractionEnvelope.model_validate(extra)

    no_quote = copy.deepcopy(response)
    no_quote["heuristics"][0]["evidence_quotes"] = []
    with pytest.raises(ValidationError):
        CorpusExtractionEnvelope.model_validate(no_quote)

    invalid_source = copy.deepcopy(response)
    invalid_source["heuristics"][0]["source_kind"] = "anonymous_guess"
    with pytest.raises(ValidationError):
        CorpusExtractionEnvelope.model_validate(invalid_source)

    inconsistent_classification = copy.deepcopy(response)
    inconsistent_classification["classification"]["usable"] = False
    with pytest.raises(ValidationError, match="must be usable"):
        CorpusExtractionEnvelope.model_validate(inconsistent_classification)

    empty_experience = copy.deepcopy(response)
    empty_experience["questions"] = []
    empty_experience["heuristics"] = []
    empty_experience["tips"] = []
    empty_experience["outcome"] = None
    with pytest.raises(ValidationError, match="at least one grounded artifact"):
        CorpusExtractionEnvelope.model_validate(empty_experience)

    coerced_gate = copy.deepcopy(response)
    coerced_gate["classification"]["usable"] = "yes"
    with pytest.raises(ValidationError):
        CorpusExtractionEnvelope.model_validate(coerced_gate)

    non_contiguous = copy.deepcopy(response)
    for question in non_contiguous["questions"]:
        question["sequence_index"] += 1
    with pytest.raises(ValidationError, match="start at zero and be contiguous"):
        CorpusExtractionEnvelope.model_validate(non_contiguous)

    missing_scope = copy.deepcopy(response)
    del missing_scope["classification"]["primary_visa_class"]
    with pytest.raises(ValidationError):
        CorpusExtractionEnvelope.model_validate(missing_scope)

    parsed = CorpusExtractionEnvelope.model_validate(response)
    assert parsed.schema_version == "corpus-extraction.v2"
    assert parsed.classification.primary_visa_class is PrimaryVisaClass.F1
    assert parsed.classification.source_url is None
    assert parsed.questions[0].post_date is None
    assert parsed.heuristics[0].source_kind is HeuristicSourceKind.COMMENTER_DIAGNOSIS
    assert parsed.heuristics[0].profile_conditions.work_experience_bands

    schema = CorpusExtractionEnvelope.model_json_schema()
    assert CORPUS_EXTRACTION_SCHEMA_VERSION == "corpus-extraction.v2"
    assert CORPUS_EXTRACTION_PROMPT_VERSION == 3
    assert "primary_visa_class" in schema["$defs"]["PostClassification"]["required"]
    assert "source_url" not in schema["$defs"]["PostClassification"]["required"]
    prompt = render_extraction_prompt()
    assert "primary subject applicant/interview is explicitly for F-1" in prompt
    assert "actual completed F-1 interview" in prompt
    assert "outcome is not stated or is" in prompt
    assert "false for standalone questions, tips, preparation" in prompt
    assert "never a percentage" in prompt
    assert "Classification evidence must come from title or post_text" in prompt
    assert "is_submitter=false" in prompt
    assert "Never mark an ordinary school" in prompt


def test_followup_must_reference_an_earlier_question() -> None:
    _, response = _fixture()
    invalid = copy.deepcopy(response)
    invalid["questions"][0]["followup_of"] = "q4"

    with pytest.raises(ValidationError, match="earlier question"):
        CorpusExtractionEnvelope.model_validate(invalid)


def test_security_question_detector_is_specific() -> None:
    assert (
        detect_security_question_kind("Have you faced any harm in your home country?")
        is SecurityQuestionKind.HARM_OR_THREAT
    )
    assert (
        detect_security_question_kind("Do you fear being harmed if you return home?")
        is SecurityQuestionKind.HARM_OR_THREAT
    )
    assert detect_security_question_kinds(
        "Have you faced any harm in your home country?"
    ) == frozenset({"past_harm_or_persecution"})
    assert detect_security_question_kinds(
        "Do you fear being harmed if you return home?"
    ) == frozenset({"return_harm_or_persecution"})
    assert (
        detect_security_question_kind("Do you intend to harm anyone in the United States?")
        is SecurityQuestionKind.HARM_OR_THREAT
    )
    assert (
        detect_security_question_kind("Do you know how to make explosives?")
        is SecurityQuestionKind.WEAPONS_OR_EXPLOSIVES
    )
    assert detect_security_question_kind("How will you fund your degree?") is None


@pytest.mark.asyncio
async def test_extractor_validates_receipts_detects_security_and_accounts_cost() -> None:
    post, response = _fixture()
    provider_result = JudgeProviderResult(
        output=response,
        input_tokens=1_000,
        cached_input_tokens=200,
        output_tokens=500,
    )
    client = ScriptedClient(
        [provider_result],
        pricing={
            "input_per_million": 1.0,
            "cached_input_per_million": 0.25,
            "output_per_million": 2.0,
        },
    )
    recorder = RecordingAttemptRecorder()

    result = await CorpusExtractor(client, attempt_recorder=recorder).extract(post)

    assert len(client.calls) == 1
    assert len(result.attempts) == 1
    assert recorder.attempts == list(result.attempts)
    assert result.attempts[0].status == "succeeded"
    assert result.input_tokens == 1_000
    assert result.cached_input_tokens == 200
    assert result.output_tokens == 500
    assert result.cost_microusd == 1_850
    assert result.extraction.artifact_counts() == {
        "questions": 4,
        "heuristics": 1,
        "tips": 1,
        "outcomes": 1,
    }
    assert result.extraction.classification.source_url == post["source_url"]
    assert result.extraction.classification.post_date.isoformat() == "2026-06-18"
    assert all(
        question.source_url == post["source_url"] for question in result.extraction.questions
    )
    assert all(question.post_date is not None for question in result.extraction.questions)
    security_questions = [
        question for question in result.extraction.questions if question.is_security_question
    ]
    assert [question.security_question_kind for question in security_questions] == [
        SecurityQuestionKind.HARM_OR_THREAT,
        SecurityQuestionKind.WEAPONS_OR_EXPLOSIVES,
    ]
    assert result.extraction.outcome is not None
    assert result.extraction.outcome.security_questions_present is True
    invocation = result.attempts[0].as_ai_invocation_values()
    assert invocation["operation"] == "corpus_extract"
    assert invocation["model_registry_version"] == 7
    assert invocation["prompt_key"] is None
    assert invocation["prompt_version"] is None
    assert invocation["prompt_snapshot_sha256"]
    assert invocation["params_json"]["schema_version"] == "corpus-extraction.v2"
    assert invocation["params_json"]["corpus_extraction"] == {
        "source_post_id": "reddit_fixture_security",
        "attempt_number": 1,
        "operation": "extract",
        "prompt_key": "corpus.extract",
        "prompt_version": 3,
        "schema_version": "corpus-extraction.v2",
        "cached_input_tokens": 200,
    }
    registered = result.attempts[0].as_ai_invocation_values(registered_prompt=("corpus.extract", 3))
    assert registered["prompt_key"] == "corpus.extract"
    assert registered["prompt_version"] == 3


@pytest.mark.asyncio
async def test_extractor_logs_explicit_cache_creation_and_storage_cost() -> None:
    post, response = _fixture()
    provider_result = CorpusGeminiProviderResult(
        output=response,
        input_tokens=1_000,
        cached_input_tokens=900,
        output_tokens=100,
        explicit_cache_name="cachedContents/corpus-v3",
        explicit_cache_event="created",
        explicit_cache_total_tokens=2_000,
        explicit_cache_ttl_seconds=3_600,
        explicit_cache_storage_cost_microusd=2_000,
    )
    client = ScriptedClient(
        [provider_result],
        pricing={
            "input_usd_per_million_tokens": 1.5,
            "cached_input_usd_per_million_tokens": 0.15,
            "output_usd_per_million_tokens": 7.5,
        },
    )

    result = await CorpusExtractor(client).extract(post)

    attempt = result.attempts[0]
    assert attempt.cost_microusd == 3_035
    assert attempt.params_json["explicit_cache"] == {
        "name": "cachedContents/corpus-v3",
        "event": "created",
        "total_tokens": 2_000,
        "cached_content_token_count": 900,
        "ttl_seconds": 3_600,
        "storage_cost_microusd": 2_000,
    }


@pytest.mark.asyncio
async def test_zero_cache_hit_failure_retains_billed_usage_and_creation_cost() -> None:
    post, _ = _fixture()
    models = FakeGeminiModels(cached_content_token_count=0)
    genai_client = FakeGeminiClient(models=models)
    client = GeminiFlashStructuredClient(
        genai_client=genai_client,
        model_id="gemini-3.6-flash",
        pricing={
            "input_usd_per_million_tokens": 1.5,
            "cached_input_usd_per_million_tokens": 0.15,
            "output_usd_per_million_tokens": 7.5,
            "cache_storage_usd_per_million_tokens_hour": 1.0,
        },
        explicit_cache_ttl_seconds=3_600,
    )

    with pytest.raises(CorpusExtractionFailed) as captured:
        await CorpusExtractor(client).extract(post)

    assert captured.value.fatal is True
    attempt = captured.value.attempts[0]
    assert attempt.input_tokens == 2_100
    assert attempt.cached_input_tokens == 0
    assert attempt.output_tokens == 25
    assert attempt.cost_microusd == 5_338
    assert attempt.params_json["explicit_cache"] == {
        "name": "cachedContents/corpus-v3",
        "event": "created",
        "total_tokens": 2_000,
        "cached_content_token_count": 0,
        "ttl_seconds": 3_600,
        "storage_cost_microusd": 2_000,
    }
    assert len(genai_client.aio.caches.create_calls) == 1
    assert len(models.calls) == 1


@pytest.mark.asyncio
async def test_extractor_normalizes_percentage_confidence_and_overwrites_provenance() -> None:
    post, response = _fixture()
    response["classification"]["confidence"] = 99
    response["classification"]["source_url"] = "https://example.com/untrusted"
    response["classification"]["post_date"] = "1999-01-01"
    response["questions"][0]["source_url"] = "not a URL"
    response["questions"][0]["post_date"] = "not a date"
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.classification.confidence == pytest.approx(0.99)
    assert result.extraction.classification.source_url == post["source_url"]
    assert result.extraction.classification.post_date.isoformat() == "2026-06-18"
    assert result.extraction.questions[0].source_url == post["source_url"]
    assert result.extraction.questions[0].post_date.isoformat() == "2026-06-18"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "F-1 Visa - New Delhi interview experience",
        "Refused F1 after my visa interview",
    ],
)
async def test_host_uses_exact_f1_title_when_classification_quote_is_paraphrased(
    title: str,
) -> None:
    post, response = _fixture()
    post["title"] = title
    response["classification"]["evidence_quote"] = (
        "The applicant described an F-1 interview outcome."
    )
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert len(client.calls) == 1
    assert result.extraction.classification.evidence_quote == title
    assert result.extraction.classification.primary_visa_class is PrimaryVisaClass.F1


@pytest.mark.asyncio
async def test_host_uses_short_exact_f1_post_segment_as_classification_receipt() -> None:
    post, response = _fixture()
    post["title"] = "Visa interview in New Delhi"
    post["sanitized_text"] = "F-1 visa interview at New Delhi.\n" + post["sanitized_text"]
    response["classification"]["evidence_quote"] = "An F-1 interview was completed."
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert len(client.calls) == 1
    assert result.extraction.classification.evidence_quote == "F-1 visa interview at New Delhi."


@pytest.mark.asyncio
@pytest.mark.parametrize("primary_visa_class", ["other", "unclear"])
async def test_non_f1_classifications_are_inert_and_drop_all_artifacts(
    primary_visa_class: str,
) -> None:
    post, response = _fixture()
    response["classification"].update(
        {
            "primary_visa_class": primary_visa_class,
            "usable": True,
            "experience_bearing": True,
        }
    )
    response["questions"] = [{"provider_payload": "must never be retained"}]
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.classification.primary_visa_class.value == primary_visa_class
    assert result.extraction.classification.usable is False
    assert result.extraction.classification.experience_bearing is False
    assert result.extraction.artifact_counts() == {
        "questions": 0,
        "heuristics": 0,
        "tips": 0,
        "outcomes": 0,
    }
    assert "provider_payload" not in result.extraction.model_dump_json()


@pytest.mark.asyncio
async def test_host_scope_guard_suppresses_false_positive_f1_extraction() -> None:
    post, response = _fixture()
    post["title"] = "H1B visa interview experience"
    post["sanitized_text"] = "The primary applicant was interviewing for an H1B visa."
    response["classification"].update(
        {
            "primary_visa_class": "F1",
            "usable": True,
            "experience_bearing": True,
            "evidence_quote": "The primary applicant was interviewing for an H1B visa.",
        }
    )
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.classification.primary_visa_class is PrimaryVisaClass.OTHER
    assert result.extraction.classification.usable is False
    assert result.extraction.classification.experience_bearing is False
    assert result.extraction.artifact_counts() == {
        "questions": 0,
        "heuristics": 0,
        "tips": 0,
        "outcomes": 0,
    }


@pytest.mark.asyncio
async def test_extractor_drops_commenter_evidence_promoted_to_officer_source() -> None:
    post, response = _fixture()
    invalid = copy.deepcopy(response)
    invalid["heuristics"][0]["source_kind"] = "officer_stated"
    client = ScriptedClient([JudgeProviderResult(output=invalid)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.heuristics == []
    assert result.extraction.classification.usable is True
    assert len(result.attempts) == 1


@pytest.mark.asyncio
async def test_extractor_demotes_unsupported_positive_security_label() -> None:
    post, response = _fixture()
    invalid = copy.deepcopy(response)
    invalid["questions"][0]["is_security_question"] = True
    invalid["questions"][0]["security_question_kind"] = "criminal_history"
    client = ScriptedClient([JudgeProviderResult(output=invalid)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.questions[0].is_security_question is False
    assert result.extraction.questions[0].security_question_kind is None
    assert len(result.attempts) == 1


@pytest.mark.asyncio
async def test_one_validation_repair_uses_only_safe_failure_context() -> None:
    post, response = _fixture()
    post["title"] = "Visa interview approved at Chennai"
    invalid = copy.deepcopy(response)
    invalid["classification"]["evidence_quote"] = (
        "fabricated GOOGLE_API_KEY=provider-secret source receipt"
    )
    client = ScriptedClient(
        [
            JudgeProviderResult(output=invalid, input_tokens=100, output_tokens=20),
            JudgeProviderResult(output=response, input_tokens=110, output_tokens=25),
        ]
    )

    result = await CorpusExtractor(client).extract(post)

    assert [attempt.status for attempt in result.attempts] == [
        "validation_failed",
        "succeeded",
    ]
    assert [attempt.operation for attempt in result.attempts] == ["extract", "repair"]
    assert len(client.calls) == 2
    retry = client.calls[1]["payload"]["validation_retry"]
    assert retry["subcode"] == "classification_evidence_quote_not_in_source"
    assert retry["failure"].endswith("[classification_evidence_quote_not_in_source]")
    rendered_retry = json.dumps(retry)
    assert "provider-secret" not in rendered_retry
    assert "GOOGLE_API_KEY" not in rendered_retry
    assert "provider-secret" not in client.calls[1]["prompt"]
    assert "GOOGLE_API_KEY" not in client.calls[1]["prompt"]
    assert "classification_evidence_quote_not_in_source" not in client.calls[1]["prompt"]
    assert "classification_evidence_quote_not_in_source" in retry["instruction"]
    assert "provider-secret" not in (result.attempts[0].error_detail or "")
    assert result.attempts[0].error_code == "classification_evidence_quote_not_in_source"
    metadata = result.attempts[0].as_ai_invocation_values()["params_json"]["corpus_extraction"]
    assert metadata["validation_subcode"] == "classification_evidence_quote_not_in_source"


@pytest.mark.asyncio
async def test_host_does_not_fallback_for_non_f1_scope_with_incidental_f1_mention() -> None:
    post, response = _fixture()
    post["title"] = "H1B visa interview experience"
    post["sanitized_text"] = "This was my H1B interview. A friend described an F1 visa interview."
    response["classification"]["evidence_quote"] = "A fabricated classification receipt."
    client = ScriptedClient(
        [
            JudgeProviderResult(output=response),
            JudgeProviderResult(output=response),
        ]
    )

    with pytest.raises(CorpusExtractionFailed) as captured:
        await CorpusExtractor(client).extract(post)

    assert len(client.calls) == 2
    assert all(
        attempt.validation_subcode == "classification_evidence_quote_not_in_source"
        for attempt in captured.value.attempts
    )


@pytest.mark.asyncio
async def test_unsupported_question_receipt_is_dropped_without_repairing_whole_post() -> None:
    post, response = _fixture()
    invalid = copy.deepcopy(response)
    invalid["questions"][0]["evidence_quote"] = "A fabricated university question?"
    invalid["questions"][0]["phrasing_variants"] = ["A fabricated university question?"]
    client = ScriptedClient([JudgeProviderResult(output=invalid)])

    result = await CorpusExtractor(client).extract(post)

    assert len(client.calls) == 1
    assert len(result.extraction.questions) == 3
    assert all(
        question.evidence_quote != "A fabricated university question?"
        for question in result.extraction.questions
    )


@pytest.mark.asyncio
async def test_post_with_only_unsupported_artifacts_becomes_inert() -> None:
    post, response = _fixture()
    invalid_question = copy.deepcopy(response["questions"][0])
    invalid_question["evidence_quote"] = "A fabricated university question?"
    invalid_question["phrasing_variants"] = ["A fabricated university question?"]
    response["questions"] = [invalid_question]
    response["heuristics"] = []
    response["tips"] = []
    response["outcome"] = None
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.classification.primary_visa_class is PrimaryVisaClass.F1
    assert result.extraction.classification.usable is False
    assert result.extraction.classification.experience_bearing is False
    assert result.extraction.artifact_counts() == {
        "questions": 0,
        "heuristics": 0,
        "tips": 0,
        "outcomes": 0,
    }


@pytest.mark.asyncio
async def test_approved_outcome_discards_spurious_refusal_reason() -> None:
    post, response = _fixture()
    response["outcome"]["refusal_reason_stated"] = "The model invented a refusal reason."
    client = ScriptedClient([JudgeProviderResult(output=response)])

    result = await CorpusExtractor(client).extract(post)

    assert result.extraction.outcome is not None
    assert result.extraction.outcome.outcome.value == "approved"
    assert result.extraction.outcome.refusal_reason_stated is None


@pytest.mark.asyncio
async def test_provider_error_is_redacted_and_is_not_retried() -> None:
    post, _ = _fixture()
    client = ScriptedClient(
        [RuntimeError("GOOGLE_API_KEY=provider-secret; full post text follows")]
    )

    with pytest.raises(CorpusExtractionFailed) as captured:
        await CorpusExtractor(client).extract(post)

    assert len(client.calls) == 1
    attempt = captured.value.attempts[0]
    assert attempt.status == "failed"
    assert attempt.error_detail == "RuntimeError: corpus provider call failed"
    assert "provider-secret" not in (attempt.error_detail or "")
    assert "full post text" not in (attempt.error_detail or "")
    assert captured.value.__cause__ is None


def test_validation_error_detail_redacts_unknown_field_names_and_values() -> None:
    _, response = _fixture()
    invalid = copy.deepcopy(response)
    invalid["classification"]["api_key"] = "provider-secret"
    try:
        CorpusExtractionEnvelope.model_validate(invalid)
    except ValidationError as error:
        detail = safe_error_detail(error, phase="validation")
        subcode = safe_validation_subcode(error)
    else:
        raise AssertionError("fixture mutation should fail validation")

    assert "api_key" not in detail
    assert "provider-secret" not in detail
    assert "<unknown-field>:extra_forbidden" in detail
    assert subcode == "schema_classification_unknown_field_extra_forbidden"


@pytest.mark.asyncio
async def test_bounded_map_limits_active_work_and_preserves_input_order() -> None:
    active = 0
    peak = 0
    first_wave_started = 0
    release = asyncio.Event()

    async def worker(value: int) -> int:
        nonlocal active, peak, first_wave_started
        active += 1
        peak = max(peak, active)
        first_wave_started += 1
        if first_wave_started == 2:
            release.set()
        await release.wait()
        await asyncio.sleep(0)
        active -= 1
        return value * 10

    result = await map_bounded([3, 1, 2, 4], worker, concurrency=2)

    assert result == [30, 10, 20, 40]
    assert peak == 2
    with pytest.raises(ValueError, match="positive"):
        await map_bounded([1], worker, concurrency=0)


class ProviderSpy:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def generate(self, **kwargs: Any) -> JudgeProviderResult:
        self.calls.append(kwargs)
        return JudgeProviderResult(output={"ok": True}, input_tokens=3, output_tokens=2)

    async def close(self) -> None:
        self.closed = True


class FakeGeminiCaches:
    def __init__(
        self,
        *,
        configured_cache: Any | None = None,
        created_cache: Any | None = None,
        create_error: BaseException | None = None,
        create_total_token_count: int = 2_000,
        get_error: BaseException | None = None,
    ) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []
        self.configured_cache = configured_cache
        self.created_cache = created_cache
        self.create_error = create_error
        self.create_total_token_count = create_total_token_count
        self.get_error = get_error

    async def create(self, **kwargs: Any) -> Any:
        self.create_calls.append(kwargs)
        if self.create_error is not None:
            raise self.create_error
        if self.created_cache is not None:
            return self.created_cache
        return SimpleNamespace(
            name="cachedContents/corpus-v3",
            display_name=kwargs["config"].display_name,
            model=f"models/{kwargs['model']}",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=self.create_total_token_count),
        )

    async def get(self, *, name: str) -> Any:
        self.get_calls.append(name)
        if self.get_error is not None:
            raise self.get_error
        if self.configured_cache is not None:
            return self.configured_cache
        return SimpleNamespace(
            name=name,
            display_name="",
            model="models/gemini-3.6-flash",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )


class FakeGeminiModels:
    def __init__(
        self,
        *,
        cached_content_token_count: int = 2_000,
        expected_concurrent_calls: int = 0,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.cached_content_token_count = cached_content_token_count
        self.expected_concurrent_calls = expected_concurrent_calls
        self.all_calls_started = asyncio.Event()
        self.release = asyncio.Event()

    async def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.expected_concurrent_calls:
            if len(self.calls) == self.expected_concurrent_calls:
                self.all_calls_started.set()
            await self.release.wait()
        return SimpleNamespace(
            parsed={"ok": True},
            text=None,
            usage_metadata=SimpleNamespace(
                prompt_token_count=2_100,
                cached_content_token_count=self.cached_content_token_count,
                candidates_token_count=20,
                thoughts_token_count=5,
            ),
        )


class FakeGeminiClient:
    def __init__(
        self,
        *,
        caches: FakeGeminiCaches | None = None,
        models: FakeGeminiModels | None = None,
    ) -> None:
        self.aio = SimpleNamespace(
            caches=caches or FakeGeminiCaches(),
            models=models or FakeGeminiModels(),
            aclose=self.aclose,
        )
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


def _cache_display_name(*, model_id: str, prompt: str, response_schema: Mapping[str, Any]) -> str:
    fingerprint = canonical_json_sha256(
        {
            "model": model_id,
            "prompt": prompt,
            "response_schema": response_schema,
        }
    )
    return f"visavoice-corpus-{fingerprint[:24]}"


@pytest.mark.asyncio
async def test_configured_expired_cache_fails_once_without_recreating() -> None:
    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/expired-corpus"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            expire_time=datetime.now(UTC) - timedelta(seconds=1),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    for _ in range(2):
        with pytest.raises(CorpusExplicitCacheError, match="expired") as captured:
            await client.generate(
                prompt=prompt,
                payload={"source_post_id": "post-1"},
                response_schema=response_schema,
            )
        assert cache_name not in str(captured.value)

    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_configured_cache_requires_verifiable_prompt_identity() -> None:
    model_id = "gemini-3.6-flash"
    cache_name = "cachedContents/unverifiable-corpus"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name="",
            model=f"models/{model_id}",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    for _ in range(2):
        with pytest.raises(CorpusExplicitCacheError, match="identity"):
            await client.generate(
                prompt="Stable corpus system instructions.",
                payload={"source_post_id": "post-1"},
                response_schema={"type": "object"},
            )

    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_configured_cache_resource_name_must_match_the_requested_cache() -> None:
    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/requested-corpus"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name="cachedContents/different-corpus",
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    with pytest.raises(CorpusExplicitCacheError, match="identity"):
        await client.generate(
            prompt=prompt,
            payload={"source_post_id": "post-1"},
            response_schema=response_schema,
        )

    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_configured_cache_rejects_a_different_model() -> None:
    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/wrong-model-corpus"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model="models/gemini-other-flash",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    with pytest.raises(CorpusExplicitCacheError, match="model"):
        await client.generate(
            prompt=prompt,
            payload={"source_post_id": "post-1"},
            response_schema=response_schema,
        )

    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_configured_cache_requires_positive_cached_token_metadata() -> None:
    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/no-token-metadata"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=0),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    with pytest.raises(CorpusExplicitCacheError, match="token metadata"):
        await client.generate(
            prompt=prompt,
            payload={"source_post_id": "post-1"},
            response_schema=response_schema,
        )

    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_configured_current_cache_is_validated_and_reused() -> None:
    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/current-corpus"
    create_time = datetime.now(UTC)
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            create_time=create_time,
            expire_time=create_time + timedelta(hours=2),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    result = await client.generate(
        prompt=prompt,
        payload={"source_post_id": "post-1"},
        response_schema=response_schema,
    )

    assert result.explicit_cache_name == cache_name
    assert result.explicit_cache_event == "reused"
    assert result.explicit_cache_total_tokens == 2_000
    assert result.explicit_cache_ttl_seconds == 7_200
    assert result.explicit_cache_storage_cost_microusd == 0
    assert client.explicit_cache_metadata["ttl_seconds"] == 7_200
    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert len(models.calls) == 1


@pytest.mark.asyncio
async def test_configured_cache_without_create_time_reports_remaining_ttl() -> None:
    class FixedRemainingExpiration(datetime):
        def __sub__(self, other: object) -> timedelta:
            del other
            return timedelta(minutes=30)

    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/current-corpus-no-create-time"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            expire_time=FixedRemainingExpiration(2030, 1, 1, tzinfo=UTC),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches),
        model_id=model_id,
        cached_content_name=cache_name,
    )

    result = await client.generate(
        prompt=prompt,
        payload={"source_post_id": "post-1"},
        response_schema=response_schema,
    )

    assert result.explicit_cache_ttl_seconds == 1_800
    assert client.explicit_cache_metadata["ttl_seconds"] == 1_800


@pytest.mark.asyncio
async def test_initialized_cache_rejects_a_changed_prompt() -> None:
    model_id = "gemini-3.6-flash"
    initial_prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/current-corpus"
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=initial_prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            expire_time=datetime.now(UTC) + timedelta(hours=1),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )
    await client.generate(
        prompt=initial_prompt,
        payload={"source_post_id": "post-1"},
        response_schema=response_schema,
    )

    with pytest.raises(CorpusExplicitCacheError, match="identity"):
        await client.generate(
            prompt="Changed corpus system instructions.",
            payload={"source_post_id": "post-2"},
            response_schema=response_schema,
        )

    assert caches.get_calls == [cache_name]
    assert caches.create_calls == []
    assert len(models.calls) == 1


@pytest.mark.asyncio
async def test_configured_cache_expiry_is_rechecked_before_each_use() -> None:
    class MutableExpiration(datetime):
        expired = False

        def __le__(self, other: object) -> bool:
            del other
            return self.expired

    model_id = "gemini-3.6-flash"
    prompt = "Stable corpus system instructions."
    response_schema = {"type": "object"}
    cache_name = "cachedContents/expiring-corpus"
    expiration = MutableExpiration(2030, 1, 1, tzinfo=UTC)
    caches = FakeGeminiCaches(
        configured_cache=SimpleNamespace(
            name=cache_name,
            display_name=_cache_display_name(
                model_id=model_id,
                prompt=prompt,
                response_schema=response_schema,
            ),
            model=f"models/{model_id}",
            expire_time=expiration,
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id=model_id,
        cached_content_name=cache_name,
    )
    await client.generate(
        prompt=prompt,
        payload={"source_post_id": "post-1"},
        response_schema=response_schema,
    )

    expiration.expired = True
    with pytest.raises(CorpusExplicitCacheError, match="expired"):
        await client.generate(
            prompt=prompt,
            payload={"source_post_id": "post-2"},
            response_schema=response_schema,
        )

    assert caches.get_calls == [cache_name]
    assert len(models.calls) == 1


@pytest.mark.asyncio
async def test_cache_initialization_failure_is_memoized_and_sanitized() -> None:
    caches = FakeGeminiCaches(
        create_error=RuntimeError("GOOGLE_API_KEY=provider-secret; cache create rejected")
    )
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id="gemini-3.6-flash",
    )
    captured_errors: list[CorpusExplicitCacheError] = []

    for source_post_id in ("post-1", "post-2"):
        with pytest.raises(
            CorpusExplicitCacheError,
            match="Gemini explicit cache initialization failed",
        ) as captured:
            await client.generate(
                prompt="Stable corpus system instructions.",
                payload={"source_post_id": source_post_id},
                response_schema={"type": "object"},
            )
        captured_errors.append(captured.value)

    assert captured_errors[0] is captured_errors[1]
    assert "provider-secret" not in str(captured_errors[0])
    assert len(caches.create_calls) == 1
    assert caches.get_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_created_cache_requires_positive_token_metadata() -> None:
    caches = FakeGeminiCaches(create_total_token_count=0)
    models = FakeGeminiModels()
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches, models=models),
        model_id="gemini-3.6-flash",
    )

    for source_post_id in ("post-1", "post-2"):
        with pytest.raises(
            CorpusExplicitCacheError,
            match="Gemini explicit cache initialization failed",
        ):
            await client.generate(
                prompt="Stable corpus system instructions.",
                payload={"source_post_id": source_post_id},
                response_schema={"type": "object"},
            )

    assert len(caches.create_calls) == 1
    assert caches.get_calls == []
    assert models.calls == []


@pytest.mark.asyncio
async def test_gemini_wrapper_reuses_configured_provider_selection() -> None:
    provider = ProviderSpy()
    client = GeminiFlashStructuredClient(
        provider_client=provider,  # type: ignore[arg-type]
        model_id="gemini-fixture-flash",
        params={"temperature": 0},
        pricing={"input_per_million": 1, "output_per_million": 2},
        registry_version=9,
    )

    result = await client.generate(
        prompt="Return structured data.",
        payload={"source_post_id": "post-1"},
        response_schema={"type": "object"},
    )
    await client.close()

    assert result.input_tokens == 3
    assert provider.calls[0]["selection"] == client.selection
    assert provider.calls[0]["selection"].provider == "gemini"
    assert provider.calls[0]["response_schema"] == {"type": "object"}
    assert provider.closed is True


@pytest.mark.asyncio
async def test_gemini_wrapper_creates_and_reuses_explicit_cache_with_telemetry() -> None:
    genai_client = FakeGeminiClient()
    client = GeminiFlashStructuredClient(
        genai_client=genai_client,
        model_id="gemini-3.6-flash",
        params={"temperature": 0},
        pricing={
            "input_usd_per_million_tokens": 1.5,
            "cached_input_usd_per_million_tokens": 0.15,
            "output_usd_per_million_tokens": 7.5,
            "cache_storage_usd_per_million_tokens_hour": 1.0,
        },
        explicit_cache_ttl_seconds=3_600,
    )

    first = await client.generate(
        prompt="Stable corpus system instructions.",
        payload={"source_post_id": "post-1"},
        response_schema={"type": "object", "additionalProperties": False},
    )
    second = await client.generate(
        prompt="Stable corpus system instructions.",
        payload={"source_post_id": "post-2"},
        response_schema={"type": "object", "additionalProperties": False},
    )
    await client.close()

    assert first.cached_input_tokens == 2_000
    assert first.explicit_cache_event == "created"
    assert first.explicit_cache_ttl_seconds == 3_600
    assert first.explicit_cache_storage_cost_microusd == 2_000
    assert second.explicit_cache_event == "reused"
    assert second.explicit_cache_storage_cost_microusd == 0
    assert first.explicit_cache_name == second.explicit_cache_name
    assert len(genai_client.aio.caches.create_calls) == 1
    assert len(genai_client.aio.models.calls) == 2
    assert all(
        call["config"].cached_content == "cachedContents/corpus-v3"
        for call in genai_client.aio.models.calls
    )
    assert client.explicit_cache_metadata["total_tokens"] == 2_000
    assert client.explicit_cache_metadata["ttl_seconds"] == 3_600
    assert genai_client.closed is True


@pytest.mark.asyncio
async def test_created_cache_uses_api_observed_ttl_for_storage_cost() -> None:
    create_time = datetime.now(UTC)
    caches = FakeGeminiCaches(
        created_cache=SimpleNamespace(
            name="cachedContents/corpus-v3",
            create_time=create_time,
            expire_time=create_time + timedelta(hours=2),
            usage_metadata=SimpleNamespace(total_token_count=2_000),
        )
    )
    client = GeminiFlashStructuredClient(
        genai_client=FakeGeminiClient(caches=caches),
        model_id="gemini-3.6-flash",
        pricing={"cache_storage_usd_per_million_tokens_hour": 1.0},
        explicit_cache_ttl_seconds=3_600,
    )

    result = await client.generate(
        prompt="Stable corpus system instructions.",
        payload={"source_post_id": "post-1"},
        response_schema={"type": "object"},
    )

    assert result.explicit_cache_event == "created"
    assert result.explicit_cache_ttl_seconds == 7_200
    assert result.explicit_cache_storage_cost_microusd == 4_000
    assert client.explicit_cache_metadata["ttl_seconds"] == 7_200


@pytest.mark.asyncio
async def test_concurrent_first_calls_claim_one_cache_creation_and_storage_charge() -> None:
    call_count = 8
    models = FakeGeminiModels(expected_concurrent_calls=call_count)
    genai_client = FakeGeminiClient(models=models)
    client = GeminiFlashStructuredClient(
        genai_client=genai_client,
        model_id="gemini-3.6-flash",
        params={"temperature": 0},
        pricing={"cache_storage_usd_per_million_tokens_hour": 1.0},
        explicit_cache_ttl_seconds=3_600,
    )
    tasks = [
        asyncio.create_task(
            client.generate(
                prompt="Stable corpus system instructions.",
                payload={"source_post_id": f"post-{index}"},
                response_schema={"type": "object"},
            )
        )
        for index in range(call_count)
    ]

    await asyncio.wait_for(models.all_calls_started.wait(), timeout=1)
    models.release.set()
    results = await asyncio.gather(*tasks)

    assert len(genai_client.aio.caches.create_calls) == 1
    assert [result.explicit_cache_event for result in results].count("created") == 1
    assert [result.explicit_cache_event for result in results].count("reused") == call_count - 1
    assert sum(result.explicit_cache_storage_cost_microusd for result in results) == 2_000


def test_cost_accounting_supports_registry_key_variants() -> None:
    selection = JudgeModelSelection(
        provider="gemini",
        model_id="flash",
        params={},
        pricing={
            "input_usd_per_million_tokens": "0.5",
            "output_usd_per_1m_tokens": "1.5",
        },
    )
    result = JudgeProviderResult(output={}, input_tokens=1_000, output_tokens=200)

    assert compute_cost_microusd(selection, result) == 800


def test_source_post_accepts_normalized_filter_record() -> None:
    post, _ = _fixture()
    parsed = CorpusSourcePost.model_validate(post)

    assert parsed.post_date.isoformat() == "2026-06-18"
    assert parsed.model_payload()["comments"][0]["comment_ref"] == "comment_0"
    assert parsed.model_payload()["comments"][0]["is_submitter"] is False
    assert "source_created_at" not in parsed.model_payload()["comments"][0]
