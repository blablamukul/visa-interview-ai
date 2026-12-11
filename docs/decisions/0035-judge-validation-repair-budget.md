# 0035 - Judge validation repair within the report-latency budget

Date: 2026-07-21
Status: superseded by 0037
Milestone: M3 - Judgment and results

## Context

The first deployed literal-signup runs reached the worker successfully, but the Azure primary used
most of the report budget before timing out and the single Gemini fallback returned JSON that
failed the strict report boundary. The worker correctly persisted `delayed`, yet there was no time
or configured attempt left to repair a small validation miss such as a one-sentence officer note.
After adding a split fallback correction window, a later deployed run exposed the opposite failure:
Gemini reached its 19-second transport timeout without returning output, so the reserved correction
window could not be used at all.
The M3 contract requires both strict, transcript-grounded output and a ready report within 60
seconds; weakening the schema or silently accepting invalid output is not an option.

## Decision

- Keep the provider-call ceiling at 30 seconds and the total evaluator budget at 56 seconds.
  Reserve 38 seconds after the initial Azure window. A transport failure therefore follows the
  `18s Azure + up to 30s Gemini + up to 8s Gemini correction` branch. The correction uses only the
  residual total budget when Gemini returned invalid output before its call ceiling; a Gemini
  transport timeout does not retry the same provider. If Azure instead returns invalid output,
  preserve the mandatory sequence as `18s Azure + up to 18s Azure correction + one 20s Gemini
  fallback`.
- Retry a provider only after a validation failure. Transport failures advance immediately to the
  next configured provider. A correction attempt receives only the sanitized validation status,
  error type and whitelisted schema path, plus an instruction to regenerate the complete JSON;
  provider output is never replayed or logged. Each invocation fingerprints the exact payload sent,
  including the sanitized correction envelope.
- Keep Gemini on the provider-compatible `response_schema` path with the existing schema sanitizer,
  then enforce the complete `JudgeAssessment` contract at the application boundary. A live probe
  rejected the attempted raw `response_json_schema` request with HTTP 400, so that incompatible
  path is not part of this repair.
- Version `judge.f1` to v5. The prompt explicitly requires the five rubric dimensions, exact plan
  trap IDs, empty references for `not_observed`, exact persisted reference ranges, and exactly two
  or three complete sentences for the officer note and every model answer.
- Emit one sanitized operational log per attempt containing only report/session IDs, provider,
  model, attempt number, status, error type, whitelisted schema path, and latency. Unknown output
  keys collapse to `<unknown-field>`; prompts, outputs, credentials, and validation values stay out
  of Cloud Logging.

## Consequences

- Gemini receives the full normal call ceiling after an Azure transport failure. A minor fallback
  formatting or grounding miss can still be corrected when the first Gemini response returns early
  enough to leave residual budget, while a genuinely exhausted run reaches the truthful
  delayed/manual-retry state. The full session-end-to-ready target remains a deployed acceptance
  measurement because it also includes task dispatch, persistence, and audio/report assembly.
- Azure remains the configured primary and is attempted on every fresh judgment, but the user-facing
  latency contract takes precedence over waiting longer than 18 seconds for an xhigh response.
- Strict schema, citation, trap, grounding, tone, and legal-safety validation remain unchanged.
- Production failures can be diagnosed after disposable-fixture cleanup using sanitized attempt
  telemetry rather than retaining applicant data or raw model output.
