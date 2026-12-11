# VisaVoice ACME renewer

This image obtains a standard Let's Encrypt DNS certificate for
`203-0-113-10.sslip.io`, which resolves to the fixed load-balancer IP `203.0.113.10`, with
Certbot 5.7.0. It publishes HTTP-01 key authorizations to a private GCS prefix; the API's public
`/.well-known/acme-challenge/{token}` route is the only reader.

Required environment variables:

- `ACME_EMAIL`
- `ACME_STATE_GCS_URI`, an exact private object URI such as
  `gs://<private-bucket>/acme/state/certbot.tar.gz`
- `ACME_CHALLENGE_GCS_URI`, a private prefix such as
  `gs://<private-bucket>/http-01`
- `ACME_DOMAIN=203-0-113-10.sslip.io` and `ACME_EXPECTED_LB_IP=203.0.113.10`
- `GCP_PROJECT_ID`, `GCP_REGION`, `LB_HTTPS_PROXY_NAME`, and `ACME_CERT_RESOURCE_PREFIX`

The API service receives the same challenge location as `ACME_CHALLENGE_BUCKET=<bucket>` and
`ACME_CHALLENGE_PREFIX=http-01`. The challenge prefix must be routed over port 80 to the API
while ordinary HTTP traffic may redirect to HTTPS.

Run the Cloud Run Job at least daily. Certbot decides when the standard/default-profile
certificate is due;
`ACME_FORCE_RENEWAL=true` exists only for a deliberate operator recovery. The job restores and
persists Certbot account, renewal, archive, and key state in GCS, creates an immutable regional
Compute certificate, attaches it ahead of the previous certificate, verifies the public endpoint
against the fixed IP with normal CA validation, the DNS hostname, and explicit SNI, then detaches
and deletes only ACME-owned or explicitly listed legacy certificate resources. A failed
verification rolls the proxy back.

Regional proxy updates are postcondition-checked. If the Compute PATCH commits
but the CLI returns a transient non-zero status, the renewer confirms the exact
attached certificate set before deciding whether cleanup or rollback is safe.

The job identity is assumed to have only:

- object create/read/delete permissions on the state and challenge prefixes;
- regional Compute SSL certificate create/get/delete permissions;
- regional target HTTPS proxy get/update permissions.

No service-account key or ACME secret belongs in the image. Cloud Run supplies Application
Default Credentials. Logs contain event codes only; challenge values and private-key material are
never printed. Validate locally without contacting GCP:

```bash
infra/acme-renewer/test.sh
```
