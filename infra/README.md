# VisaVoice infrastructure

This directory is the reproducible M0 foundation for the existing GCP project
`visavoice-gcp-project` in `asia-south1` and the private GitHub repository
`blablamukul/visa-interview-ai`.

All operator scripts are read-only by default. They describe existing state and
print the mutations they would make. Passing `--apply` is required to change
GCP, GitHub, Artifact Registry, or local Docker state.

## Provisioned topology

| Layer | Resources |
| --- | --- |
| Network | Custom VPC, application subnet, regional proxy-only subnet, private service allocation and Service Networking peering |
| Runtime | Cloud Run `visavoice-frontend`, `visavoice-api`, `visavoice-realtime`, `visavoice-worker`; Cloud Run jobs `visavoice-migrate` and `visavoice-voice-harness` |
| Data | Private-IP Cloud SQL PostgreSQL 16, private-service-access Memorystore Redis 7.2 with AUTH, Cloud Tasks judge queue |
| Storage | Three private regional buckets for user documents, session audio, and ambience assets |
| Edge | Regional external HTTP/HTTPS Application Load Balancer, three regional serverless NEGs, same-origin path routing |
| Delivery | Regional Artifact Registry, GitHub Actions WIF, SHA-tagged linux/amd64 images |
| Identity | Shared runtime and Cloud Tasks identity plus a keyless GitHub deployer identity |

The URL map is explicit:

- `/`, `/app/*`, and `/admin/*` route to frontend.
- `/api/*` routes to API.
- `/ws/*` routes to realtime, including WebSockets.
- Worker is not attached to the public load balancer. Cloud Tasks invokes it
  with an OIDC token from the runtime service account.

API, realtime, worker, and the deployed voice-harness job use Direct VPC egress
through the application subnet with `private-ranges-only`. Frontend has no
data-plane VPC attachment. This matches the current Talenoa production pattern
and avoids an idle Serverless VPC Access connector.

## Certificate and hostname status

Production uses `TLS_MODE=acme-ip` with
`203-0-113-10.sslip.io`, which resolves to the reserved regional address
`203.0.113.10`. The dedicated ACME job issues a normal DNS-SAN certificate,
rotates the regional self-managed certificate, and verifies the public chain
and hostname without insecure client flags. Bootstrap emits
`https://203-0-113-10.sslip.io` as `PROD_BASE_URL`.

The DNS alias avoids blocking the owner demo on domain provisioning, while all
traffic still terminates at the mandatory fixed-IP load balancer. It is a
temporary external DNS dependency; a branded owned hostname should replace it
without changing the certificate-rotation or same-origin architecture.

To install an operator-provided trusted certificate after DNS is assigned:

1. Copy `infra/gcp/config.example.env` to the ignored
   `infra/gcp/config.env`.
2. Set `TLS_MODE=self-managed`, `LB_HOSTNAME`, `TLS_CERT_FILE`, and
   `TLS_KEY_FILE`.
3. Set a new `TLS_CERT_RESOURCE_NAME`. Compute Engine SSL certificate objects
   are immutable; rotation uses a new resource name.
4. Keep `HTTP_REDIRECT=false` until DNS resolves to the reserved IP and the
   certificate chain is independently verified.
5. Run `infra/gcp/configure-load-balancer.sh --apply`.
6. Set `PUBLIC_BASE_URL=https://<hostname>`, run the GitHub bootstrap again,
   and verify from a fresh browser before enabling `HTTP_REDIRECT=true`.

`TLS_MODE=self-signed` remains available only for transport-path recovery and
must never be represented as browser trusted.

## First bootstrap

Prerequisites:

- authenticated `gcloud` access to `visavoice-gcp-project`;
- billing already attached to that existing project;
- `gcloud`, `python3`, `openssl`, and `curl` installed;
- `gh` authenticated as the owner for GitHub setup.

Review the plan:

```bash
infra/gcp/bootstrap.sh
```

Apply it:

```bash
infra/gcp/bootstrap.sh --apply
```

The first apply enables APIs, provisions private SQL and Redis, creates the
Cloud Run skeleton, and configures the regional load balancer. These managed
operations can take several minutes. Re-running the same command reconciles
the named resources. Existing incompatible network CIDRs or NEG targets fail
closed instead of being silently replaced.

Outputs are written with mode `0600` to the ignored file
`infra/gcp/.generated/outputs.env`. It includes the WIF provider resource,
deployer service account, reserved IP, public base URL, and TLS trust
state.

Create or reconcile the private repository and Actions variables:

```bash
infra/github/bootstrap.sh
infra/github/bootstrap.sh --apply
```

The WIF provider accepts tokens only when all of these are true:

- repository is exactly `blablamukul/visa-interview-ai`;
- Git ref is exactly `refs/heads/main`;
- workflow identity starts with
  `blablamukul/visa-interview-ai/.github/workflows/deploy.yml@`.

The deploy workflow also checks the repository, branch, successful CI commit,
and checked-out SHA before requesting credentials. GitHub stores no long-lived
GCP key.

## Secret placeholders

Bootstrap creates Secret Manager containers for:

