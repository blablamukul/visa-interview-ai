# 0010 - Run deployed voice verification as an isolated Cloud Run job

Status: accepted on 2026-07-18

## Context

PRD section 7.9 requires the same headless voice harness to verify local and
deployed behavior. The deployed gate also needs private Cloud SQL access and
must prove that persisted recording references resolve to actual private GCS
objects. Shipping these tools inside the realtime service would enlarge its
latency-sensitive image and grant test-only read permissions to production
traffic.

## Decision

Build a dedicated `visavoice-voice-harness` image and Cloud Run job. The image
contains only the locked backend runtime dependencies, `tools/`, and
`assets/test-audio/`; it runs as UID/GID 10001. The job has a separate service
account, Direct VPC egress, the Cloud SQL attachment, `DATABASE_URL` and
`REDIS_URL` secret references, and read-only access to the session-audio bucket.
It receives no model credentials because it exercises the public browser
WebSocket path exactly as a client does.

The release updates the job definition but never executes model traffic
automatically. Operators explicitly run `infra/gcp/run-voice-harness.sh
--apply --scenario m1`. The M1 suite covers the three-minute, ramble,
barge-in, and paired Clean/Standard spectral scenarios. A single scenario can
be repeated through the same job for the M6 burn-in.

Every job scenario requires strict DB evidence. It additionally downloads the
immutable GCS generations for both WAV tracks, checks size and SHA-256,
validates the WAV format, and resolves every persisted turn byte range against
the downloaded object. Results are emitted as one structured, secret-free JSON
log record and copied to ignored operator evidence files.

## Consequences

- The realtime image and runtime identity remain free of harness code and
  recording-read permissions.
- Failed assertions fail the Cloud Run execution; retries are disabled so a
  failed or expensive voice run is never silently duplicated.
- The task timeout is three hours, which covers the M1 suite and later repeated
  burn-in scenarios while retaining one task and one-way execution.
- First-deploy preflight skips the not-yet-created job; post-deploy verification
  requires its full VPC, secret, identity, and command contract.
