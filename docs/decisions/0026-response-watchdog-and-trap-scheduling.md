# 0026 — Response-start watchdog and explicit trap scheduling

## Status

Accepted for M2 on 2026-07-19.

## Context

A provider-backed interview committed an applicant turn but never emitted a
response start. The session waited until the harness timed out. A later run
also showed that assigning trap phases from the current probe-area index could
link a salary answer to the loan trap even when the officer had not asked the
trap question.

## Decision

- Each post-user response expectation carries a monotonic creation time.
- The runtime waits 15 seconds for a response start, records
  `response_start_timeout`, and uses the existing single response retry. A
  second timeout fails the runtime instead of allowing an eight-minute hang.
- A non-cancelled active or provisional response suppresses the watchdog so a
  provider that starts responding before its turn-commit acknowledgement is
  not retried.
- Consistency-trap setup and probe are explicit scheduled questions. Setup is
  asked early; when its directive materially overlaps the next planned
  question, it replaces that question instead of producing an immediate
  duplicate. The probe is asked only after the final planned question.
- Trap evidence is attached only to the applicant answer following the
  scheduled trap question. Probe-area position alone never creates a link.
- Trap probes do not inherit an unrelated final-area required-want. A setup
  that replaces a planned question retains that question's required-want.

## Consequences

The session now has bounded recovery for the observed no-start failure and the
voice harness can prove that persisted trap events reference the questions the
officer actually spoke. Separate opener and already-started-but-stalled
watchdogs, plus deeper concurrent-upload recovery, remain deliberate non-exit
deferrals in `docs/progress.md`.
