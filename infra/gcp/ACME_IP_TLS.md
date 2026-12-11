# Trusted HTTPS on the fixed load-balancer through a DNS alias

`TLS_MODE=acme-ip` uses the public alias `203-0-113-10.sslip.io`, which resolves
to the fixed regional address `203.0.113.10`. Let's Encrypt issues a normal
DNS-SAN certificate through HTTP-01. A private GCS bucket holds Certbot state
and challenge objects. Only the renewer can modify that bucket; the API runtime
has read-only object access. A dedicated Scheduler identity can invoke only the
renewer job.

The renewer custom role is limited to regional SSL-certificate create/get/list/delete, regional
target-HTTPS-proxy get/set-certificate/update, and regional URL-map use permissions. The regional
proxy update command uses the Compute patch API, so `compute.regionTargetHttpsProxies.update` and
`compute.regionUrlMaps.use` are required to retain the proxy's existing URL map while replacing
its certificate set; no global certificate or proxy permissions are granted.

The HTTP URL map always sends `/.well-known/acme-challenge/*` to the API. Other
port-80 requests redirect to HTTPS when `HTTP_REDIRECT=true`. Reconciliation in
ACME mode never replaces certificates already attached to the HTTPS proxy. The
renewer attaches a new certificate before verification and removes the previous
ACME/provisional certificate only after normal CA, hostname, and SNI validation
passes.

## Apply sequence

Create `infra/gcp/config.env` from `config.example.env`, uncomment and set
`ACME_EMAIL` to the certificate operator's real email address, and leave
credentials out of the file. Then run:

```bash
infra/gcp/bootstrap.sh --apply --config infra/gcp/config.env
tag="$(git rev-parse HEAD)"
gcloud auth configure-docker asia-south1-docker.pkg.dev --quiet
infra/gcp/build-images.sh --apply --push --tag "$tag" --config infra/gcp/config.env
source infra/gcp/.generated/images.env
infra/gcp/deploy.sh --apply --config infra/gcp/config.env \
  --backend-image "$BACKEND_IMAGE" \
  --frontend-image "$FRONTEND_IMAGE" \
  --acme-renewer-image "$ACME_RENEWER_IMAGE"
infra/gcp/verify.sh --config infra/gcp/config.env
```

Deployment executes the renewer once before smoke verification and creates a
UTC Scheduler trigger at `0 */12 * * *`. Verification confirms that the alias
still resolves to the reserved IP and writes the alert-ready snapshot
`infra/gcp/.generated/acme-status.json`, including certificate expiry,
scheduler state, and the latest renewal execution result.

The alias is a temporary demo dependency, not a branded domain. Replacing it
with an owned hostname requires only changing `ACME_HOSTNAME` after DNS points
to the same reserved address.
