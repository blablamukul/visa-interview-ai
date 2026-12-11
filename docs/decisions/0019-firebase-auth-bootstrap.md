# 0019 - Bootstrap Firebase Authentication through auditable APIs

Date: 2026-07-18
Status: accepted

## Context

M2 requires Google, phone, and email/password authentication in the existing
`visavoice-gcp-project` Firebase project. Google sign-in was already configured
through the Firebase console, while phone test fixtures, the SMS-region policy,
authorized domains, and a reusable Web App still needed a reproducible
bootstrap path.

This configuration contains sensitive surfaces. A bootstrap command must not
print OAuth provider configuration, access tokens, Firebase Web API keys, or
phone verification codes. It must also avoid granting the GitHub deployer
write access to Firebase Authentication merely so deployments can verify the
result.

## Decision

Use `infra/gcp/configure-firebase-auth.sh` as the standalone Firebase Auth
bootstrap. The script uses a short-lived token from the active `gcloud`
identity and the official Firebase Management and Identity Toolkit Admin REST
APIs. It does not require the Firebase CLI and does not read a Web App SDK
configuration artifact or API key.

Every REST request carries `X-Goog-User-Project: visavoice-gcp-project` so
service-usage quota and billing checks are attributed to the target project;
the bearer token alone is insufficient for Firebase Management requests made
with local Application Default Credentials.

The command defaults to `--plan`. Only `--apply` performs mutations.

```bash
bash infra/gcp/configure-firebase-auth.sh --plan
bash infra/gcp/configure-firebase-auth.sh --apply
```

An operator may pass the existing infrastructure configuration explicitly:

```bash
bash infra/gcp/configure-firebase-auth.sh \
  --plan \
  --config infra/gcp/config.env
```

The script reconciles these resources:

1. It verifies the Firebase and Identity Toolkit APIs and plans or applies
   their enablement.
2. It retrieves the Firebase project and calls `projects:addFirebase` only
   when the existing Google Cloud project has not yet been Firebase-enabled.
3. It retrieves `projects/{project}/config` and calls
   `identityPlatform:initializeAuth` only when no Auth configuration exists.
4. It patches only these Auth fields through an explicit update mask:
   - email enabled with passwords required;
   - phone-number sign-in enabled;
   - the four fixed test-number mappings;
   - the SMS allowlist policy, preserving existing allowed regions and adding
     India (`IN`); and
   - authorized domains.
5. It reads `defaultSupportedIdpConfigs/google.com` before and after apply but
   never creates, patches, or deletes that provider. An enabled Google
   provider must remain enabled.
6. It lists active Firebase Web Apps named `VisaVoice Web`. Zero causes one
   app to be created; one is reused; more than one fails safely rather than
   deleting or selecting an arbitrary app.
7. It grants the Workload Identity deployer only
   `roles/firebase.viewer` and `roles/identitytoolkit.viewer`.

The fixed phone fixtures are `+919999990101` through `+919999990104`, with
their corresponding six-digit test codes. Existing unrelated test numbers are
preserved. The regional SMS policy is `allowlistOnly`; existing allowed regions
are preserved and `IN` is required. This applies to test-phone sign-in too:
without an allowed region, Identity Platform rejects the request before it can
resolve the fixed test fixture. Required authorized domains are:

- `localhost`
- `127.0.0.1`
- `visavoice-gcp-project.firebaseapp.com`
- `visavoice-gcp-project.web.app`
- `203-0-113-10.sslip.io`

Existing unrelated authorized domains are preserved.

## Safe verification output

The script emits one JSON object to standard output. It contains only the
project ID, the selected mode, booleans, counts, and the opaque Firebase Web
App ID. REST response bodies are never echoed. Errors report only operation
names and HTTP status codes. Access tokens, provider secrets, API keys, phone
numbers, and phone codes are excluded from output.

The verification object reports:

- Firebase project and Auth initialization state;
- email/password and phone enablement;
- whether all required test-phone mappings, SMS regions, and authorized
  domains exist;
- test-phone, SMS allowed-region, and authorized-domain counts;
- Google-provider enabled and preservation booleans;
- matching VisaVoice Web App count and ID;
- deployer viewer-role booleans; and
- whether any configuration drift remains.

## Runtime and seed IAM

The bootstrap intentionally does not grant runtime or seed roles because those
identities are owned by deployment infrastructure.

- Basic local Firebase ID-token signature verification does not require Auth
  configuration write access. The credential identity used by API/realtime
  must have `roles/firebaseauth.viewer` when revocation checking or Firebase
  user lookup is enabled, because those paths require reading user records.
- The identity used by the deployed seed job needs
  `roles/firebaseauth.admin` to create, repair, and inspect the documented test
  users. This role should belong to a dedicated seed identity, not the
  frontend, ordinary runtime services, or GitHub deployer.
- An operator applying this bootstrap needs the equivalent of Firebase project
  update/client-create permissions plus Identity Toolkit configuration update
  permissions. Those administrative roles are deliberately not persisted on
  the WIF deployer.

## Validation

`infra/gcp/test-firebase-auth-integration.sh` uses fake `gcloud` and REST
transports to verify:

- plan mode is read-only and reports drift without leaking test codes, access
  tokens, or provider secrets;
- apply merges existing test phones, SMS allowed regions, and authorized
  domains, preserves Google, creates exactly one Web App, and grants only the
  two viewer roles;
- an isolated live-shape regression with
  `smsRegionConfig.allowlistOnly == {}` proves that SMS-region drift alone
  requires exactly one Auth PATCH and converges to `allowedRegions == ["IN"]`;
- a second apply emits no Auth/Web-App/IAM mutation;
- an uninitialized project follows the Firebase and Identity initialization
  paths; and
- duplicate active `VisaVoice Web` apps fail without destructive cleanup.

Shell syntax and ShellCheck are required alongside the contract test.

## Consequences

- Firebase Auth configuration is repeatable without storing an API key or
  deploy-time service-account key in the repository or logs.
- Google sign-in remains console-owned and cannot be accidentally overwritten
  by this script.
- The deployer can verify Firebase and Identity Toolkit state but cannot edit
  providers, users, or Auth configuration.
- Root infrastructure integration must invoke this script explicitly and grant
  the separately documented runtime/seed roles; this decision does not modify
  bootstrap, deploy, build-image, workflow, or shared configuration files.
