# VisaVoice testing guide

This is the owner's entry point for the current M3 judgment-and-results
checkpoint. Agent-run seed, browser, planning, persistence, recording, voice,
judge, audio-reference, and results-design gates are recorded in
`docs/progress.md`. Production Google sign-in, phone OTP, and subjective voice
feel remain explicit owner checks. This guide covers Firebase sign-in, seeded
case profiles, intake, planning, the case-specific voice gate, processing, and
the full report in local development and on GCP.

The specimen documents are fictional QA assets. Never upload real identity,
financial, academic, or immigration documents while following this guide.

## Test environment

- GCP and Firebase project: `visavoice-gcp-project`
- GCP region: `asia-south1`
- Deployed application: `https://203-0-113-10.sslip.io`
- Local frontend: `http://localhost:3000`
- Local combined backend: `http://127.0.0.1:8000`
- Fixture contract: `assets/mock-profiles/manifest.json`
- Specimen PDFs: `assets/mock-profiles/<profile-slug>/*.pdf`

The deployed URL can also be read without contacting Secret Manager:

```bash
sed -n 's/^PROD_BASE_URL=//p' infra/gcp/.generated/outputs.env
```

## Credential handling

Passwords are not committed. Each account below points to a dedicated Secret
Manager secret. Do not paste a password into this file, a ticket, a screenshot,
or a command argument. Do not use these commands with shell tracing (`set -x`).

Every password name in the account table expands to
`projects/visavoice-gcp-project/secrets/<name>/versions/latest`. The admin
allowlist is
`projects/visavoice-gcp-project/secrets/admin-emails/versions/latest`, and the
harness's Firebase client key is
`projects/visavoice-gcp-project/secrets/firebase-web-api-key/versions/latest`.
These references are safe to document; their payloads are not.

For a browser login on macOS, copy one password directly to the clipboard
without printing it in the terminal:

```bash
gcloud secrets versions access latest \
  --project=visavoice-gcp-project \
  --secret=visavoice-test-arjun-password | pbcopy
```

Paste it into the password field, then clear the clipboard:

```bash
pbcopy </dev/null
```

For a harness process, inject a password into that process's environment rather
than printing it:

```bash
export VISAVOICE_TEST_PASSWORD="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project \
  --secret=visavoice-test-arjun-password)"
```

Run `unset VISAVOICE_TEST_PASSWORD` when finished. Access requires an account
authorized to read the named secret.

## Seeded accounts and purposes

| Account | Sign-in fixtures | Purpose |
|---|---|---|
| Arjun Mehta | `arjun.test@visavoice.test` · `+919999990101` · OTP `101101` · secret `visavoice-test-arjun-password` | Canonical borderline case: loan-funded MS CS applicant, regional university, one gap year, and a Purdue rejection. The only planted conflict is the ₹38 lakh documented loan versus the ₹40 lakh gap-fill answer. Use this account for the M2 consistency-trap gate. |
| Priya Nair | `priya.test@visavoice.test` · `+919999990102` · OTP `102102` · secret `visavoice-test-priya-password` | Strong PhD Biology case with 80% funding and strong academics, but a sister in the US on H1B. Use it to prove the planner produces a family-abroad interview distinct from Arjun's finance interview. |
| Rohit Sharma | `rohit.test@visavoice.test` · `+919999990103` · OTP `103103` · secret `visavoice-test-rohit-password` | High-risk reapplicant: February 19, 2026 F1 214(b) refusal, maternal-uncle sponsor, IELTS 6.0, and two cleared backlogs. Use it for prior-refusal, sponsor, and academic-risk probes. |
| Fresh intake tester | `fresh.test@visavoice.test` · `+919999990104` · OTP `104104` · secret `visavoice-test-fresh-password` | Intentionally has no case file, documents, plans, or sessions after seeding. Use it for the full five-step intake flow from zero. |
| Superadmin | `superadmin.test@visavoice.test` · secret `visavoice-test-superadmin-password` | Has the seeded `superadmin` database role and is allowlisted through the `admin-emails` secret. Use it to verify the admin identity and `/admin` route. Full operational admin functionality is an M5 exit criterion, not an M2 claim. |

