# 0045 - DS-160 canonical claim reconciliation

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - DS-160 rehearsal file

## Context

The DS-160 is the legitimate source of consular discrepancy questions, but VisaVoice must not
create a second profile store or bypass the claim/conflict rules hardened in Phases A through C.
Imported confirmation artifacts also need to retain document, extraction-run, page, and verbatim
evidence after the applicant confirms or corrects a value. Broadly copying atomic DS-160 values
into older composite profile fields would create new phantom conflicts.

## Decision

- `0008_m35_ds160` adds an owner-scoped `ds160_forms` anchor while the append-only
  `case_field_claims` table remains the source of truth for every DS-160 value, conflict, and
  resolution.
- The structured registry uses primary `ds160.*` field keys. A registry item may project into an
  existing case field only when both sides are semantically atomic and equivalent. Composite or
  free-form fields such as family-abroad narratives, work/education histories, social-handle
  summaries, and sponsor summaries are never raw aliases.
- DS-160 provenance is explicit:
  - `ds160_extracted` claims require document ID, extraction-run ID, positive page, and verbatim
    text.
  - `ds160_manual` claims record applicant confirmation or entry. When a manual confirmation
    follows an import, it resolves the imported claim IDs while retaining the original receipts in
    the current response and conflict options.
- Confirmation-document import reuses the existing document storage and structured extraction
  pipeline. Manual entry remains the guaranteed path; import is only an accelerator.
- Semantic reconciliation reuses the canonical claim merger, including money/unit normalization.
  No DS-160-specific string comparison or parallel conflict table is introduced.
- The Phase B conflict UI remains the only resolution surface. A DS-160 discrepancy can influence
  planning only when the exact current conflict fingerprint has a persisted render-time exposure
  row under ADR 0043; seed data never pre-authorizes exposure.
- The code-authoritative acceptance fixtures are clean Priya and exactly-one-mismatch Rohit. The
  Rohit mismatch is `admission.university`: DS-160 manual value versus two extracted document
  receipts, so the Phase E proof is genuinely DS-160-versus-document.
- User-facing copy states that the module is a rehearsal aid, not a filing tool, and provides no
  legal or filing advice.

## Consequences

- Planner, runtime, judge, report, replay, and exposure auditing consume the same claims and
  receipts as ordinary intake; DS-160 cannot silently bypass tenant or provenance boundaries.
- Confirming an import does not erase its evidence, while later source-scoped corrections remain
  append-only and auditable.
- A clean form produces neither conflict UI nor discrepancy probe. A changed or newly imported
  conflict must be rendered again before it can arm a probe.
- Supporting another DS-160 artifact variant is a registry/extractor change, not a schema fork.
- Future extraction improvements may add safe atomic projections, but ambiguous name splitting or
  composite-field projection requires a separate evidence-backed decision.
