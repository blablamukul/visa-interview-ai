# 0041 - Phase B provenance and resolution contract

Date: 2026-07-22
Status: accepted
Milestone: M3.5 - Transparency and information architecture

## Context

The case-intake backend already persists document IDs, extraction-run IDs, page numbers,
verbatim evidence, manual-entry context, currencies, entities, and claim-resolution links. The
frontend previously reduced those receipts to labels such as "from loan sanction letter" and
reduced conflicts to a generic warning. That made the UI less truthful than the stored data and
forced any richer conflict UI to reimplement semantic equality in TypeScript.

The Phase B field restructure also introduces passport-semantic names and decomposed financial
and co-signer inputs while the planner, fixtures, and historical cases still consume established
aggregate keys.

## Decision

- Claim receipts remain the only provenance source. Frontend state preserves the server-provided
  document ID, filename join, page, verbatim text, source context, entity, currency, and claim ID.
  Document viewing uses the tenant-scoped preview URL and opens the cited PDF page when available.
- The backend groups active conflicts into semantic value options using the same normalization that
  determines whether claims conflict. The client never decides that two monetary or textual values
  are equivalent.
- Conflict resolution is a server-owned action. The client supplies the current case version and a
  selected claim/option; the server validates the exact active conflict, derives the selected value
  and provenance, resolves every competing active claim, rejects stale requests, and returns the
  refreshed review. Generic caller-composed claim patches are not treated as authoritative
  one-tap conflict resolution. The action is
  `POST /api/case-files/current/conflict-resolutions` with `base_version`, `field_key`, optional
  `entity_key`, and the server-issued option `selected_claim_id`.
- Only actionable unresolved conflicts appear in intake. A successful resolution refreshes the
  review immediately; zero actionable conflicts removes the differences stage entirely.
- Field specifications are data-driven and complete: what is requested, exact expected format, one
  worked example, and the source document or DS-160 item. The nine profile sections remain directly
  navigable with completion state inside the three user-facing mental stages.
- New decomposed fields are stored explicitly. Compatibility projections for established aggregate
  keys remain deterministic until downstream planner/extraction consumers migrate, so Phase B does
  not silently invalidate existing cases or fixtures.
- Interview history is read through an authenticated, tenant-and-user-scoped list contract. Report
  and transcript-replay links are derived from session IDs; users never need to know hidden URLs.

## Consequences

- Every user-visible extracted value and conflict alternative can show its receipt without a new
  document-storage endpoint or database migration.
- Three-way conflicts, later contradictory evidence, duplicate resolution writes, and stale tabs
  are handled at one canonical server boundary.
- The frontend can be restyled in Phase D without changing provenance or resolution semantics.
- Compatibility projections are temporary integration affordances, not a second source of truth;
  future milestones may migrate downstream consumers to the decomposed keys and then retire them.