The four fixed phone numbers are Firebase test fixtures. They do not send SMS.
The superadmin deliberately has no phone fixture.

The five-document sets are under:

- Arjun: `assets/mock-profiles/arjun-mehta/`
- Priya: `assets/mock-profiles/priya-nair/`
- Rohit: `assets/mock-profiles/rohit-sharma/`

Google sign-in has no shared test credential. Test it with a Google account you
control. A first Google sign-in should create an isolated personal workspace;
it must not attach any seeded applicant's case.

## Local setup

### 1. Prepare authentication and dependencies

```bash
gcloud auth login mukul@vernsense.tech --update-adc
gcloud config set project visavoice-gcp-project
gcloud auth application-default set-quota-project visavoice-gcp-project

bash infra/gcp/configure-firebase-auth.sh --apply
bash infra/gcp/configure-firebase-runtime.sh --apply

cp .env.example .env
chmod 600 .env
printf '\nADMIN_EMAILS=superadmin.test@visavoice.test\n' >>.env

make setup
make configure-frontend-env
make infra-up
make migrate
```

The two Firebase commands emit safe JSON containing only identifiers, counts,
and booleans. Before continuing, both must report
`configuration_changes_required: false`. The Auth result must confirm
email/password, phone, required test phones, the required `IN` SMS region,
required authorized domains, and Google are enabled and exactly one `VisaVoice
Web` app exists. Specifically,
`required_sms_regions_configured: true` and
`sms_allowed_region_count >= 1` must be present. The runtime result must
confirm five password-secret versions, read-only runtime Firebase access,
isolated seed-admin access, and no Firebase Admin role on shared runtime
identities.

The backend reads the root `.env`. The Next.js process does not: it requires
`frontend/.env.local`. `make configure-frontend-env` uses the active `gcloud`
identity and the Firebase Management API to fetch the existing active web app
named `VisaVoice Web`. It writes the ignored file with mode `600`, does not
print any client values, and does not access Secret Manager. An existing
`BACKEND_URL` is preserved; otherwise the helper writes
`BACKEND_URL=http://127.0.0.1:8000`.

The generated client fields are:

```text
NEXT_PUBLIC_FIREBASE_API_KEY
NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN
NEXT_PUBLIC_FIREBASE_PROJECT_ID
NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET
NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID
NEXT_PUBLIC_FIREBASE_APP_ID
NEXT_PUBLIC_FIREBASE_MEASUREMENT_ID  # optional; blank when Firebase omits it
```

These are Firebase client configuration values, not server credentials. Keep
the generated local file uncommitted anyway. The helper fails closed if the
named app is missing or duplicated, if required fields are absent, or if the
returned project differs from `visavoice-gcp-project`; an existing file is not
overwritten on those failures. Confirm both local environment files are
ignored:

```bash
git check-ignore .env frontend/.env.local
```

Do not copy a service-account JSON key into either environment file. To restore
the standard backend URL after a local override, edit only `BACKEND_URL` and
rerun `make configure-frontend-env`; the helper preserves that setting while
refreshing every Firebase client field.

### 2. Run the real extraction seed twice

The wrapper injects `google-api-key` only into the seed child process. Inside
that process, the seeder reads the five password secrets directly through ADC.
Neither path prints secret values.

```bash
bash infra/gcp/run-local-seed.sh --apply > /tmp/visavoice-seed-first.json
bash infra/gcp/run-local-seed.sh --apply > /tmp/visavoice-seed-second.json
```

On a new database, the first report must process 15 extractions. An existing
database can process any positive number needed to repair stale model, prompt,
schema, claim, or telemetry state. Both successful reports must contain this
exact fixture-scoped post-state:

```json
{
  "fixture_users": 5,
  "fixture_superadmins": 1,
  "ready_profile_cases_v2": 3,
  "fixture_documents": 15,
  "succeeded_current_extraction_runs": 15,
  "verified_current_extraction_attempts": 15,
  "active_questions": 120,
  "active_personas": 3,
  "active_model_registry_entries": 5,
  "active_prompt_registry_entries": 5,
  "unresolved_arjun_loan_conflicts": 1,
  "fresh_fixture_cases": 0,
  "fresh_fixture_documents": 0,
  "fresh_fixture_plans": 0,
  "fresh_fixture_sessions": 0,
  "converged": true
}
```

