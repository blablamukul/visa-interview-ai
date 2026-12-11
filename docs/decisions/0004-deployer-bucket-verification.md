# 0004 - Bucket-scoped deployment verification access

Date: 2026-07-18
Status: accepted

## Context

The production deployment verifies that the three private application buckets exist by calling `gcloud storage buckets describe`. That operation requires `storage.buckets.get`. Google's current `roles/storage.viewer` definition grants bucket-listing metadata but does not grant `storage.buckets.get`, so the Workload Identity deployer could complete the rollout and then fail its inventory verification.

## Decision

- Grant the GitHub deployer `roles/storage.bucketViewer` separately on the user-documents, session-audio, and ambience-assets buckets.
- Remove the deployer's project-wide `roles/storage.viewer` grant.
- Run the inventory verification once immediately after Workload Identity authentication, before image builds, and again after rollout.
- Keep object read and write permissions exclusive to the runtime service accounts that need them.

## Consequences

- The deployer can read bucket metadata for exactly the three application buckets but cannot list or read their objects.
- Missing or drifted deployment permissions fail before the expensive image build.
- The final verification still proves that the deployed resource inventory remains readable through the same keyless CI identity used for rollout.
