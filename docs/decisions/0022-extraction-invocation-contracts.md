# 0022 - Auditable extraction invocation contracts

Date: 2026-07-18
Status: accepted
Milestone: M2 - Case and plan

## Context

Document extraction can classify, extract, and repair structured output before one document run
succeeds. Aggregate token and cost totals are insufficient to reconstruct which prompt and output
produced a case claim, while persisting raw document bytes or full prompts in telemetry would
expand the sensitive-data surface.

## Decision

- Record every classifier, extractor, and repair model call as a separate `ai_invocations` row.
- Hash the exact UTF-8 rendered prompt with SHA-256 and persist the digest as
  `prompt_snapshot_sha256`. Do not put the raw prompt or document bytes in telemetry.
- Canonically JSON-serialize each returned structured output with sorted keys and compact UTF-8
  separators, then persist its SHA-256 as `output_sha256`. Validation-failed provider output is
  still hashed; calls that fail before returning output use a null output hash.
- Persist the source document SHA-256 as `input_sha256`, plus the exact operation, provider,
  deployment, prompt artifact, schema version, tokens, computed cost, latency, outcome, and error
  code.
- Let `document_extraction_runs` aggregate invocation accounting and retain the actual terminal
  prompt and schema versions. The per-call rows remain authoritative when a repair changes the
  prompt version within one run.
- Use the same prompt renderer and canonical hashing functions in runtime extraction and M2 seed
  extraction. Seed idempotency includes prompt version so prompt drift creates one new historical
  invocation and increments the extraction attempt rather than rewriting prior evidence.

## Consequences

- An extraction result can be tied to exact immutable input, prompt, and output fingerprints
  without logging credentials, raw documents, or full prompt text.
- Cost and latency remain answerable per call and per document run.
- Seed reruns are stable, while a deliberate prompt-contract change is visible as a new attempt
  with preserved invocation history.