The second report must show `status: "ok"`,
`m2_extractions_processed: 0`, `m2_extractions_deferred: 0`, and
`m2_created: {}`. Validate both files without relying on global row counts:

```bash
python3 - <<'PY'
import json
from pathlib import Path

first = json.loads(Path('/tmp/visavoice-seed-first.json').read_text())
second = json.loads(Path('/tmp/visavoice-seed-second.json').read_text())
expected = {
    'fixture_users': 5,
    'fixture_superadmins': 1,
    'ready_profile_cases_v2': 3,
    'fixture_documents': 15,
    'succeeded_current_extraction_runs': 15,
    'verified_current_extraction_attempts': 15,
    'active_questions': 120,
    'active_personas': 3,
    'active_model_registry_entries': 5,
    'active_prompt_registry_entries': 5,
    'unresolved_arjun_loan_conflicts': 1,
    'fresh_fixture_cases': 0,
    'fresh_fixture_documents': 0,
    'fresh_fixture_plans': 0,
    'fresh_fixture_sessions': 0,
    'converged': True,
}
assert first['status'] == second['status'] == 'ok'
assert first['m2_post_state'] == expected
assert second['m2_post_state'] == expected
assert second['m2_extractions_processed'] == 0
assert second['m2_extractions_deferred'] == 0
assert second['m2_created'] == {}
print('Local M2 seed convergence passed.')
PY
```

The report is the mandatory seed gate. The following read-only SQL is useful
only when diagnosing a failed report:

```bash
docker compose exec -T postgres psql -U visavoice -d visavoice -v ON_ERROR_STOP=1 <<'SQL'
SELECT count(*) AS users FROM users;
SELECT count(*) AS cases FROM case_files;
SELECT count(*) AS documents FROM case_documents;
SELECT count(*) AS successful_extractions
FROM document_extraction_runs WHERE status = 'succeeded';
SELECT count(*) AS questions FROM question_bank_entries WHERE active IS TRUE;
SELECT count(*) AS personas FROM personas WHERE active IS TRUE;
SELECT count(*) AS arjun_open_loan_conflicts
FROM case_files AS case_file
JOIN case_file_versions AS version
  ON version.case_file_id = case_file.id
 AND version.org_id = case_file.org_id
 AND version.version = case_file.current_version
WHERE case_file.id = '3c572d048f9a7be495eda8dab2d9fa41'
  AND version.conflicts::text LIKE '%education_loan_amount%'
  AND version.conflicts::text LIKE '%3800000%'
  AND version.conflicts::text LIKE '%4000000%';
SQL
```

Do not substitute global minimums for `m2_post_state`; unrelated development
rows may legitimately exist.

### 3. Start ports 8000 and 3000

Backend terminal:

```bash
export GOOGLE_API_KEY="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project \
  --secret=google-api-key)"
export ADMIN_EMAILS=superadmin.test@visavoice.test
make dev-backend
```

Frontend terminal:

```bash
make dev-frontend
```

Readiness checks:

```bash
curl --fail --silent --show-error http://127.0.0.1:8000/readyz
curl --fail --silent --show-error http://127.0.0.1:8000/api/healthz
curl --fail --silent --show-error http://127.0.0.1:8000/ws/healthz
curl --fail --silent --show-error http://localhost:3000/login >/dev/null
curl --fail --silent --show-error http://127.0.0.1:8000/openapi.json | \
  python3 -c 'import json,sys; p=json.load(sys.stdin)["paths"]; required={"/api/auth/me","/api/case-files/current/review","/api/case-files/current/finalize","/api/personas","/api/interview-plans"}; missing=required-set(p); assert not missing, missing'
```

## Manual browser checks

Use a fresh private/incognito window for each identity. Sign out before changing
accounts, and check both desktop width and 375 px mobile width.

### Email/password

1. Open `/login`.
2. Enter one seeded email and paste the matching password from Secret Manager.
3. Confirm navigation to `/app` and that `GET /api/auth/me` returns the expected
   Firebase UID, tenant-scoped user, and role.
4. Repeat with at least Arjun, the fresh account, and the superadmin.

