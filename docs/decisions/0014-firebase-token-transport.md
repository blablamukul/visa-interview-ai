# 0014 - Transport Firebase ID tokens without URLs or cookies

Date: 2026-07-18
Status: accepted

## Context

VisaVoice uses Firebase Google, phone, and email/password authentication while
the Python API and realtime services remain the authorization boundary. Browser
WebSocket clients cannot set an `Authorization` header, and placing Firebase ID
tokens in page or WebSocket query strings would expose bearer credentials to
browser history, proxies, and load-balancer request logs.

## Decision

- Let the Firebase browser SDK own login persistence and ID-token refresh. The
  application does not copy raw ID tokens into URLs, cookies, local storage, or
  logs.
- Send HTTP credentials only as `Authorization: Bearer <Firebase ID token>`.
  The API verifies each token before resolving or provisioning the tenant user.
- After the WebSocket handshake, require the first frame within five seconds to
  be a UTF-8 JSON object shaped as
  `{"type":"authenticate","id_token":"..."}` and no larger than 8 KiB.
  Binary audio, `client_ready`, malformed JSON, oversized frames, and invalid
  tokens are rejected with WebSocket policy close code 1008.
- The realtime route must call the first-frame authentication helper before it
  creates a database session row, opens a model-provider connection, creates a
  recording, publishes presence, or processes any browser protocol frame.
- Verification uses Firebase Admin with revocation checking enabled. A
  reconnect obtains and verifies a fresh token; token expiry does not interrupt
  an already authenticated interview within the server-enforced session cap.
- Derive user and organization identity only from the verified Firebase UID.
  User-provided `user_id` and `org_id` values are never authorization inputs.
- Superadmin access requires all three conditions on every admin API: a verified
  email claim, normalized exact membership in the `ADMIN_EMAILS` environment
  allowlist, and the UID-linked database user role `superadmin`.
- Local and deployed application flows use the same Firebase project and named
  test users. Automated unit tests inject a verifier and do not require live
  Firebase access; explicit integration gates exercise the real project.

## Consequences

- Bearer credentials are absent from request URLs and ordinary access logs.
- A WebSocket is transport-connected briefly before authentication, so the
  realtime service must retain the frame-size/deadline limits and separately
  rate-limit pending unauthenticated sockets.
- Frontend route guards improve navigation but are not security boundaries;
  HTTP, WebSocket, tenant-resource, and admin checks remain server-enforced.
- The deployed voice harness must obtain a current Firebase ID token and send
  the authentication frame before `client_ready` or audio.
