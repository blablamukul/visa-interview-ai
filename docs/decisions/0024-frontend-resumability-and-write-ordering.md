# 0024 - Account-scoped resumability and ordered case writes

Date: 2026-07-18
Status: accepted
Milestone: M2 - Case and plan

## Context

The five-step intake must survive refreshes and abandoned sessions, including a fresh server case
at version zero. Firebase users can sign out and switch accounts in one browser. Autosave and
review-save requests can also overlap with new typing, which creates a risk of leaking another
user's draft or marking an unsent edit as saved.

## Decision

- Scope intake and pre-interview local-storage keys by the authenticated Firebase UID. Do not read
  or reuse another account's local draft after sign-out or identity change.
- Treat case version zero as a valid authenticated optimistic-concurrency base. Serialize PATCH
  requests through one client queue and keep the latest server version in a ref so each request
  starts from the preceding response.
- Persist the current intake step on the server and locally. On refresh, merge server evidence with
  local dirty fields and resume at the furthest valid step without discarding unfinished edits.
- Snapshot the exact dirty review values included in a PATCH. When it resolves, mark a field clean
  only if its current value still equals the submitted value; a newer edit remains dirty and is
  included in the next save batch.
- Represent deletion explicitly as a `clear` claim operation rather than sending an empty string.
- Require a server-confirmed ready case and a completed non-silent three-second echo playback
  before creating a plan. Mic readiness remains tab-scoped so a refreshed page performs a fresh
  hardware check.

## Consequences

- Browser account switching cannot expose another fixture user's intake or interview preferences.
- Refresh, retry, and concurrent typing preserve the user's latest value without optimistic-version
  races.
- Clearing a value and editing a finalized case produce auditable new case versions and invalidate
  readiness before another interview.