### Phone OTP

1. Open `/login`, select phone sign-in, and enter one fixed number exactly as
   listed above.
2. Complete any Firebase reCAPTCHA prompt.
3. Enter its six-digit fixed OTP.
4. Confirm the login succeeds without sending an SMS and creates or resolves
   only that Firebase phone identity.

### Google

1. Open `/login` and choose Google.
2. Use a Google account you control.
3. Confirm the first login creates a fresh personal workspace and does not show
   Arjun, Priya, or Rohit's case data.

### Fresh five-step intake

1. Sign in as `fresh.test@visavoice.test` and open `/app/intake`.
2. Confirm the progress rail starts at step 1 and a refresh resumes the current
   step.
3. Upload the five Arjun PDFs from `assets/mock-profiles/arjun-mehta/`.
4. Wait for all five extraction statuses to finish. Confirm low-confidence
   fields can be reviewed and edited, document previews are private, and a
   refresh preserves server state.
5. In gap fill, enter the loan answer as ₹40 lakh if reproducing the canonical
   trap. The extracted loan document must remain ₹38 lakh; do not “correct”
   either side of this intentional conflict.
6. Review the case summary and finalize it. Confirm the CTA reaches
   `/app/pre-interview`; a finalized case must be eligible for planning.

### Seeded profile and planning checks

For Arjun, Priya, and Rohit:

1. Sign in, open `/app/pre-interview`, and confirm all three personas appear.
2. Select a persona and Clean, Standard, or Full realism.
3. Complete the microphone permission and echo check.
4. Choose “Walk to the window”. Confirm the browser first creates a plan, then
   navigates to `/interview` with non-empty `plan`, `session`, and `realism`
   query values.
5. Refresh once before connecting and confirm those values survive auth and
   route handling.

The expected case emphasis is different for each profile: Arjun must receive
loan/gap/university probes and the ₹38 lakh/₹40 lakh trap; Priya must receive
scholarship/research/sister-in-US probes; Rohit must receive prior-refusal,
uncle-sponsor, IELTS, and backlog probes.

### Superadmin identity

1. Sign in with `superadmin.test@visavoice.test`.
2. Confirm `/api/auth/me` reports role `superadmin` and the verified email.
3. Open `/admin` and confirm the admin shell renders. Do not treat this M2 check
   as evidence for M5 live monitoring or session-inspector completion.

## Local M2 voice harness

Voice behavior is verified only with the test harness, never by listening to
audio. Use the VisaVoice Postgres instance on isolated host port `55432`; do
not point this harness or the backend at an unrelated Cloud SQL proxy on
`5432`. The backend and harness must use the same `DATABASE_URL`. If the
backend was already running against another database, export this URL in both
the backend and harness shells, then restart the backend:

```bash
export POSTGRES_PORT=55432
docker compose up -d postgres redis
export DATABASE_URL=postgresql+asyncpg://visavoice:visavoice@127.0.0.1:55432/visavoice
export FIREBASE_WEB_API_KEY="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project \
  --secret=firebase-web-api-key)"
```

Run the three M2 sessions separately. The Arjun case-plan session proves both
the immediate contradiction challenge and the existing later setup/probe trap:

```bash
export VISAVOICE_TEST_EMAIL=arjun.test@visavoice.test
export VISAVOICE_TEST_PASSWORD="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project \
  --secret=visavoice-test-arjun-password)"
(cd backend && PYTHONPATH=.. uv run python -m tools.voice_client \
  --url ws://127.0.0.1:8000/ws/browser \
  --scenario case-plan --case-profile arjun --persona-id strict \
  --provider gemini \
  --verify-arjun-loan-trap \
  --verify-immediate-case-contradiction-challenge \
  > /tmp/visavoice-m2-arjun.json)
```

The Priya case-plan session proves a provider-backed plan and spoken question
context distinct from Arjun's:

```bash
export VISAVOICE_TEST_EMAIL=priya.test@visavoice.test
export VISAVOICE_TEST_PASSWORD="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project \
  --secret=visavoice-test-priya-password)"
(cd backend && PYTHONPATH=.. uv run python -m tools.voice_client \
  --url ws://127.0.0.1:8000/ws/browser \
  --scenario case-plan --case-profile priya --persona-id strict \
  --provider gemini \
  > /tmp/visavoice-m2-priya.json)
```

