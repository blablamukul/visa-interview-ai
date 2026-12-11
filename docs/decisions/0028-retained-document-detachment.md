# 0028 - Retained document detachment and source-faithful review

Date: 2026-07-20
Status: accepted
Milestone: M2 - Case and plan

## Context

PRD section 5.3 requires uploaded documents to remain retained in GCS, while the intake UI must
let an applicant recover from a mistaken upload. A physical delete would violate the retention
contract. The review UI also previously collapsed competing claims to one case-level winner before
grouping by source, which made a successfully extracted admission letter appear to contain zero
fields.

## Decision

- "Remove from case" is a logical detach. The document and immutable extraction history remain
  retained, but `detaching` and `archived` documents are excluded from the active case projection.
- Active review data is source-faithful: each visible document keeps its own extracted claims even
  when another source currently wins case-level resolution.
- Re-extraction preserves immutable run and claim history, but replaces that document's active
  extracted evidence with claims from the latest successful run. User-entered corrections remain
  active and may legitimately conflict with the replacement evidence.
- Detachment hides the document and its extracted evidence together. User-entered corrections are
  preserved, and a derived claim is invalidated only when no active antecedent remains.
- Re-uploading retained bytes reattaches the existing document through a new current extraction run
  instead of creating duplicate retained evidence.
- Extraction completion locks the run, document, and case rows, then rebases the completed
  document's claims over the latest case aggregate. Concurrent document completions therefore merge
  without repeating model calls or dropping another document's evidence.
- Extraction ownership is a 15-minute lease fenced by both attempt number and exact start time.
  Stale workers cannot complete or fail a reclaimed attempt; every fenced non-success completion is
  surfaced to Cloud Tasks as a retryable HTTP 409.
- Document detachment is a 60-second lease. Review, same-content upload, and finalization recover an
  expired detachment, while fresh duplicate lifecycle operations remain guarded.
- Lifecycle writes retain version/current-run guards so stale workers, repeat DELETE requests, and
  concurrent intake edits cannot resurrect archived evidence or silently overwrite newer case data.

## Consequences

- Applicants can correct active-case mistakes without contradicting the V1 retention rule.
- The admission-letter extraction screen reflects the real five persisted fields rather than a
  case-resolution artifact.
- Concurrent extraction deliveries converge on one active evidence set, and abandoned workers are
  safely retried instead of returning a false success response.
- Account deletion remains the only V1 path that physically deletes user document objects.
