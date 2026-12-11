# 0030 - Server-backed M2 completion state

Date: 2026-07-20
Status: accepted
Milestone: M2 - Case and plan

## Context

The processing route previously ticked four review stages using local timers, then remained on the
page. M3 judge tasks and reports do not exist yet, so presenting transcript review, case checking,
and decision preparation as completed work was false and created a dead end.

## Decision

- M2 processing polls an authenticated, tenant-scoped interview-session status endpoint.
- The page displays only states supported by persisted session data. A completed M2 session is
  described as saved, with direct actions to return home or start another interview.
- No timer may claim judge, report, or decision progress before the M3 worker pipeline exists.
- M3 will extend the same server-backed status surface with real queued/running/report-ready stages
  rather than replacing it with client choreography.

## Consequences

- Completed interviews no longer strand users or fabricate pipeline progress.
- The M2 UI remains honest while preserving the route and status seam needed by M3.