The separate Priya pressure session streams the evasive fixture and proves the
strict persona waits for its full advertised patience floor before taking the
turn. It intentionally does not reuse Arjun's longer trap flow:

```bash
(cd backend && PYTHONPATH=.. uv run python -m tools.voice_client \
  --url ws://127.0.0.1:8000/ws/browser \
  --scenario plan-want-interruption --case-profile priya --persona-id strict \
  --provider gemini \
  --patience-budget-ms 11000 \
  --expected-interruption-reason patience_budget \
  --verify-plan-want-cutoff \
  > /tmp/visavoice-m2-priya-pressure.json)
```

Validate all three sanitized results:

```bash
(
  cd backend
  PYTHONPATH=.. uv run python - <<'PY'
import json
from pathlib import Path
from tools.voice_harness.assertions import assert_distinct_case_plan_contexts

arjun = json.loads(Path('/tmp/visavoice-m2-arjun.json').read_text())
priya = json.loads(Path('/tmp/visavoice-m2-priya.json').read_text())
pressure = json.loads(Path('/tmp/visavoice-m2-priya-pressure.json').read_text())
assert arjun['session_evidence_verified'] is True
assert priya['session_evidence_verified'] is True
assert pressure['session_evidence_verified'] is True
assert arjun['planner_provider_backed'] is True
assert priya['planner_provider_backed'] is True
assert arjun['planner_invocation_fingerprints_verified'] is True
assert priya['planner_invocation_fingerprints_verified'] is True
assert 'gemini' in arjun['planner_invocation_providers']
assert 'gemini' in priya['planner_invocation_providers']
semantic = assert_distinct_case_plan_contexts(arjun, priya)
assert all(semantic.values()), semantic
assert arjun['loan_trap_phases'] == ['setup', 'probe']
assert arjun['loan_claim_amounts_inr'] == [3_800_000, 4_000_000]
assert arjun['loan_trap_observed_answer_amounts_inr'] == {
    'setup': [4_000_000],
    'probe': [3_800_000],
}
assert arjun['loan_trap_ground_truth_fingerprint']
assert arjun['loan_trap_spoken_question_fingerprint']
assert len(arjun['loan_trap_officer_turn_sequences']) == 2
assert arjun['case_contradiction_challenge_verified'] is True
assert arjun['case_contradiction_challenge_plan_id'] == arjun['persisted_plan_id']
assert arjun['case_contradiction_challenge_trap_id'] == 'loan_amount_conflict'
assert arjun['case_contradiction_answered_amount_inr'] == 4_000_000
assert arjun['case_contradiction_conflicting_amount_inr'] == 3_800_000
assert (
    arjun['case_contradiction_officer_turn_sequence']
    > arjun['case_contradiction_user_turn_sequence']
)
assert pressure['plan_want_cutoff_verified'] is True
assert pressure['plan_want_cutoff_plan_id']
assert pressure['plan_want_cutoff_reason'] == 'patience_budget'
assert pressure['plan_want_cutoff_transcript_backed'] is False
assert pressure['plan_want_cutoff_persona_id'] == 'strict'
assert pressure['plan_want_cutoff_patience_ms'] == 11_000
assert abs(pressure['plan_want_cutoff_duration_ms'] - 11_000) <= 750
assert pressure['plan_want_cutoff_required_want']
assert pressure['plan_want_cutoff_probe_area']
assert (
    pressure['plan_want_cutoff_officer_turn_sequence']
    < pressure['plan_want_cutoff_user_turn_sequence']
    < pressure['plan_want_cutoff_follow_up_turn_sequence']
)
follow_up_hash = pressure['plan_want_cutoff_follow_up_question_fingerprint']
assert len(follow_up_hash) == 64
int(follow_up_hash, 16)
print('Local M2 case plans, contradiction, and plan-want pressure passed.')
PY
)

unset VISAVOICE_TEST_EMAIL VISAVOICE_TEST_PASSWORD FIREBASE_WEB_API_KEY DATABASE_URL POSTGRES_PORT
```

