# 0015 - Append-only case claims and exact version references

Date: 2026-07-18
Status: accepted

## Context

The intake pipeline receives evidence from documents, user-entered gap-fill answers, and
system-derived fields. Those sources can disagree. The M2 fixture deliberately states Arjun's
education loan as both INR 3,800,000 in a document and INR 4,000,000 in a user answer. Flattening
those values into one mutable case JSON would discard the provenance needed by the planner, trap
tracker, and judge.

Plans and reports also need stable references. A later profile edit, persona edit, or registry swap
must not change what a completed session means.

## Decision

- Store every evidence value as an append-only `case_field_claims` row. A claim records its source
  kind, optional document and extraction-run references, normalized and display values, confidence,
  and the case version that first introduced it.
- Deduplicate only an identical claim fingerprint within one case file. There is intentionally no
  uniqueness constraint on field key, entity key, or normalized value, so competing claims coexist.
- Materialize each user-visible case state in `case_file_versions`. A version stores the complete
  claim-id set, resolved fields, unresolved and resolved conflicts, derived archetypes,
  completeness, and a content hash. Version rows and claim rows have no `updated_at` field; changes
  create a new version or an explicit resolving claim.
- Reference case versions through tenant-safe composite keys containing `org_id`. Interview plans,
  sessions, and AI invocation logs therefore cannot point at another tenant's case, document,
  extraction run, user, plan, or session.
- Version question-bank entries, personas, model-registry entries, and prompt-registry entries with
  composite logical-key/version primary keys. Content edits create a new version. Lifecycle flags
  such as `active` and `kill_switched` may change without rewriting historical content.
- Persist exact case, persona, plan, prompt, and model snapshots or version references on the
  session and invocation rows. A ready plan points to one immutable case version and one persona
  version.
- During the 0003 migration, convert M1's unversioned hardcoded persona identifiers into inactive
  version-1 compatibility snapshots. Any legacy placeholder plan identifier is retained inside the
  session snapshot and cleared before enforcing the M2 plan foreign key.

## Consequences

- Arjun's INR 3,800,000 document claim and INR 4,000,000 self-report remain independently
  queryable and can form trap ground truth without selecting either as canonical.
- Historical plans, sessions, and later judge reports remain reproducible after profile and
  registry changes.
- Tenant isolation is enforced by PostgreSQL in addition to application query scoping.
- Storage grows by immutable versions and claims. This is deliberate for v1 auditability; account
  deletion still removes the tenant graph through cascading ownership foreign keys.
- Writers must create a new version rather than updating versioned content. Repository and service
  code owns that write discipline, while positive-version, uniqueness, provenance, and exact
  composite-reference constraints guard the database boundary.
