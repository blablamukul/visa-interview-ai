# 0017 - Deterministic specimen document fixtures

**Status:** Accepted
**Date:** 2026-07-18
**Milestone:** M2 - Case and plan

## Context

PRD section 5.4 requires three complete mock applicants and five realistic documents per
applicant. The documents must exercise the real upload and extraction path, remain internally
consistent, and be unmistakably fictional. Arjun must contain one deliberate material conflict:
the education-loan document states INR 38 lakh while his gap-fill answer states INR 40 lakh.

The repository also needs stable identifiers and checksums so local and deployed seeding can
repair fixtures without creating duplicate users, case files, documents, or extraction runs.

## Decision

`tools/generate_mock_documents.py` is the code-authoritative source for the fixture set. It emits:

- `assets/mock-profiles/manifest.json` for authentication references and profile-manifest hashes.
- One deterministic profile manifest for Arjun Mehta, Priya Nair, and Rohit Sharma.
- Five A4 PDFs per profile: I-20-style student summary, admission letter, bank statement,
  funding evidence, and academic transcript.

The generator uses ReportLab invariant mode, fixed metadata timestamps, built-in fonts, and
uncompressed page streams. Every committed PDF is therefore byte-stable across repeated runs in
the supported PDF runtime. Each profile manifest records both the PDF SHA-256 and a separately
canonicalized expected-claims SHA-256.

## Safety boundary

Every page contains the diagonal text `SPECIMEN - FICTIONAL TRAINING DOCUMENT` and the footer:

> Generated for VisaVoice QA. Not valid for admission, banking, immigration, identity, or credit verification.

The fixtures use text-only fictional mastheads. They contain no seals, logos, signature images,
government form reproductions, or potentially valid government identifiers. Student references
begin with `SPEC-N-`. Institution and bank contact domains use the reserved `.example` suffix.

The PRD-mandated Purdue rejection exists only as self-reported application history in Arjun's
manifest. No PDF purports to have been issued by Purdue or contains its name or branding.

## Consistency contract

The only material discrepancy is:

| Source | Value |
|---|---:|
| Bank of Ashwapur education-loan sanction | INR 38,00,000 |
| Arjun gap-fill answer | INR 40 lakh |

Both values remain present. Seed and planner code must not silently resolve the conflict. It is a
case-file consistency flag and future interview-plan trap input.

Priya's fellowship is exactly USD 39,600, or 80% of her USD 49,500 first-year estimate. Rohit's
uncle commits INR 38,00,000 from an INR 42,50,000 available balance. Bank activity equations,
program dates, academic averages, and document-to-case claims are validated by tests.

## Authentication fixtures

The root manifest defines five Firebase identities: the three profile accounts, one fresh account,
and one superadmin. It commits email addresses, deterministic Firebase UIDs, and allowed Firebase
test-phone OTP fixtures. Passwords are never present; each account references a dedicated Google
Secret Manager secret. The superadmin has no test-phone fixture and also references the admin
allowlist secret.

## Regeneration and verification

Run with the bundled PDF runtime:

```bash
RUNTIME_PY=python3.12
"$RUNTIME_PY" tools/generate_mock_documents.py
"$RUNTIME_PY" tools/generate_mock_documents.py --check
```

Asset contracts:

```bash
cd backend
uv run pytest tests/test_mock_profile_assets.py -q
uv run ruff check ../tools/generate_mock_documents.py tests/test_mock_profile_assets.py
uv run ruff format --check ../tools/generate_mock_documents.py tests/test_mock_profile_assets.py
```

For visual verification, render every PDF with Poppler into `tmp/pdfs/`, inspect each PNG for
clipping, overlap, broken glyphs, and watermark/footer presence, then remove the temporary output.

## Consequences

- M2 seeding can key document uploads and extraction idempotency from committed checksums.
- Fixture changes are explicit: changing any claim regenerates the PDF and profile-manifest hash.
- The PDFs favor extraction clarity and fictional safety over exact imitation of real institutions.
- The generator requires ReportLab only when regenerating assets; runtime and backend tests consume
  committed PDFs and JSON using standard-library checks.