The JSON files contain sanitized harness evidence, not login credentials.
Gemini is the launch-gated M2 pressure provider. Its truthful M2 path does not
assume a live applicant transcript: transcriptless duration pressure uses
`patience_budget` at the persisted persona patience floor (11,000 ms for Strict,
with a 750 ms evidence tolerance). This is plan-aware duration pressure, not
semantic wrong-answer scoring. `missing_plan_want`
remains valid only when the provider supplied a non-empty live transcript that
omitted the required fact. Azure realtime remains available for non-pressure testing, but Azure
live-streaming plan-want pressure is provider-limited and deferred beyond the
M2 exit gate.

## Deployed M2 verification

### 1. Verify infrastructure and seed idempotence

```bash
bash infra/gcp/verify.sh

gcloud run jobs execute visavoice-seed \
  --project=visavoice-gcp-project --region=asia-south1 \
  --args=seed --wait
gcloud run jobs execute visavoice-seed \
  --project=visavoice-gcp-project --region=asia-south1 \
  --args=seed --wait

curl --fail --silent --show-error https://203-0-113-10.sslip.io/api/healthz
curl --fail --silent --show-error https://203-0-113-10.sslip.io/ws/healthz
curl --fail --silent --show-error https://203-0-113-10.sslip.io/login >/dev/null
```

Both job executions must finish successfully. Save the single sanitized JSON
stdout record from each execution in Cloud Logging as
`/tmp/visavoice-deployed-seed-first.json` and
`/tmp/visavoice-deployed-seed-second.json`, then apply the same exact fixture
contract used locally:

```bash
python3 - <<'PY'
import json
from pathlib import Path

first = json.loads(Path('/tmp/visavoice-deployed-seed-first.json').read_text())
second = json.loads(Path('/tmp/visavoice-deployed-seed-second.json').read_text())
expected = {
    'fixture_users': 5,
    'fixture_superadmins': 1,
    'ready_profile_cases_v2': 3,
    'fixture_documents': 15,
    'succeeded_current_extraction_runs': 15,
    'verified_current_extraction_attempts': 15,
    'active_questions': 120,
    'active_personas': 3,
    'active_model_registry_entries': 5,
    'active_prompt_registry_entries': 5,
    'unresolved_arjun_loan_conflicts': 1,
    'fresh_fixture_cases': 0,
    'fresh_fixture_documents': 0,
    'fresh_fixture_plans': 0,
    'fresh_fixture_sessions': 0,
    'converged': True,
}
assert first['status'] == second['status'] == 'ok'
assert first['m2_post_state'] == expected
assert second['m2_post_state'] == expected
assert second['m2_extractions_processed'] == 0
assert second['m2_extractions_deferred'] == 0
assert second['m2_created'] == {}
print('Deployed M2 seed convergence passed.')
PY
```

Re-running the seed must not create duplicate Firebase users, documents,
cases, questions, personas, models, or prompts.

### 2. Repeat browser paths on the deployed URL

In fresh private windows, repeat the email/password, phone OTP, Google, fresh
intake, seeded planning, and superadmin checks above against
`https://203-0-113-10.sslip.io`. Use browser developer tools to confirm API and
WebSocket traffic stays on that HTTPS/WSS origin and no Firebase ID token or
password appears in a URL.

### 3. Run the deployed M2 voice gate

```bash
bash infra/gcp/run-voice-harness.sh --apply --scenario m2 --provider gemini
```

The wrapper runs Arjun and Priya through the deployed Cloud Run harness job. It
creates three separate sessions: Arjun case-plan, Priya case-plan, and Priya
plan-want pressure. It must exit zero and its sanitized result must show:

- `all_persisted_evidence_verified: true`
- `all_recording_objects_verified: true`
- `session_count: 3`
- `m2_case_plan_verified: true`
- `m2_verified_iterations: 1`
- `m2_immediate_case_contradiction_verified: true`
- `m2_immediate_case_contradiction_verifications: 1`
- `m2_plan_want_cutoff_verified: true`
- `m2_plan_want_cutoff_verifications: 1`
- three persisted sessions with recording objects verified
- `distinct_case_files: true`
- `distinct_question_context: true`
- `distinct_spoken_question_context: true`
- `case_specific_spoken_questions: true`
- provider-backed, fingerprinted planner evidence for both runs using the
  active `gemini` provider and an identified model
