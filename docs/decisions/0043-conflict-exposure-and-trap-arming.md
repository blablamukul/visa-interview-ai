# 0043 - Conflict exposure and trap arming

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Silent-by-default discrepancy traps

## Context

Phase C may arm a discrepancy trap only when a high-confidence, semantically distinct conflict is
still unresolved after the applicant has actually seen it. Case readiness and intake-step numbers
do not prove that a particular conflict was rendered: evidence can change later, a new document can
introduce another conflict, and DS-160 import can add discrepancies after the original intake was
completed.

The earlier planner inferred `conflicts_user_seen` from `case_file.status == "ready"` and
`onboarding_step == 5`. That global shortcut could arm a newly created or changed conflict without
user exposure.

## Decision

- `case_conflict_exposures` stores owner-scoped evidence that one exact actionable conflict was
  rendered. The row records case, field/entity, current claim IDs, case version at exposure, a
  canonical conflict fingerprint, and exposure time.
- The fingerprint hashes the normalized field key, entity key, and every active receipt behind the
  conflict's semantically distinct value options. Field/entity or case version alone is never
  sufficient.
- `POST /api/case-files/current/conflict-exposures` is server owned and idempotent. It accepts the
  field/entity identity plus the current server-issued claim IDs, re-derives the active conflict
  and its fingerprint, and rejects clean, resolved, stale, cross-tenant, or mismatched evidence.
  The client never authors or weakens the canonical fingerprint.
- The frontend records exposure only after the actionable conflict UI commits to the page. Loading
  a review payload or completing intake does not count as seeing a conflict.
- Planner loading recomputes the current trap conflict fingerprint and requires a matching
  `(org_id, user_id, case_file_id, conflict_fingerprint)` exposure row. Evidence changes therefore
  invalidate an old exposure automatically.
- Exposure is only one arming condition. The planner still requires unresolved status, at least two
  semantically different values, complete claim IDs, and a minimum claim confidence of `0.90`.
  When fresh non-repeating trap wording is exhausted, the trap remains unarmed rather than asking a
  prior question again.

## Consequences

- A ready case with an unseen conflict produces no trap.
- A conflict that changes after it was shown must be rendered again before it can influence an
  interview.
- Exposure rows are auditable product truth, not analytics guesses or client-authored assertions.
- Future DS-160 discrepancy probes can reuse the same fingerprint contract without weakening the
  silent-by-default rule.
