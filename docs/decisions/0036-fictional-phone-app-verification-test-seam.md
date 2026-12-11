# 0036 - Guarded fictional-phone app-verification test seam

Date: 2026-07-21
Status: retired after M3 acceptance
Milestone: M3 - Judgment and results

## Context

Firebase's web phone flow repeatedly challenged the automated production acceptance browser even
after the owner completed the visible reCAPTCHA correctly. The PRD requires fictional fixed-code
phone numbers to keep the deployed product testable, but normal users and real phone numbers must
retain Firebase app verification.

## Decision

- Use Firebase's supported `appVerificationDisabledForTesting` setting only for the guarded M3
  acceptance browser. Normal production sessions continue to construct the real invisible
  reCAPTCHA verifier.
- The production-only seam activates only when all of these checks pass: the exact production host,
  an automated browser (`navigator.webdriver`), and a session-scoped token whose SHA-256 matches the
  committed digest. The token is stored in Secret Manager as
  `visavoice-m3-phone-auth-test-token`; it is never committed, logged, or placed in a URL. The
  guarded acceptance runner scopes it to the test process, which removes the environment entry
  before browser launch. The Playwright configuration explicitly excludes it from the
  launched Chrome environment.
- After the exact production login document loads, the headed acceptance process injects the token
  into that top-level document's session storage. It never uses a navigation init script, so child
  frames and later documents cannot receive a copy. The client marks the token consumed and removes
  the raw marker before hashing it. A session-scoped consumed sentinel prevents reloads or later
  navigations from restoring the marker; the browser context removes the sentinel when it closes.
- The Firebase test setting is disabled as soon as the OTP request settles, including failure and
  verifier-construction failure, so later phone requests return to the normal verifier.
- Keep the existing non-production `NEXT_PUBLIC_FIREBASE_AUTH_TEST_MODE` behavior unchanged.

## Consequences

- The fictional fixed-code phone journey can be exercised without an unreliable image challenge,
  while ordinary production traffic and non-automated Chrome sessions retain reCAPTCHA.
- Possession of the Secret Manager token is required to activate the seam through the shipped app.
  This client-side guard is defense in depth, not a server authorization boundary: anyone who can
  replace the client and also knows a configured fictional number and OTP can call Firebase's
  documented test mode directly. Test identities therefore remain least-privileged fixtures.
- The seam is an acceptance/testing mechanism, not a general authentication mode. Remove the secret
  and production branch when the owner no longer needs deployed fictional-phone testing.

## Retirement

The final M3 production acceptance used a disposable email/password Firebase identity through the
existing production test-account UI, so reCAPTCHA was not involved. Secret Manager version 1 of
`visavoice-m3-phone-auth-test-token` was disabled after acceptance on 2026-07-21. The guarded code
path remains inert for auditability; it cannot activate without the disabled secret payload.