- Arjun trap phases exactly `setup`, then `probe`
- Arjun claim amounts exactly `3800000` and `4000000`
- Arjun observed answers exactly `setup: [4000000]`, then `probe: [3800000]`
- non-empty immutable ground-truth and spoken-question fingerprints, with two
  linked officer-turn sequences
- the Arjun run has `case_contradiction_challenge_verified: true`,
  `case_contradiction_challenge_trap_id: loan_amount_conflict`,
  `case_contradiction_answered_amount_inr: 4000000`, and
  `case_contradiction_conflicting_amount_inr: 3800000`
- `case_contradiction_officer_turn_sequence` is after
  `case_contradiction_user_turn_sequence`, proving the immediate challenge was
  delivered before any later applicant turn
- the Priya pressure run has `plan_want_cutoff_verified: true`,
  `plan_want_cutoff_reason: patience_budget`,
  `plan_want_cutoff_transcript_backed: false`,
  `plan_want_cutoff_persona_id: strict`, and
  `plan_want_cutoff_patience_ms: 11000`
- `plan_want_cutoff_required_want` is non-empty and
  `plan_want_cutoff_duration_ms` is within 750 ms of persisted patience
- `plan_want_cutoff_plan_id` and `plan_want_cutoff_probe_area` are non-empty;
  `plan_want_cutoff_officer_turn_sequence` precedes
  `plan_want_cutoff_user_turn_sequence`, which precedes
  `plan_want_cutoff_follow_up_turn_sequence`, proving the first delivered
  officer follow-up happened before another applicant turn
- `plan_want_cutoff_follow_up_question_fingerprint` is a 64-character SHA-256
  hex digest of that persisted required-fact re-ask

The deployed M2 command intentionally uses `--provider gemini`. Gemini live
streaming pressure is launch-gated; Azure live-streaming semantic pressure is
deferred/provider-limited for M2 and is not a substitute for this gate.

Evidence is written under `infra/gcp/.generated/`; that directory is ignored by
Git. Do not replace the harness with a subjective audio-listening check.

## M3 judgment and results gate

The normal M3 path continues automatically from the interview room to
`/interview/processing?session=<id>` and then to `/reports/<id>` when the
owner-scoped report becomes ready. Processing checks reflect persisted stages;
after roughly 75 seconds, the slow state allows returning home, and a delayed
report exposes an authenticated retry instead of a broken results page.

### Local literal acceptance

Start PostgreSQL, Redis, the combined backend, and the frontend. The documented
backend target pins local document and recording roots to the repo-level
`output/` directory:

```bash
make infra-up
make dev-backend
make dev-frontend
make m3-acceptance-local
```

The guarded wrapper temporarily unbinds the canonical Fresh fixture phone,
creates a disposable Firebase identity through the literal signup UI, completes
the full intake/interview/report path, deletes only disposable data, rebinds the
canonical account, and restores seed convergence. Do not interrupt cleanup. The
newest `output/m3/local-*.json` must finish with `phase: "cleaned"`; its restore
seed artifact must report a converged Fresh-empty state.

Expected acceptance evidence:

- `total_monotonic_ms < 1200000`
- `server_report_ready_after_session_ms < 180000`
- `report_ready_after_voice_ms < 180000`
- `document_count: 5`
- positive `finding_count` and `unique_audio_count`
- terminal session plus ready report
- non-empty judge provider/model, positive latency, attempt count, and cost

### All report-reference verification

Run the authenticated verifier for a retained session before deleting its data.
Inject credentials through environment variables or Secret Manager; never place
passwords or tokens in command arguments or captured output:

```bash
set -a
source .env
set +a
export VISAVOICE_TEST_EMAIL="<seeded account email>"
export VISAVOICE_TEST_PASSWORD="$(gcloud secrets versions access latest \
  --project=visavoice-gcp-project --secret=<matching-password-secret>)"
export PUBLIC_BASE_URL=http://127.0.0.1:8000
cd backend
PYTHONPATH=.. uv run python ../tools/m3_report_verifier.py <session-id>
unset VISAVOICE_TEST_PASSWORD
```

