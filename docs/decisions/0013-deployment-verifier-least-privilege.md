# 0013 - Least-privilege deployment inventory verification

Date: 2026-07-18

## Status

Accepted

## Context

The production workflow deploys with a GitHub Workload Identity Federation
service account and performs an independent inventory check after rollout. The
ACME path reads the certificate-renewer role and bucket policy; M2 additionally
checks project and service-account policies for Firebase, seed, signed-URL, and
Cloud Tasks boundaries. Existing resource roles do not cover every one of
those policy reads, so otherwise-successful rollouts could fail only during
final inventory verification.

Broad IAM or Storage administration roles would grant mutation capabilities the deploy workflow does not need.

## Decision

Create the project custom role `visavoiceDeploymentVerifier` with exactly the
read-only IAM-policy permissions exercised by deployment verification:

- `iam.roles.get`
- `iam.serviceAccounts.getIamPolicy`
- `resourcemanager.projects.getIamPolicy`
- `storage.buckets.getIamPolicy`

Bind that role to the GitHub deployer. Remove the broader `roles/iam.roleViewer` binding. Keep existing bucket-viewer bindings for ordinary bucket metadata.

Run all privileged inventory reads during deployment preflight, even when the
expensive ACME runtime and voice-harness checks are skipped. The same checks
remain part of full verification through the shared baseline path.

## Consequences

- Missing verifier permissions fail before image builds and service rollout.
- The deployer can inspect the project, service-account, custom-role, and bucket
  policy surfaces not covered by its existing resource viewer/deployer roles,
  but cannot change those policies through this verifier role.
- The custom role definition is itself verified for exact permission equality, preventing accidental privilege growth.
