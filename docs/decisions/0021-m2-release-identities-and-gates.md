# 0021 — M2 release identities and gates

**Status:** Accepted  
**Date:** 2026-07-18  
**Milestone:** M2 — Case and plan

## Context

M2 adds Firebase test-user provisioning, real document extraction, private worker
callbacks, and signed document previews. Reusing a general runtime identity for
Firebase administration or passing a long-lived Firebase key would expand the
blast radius. Seeding before the schema and code-authoritative registries are
ready would also make a release non-reproducible.

## Decision

- Run the deployed seed as its own Cloud Run job and dedicated service account.
  Only that identity receives Firebase Authentication administration, access to
  the five test-password secrets, Cloud SQL, Gemini credentials, and object
  administration on the specimen-document bucket.
- API and realtime verify Firebase tokens with Application Default Credentials
  and read-only Firebase Authentication access. No runtime consumes the legacy
  Firebase Admin credential secret.
- The deployed voice harness receives only the Firebase Web API key and the
  Arjun and Priya fixture passwords needed by the M2 differentiation scenario
  as Cloud Run secret mappings. It cannot read the Rohit, fresh-account, or
  superadmin passwords.
- Cloud Tasks calls the private worker with an OIDC token minted for the tasks
  identity. The Cloud Tasks service agent may mint that token, and the worker's
  `roles/run.invoker` policy is restricted to the tasks identity.
- The API signs short-lived GCS preview URLs keylessly: it can read the object
  and has `iam.serviceAccounts.signBlob` through a self-scoped Token Creator
  binding.
- Release execution is fail-closed and ordered: migrate schema, sync registries,
  run the idempotent real-extraction seed, then deploy worker, API, realtime,
  frontend, and supporting jobs.

## Consequences

- A seed or registry failure prevents any service rollout.
- Passwords and Firebase API-key values never appear in source, command
  arguments, deployment logs, or image history.
- Verification must inspect project, service-account, secret, bucket, Cloud Run,
  and job policies. The deployment verifier custom role contains only the
  read-only IAM-policy permissions needed for those checks.
