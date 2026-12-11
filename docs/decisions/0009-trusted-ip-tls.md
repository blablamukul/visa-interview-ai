# 0009 - Browser-trusted TLS through a DNS alias of the fixed load-balancer IP

Date: 2026-07-18
Status: accepted

## Context

The regional application load balancer has the reserved address `203.0.113.10`, but the project
has no controlled DNS zone. Its provisional self-signed certificate is sufficient for
transport-path smoke tests but not for a fresh-browser microphone session. Direct Cloud Run URLs
bypass the mandatory same-origin load balancer and are blocked by the configured ingress.

Let's Encrypt successfully issued a standards-valid short-lived certificate containing the IP
SAN, but the regional Compute SSL certificate API rejected that leaf. Continuing to retry the
same IP-only certificate cannot produce a deployable regional load-balancer configuration.

## Decision

- Use `203-0-113-10.sslip.io`, which resolves to `203.0.113.10`, as the temporary production
  hostname. Request a standard DNS certificate through HTTP-01 with Certbot's normal/default
  certificate profile and rotate it as a regional self-managed Compute SSL certificate.
- Route `/.well-known/acme-challenge/*` over both HTTP and HTTPS to the API.
  The API reads one validated key authorization from a private GCS prefix and
  otherwise returns a uniform, non-cacheable 404.
- Run Certbot in a dedicated non-root Cloud Run job. Store Certbot account and
  renewal state in the private ACME bucket; never place keys or credentials in
  the image or repository.
- Before issuance, require the alias to resolve to the reserved IP. Attach the new certificate
  before verification, connect to the fixed IP while sending the alias as SNI, validate the DNS
  identity and normal CA chain without insecure curl flags, then remove only the prior
  VisaVoice-managed certificate. Roll back the proxy on failure.
- Invoke the job once during deployment and every 12 hours through Cloud
  Scheduler. Persist certificate expiry and last-execution status as deployment
  evidence.

## Consequences

- The canonical deployed URL is `https://203-0-113-10.sslip.io` until a branded domain is
  available; HTTPS and WSS remain same-origin through the required regional load balancer.
- The temporary hostname depends on sslip.io DNS availability. The fixed-IP check prevents an
  unexpected DNS answer from being accepted by the renewal job, but a DNS outage can still delay
  issuance or user access.
- Renewal uses Certbot's normal lifecycle. The scheduler, post-deploy verifier, and later M5
  monitoring must still alert before trust expires.
- No owner DNS action is required, and bootstrap reconciliation cannot replace the active ACME
  certificate with the provisional self-signed certificate.
