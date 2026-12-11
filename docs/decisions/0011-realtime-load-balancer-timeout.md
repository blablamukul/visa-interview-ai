# 0011 - Govern realtime WebSocket lifetime at Cloud Run

Date: 2026-07-18
Status: accepted

## Context

The regional Application Load Balancer routes all three Cloud Run services
through serverless NEGs. Compute backend service timeout settings do not apply
to serverless NEG backends and GCP rejects attempts to change them. The
`timeoutSec` field can still read as 30 seconds, but it is not the WebSocket
connection lifetime for this topology.

Cloud Run WebSockets are subject to the service request timeout. The M1 harness
must hold a connection for three minutes, the interview runtime permits up to
eight minutes, and the realtime Cloud Run service supports a 3600-second
request timeout.

References:

- https://cloud.google.com/load-balancing/docs/negs/serverless-neg-concepts
- https://cloud.google.com/run/docs/triggering/websockets

## Decision

- Do not pass `--timeout` when creating or updating backend services backed by
  serverless NEGs.
- Keep the realtime Cloud Run deployment request timeout at 3600 seconds.
- Make deployment verification read back the realtime Cloud Run service's
  `spec.template.spec.timeoutSeconds` value and fail if it differs from 3600.

## Consequences

- Load-balancer reconciliation uses only settings supported for serverless
  NEGs and no longer fails while trying to update `timeoutSec`.
- Verification checks the timeout that actually governs the WebSocket request.
- The runtime's 480-second interview cap remains the product guardrail.
- Timeout drift is detected before deployed voice-harness evidence is accepted.
