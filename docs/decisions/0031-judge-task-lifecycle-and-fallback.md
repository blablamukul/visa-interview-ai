# 0031 - Judge task lifecycle and fallback

Date: 2026-07-21
Status: accepted
Milestone: M3 - Judgment and results

## Context

The report must start only after the session, turns, and recording manifest are durable. Cloud Tasks
may redeliver work, provider calls may fail before returning structured output, and invalid output
must never become a partially rendered report. The product target is a ready report within 60
seconds of session end.

## Decision

- Session finalization creates or reuses one tenant-owned report row, then dispatches an OIDC-
  authenticated Cloud Task to the private worker. The initial task name is a SHA-256 function of
  the session ID; duplicate creation is success.
- The worker claims the report under a database lease and treats an already-ready report as
  idempotent success. Completed and partial interviews are eligible.
- Azure `gpt-5.6-sol` with `reasoning_effort=xhigh` is primary. A provider or transport failure
  advances immediately to Gemini rather than repeating the same unavailable provider.
- Only returned output that fails strict schema, safety, playable-reference, or model-answer
  validation receives the mandatory one retry on the primary. Model answers must contain two or
  three spoken-style sentences and share a concrete fact anchor with the supplied case file. If
  that retry also fails, the evaluator advances to the configured alternate.
- Model evaluation is bounded below the 60-second product target. Exhaustion persists `delayed`
  with safe error metadata; it never stores malformed report JSON.
- Every provider attempt creates an `ai_invocations` row with model and prompt versions, input and
  output fingerprints, tokens, computed cost, latency, status, and a sanitized error.
- An authenticated owner can retry a delayed or missing report. Retries use a fresh task-name
  suffix while the database claim keeps processing idempotent. A successful retry clears the
  delayed error and returns the report to `queued`.

## Consequences

- Cloud Tasks redelivery, ambiguous dispatch acknowledgement, and user-initiated retry cannot
  produce two reports for one session.
- Provider outages consume the minimum useful latency budget, while validation failures follow the
  exact retry-then-fallback contract in PRD section 8.
- Report status remains truthful and recoverable through processing and workspace return states.