- `database-url` and `database-password`;
- `redis-url`;
- `google-api-key`;
- `azure-openai-endpoint` and `azure-openai-api-key`;
- `azure-openai-deployments`;
- `firebase-admin-credentials`;
- `admin-emails`.

Database and Redis connection secret versions are generated from the private
managed resources. Model and Firebase credential containers intentionally have
no version until an operator supplies real values. Add a value without placing
it in shell history:

```bash
printf '%s' "$GOOGLE_API_KEY" | \
  infra/gcp/set-secret.sh --apply --secret google-api-key
```

Or use a permission-restricted file:

```bash
infra/gcp/set-secret.sh \
  --apply \
  --secret firebase-admin-credentials \
  --value-file /secure/path/firebase-admin.json
```

The runtime identity receives secret access, while the frontend Cloud Run
revision receives no secret environment mappings. Secret payloads are never
baked into either image or exposed to browser code.

## Build and deploy

Build local linux/amd64 images and run the same container smoke used by CI:

```bash
infra/gcp/build-images.sh --apply --load --tag local-m0
source infra/gcp/.generated/images.env
infra/docker/container-smoke.sh "$BACKEND_IMAGE" "$FRONTEND_IMAGE"
```

Build and push an immutable release tag:

```bash
gcloud auth configure-docker asia-south1-docker.pkg.dev --quiet
infra/gcp/build-images.sh --apply --push --tag "$(git rev-parse HEAD)"
```

Deploy that tag:

```bash
infra/gcp/deploy.sh --apply --tag "$(git rev-parse HEAD)"
```

The deploy script enforces this sequence:

1. update the migration job to the new backend image;
2. execute Alembic migration and wait for success;
3. execute registry sync through the same release job and wait for success;
4. execute the idempotent deployed seed and wait for success;
5. deploy worker and bind only the Cloud Tasks caller as invoker;
6. deploy API;
7. deploy realtime with 2 CPU, 2 GiB, concurrency 5, one warm instance,
   three maximum instances, 3600-second timeout, and session affinity;
8. deploy frontend;
9. update the isolated voice-harness job without executing it;
10. execute ACME renewal and reconcile its 12-hour scheduler;
11. verify Cloud Run Ready conditions and `/`, `/api/healthz`, and
   `/ws/healthz` through the load balancer.

The regional load balancer uses Cloud Run serverless NEGs, so Compute backend
service timeout settings do not apply and must not be reconciled. Realtime
WebSocket lifetime is governed by the Cloud Run request timeout instead. The
deploy and verification paths enforce 3600 seconds there, while the runtime's
eight-minute interview cap remains the product guardrail.

When a release predates database migrations or code-backed registries, the
release task records that the current schema/registry is empty and exits
successfully. As soon as `alembic.ini` or
`backend.scripts.sync_runtime_registries` is packaged, the same immutable
release command runs the real operation without a service-startup migration.

Rollback is a normal ordered redeploy of a previously successful immutable SHA
tag. Schema rollback is not automatic; forward-compatible migrations remain
the release contract.

## Deployed voice harness

The release builds a dedicated non-root image containing `tools/` and the
checked-in `assets/test-audio/` library. The Cloud Run job receives private
Cloud SQL and Redis connection secret references, Direct VPC egress, and
read-only access to session recordings. Secret payloads are never command-line
arguments, image layers, generated results, or structured logs.

Plan the complete M1 gate without executing it:

```bash
infra/gcp/run-voice-harness.sh --scenario m1
```

Run the complete deployed M1 gate after trusted HTTPS and services are ready:

```bash
infra/gcp/run-voice-harness.sh --apply --scenario m1
```

Run one scenario repeatedly through the same seam for a later burn-in:

```bash
infra/gcp/run-voice-harness.sh \
  --apply \
  --scenario three-minute \
  --repeat 20
```

The M1 suite runs the full three-minute interview, ramble interruption, barge-in,
and paired Clean/Standard spectral checks. Every scenario requires completed DB
evidence, downloads both immutable GCS WAV generations, verifies checksums and
format, and resolves persisted turn byte slices. Sanitized execution and result
evidence is written under ignored `infra/gcp/.generated/` files.

## CI/CD

`.github/workflows/ci.yml` runs backend lint/tests, frontend verification,
shell and workflow validation, linux/amd64 image builds, real PostgreSQL and
Redis containers, migration/registry release commands, and health checks for
all four runtime roles.

`.github/workflows/deploy.yml` runs only after the named CI workflow succeeds
on `main`, or by a manual dispatch from `main`. It uses WIF, skips an existing
immutable SHA image rather than overwriting it, deploys in the order above,
and uploads the Cloud Run readback as release evidence.

## Verification

Inventory plus public-route verification:

```bash
infra/gcp/verify.sh
```

Route verification alone:

```bash
infra/gcp/smoke-test.sh --base-url http://<reserved-ip>
```

For the provisional self-signed HTTPS path only:

```bash
infra/gcp/smoke-test.sh \
  --base-url https://<reserved-ip> \
  --insecure
```

Static local validation that does not contact GCP:

```bash
infra/validate.sh
```

There is intentionally no destroy script. Cloud SQL, buckets, and recordings
contain durable user data; destructive teardown requires a separately reviewed
operator procedure.