The safe JSON result must report `event: "m3_report_verified"`, five
dimensions, positive findings/key moments, the expected trap count, and audio
with `mono_pcm16: true`, `all_non_silent: true`, and a positive reference count.
When `DATABASE_URL` is present, it also verifies tenant ownership, terminal
session/ready report state, successful judge invocations, and end-to-ready
latency below the owner-approved 180-second frontier-judge ceiling.

### Deployed literal acceptance

After the immutable M3 release is deployed, use an isolated Cloud SQL proxy port
or another scoped production database connection. Never reuse an unrelated
proxy. Set only the process environment, then run:

```bash
export VISAVOICE_M3_BASE_URL=https://203-0-113-10.sslip.io
export VISAVOICE_M3_WS_URL=wss://203-0-113-10.sslip.io/ws/browser
export DATABASE_URL='<isolated production PostgreSQL URL>'
make m3-acceptance-deployed
unset DATABASE_URL VISAVOICE_M3_BASE_URL VISAVOICE_M3_WS_URL
```

The repository `make m3-acceptance-deployed` target performs the guarded
prepare, Playwright, cleanup, and seed sequence for the fictional-phone path. It
does **not** generate or provision disposable email credentials. With the
retired phone seam disabled, an unattended email-path rerun needs an equivalently
guarded release-operator wrapper that calls `m3_fixture prepare`, generates a
one-run email/password identity, calls `m3_fixture provision-email`, passes the
credentials only to the Playwright worker, and traps cleanup plus seed restore.

The final M3 production run used the local hardened operator wrapper
`/tmp/visavoice_m3_headed_acceptance.sh`. It signed in through the existing
production **Use a test account** UI, avoiding reCAPTCHA without changing normal
user authentication. Credentials existed only in the guarded operator shell and
its provisioning and Playwright subprocesses, were removed before browser page
code ran, and were never persisted or printed. The wrapper also owned the scoped
database tunnel, cleanup, seed restore, and removal of its disposable
infrastructure.

Confirm the generated deployed artifact is `phase: "cleaned"`, every cleanup
flag is true, total journey time is below 20 minutes, and report readiness is
below the owner-approved 180-second frontier-judge ceiling. Repeat the seed once
more for convergence and record the release SHA plus CI/deploy run IDs in
`docs/progress.md`. The original 60-second report target remains an optimization
target; ADR 0037 records the owner's quality-first decision.

The final M3 production evidence is
`output/m3/deployed-headed-20260721T134021Z-78399.json`: 302,978 ms total,
104,577 ms voice-to-report, five documents, five findings, four unique playable
audio slices, and three strict judge attempts. Secret Manager version 1 of
`visavoice-m3-phone-auth-test-token` is disabled; the retired phone seam is not
required for this flow.

### Results design and owner review

Review both refused and approved report surfaces at desktop and 375x812:

- settled fictional verdict artifact, visible `SIMULATION`, score dial, band,
  officer note, and persistent full disclaimer
- approved visa-foil motif and refused 214(b) slip motif, with no government
  seals/names and no overlap
- five dimension bars, contained mobile timeline, annotated transcript, trap
  comparison, six measured delivery metrics, and prioritized next steps
- every criticism remains attached to a playable moment; starting another
  player stops the first; focused Space pauses/resumes
- keyboard focus rings, transcript-chip expansion, sticky section navigation,
  16 px mobile body copy, no horizontal page overflow, and reduced-motion fades
  of at most 150 ms
- **Drill this** remains a normal report-local link that preserves category
  context and explicitly says focused drill mode is not available until M4

No additional owner-run end-to-end journey is required for M3 closeout. For an
optional subjective talking/listening spot-check, run a new Strict + Standard
interview and confirm naturalness, immersion, interruption overlap,
glass-window speech, ambience, barge-in clearing, and latency feel. Then confirm
the resulting report is specific to the spoken case, direct but respectful,
free of legal advice or real-world outcome probabilities, and materially useful.

## Stop local services

```bash
make infra-down
unset GOOGLE_API_KEY ADMIN_EMAILS
```

Before committing any testing changes, verify that no local environment or
generated evidence file is staged:

```bash
git status --short
git diff --cached --name-only
```
