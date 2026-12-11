# 0020 — Idempotent M2 seeding

**Status:** Accepted
**Date:** 2026-07-18
**Milestone:** M2 — Case and plan

## Context

M2 needs one command to converge local and deployed environments to the same five test
identities, three complete mock case files, fifteen specimen documents, question bank,
personas, and model/prompt registries. The command must be safe to rerun, must exercise the
real case-intake extraction path, and must not commit or print credentials.

## Decision

- Stable fixture IDs and manifest SHA-256 values are authoritative. Database rows are
  upserted by those IDs and repaired to the manifest contract on each run.
- Each profile starts with version 1 containing user-entered gap-fill claims and the planted
  manifest conflict. Version 2 is created only after every document for that profile has a
  successful current extraction run with non-empty supported claims. The resulting version must
  retain document-derived core fields and normalized fixture facts required by the PRD case-file
  contract before it can count as a ready seeded profile. All five document results are batched
  into that one immutable version so reruns cannot create version churn.
- Successful extraction runs are skipped by a stable idempotency key over the fixture-manifest
  version, document SHA-256, model deployment, extraction prompt version, and schema version.
  Prompt changes therefore reprocess the affected document exactly once instead of reusing stale
  structured output. A missing extractor
  defers documents in `uploaded` state and creates no run, claim, or synthetic extraction
  result. `SEED_REQUIRE_EXTRACTION=true` makes missing Gemini credentials a hard failure.
- Production extraction uses `CaseIntakeService` for upload validation and processing with
  `GeminiStructuredExtractor` and `gemini-3.5-flash`. Deterministic extractors exist only in
  tests and schema probes.
- The normal seed entry point writes every PDF through `LocalDocumentStorage` locally or GCS
  in deployed mode. GCS create-if-absent conflicts are accepted only after downloading and
  verifying that the existing object has the same SHA-256.
- Firebase Auth users are converged through Firebase Admin using the fixed UIDs in the
  manifest. Password values are read at runtime from the manifest's Secret Manager version
  references. Passwords are never written to application tables, command output, or source.
- The dedicated fresh-intake fixture is reset to its manifest contract on every seed: its
  application-owned cases, documents, plans, and sessions are removed while its Firebase and
  application identity remain stable. This destructive convergence is limited to that explicit
  test tenant and never applies to normal users or the three profile fixtures.
- Every seed report includes fixture-scoped post-state counts and a `converged` boolean. Counts
  cover identities, ready profile cases, documents, current extraction evidence, registries, the
  planted Arjun conflict, and the fresh fixture's required zero state. Delta-only creation counts
  remain available but are not accepted as proof of final state.
- Registry defaults use the exact available Azure deployment names:
  `gpt-realtime-2.1`, `gpt-realtime-2.1-mini`, `gpt-realtime-2`, and `gpt-5.6-sol`.
- The logical Gemini Pro planner/fallback role maps to the verified available deployment
  `gemini-3.1-pro-preview`; the unavailable bare ID `gemini-3.1-pro` is not seeded.

## Runtime contract

Deployed seeding requires `DATABASE_URL`, `GCP_PROJECT_ID`, `FIREBASE_PROJECT_ID`, and
`USER_DOCS_BUCKET`. `GOOGLE_API_KEY` may be injected directly; otherwise the seeder reads
`google-api-key/versions/latest` through Secret Manager. Firebase Admin may use
application-default credentials; `FIREBASE_ADMIN_CREDENTIALS_JSON` remains an optional
explicit credential. The release identity needs access to the extractor and five test-password
secret versions, Firebase Auth user administration, the user-documents bucket, and Cloud SQL.

The five password references are:

- `visavoice-test-arjun-password`
- `visavoice-test-priya-password`
- `visavoice-test-rohit-password`
- `visavoice-test-fresh-password`
- `visavoice-test-superadmin-password`

## Consequences

- A successful second run reports no newly created rows or Firebase users and makes no repeat
  extraction calls, while still revalidating document storage, authoritative fields, current
  invocation telemetry, normalized case coverage, and the fresh fixture's empty state.
- An environment without extraction credentials remains honest and inspectable rather than
  appearing seeded with fabricated AI output.
- Fixture manifest changes require an intentional manifest-version/checksum update; silent
  fixture drift fails before any database or identity mutation.
