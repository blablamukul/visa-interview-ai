# VisaVoice build progress

Last updated: 2026-07-22

This file is the evidence ledger for `PRD.md`. An item is checked only after the stated command or end-to-end observation has succeeded. Owner-only voice-feel checks are queued here and do not block continued agent implementation.

## M0 - Bootstrap

Status: complete on 2026-07-18 at commit `97494806b726ada997033dacccd1a34938a59768`.

- [x] Private GitHub repository created.
  - Evidence: `https://github.com/blablamukul/visa-interview-ai` created private on 2026-07-17 and configured as `origin`.
- [x] Monorepo scaffold installs, builds, lints, and tests.
  - Evidence: `make verify` on 2026-07-18 completed Ruff lint/format, 17 backend tests, ESLint, TypeScript, 3 frontend tests, Next.js production build, shell syntax, and Actionlint validation. Separate linux/amd64 image builds and `infra/docker/container-smoke.sh` passed for all four service roles, migrations, and registry sync.
- [x] Local PostgreSQL and Redis start healthy.
  - Evidence: `docker compose up -d postgres redis`; Docker health reported PostgreSQL 16 and Redis 7.4 healthy on `127.0.0.1:5432` and `127.0.0.1:6379`. Alembic reached `0001_bootstrap (head)`.
- [x] Local `backend.app.local_main:app` and frontend run together with `/api` and `/ws` rewrites.
  - Evidence: backend running on `localhost:8000` and frontend on `localhost:3000`; `/healthz`, `/api/healthz`, and `/ws/healthz` returned 200, with PostgreSQL and Redis both `ok`. Browser verification loaded `/`, `/login`, `/app`, and `/admin`; the 375 px layout had `scrollWidth=375`, and browser console errors/warnings were empty.
- [x] GCP APIs, VPC, Cloud SQL, Memorystore Redis, three private GCS buckets, Secret Manager, Artifact Registry, and Cloud Run services are provisioned in `visavoice-gcp-project`.
  - Evidence: `infra/gcp/bootstrap.sh --apply` completed in `asia-south1`; Cloud SQL PostgreSQL 16 and authenticated Redis 7.2 are private-IP only, all three buckets enforce uniform access/public-access prevention, WIF is repo/branch/workflow restricted, and four Cloud Run skeleton services plus the migration job report Ready.
- [x] Same-origin load-balancer routes reach frontend, API, realtime, and worker health endpoints.
  - Evidence: `bash infra/gcp/verify.sh` returned exit 0 on 2026-07-18. It observed all four Cloud Run services Ready and returned 200 through `http://203.0.113.10` for `/`, `/api/healthz`, and `/ws/healthz`; direct `curl -k` checks returned 200 for the same routes through the regional HTTPS listener. The worker is verified as Ready and through its authenticated service health check because the mandatory public URL map intentionally has no worker route.
- [x] GitHub Actions authenticates through Workload Identity Federation and deploys the skeleton in the required order.
  - Evidence: CI run `29609405677` passed backend, frontend, infrastructure, ShellCheck, Actionlint, linux/amd64 build, and all-service container smoke for commit `97494806b726ada997033dacccd1a34938a59768`. Production run `29609649355` then passed the keyless WIF permission preflight, immutable image push, migration/registry sync, worker -> API -> realtime -> frontend rollout, and post-deploy inventory verification.
- [x] Deployed skeleton health verification passes.
  - Evidence: independent GCP readback showed `visavoice-frontend`, `visavoice-api`, `visavoice-realtime`, `visavoice-worker`, and `visavoice-migrate` all reference the exact `97494806b726ada997033dacccd1a34938a59768` release image. Local readback simultaneously returned 200 from frontend `localhost:3000`, its `/api/healthz` rewrite, and backend `localhost:8000/api/healthz`.

## M1 - Talking officer

Status: agent-verifiable exit complete on 2026-07-18 at commit `72f49f2296b1567992c1698293ed113ac68a1c50`; owner voice-feel review is queued below and remains a human sign-off item.

- [x] Full scripted three-minute voice-harness interview completes.
  - Evidence: local strict run `m1threealign0718` completed with `officer_completed` after 197.324 seconds against a 180-second target. It produced 266 protocol events, 669 persisted events, 19 turns (10 officer, 9 user), and 9,223,786 officer-audio bytes; the strengthened session-evidence validator passed.
- [x] Thirty-second ramble triggers `officer_interruption` within persona budget and logs the correct reason.
  - Evidence: local strict run `m1align0718c` completed in 39.865 seconds; the patience-budget interruption fired while `ramble_30s.wav` was still streaming, the persisted event carried the current question context and duration, and strict recording evidence passed.
- [x] Glass DSP attenuates out-of-band energy and adds less than 10 ms processing latency.
  - Evidence: deployed execution `visavoice-voice-harness-4c74g` replayed the exact live Clean officer PCM through the shipped production `GlassWindowDsp` and measured -13.336 dB stopband attenuation, satisfying the -10 dB threshold without comparing nondeterministic utterances. A separate live Standard session persisted `standard` in both the session row and runtime config snapshot. The combined 20 ms glass-plus-ambience path benchmark measured 0.461 ms p95.
- [x] Barge-in clears queued officer audio with the required fade.
  - Evidence: local strict run `m1barge0718b` observed `assistant_audio_start` -> `assistant_audio_clear` -> `barge_in`, with the 35 ms fade contract, and completed with 72 persisted events plus valid recording evidence.
- [x] Session, turns, events, recordings, and offsets are fully inspectable.
  - Evidence: `m1threealign0718` persisted 19 playable turns (10 officer, 9 user), 669 events, two mono PCM16 WAV legs, checksums, and exact byte/time offsets. Independent readback measured 0 ms maximum and average skew between every persisted turn range and its WAV byte slice. The harness now rejects the earlier skewed session `m1three0718d`.
- [x] Gemini and Azure latency measurements from `asia-south1` are recorded in `docs/decisions/latency.md`.
  - Evidence: Cloud Run executions `visavoice-provider-latency-dbgwt` and `visavoice-provider-latency-4fzzd` recorded Gemini, `gpt-realtime-2.1-mini`, and `gpt-realtime-2` timings plus the sanitized `gpt-realtime-2.1` `OperationNotSupported` result.
- [x] Azure Foundry credentials and exact deployment mapping are stored securely for M1.
  - Evidence: Azure CLI verified the `swedencentral` Foundry deployments `gpt-realtime-2.1`, `gpt-realtime-2.1-mini`, `gpt-realtime-2`, and `gpt-5.6-sol`; endpoint, key, and JSON mapping were added as enabled GCP Secret Manager versions without printing or committing credential values.
- [x] Full deployed M1 voice-harness gate passes against immutable database and recording evidence.
  - Evidence: Cloud Run execution `visavoice-voice-harness-4c74g` completed successfully on 2026-07-18 at 02:09:02 UTC in 5m31.56s using image `823b0fc9557a07ba45e6245bf0dc064403bcb00a`. All five sessions completed and independently verified their PostgreSQL timeline plus both immutable GCS WAV objects: three-minute `harness-e011042d7795446f99c39a71` (198.359s, 705 persisted events, 17 playable slices), ramble `harness-7da9d8d4a4034f7f9451d56b`, barge-in `harness-39abaeca80c747fc8de01d05`, Clean spectral source `harness-208e9b7de43846c0ba128200`, and live Standard `harness-2c4b67d2b9764dddbace00f3`.
- [x] Trusted deployed browser path and release repeatability pass.
  - Evidence: `infra/gcp/verify.sh --config infra/gcp/config.env` passed with normal CA/hostname verification at `https://203-0-113-10.sslip.io`; ACME execution `visavoice-cert-renewer-8cggv` succeeded and scheduler `visavoice-cert-renewer-12h` is enabled. Deployed Playwright passed both the real fake-microphone capture/playback/captions/end flow and the production-build 35 ms duplicate-clear barge-in regression. A second deployed seed execution, `visavoice-migrate-z2mzq`, completed successfully.
- [x] Final M1 release is reproducible through the trusted WIF pipeline.
  - Evidence: CI run `29629056611` passed backend, frontend, infrastructure, ShellCheck, Actionlint, and linux/amd64 all-role container smoke for commit `72f49f2296b1567992c1698293ed113ac68a1c50`. Production run `29629249646` passed WIF preflight before image build, immutable image rollout, migration/registry/seed ordering, and final inventory verification. The deployer now uses custom role `visavoiceDeploymentVerifier` with exactly `iam.roles.get` and `storage.buckets.getIamPolicy`; broader `roles/iam.roleViewer` was removed. Independent `infra/gcp/verify.sh --config infra/gcp/config.env` then passed all ACME, harness-job, Cloud Run readiness, and trusted HTTPS route checks; all four services referenced the `72f49f2` release image.
- [x] Owner feel test queued with deployed URL and listening checklist.
  - URL: `https://203-0-113-10.sslip.io/interview?session=owner-m1-feel-0718a&realism=standard` (use a new unique `session` value for another attempt).
  - What to listen for: the opener finishes before the microphone is accepted; speech remains intelligible but has the narrow, slightly muffled window-speaker character; hall ambience stays subtle and ducks under the officer; a deliberately rambling answer is interrupted near the patience limit with a curt re-ask; speaking over the officer fades and clears playback without a click or stale audio; the officer remains concise and in character, ends procedurally rather than coaching, and has no clipping, echo, dropouts, or distracting latency. Human feel sign-off remains pending.

## M2 - Case and plan

Status: agent-verifiable M2 exit complete on 2026-07-20 at immutable commit
`5d59691152cd0b5ecb695e1f4272457322be474a`. Final CI run `29767508388`,
production deploy `29768107156`, deployed seed/browser/planner/trap,
persistence, recording, ramble, and spectral gates passed. Production Google
sign-in, phone OTP, and subjective voice feel remain explicit owner-manual
checks. The accepted processing-screen boundary became the starting point for
M3; the M2 release itself remains unchanged.

- [x] Firebase providers and fixtures are configured; deployed email/password paths are agent-verified.
- [ ] Owner: verify production Google sign-in creates an isolated workspace.
- [ ] Owner: verify production fixed-phone OTP without a real SMS.
- [x] Five-step resumable docs-first intake works on desktop and 375 px mobile.
- [x] Real structured extraction populates the mandatory case-file schema.
- [x] Re-extraction, remove-upload, concurrency, and crash-recovery paths are verified.
- [x] Idempotent seed provisions four test users, one superadmin, three extracted mock profiles, and realistic specimen documents locally and deployed.
- [x] At least 120 versioned, curated question-bank entries are active.
- [x] Three personas and the pre-interview setup work locally and deployed.
- [x] Planner persists strict structured plans and selects only case-relevant context.
- [x] Realtime loads the persisted plan and selected case context.
- [x] Arjun and Priya receive visibly different case-specific interviews.
- [x] Arjun's planted loan inconsistency produces an immediate challenge and a later setup/probe trap.
- [x] Owner feel test queued with deployed URL and listening checklist.
- [ ] Owner: complete the queued subjective voice-feel review.

Final local release evidence collected on 2026-07-20:

- `PLANNER_TEST_DATABASE_URL=postgresql+asyncpg://visavoice:visavoice@127.0.0.1:55432/visavoice make verify`
  passed: Ruff lint/format, ESLint, TypeScript, 423 backend tests including
  PostgreSQL integration, 109 voice-harness tests, 121 frontend tests, the
  production Next.js build, and 34 infrastructure/GitHub workflow contracts.
- The final two narrow harness corrections passed 111 harness tests plus
  focused positive/negative regressions. They accept a semantically linked
  direct officer demand such as "I need the exact scholarship coverage" and
  avoid requiring a full multi-question plan summary from short ramble/quiet
  scenarios; all scenario, persistence, realism, recording, and spectral
  assertions remain active.
- The final automated local Playwright M2 suite passed 6 tests with 2 explicit
  owner-manual skips and 0 failures in 2.2 minutes. It covered desktop and
  375px navigation/profile/logout/home, ready-case story editing, Fresh's
  five-document real extraction with populated source tabs, rerun/remove UI,
  finalization, Arjun/Priya/Rohit plans, and the member/admin boundary.
  Evidence: `output/playwright/.last-run.json`.
- Two final local seed executions
  (`/tmp/visavoice-seed-m2-final-first.json` and
  `/tmp/visavoice-seed-m2-final-second.json`) both reported `status: ok`, zero
  processed/deferred extraction work, empty `m2_created`, and exact converged
  fixture state: five users, one superadmin, three ready v2 cases, 15 current
  verified extractions, 120 questions, three personas, five model entries,
  five prompt entries, one unresolved Arjun loan conflict, and an empty Fresh
  fixture.
- PostgreSQL-backed intake lifecycle verification passed 83 tests, including
  latest-run re-extraction projection, five concurrent completions, user-edit
  rebasing, 15-minute extraction leases with attempt/start fencing, retryable
  stale-worker delivery, and 60-second detachment recovery.
- Final provider-backed local M2 voice evidence passed for Arjun session
  `0b1f48834cf84197a4c8d641b5bcb9ee`, Priya session
  `80cbb9845ef84bceba9ab4e44fad92f9`, and Priya pressure session
  `c4f9f1892cf54c70bcbf618db272b733`. Arjun proved the immediate 40-lakh versus
  38-lakh challenge plus the later setup/probe trap. Priya proved distinct
  case-plan/spoken context. The plan-want deadline interrupted at 6,016 ms
  against 11,000 ms persisted patience, while audio was still streaming, and
  the first delivered officer turn re-asked the persisted required fact.
- VisaVoice readiness passed on port 8000 through `/readyz`, `/api/healthz`,
  and `/ws/healthz`; the frontend remained available on port 3000. PostgreSQL
  used isolated host port 55432 and Redis used 6379. No Talenoa process was
  running on port 8000, and the unrelated Cloud SQL proxy was not used.

Final deployed release evidence collected on 2026-07-20:

- CI run `29767508388` passed backend, frontend, infrastructure, and
  linux/amd64 all-role container smoke for commit
  `5d59691152cd0b5ecb695e1f4272457322be474a`. Production run `29768107156`
  passed migration, registry sync, seed, rollout, and final inventory checks.
  Independent CLI readback confirmed all four services and the migrate, seed,
  voice-harness, and certificate-renewer jobs reference that exact SHA with
  ready revisions receiving traffic.
- `infra/gcp/verify.sh --config infra/gcp/config.env` passed trusted HTTPS,
  all four Cloud Run services, Firebase runtime/IAM, ACME, database/recording
  secret mappings, and the deployed harness contract at
  `https://203-0-113-10.sslip.io`.
- Deployed browser automation covered the five-document Fresh intake,
  admission-letter extraction, source review, remove/rerun, finalization,
  desktop/375 px navigation, profile/logout/home, ready-case resume/edit,
  Arjun/Priya/Rohit planning, and the member/admin boundary. The consolidated
  run recorded five passes and the two explicit owner-provider skips; its last
  superadmin login hit a transient timeout after the rapid fixture-login
  sequence, and the isolated boundary rerun passed in 3.75 seconds. The two
  later commits changed only harness code, not browser application code.
- Official deployed M2 execution `visavoice-voice-harness-f4kjh` passed all
  three sessions with persisted database and GCS recording evidence:
  Arjun `a8206c5b25d84d0caf9f230bda79161f`, Priya
  `07211e2bcb454de599a45e978df021a5`, and Priya pressure
  `f142901499ce46faac9dcba36e25142a`. It proved distinct case files, plan
  contexts, and spoken questions; provider-backed fingerprinted Gemini plans;
  Arjun's immediate ₹40 lakh versus ₹38 lakh reconciliation challenge and
  ordered `setup`/`probe` trap; and a `plan_want_deadline` cutoff at 6,016 ms
  against 11,000 ms persisted Strict patience. All six recording objects and
  all playable transcript-linked slices verified.
- Final ramble execution `visavoice-voice-harness-fk8s2` completed session
  `b1d2efcde7fe4d0a92e38633ed4296f0`; the scenario's enforced
  `patience_budget` timing/reason assertion passed, with 85 persisted events,
  two recording objects, and three playable slices. "30-second ramble" means
  the harness streams a deliberately long 30-second stress-test answer and
  expects the officer to interrupt before the clip ends; it does not mean the
  officer waits exactly 30 seconds.
- Final spectral execution `visavoice-voice-harness-phcxv` completed Clean
  session `e4313723cc8b4f6fa43b9950a876421a` and Standard session
  `04378ed410ec45edbf381ced8c84b413`. Both persisted two recording objects;
  the shipped glass DSP measured -13.511 dB stopband attenuation against the
  same live Clean PCM, exceeding the required -10 dB threshold.
- Final-SHA deployed seed executions `visavoice-seed-sbvl4` and
  `visavoice-seed-nlsg2` both reported `status: ok`, zero processed/deferred
  extraction work, empty `m2_created`, and identical converged state: five
  users, one superadmin, three ready v2 cases, 15 current verified
  extractions, 120 active questions, three personas, five model entries, five
  prompt entries, one unresolved Arjun loan conflict, and zero Fresh cases,
  documents, plans, or sessions.
- Owner listening checklist at `https://203-0-113-10.sslip.io`: choose Strict
  + Standard; confirm the Arjun ₹40 lakh answer receives the immediate ₹38
  lakh reconciliation challenge; give an intentionally long answer and assess
  interruption timing/overlap; listen for narrow glass-window speech, subtle
  ambience, clean barge-in clearing, and acceptable latency feel. Naturalness,
  immersion, interruption feel, and latency feel are human judgments and are
  not claimed as agent-verified.
- At M2 acceptance, the saved processing screen was the deliberate product
  boundary, with working Return home / Start another interview navigation. M3
  continues from that historical boundary with judgment and results.

Earlier implementation evidence (retained for history; superseded by the final
2026-07-20 release gate above):

- GCP user credentials and Application Default Credentials were refreshed on
  2026-07-18. That day's `configure-firebase-auth.sh --apply` output did not
  yet validate the SMS-region policy, so its
  `configuration_changes_required: false` result was insufficient evidence
  for phone OTP. On 2026-07-19, the extended live plan reported
  `required_sms_regions_configured: false` and zero allowed regions; the
  idempotent apply added `IN` and then reported
  `required_sms_regions_configured: true`, one allowed region, and
  `configuration_changes_required: false`. The local credentialed Playwright
  phone gate then passed with 1 expected, 0 skipped, 0 unexpected, and 0
  flaky tests (`/tmp/visavoice-m2-phone-local.json`). The real Google OAuth
  gate then passed in authenticated Chrome with `mukul@vernsense.tech`: it
  created an isolated `member` workspace, showed a fresh 0% dashboard, stored
  only a version-zero draft with zero documents and plans, and `/admin` showed
  the verified server-role restriction. The email/password browser paths had
  already passed for Arjun, Fresh, and superadmin.
  `configure-firebase-runtime.sh --apply`
  independently reported `configuration_changes_required: false`, five ready
  password-secret versions, read-only runtime Firebase access, isolated
  seed-admin access, and no shared-runtime Firebase Admin role.
- Final serial `make verify` passed with PostgreSQL integration enabled: Ruff,
  ESLint, TypeScript, all 348 backend tests, all 92 voice-harness tests, all
  106 frontend tests, the production Next.js build, and all 32
  infrastructure/GitHub workflow contracts.
- Focused M2 verification passed independently: 68 case-intake/seed/planner
  backend tests, 94 frontend tests, TypeScript, 70 harness tests, and
  `git diff --check`.
- Local combined backend readiness passed on port 8000 through `/readyz`,
  `/api/healthz`, and `/ws/healthz`; PostgreSQL and Redis reported healthy.
  Frontend `/login` and its `/api/healthz` rewrite passed on port 3000.
- Final local seed runs
  (`/tmp/visavoice-seed-m2-release-first.json` and
  `/tmp/visavoice-seed-m2-release-second.json`) both reported `status: ok`,
  zero processed/deferred extraction work, empty `m2_created`, and exact
  converged M2 state: five fixture users, one superadmin, three ready v2
  cases, 15 documents/current verified extractions, 120 questions, three
  personas, five model and five prompt entries, one unresolved Arjun loan
  conflict, and zero Fresh cases/documents/plans/sessions.
- Local browser gates passed the complete fresh five-step intake including the
  committed-upload/lost-response recovery
  (`/tmp/visavoice-m2-browser-upload-recovery-final.json`) plus Arjun, Priya,
  Rohit planning and the admin boundary
  (`/tmp/visavoice-m2-browser-seeded-current.json`).
- Static and unit evidence now covers Firebase-to-case-API token wiring,
  UID-scoped resumability, version-zero intake writes, explicit clear claims,
  in-flight review-save races, server-owned ranking derivation, normalized
  free-text planner triggers, prompt-version seed invalidation, exact
  extraction prompt/output hashes, distinct spoken case-question assertions,
  and ordered semantic trap assertions. These do not substitute for the
  required local and deployed browser/voice runs.
- A local provider-backed Arjun run (`f41a413479d442a5b80f3e326c1172d0`)
  completed normally and proved the response-start watchdog removed the prior
  provider hang, but it is excluded from M2 evidence because the runtime linked
  the trap probe to a salary question. The runtime now schedules standalone
  setup/probe questions, asks the probe only after the final planned question,
  and links only answers to those scheduled turns. All 31 focused session
  runtime tests pass, including the reproduced early-unplanned-re-ask and
  final-area false-link regression. The replacement Arjun session
  `cb222259be024773926bd51e8f36bd16` and Priya session
  `3c5f322ed70448318a09cfa9c82ade50` both passed persisted provider-backed
  evidence. The distinct-context gate proved different case files, plan
  context, case-specific questions, and spoken questions. Arjun's ordered trap
  used officer turns 3 and 19, with ₹40 lakh setup then ₹38 lakh probe answers,
  immutable ground-truth/spoken-question fingerprints, and the unchanged
  strict semantic matcher.

Deliberate V1 deferrals that are not M2–M6 exit requirements:

- Separate watchdogs for an opener that never starts and a response that starts
  but never completes. The mandatory no-response-start hang is bounded; revisit
  only if the required burn-in exposes either additional failure mode.
- Concurrent identical-upload orphan-object cleanup and ambiguous Cloud Tasks
  acknowledgement recovery. Sequential lost-response recovery required by the
  intake gate is implemented and verified.
- Additional questions beyond 120, personas beyond three, extraction fields
  beyond the PRD minimum, extra browsers/devices beyond desktop plus 375 px,
  and other post-exit hardening. These remain skipped unless a mandatory gate
  demonstrates they are necessary.
- Automated production Google popup sign-in and phone-OTP execution are
  owner-manual checks after M2 deployment; email/password remains automated.
- Subjective naturalness, immersion, interruption feel, and latency feel are
  owner-manual checks. Harness evidence is authoritative only for protocol,
  timing, persistence, ordering, and spectral behavior.
- Repeated manual local browser journeys are skipped after the automated M2
  suite passed. The owner receives one production playbook instead.
- Live Azure pressure/provider verification is deferred for M2. Gemini is the
  launch-gated pressure provider; Azure remains unit-tested and swappable, and
  its live-streaming transcript limitation is documented in ADR 0029.
- Extra browser/device coverage beyond automated desktop and 375px is deferred.
- A flash-tier audio semantic drift micro-check and best-effort Gemini interim
  transcription consumption are post-M2 hardening. `plan_want_deadline` is
  explicitly duration-backed plan pressure, not semantic wrong-answer scoring.
- M4 and later work remains outside the active M3 scope.

## M3 - Judgment and results

Status: complete on 2026-07-21. Local and deployed agent-verifiable gates,
immutable release, production seed convergence, local signup-to-report plus
deployed fresh-identity acceptance, audio playback, and section 14 design review
passed. M4 has not started.

- [x] Local literal phone signup through report completes in under 20 minutes.
- [x] Deployed fresh disposable identity sign-in through report completes in under 20 minutes.
- [x] Judge retries, fallback, strict schema validation, truthful delayed/manual-retry state, and idempotent task lifecycle work.
- [x] Derived metrics are computed in code from persisted turns and events.
- [x] Every report judgment resolves to a valid playable transcript/audio reference locally.
- [x] Full results screen passes the local PRD section 14 design review at desktop and 375 px.
- [x] Final M3 CI and production deployment complete from an immutable SHA.
- [x] Deployed infrastructure/image readback, two seed runs, full acceptance, audio references, and desktop/375 px results review pass.
- [x] Owner testing entry point and listening/visual checklist are published in `docs/testing.md`.

Local M3 evidence collected on 2026-07-21:

- Final
  `PLANNER_TEST_DATABASE_URL=postgresql+asyncpg://visavoice:visavoice@127.0.0.1:55432/visavoice make verify`
  passed Ruff/format, ESLint, TypeScript, 484 backend tests including the
  PostgreSQL suites, 138 tools/voice-harness tests, 146 frontend tests, the
  production Next.js build, and 35 infrastructure/GitHub workflow contracts.
- `make m3-acceptance-local` completed a literal Fresh fixed-phone signup,
  five-document intake, extraction/review/gap-fill, Strict + Standard planning,
  real voice-harness interview, processing transition, report fetch, finding
  audio decode, disposable-user cleanup, canonical Fresh rebind, and seed
  restoration. `output/m3/local-20260721T004651Z-3430.json` ended at
  `phase: cleaned` and recorded 231,008 ms signup-to-report, 43,968 ms
  server end-to-ready, 46,463 ms client voice-to-report, five findings, nine
  unique finding audio slices, and a successful Gemini fallback on attempt two
  after the Azure primary timed out. Judge latency was 43,872 ms and recorded
  cost was 70,368 microusd.
- The PostgreSQL repository suite passed two tests; migration `0004` applied
  twice; two final local seed runs converged with zero extraction work and the
  canonical Fresh fixture empty. Evidence:
  `output/m3/final-seed-first.json` and
  `output/m3/final-seed-second.json`.
- The authenticated all-reference verifier used the retained real Arjun report
  to decode all seven unique verdict/finding/trap/key-moment references: 32,364
  ms of non-silent mono PCM16 at 16 kHz. Evidence:
  `output/m3/local-all-reference-verification.json`. The separate literal
  acceptance artifact above is authoritative for the under-60-second latency;
  the retained visual fixture was judged later during M3 development.
- The section 14 browser audit used real Firebase authentication and a real
  persisted report. Desktop 1440x900 and mobile 375x812 had no document-level
  overflow or duplicate IDs; Fraunces rendered at 40/44 desktop and 36/40
  mobile; the sticky navigation, five dimensions, timeline, 23-turn annotated
  transcript, trap, six metrics, disclaimer, and report-local drill links were
  present. One-click key-moment playback and focused Space pause/resume passed;
  reduced motion collapsed to 120 ms; refused and approved artifacts kept the
  dial in bounds. Evidence: `output/m3/m3-results-visual-audit.json` and the
  associated desktop/mobile PNGs.
- The audit found and fixed the approved-mobile motif disappearing below 640 px.
  `output/m3/m3-results-approved-mobile-audit.json` now proves the visa foil and
  dial are both contained, non-overlapping, and overflow-free at 375x812.
- The final judge boundary now rejects model answers unless they contain two or
  three spoken-style sentences and share a concrete fact anchor with the case
  file. This promotes the prompt-only PRD rule into retry/fallback validation;
  the focused schema/evaluator/service/report tests passed 20 tests.
- The final contract audit also promoted the two-to-three-sentence officer note
  into judge prompt version 4 plus schema and independent verifier validation,
  aligned reference-free `not_observed` traps across the backend, frontend, and
  deployed verifier without weakening observed-trap evidence, and made a
  durable delayed report stop dashboard polling and expose the authenticated
  manual retry instead of a user-visible dead end.
- Significant discretion decisions are recorded in ADRs 0031-0037. The local
  backend command and M3 wrapper now pin document/recording roots to the repo
  `output/` directories, preventing cwd-dependent 500s on report audio.

Deployed M3 closeout evidence collected on 2026-07-21:

- Deployed application SHA:
  `32a4800ef1a058e8f98d01a2ea7c60c8287c3e01`. The closeout documentation and
  verifier commit is intentionally newer and is not a production release. Main
  CI run `29834376878` and production deployment run `29834389461` completed
  successfully. All four Cloud Run services and all four release-managed Cloud
  Run jobs were read back on that exact immutable SHA; the worker remained at
  minimum one instance and the Cloud Tasks queue remained running.
- `output/m3/deployed-headed-20260721T134021Z-78399.json` is the authoritative
  fresh-identity production artifact. The existing production test-account UI
  signed in a disposable Firebase email/password identity without reCAPTCHA,
  completed five-document intake, extraction/review/gap-fill, Strict + Standard
  planning, the real voice-harness interview, processing, the full report, and
  every finding-audio decode in 302,978 ms (5m 02.978s). It recorded five
  findings, four unique playable finding slices, a completed session, and a
  ready report.
- The Playwright fresh-identity-to-report test itself passed. The temporary outer runner
  returned nonzero only because its redundant post-run database readback still
  enforced the superseded 60-second assertion; the guarded lifecycle had already
  verified persisted completion and cleanup, and the temporary runner was
  corrected to the 180-second ceiling afterward.
- The quality-first judge completed in 102,828 ms and the server persisted the
  report in 103,837 ms; the browser reached it in 104,577 ms. Attempt one was
  Azure `gpt-5.6-sol` at `xhigh` and timed out after 60,001 ms. Gemini
  `gemini-3.1-pro-preview` returned a strict-validation miss in 20,303 ms, then
  its sanitized full repair succeeded in 22,524 ms. Final judge provider/model,
  three attempts, prompt `judge.f1` version 5, and cost 147,078 microusd were
  persisted. ADR 0037 records the owner's explicit decision to keep frontier
  reasoning and treat the original 60-second target as an optimization target.
- The acceptance state ended at `phase: cleaned`; all six cleanup flags are
  true. The disposable Firebase user, personal tenant, documents, audio, plan,
  session, and report were deleted, and the canonical Fresh account was
  restored empty. Final seed executions `visavoice-seed-rkz7r` and
  `visavoice-seed-8wq2f` completed successfully. No disposable VM, firewall,
  IAP tunnel, SSH metadata, or test credentials remain.
- Production migration readback
  `output/m3/deployed-migration-readback-20260721T134018Z.txt` confirmed
  Alembic head `0004_judgment_reports`, the M3 tables, and active judge prompt
  version 5. The obsolete phone-app-verification Secret Manager version was
  disabled after acceptance; ordinary production phone sign-in retains normal
  Firebase reCAPTCHA.
- The previously recorded deployed desktop/375 px, reduced-motion, keyboard,
  audio-singleton, overflow, duplicate-ID, approved/refused artifact, and WCAG
  checks remain applicable because the closeout releases changed only guarded
  acceptance tooling and judge timing, not the results UI.

## M3.5-A - Runtime and truth

Status: local behavior, the transcript correction, final verification, and exact-SHA production
release are complete on 2026-07-23. Deployed `m35-a` was evaluated once and is deferred on a
separate judge-validation/deadline defect recorded below.

- [x] Harness run with realistic pacing has no unplanned overlap beyond the
  250 ms tolerance; deliberate interruption honors persona patience; no
  verbatim re-ask occurs.
  - Evidence: local Priya session `5897c36691804e4cb12b7928904aff3e`
    completed with 0 ms unplanned overlap using `separated_audio_vad` /
    `silero-vad-v5`. Strict session `3318e569d4354f668ede0c72b527857f`
    recorded a `patience_budget` interruption at 11,008 ms against the 11,000
    ms advertised budget. The harness realistic-answer assertion fails if
    officer audio begins before the applicant fixture finishes, and the
    persisted no-repeat assertion passed.
- [x] A completed session produces the canonical transcript from both
  separated channels; judge/report/replay consume it; barge-in cancellation is
  represented truthfully.
  - Evidence: session `5897c36691804e4cb12b7928904aff3e` persisted 22 merged
    `tx_*` turns under `canonical_transcript.v1` from one synchronous
    `gemini-3.6-flash` Interactions call with both labeled WAVs. Gemini
    emitted segment-level anchors, which are accepted by amended §3.2 when
    word anchors are unavailable. Transcription took 45,975 ms, used
    9,003/2,303 input/output tokens, and cost 30,777 microusd (about ₹2.77).
    Report `faeee870a8b74684a6087bcddf353fbb` resolved every replay reference to
    canonical turns. Partial barge-in session
    `4adff0562f6c423aa565ea1f88aa01c9` persisted officer sequence 3 as
    `cancelled_by_barge_in: true`, excluded its live text from the canonical
    transcript, and still produced a ready six-turn transcript.
- [x] Semantically identical extracted and manual loan values produce no
  conflict or trap; gap-fill confirmation writes a resolving claim.
  - Evidence: focused claim/intake/planner regressions pass for `₹78 lakh`,
    `78 lac`, and `7800000`, including a resolving gap-fill claim and zero
    `planted_financial_conflict` output. Frontend intake/report tests passed 13
    tests.
- [x] A full interview speaks a verdict and the report carries the same
  verdict.
  - Evidence: session `5897c36691804e4cb12b7928904aff3e` canonically records
    the officer's `refused_214b` closing at 105,200-108,200 ms; report
    `faeee870a8b74684a6087bcddf353fbb` is also `refused_214b`. The report became
    ready 55,786 ms after queue/session end and used one successful
    `gemini-3.6-flash` judge call (9,106 ms).
- [x] Judge robustness regressions pass for system artifacts and the
  Patna/Delhi-NCR false contradiction.
  - Evidence: artifact-only negatives are deterministically converted to
    non-scoring `audio_issue` findings; cancelled/overlap material is excluded
    from applicant scoring; contradiction validation requires two incompatible
    quoted claims. The Patna-origin versus Delhi-NCR-family regression yields no
    contradiction.
- [x] Full `make verify`, exact-SHA CI/deploy, and independent production readback pass.
- [ ] Deployed `m35-a` acceptance passes. Deferred after one exact-SHA attempt: transcript
  completed inside the deadline, but judge validation retries delayed the report beyond 60 seconds.

Focused local and release verification through 2026-07-23:

- Commit `090e9ce` moved canonical transcription to synchronous, stateless
  `gemini-3.6-flash` Interactions calls and added a guarded final-15-second two-channel audio
  recovery when the full pass omits a played verdict. The retained production tail recovered the
  214(b) line at global 243,917-247,157 ms; live caption text remains trigger-only and never enters
  canonical data. Focused transcript/judge/seed tests passed 41 tests, and the recovery metadata
  includes visible output plus thought-token billing.
- The first post-release `m35-a` attempt, Cloud Run execution
  `visavoice-voice-harness-94lh4`, stopped before interview start because cumulative same-case
  history exhausted the three deterministic openers after a provider fallback. Commits `35fd2c6`
  and `8d9a2d2` made fallback openings case-specific and then robustly bank-grounded: once static
  openers are exhausted, an unselected, non-security, prior-filtered corpus question distinct from
  the current plan is used. The full-history regression and all 65 planner tests pass.
- Final pre-deploy `make verify` for `8d9a2d2` passed: 609 backend tests plus 27 explicit skips,
  158 tools tests, 242 frontend tests, lint/type/format, production Next.js build, and all 35
  infrastructure/workflow contracts. Exact-SHA CI run `29987696211` passed.
- Commit `f31585d` raised Gemini's Interactions output ceiling to the model's full 65,536 tokens,
  rejects every status except exact `completed`, and uses prompt v2 short-segment output. Retained
  session `72998ebfa63c4ea2a2231424c8c404af` changed from an `incomplete` 5,983-token cut to a
  complete 37-segment transcript through the final 214(b) verdict in 27,588 ms, 3,263 output
  tokens, and an estimated INR 3.72. The faithful incomplete/mid-JSON regression passes.
- Final release `f31585dd08ec3b3fb4fa8c39d2c07c2bb2c15c10` passed CI `29990576401`,
  deploy `29990970970`, and independent `infra/gcp/verify.sh`. Final closeout `make verify`
  passed 610 backend tests plus 27 skips, 158 tools tests, 242 frontend tests, the production build,
  and all 35 infrastructure/workflow contracts.
- Deployed `m35-a` execution `visavoice-voice-harness-59jdr` completed session
  `214b678ea7ba4061b8a9406963888443`; canonical transcription returned in about 25.4 seconds.
  Report `a2a4b79734dc4f5c913fa23e342f7e1a` missed the 60-second gate and became `delayed` after
  three judge attempts rejected invalid model-answer/grounding structures, finishing about 86.5
  seconds after session end. Evidence is preserved in
  `output/m35-closeout/m35-a-{execution,results}.json`; no retry was run.
- Final release `fb59a00058e6cd90ebfc6675a741ed3a5812844f` passed CI `30005531975`, deploy
  `30006050428`, and independent `infra/gcp/verify.sh`. A final deployed `m35-a` attempt,
  execution `visavoice-voice-harness-vvlgc`, completed Strict session
  `ec0c88c331bf4abf94fe58112589bd3a` and ready report
  `40c96fb2d88f4078bf3c298c27a0e429`, but the sanitized suite terminated with
  `HarnessAssertionError`. Execution and Cloud Logging evidence are retained under
  `output/m35-closeout/m35-a-*-fb59a00.json`. Per the owner's fast-close instruction, no further
  rerun or diagnosis loop was performed.

- Fresh-account closeout `make m35-closeout-local` passed in 10.1 minutes with state artifact
  `output/m35-closeout/local-20260722T190334Z-71223.json`. Strict session
  `33df8929f6a7494fa2c9c1d532c28ead` closed at the wall-clock budget with
  `time_budget_completed`; Neutral session `bdecc6b0e872460186c8ae3cf27f0ad2` completed
  naturally. Both measured 0 ms unplanned overlap, retained two scripted audio-fidelity anchors,
  and produced matching spoken/report `refused_214b` verdicts.
- The two canonical transcripts contained 32 and 29 labeled turns, used segment-level replay
  anchors, completed in 24,486 ms and 25,695 ms, and cost an estimated INR 3.8926 and INR 3.4128.
  Reports `44d1c33427d04f648e38915eb2317adc` and
  `d31348e5cd064b888eb77cae2b8e5ade` were ready in 35,258 ms and 37,005 ms with 10 and 11
  canonical audio references. Disposable database, Firebase, and object state was deleted and the
  canonical Fresh account was restored and absence-verified.
- Phase A backend set: 172 passed, 4 skipped; voice/deployed harness set: 102
  passed; frontend intake/report set: 13 passed.
- Phase-gate `make verify` passed: Ruff lint/format, ESLint, TypeScript, 514
  backend tests with 21 explicit PostgreSQL/environment skips, 142 tools and
  voice-harness tests, 170 frontend tests, the production Next.js build, and
  all 35 infrastructure/GitHub workflow contracts.
- `alembic upgrade head`, `alembic current`, and `alembic check` passed against
  local PostgreSQL; the chain is `0005_corpus` -> `0006_m35_runtime_truth`, and
  Alembic reported no new upgrade operations.
- Significant decisions are recorded in ADR 0039 (turn integrity and overlap)
  and ADR 0040 (canonical transcript and verdict binding).
- [ ] Owner: asynchronously listen to the retained caller/officer recordings
  for session `5897c36691804e4cb12b7928904aff3e` and assess transcript fidelity,
  natural pause feel, and verdict delivery. This human feel/accuracy spot-check
  is queued and does not block continued implementation.

## M3.5-B - Transparency and information architecture

Status: local implementation and browser acceptance are complete. The 2026-07-23 deployed Fresh
gate proved authentication, five-document extraction, persistence, clean-case conflict absence,
receipts, and the page-preview action; final deployed signup-to-history coverage remains assigned
to the mandatory fresh-account closeout.

- [ ] Every extracted field in deployed intake shows a source chip with
  filename, page, verbatim evidence, and a page-view action; manual values are
  labeled.
- [ ] A genuine conflict shows semantic alternatives side by side with full
  receipts and one-tap resolution; a clean case never sees conflict UI.
- [ ] The three-stage mental model is explicit and all nine profile sections
  are directly navigable with completion state.
- [ ] Passport name, education-loan, and co-signer inputs are decomposed, and
  every intake field carries the four-part field specification.
- [ ] Authenticated history lists the user's sessions and reports with report
  and transcript-replay links; the deployed signup-to-history journey passes.
- [ ] Full `make verify`, deploy, and Phase B ledger evidence pass from an
  immutable SHA.

Significant Phase B data/UX boundaries are recorded in ADR 0041.

Focused local evidence so far:

- Provenance, semantic-conflict resolution, intake-state, history, and navigation frontend
  contracts: 60 passed across seven targeted Vitest files on 2026-07-22.
- Fresh-account browser intake gate passed on 2026-07-22 in 58.4 seconds against local
  PostgreSQL: five-document upload/extraction, page-linked provenance receipts, clean-case
  conflict invisibility, injected genuine conflict with one-tap resolution, all nine profile
  sections, persisted reloads, finalization, and pre-interview arrival.
- The guarded fresh-account closeout then repeated the five-document upload from a new identity,
  verified every extracted receipt and page action, verified every profile control's four-part
  field guide, observed zero phantom conflicts, and listed both completed sessions with report and
  transcript-replay links in History. The Playwright gate passed and its exact cleanup completed.
- Deployed Fresh gate on release `8d9a2d2` completed login, empty-dashboard, three-stage state,
  five-PDF upload/extraction, reload persistence, clean conflict absence, and receipt validation.
  Its page action opened the exact expected GCS object and `#page=1&view=FitH`; the test stopped
  only because a newly issued signed URL changed `X-Goog-Date` by two seconds and therefore changed
  `X-Goog-Signature`. This is recorded as assertion volatility, not a product failure. Seed
  execution `visavoice-seed-v9hnp` restored Fresh successfully. The remaining deployed conflict,
  nine-section, finalization, and History assertions remain open because the final fresh-account
  voice closeout was not run into the already-reproduced Smart Turn failure.
- The final exact-SHA run did not repeat the full Fresh journey because deployed `m35-c` and
  `m35-e` had already reproduced the same Smart Turn early-response defect on the shared Priya
  fixture. The canonical Fresh GCS prefix was deleted after browser testing, and seed executions
  `visavoice-seed-j2hcw` and `visavoice-seed-b5rlq` both completed successfully. The remaining
  deployed signup-to-history row is explicitly deferred rather than rerun into the known voice
  failure.
- On final release `fb59a00`, the Fresh gate successfully authenticated, uploaded and extracted all
  five documents (including the formerly blocked I-20), persisted the review, and reached deployed
  provenance/page actions. It then timed out once while the preview dialog remained in its loading
  state. A direct production replay immediately received two `200` preview responses and rendered
  the iframe in 2.5 seconds, so this is retained as one browser-timing failure rather than a new
  extraction defect. Evidence is under `output/m35-closeout/phase-b-*fb59a00*`. The owner directed
  that the gate not be rerun.

## M3.5-C - Dynamic planner, live behavior, and corpus grounding

Status: local implementation, corpus handoff/import, exact-SHA deployment, and local acceptance are
complete. The single deployed `m35-c` attempt is deferred because Smart Turn answered before the
applicant fixture ended, preventing the persona-pair/corpus assertions from running.

- [ ] Two deployed interviews on the same case with different personas pass the documented
  diversity metric, show different probe emphasis, and repeat zero prior-session questions.
- [ ] Both current-era security-screening kinds appear with corpus-sourced phrasing.
- [ ] A forced interruption reacts to the applicant's actual ramble without restarting the prior
  question, and each interview contains an answer-conditioned follow-up.
- [ ] Clean cases produce zero traps; only a high-confidence, semantically distinct, unresolved
  conflict whose exact current version was rendered to the user can arm a trap.
- [ ] Report findings preserve matched corpus heuristic IDs and corroboration-tier language without
  exposing raw source material or tips.
- [ ] Corpus handoff is complete, production uses the real corpus rather than stubs, and deployed
  `m35-c` acceptance passes.
- [ ] Full `make verify`, deploy, and Phase C ledger evidence pass from an immutable SHA.

Focused local evidence so far:

- Planner regressions: 47 passed; the primary-question diversity gate allows at most 0.25
  near-duplicate overlap using the thresholds recorded in ADR 0042.
- The guarded same-case Strict/Neutral closeout passed the live diversity contract: plan
  near-duplicate fraction 0.25 (4 matches), spoken-question near-duplicate fraction 0.0 (zero
  matches), 14 prior questions represented in the second plan's exclusions, and distinct probe
  emphasis. Both reports remained canonical-transcript bound. This is local planner-contract
  evidence; production real-corpus runtime consumption remains open because deployed `m35-c`
  stopped before its corpus assertions.
- Judge/report grounding and robustness: 68 passed, 4 explicit PostgreSQL/environment skips.
- Voice/deployed-harness contracts: 108 passed, including the new `m35-c` suite definition.
- Code-authoritative seed registry: 13 passed; active officer/planner fallbacks are Gemini/GCP-only,
  and planner sampling is 0.7.
- Combined Phase C backend target: 180 passed, 8 explicit PostgreSQL/environment skips.
- Migration head is `0007_m35_conflict_exposure`, correctly chained
  `0005_corpus` -> `0006_m35_runtime_truth` -> `0007_m35_conflict_exposure`.
  Local PostgreSQL `alembic upgrade head`, `alembic current`, and `alembic check`
  passed on 2026-07-22; current reported `0007_m35_conflict_exposure (head)` and
  autogenerate reported no new upgrade operations.
- ADR 0042 records dynamic composition, hard exclusions, persona strategy, diversity policy, and
  corpus-grounding boundaries. ADR 0043 records exact render-time conflict exposure and trap
  arming.
- Deployed `m35-c` execution `visavoice-voice-harness-kgldw` stopped on its first Priya-neutral
  session `62485365f7fa4a52bb0665e2dbd5162e`: applicant audio began at 26.703 seconds, Smart Turn
  committed at 30.063 seconds, and officer audio began at 31.247 seconds although the 10.13475
  second fixture would finish near 36.838 seconds. The session became partial/connection-lost, so
  same-case diversity, real-corpus security/follow-up, and report-grounding assertions were not
  reachable. Report `26d1aca7338649dbad7c428e3a52ae0f` and evidence are preserved under
  `output/m35-closeout/m35-c-{execution,results}.json`; no retry was run.

## M3.5-D - Case File & Window design revamp

Status: complete except for the explicitly non-blocking owner gallery/feel review. Local responsive
evidence and the deployed exact-SHA gallery gate are complete.

- [x] Self-hosted fonts, exact tokens, and all four signature elements are implemented and reused.
- [x] All seven screen specifications and both world transitions match PRD-M3.5 §8.3, including
  reduced-motion behavior.
- [x] Old-style and hard-ban audit is clean; contrast and 375 px behavior are verified.
- [x] Required 1280 x 900 and 375 x 812 responsive screenshot evidence is committed under
  `docs/design/m3.5/`; the before/after gallery is queued for asynchronous owner review.
- [x] Full `make verify`, deploy, and Phase D ledger evidence pass from an immutable SHA.
- [ ] Owner: asynchronously review the queued before/after gallery and Window/verdict feel. This is
  explicitly non-blocking.

Focused local evidence:

- Phase D UI contracts: 44 passed across landing/login, live Window, Window arc,
  Results/report, and accessibility targeted Vitest files.
- `docs/design/m3.5/README.md` records 32 canonical after PNGs covering every §8.3
  screen/state at exactly 1280x900 and 375x812, plus hard-ban, contrast, and
  reduced-motion audits. Commit `6f93478` contains the complete evidence set.
- The owner gallery and Window/verdict feel review are explicitly queued in the gallery README and
  remain non-blocking.
- Deployed gallery gate against exact SHA `8d9a2d2` passed all four screen groups after one
  transient login-navigation retry. It preserved 32 exact-size captures (1280 x 900 and 375 x
  812), passed 10/10 hard bans and 9/9 contrast pairs (minimum 4.86:1), and asserted reduced motion
  before every capture. Evidence is retained at
  `/tmp/visavoice-m35-gallery-artifacts-8d9a2d2`; CI `29987696211` and deploy `29988122148` were
  both green. The later transcript-only release does not change Phase D assets or behavior.

## M3.5-E - DS-160 rehearsal file

Status: implementation, local verification, exact-SHA production release, seeded clean/mismatch
browser evidence, and final full verification are complete. The real-import browser subcase and
deployed `m35-e` voice suite are deferred with exact evidence below.

- [ ] DS-160 import and manual entry preserve item-level provenance and reconcile through canonical
  case claims.
- [ ] Clean seeded case shows zero DS-160 conflicts; mismatched seeded case shows both exact values
  and receipts and influences the interview only after explicit exposure.
- [ ] DS-160 UI, planner/runtime/judge snapshots, deployed `m35-e` acceptance, full verify, deploy,
  and ledger evidence pass.

Focused local evidence:

- Migration `0008_m35_ds160` is the single Alembic head. A fresh local PostgreSQL database passed
  `upgrade head`, `current` (`0008_m35_ds160 (head)`), and `alembic check` with no pending
  operations.
- DS-160 backend/seed/claim target: 45 passed in the main-thread PostgreSQL run; the backend close
  suite additionally passed 164 focused tests and 13 PostgreSQL lifecycle tests.
- Code-authoritative seed is strictly idempotent and reports two DS-160 forms, zero Priya
  conflicts, and exactly one Rohit DS-160/document university conflict with document/run/page/
  verbatim receipts.
- DS-160 frontend target: 41 passed across API, schema/form-state, UI contract, and accessibility
  tests; TypeScript and scoped ESLint passed. The runtime schema contains 10 sections and 33 fields
  with the four-part field specification.
- `m35-e` harness contracts: 132 focused tests passed. Acceptance preparation persists and reloads
  the exact exposure row before plan creation; evidence requires Rohit's exact values and receipt
  labels in linked spoken officer/user turns and rejects all trap artifacts for clean Priya.
- ADR 0045 records canonical DS-160 claims, atomic-only reconciliation, full imported provenance,
  and reuse of the exact conflict-exposure contract.
- Deployed Playwright with `VISAVOICE_M35_REAL_IMPORT=1`, one worker, and a 300-second timeout
  completed 6/8 cases: clean Priya, manual save/reload, and Rohit's exact university mismatch with
  receipts/exposure passed at both 1280 px and 375 px. The 1280 px confirmation-import case timed
  out waiting for `/api/case-files/current/review` after authentication; the 375 px import case was
  skipped. Trace, screenshot, and error context are preserved under
  `output/playwright/m35-ds160-M3-5-DS-160-brow-b08f1-e-and-page-action-at-1280px/`.
- Deployed `m35-e` execution `visavoice-voice-harness-9xddr` stopped on first Priya-clean session
  `527559ca14c54b24aff84e20e9bd713b`: applicant speech began at 29.296 seconds, Smart Turn
  committed at 32.656 seconds, and officer audio began at 33.422 seconds although the fixture would
  finish near 39.431 seconds. Rohit's DS-160 stage was therefore unreachable. Report
  `990e02fb9e774eeb917f7aa0ac14b8b6` and evidence are preserved in
  `output/m35-closeout/m35-e-{execution,results}.json`; no retry was run.

## M3.5-Corpus - Real-world F1 interview corpus

Status: complete on 2026-07-23. The production corpus is loaded at `0005_corpus`; later M3.5
migrations remain ordered `0005 -> 0006 -> 0007 -> 0008`.

- [x] Full histories for the three required subreddits were harvested, filtered, and processed.
  - Evidence: 109,873 posts harvested; 9,013 relevance-selected; 8,481 selected nonduplicate rows
    reached terminal extraction state; 8,474 succeeded, seven audited terminal failures remained,
    and 1,476 usable F1 experiences passed the acceptance verifier.
- [x] Question bank v2 contains real canonical archetypes, variants, frequency/position weights,
  follow-up chains, and current security screening evidence.
  - Evidence: 3,861 question observations; 2,150 active linked archetypes, including 1,604
    verifier-complete entries; four current posts show the observed two-question sequence of
    past/current harm or persecution followed by feared harm or persecution on return.
- [x] Adjudication heuristics are corroborated, tiered, profile-conditioned, and safely inert at
  low confidence.
  - Evidence: 1,720 evidence rows and 1,691 aggregates, with 25 medium/high behavior-eligible
    heuristics carrying trigger patterns and structured profile conditions.
- [x] Tips, outcomes, and era-weighted metrics are populated.
  - Evidence: 3,182 tips, 1,381 outcomes, and 2,264 era metrics; the production verifier confirmed
    current-era outcome and question-frequency views.
- [x] Every persisted artifact has provenance, direct identifiers are scrubbed, and extraction is
  fully metered.
  - Evidence: 47,119 PII-audited rows with zero findings, zero provenance/assignment gaps, 9,151
    corpus invocations, and $48.950699 lifetime metered cost. Completed extraction used
    `gemini-3.6-flash` plus an explicit 3,119-token cached-content resource with positive cached
    token telemetry.
- [x] The superadmin curation surface can inspect, promote/demote, kill, and audit corpus content.
  - Evidence: `/admin/corpus`, authenticated corpus APIs, immutable curation events, and backend/
    frontend corpus-admin targets are implemented and green.
- [x] Refresh, reaggregation, export/import, cache-smoke, and deduplication procedures are
  documented and rerunnable.
  - Evidence: `tools/corpus/README.md` documents one-command refreshes and failure-atomic snapshot
    operations; final no-network reaggregation run was `b3c56a12079c495dabfd9bb1d82c4688`.
- [x] Targeted corpus verification and the single shared completion gate pass.
  - Evidence: corpus Ruff plus 160 tests and nine PostgreSQL subtests; shared `make verify` exit 0
    with 598 backend tests plus 27 skips, 158 tools tests, 242 frontend tests, lint/type/format,
    production Next.js build, and all 35 infrastructure/workflow contracts.
- [x] The pinned snapshot was atomically imported into production from exactly `0004` to `0005`,
  and the handoff is complete.
  - Evidence: snapshot SHA-256
    `58e0d293e89fe260db02dd25a6780f75a42139bddc33cc61148520f5ff865974`, generation
    `1784718509774150`; immutable image index digest `sha256:57abb08e...d4e51`; Cloud Run execution
    `visavoice-corpus-import-kmv5l` completed one task with zero retries; result fields were
    `passed: true`, `0004_judgment_reports -> 0005_corpus`, and `failures: []` across all 52 atomic
    verifier checks. Exact image, table-count, and consumption evidence is in
    `docs/corpus/HANDOFF.md`.

## M3.5 closeout - PRD-M3.5 §10 evaluation

Closeout date: 2026-07-23. Checked items passed. Unchecked `DEFERRED` items were explicitly
evaluated, but remain unsatisfied; therefore M3.5 is not represented as done.

Final owner-directed fast closeout on 2026-07-23:

- Application release `fb59a00058e6cd90ebfc6675a741ed3a5812844f` is live. Pre-deploy
  `make verify` passed 619 backend tests plus 27 skips, 158 tools tests, 242 frontend tests, the
  production build, and all 35 infrastructure/workflow contracts. CI `30005531975`, deploy
  `30006050428`, and independent production verification passed.
- The I-20 provider envelope regression is fixed: a Gemini response carrying provider-owned
  `schema_version: "1.0.0"` is normalized only to the server-owned `i20.v1` before otherwise strict
  extraction validation. Its focused regression passes in one provider call.
- The final Fresh attempt cleared the former I-20 blocker but retained one preview-loading browser
  flake; final `m35-a` retained a sanitized `HarnessAssertionError` after producing a completed
  session and ready report. At the owner's explicit direction, Phase B was not rerun and the
  DS-160 browser gate, `m35-c`, `m35-e`, and fresh two-session deployed closeout were not repeated.
- Production seed state was restored by successful execution `visavoice-seed-nq2gx`. The
  disposable bastion, direct/IAP firewall rules, SSH tunnel, temporary project SSH metadata, and
  APIs enabled only for tunnel troubleshooting were removed or returned to their prior state.
- These skipped automated gates remain explicit deferrals, not silent passes. Owner listening and
  gallery/feel reviews remain queued and non-blocking as already recorded.

Post-closeout owner experience on deployed release `56e80a918ee874031bb3d8eecdcbf5d25f63ca47`:

- A normal 4:08 Priya/Strict browser interview completed with 11 answers and
  `time_budget_completed`, but report `a6dad18a7ecb4c87a2baada843681f33` for session
  `0ce3323fb6624c3c89786b3e6677034a` became terminal `delayed` with
  `judge_processing_failed`. The canonical transcription call completed; the worker then raised a
  `ValueError` while constructing/sanitizing judge input at `judge/service.py:483`, before any
  judge-provider attempt was recorded.
- The production error log retained only exception class and final source location, not a safe
  exception message, stable subcode, or traceback chain. The exact violated plan-snapshot invariant
  therefore cannot be recovered from the retained evidence without replaying the persisted input.
- The dashboard retry action is discoverable only while the temporary `pending_report=<session_id>`
  query parameter remains in the URL. Returning to plain `/app` hides the delayed report notice and
  its retry button even though History still shows the report as processing.

- [ ] §10.1 - `DEFERRED`: all five phase checklists were evaluated. Phase D passes; local and
  release gates for A/B/C/E are green, but deployed A/C/E voice acceptance and the remaining B
  fresh-account tail are not truthfully passable on this release. Exact evidence is recorded in
  each phase section and in `output/m35-closeout/m35-{a,c,e}-{execution,results}.json`.
- [ ] §10.2 - `DEFERRED`: `docs/corpus/HANDOFF.md` is `complete`, all 52 import verifier checks
  pass, and migration `0005_corpus` is live. The deployed `m35-c` attempt stopped on Smart Turn
  timing before the real-corpus runtime assertions could execute, so stub-retirement consumption
  is not claimed without evidence.
- [ ] §10.3 - `DEFERRED`: the complete fresh-account two-session journey passed locally in
  `output/m35-closeout/local-20260722T190334Z-71223.json`. Deployed Fresh intake proved login,
  five-document extraction, persistence, provenance, and page action before a signed-URL assertion
  changed; the exact release then reproduced the same Smart Turn early-response defect in both
  `m35-c` and `m35-e`. A third disposable-bastion voice reproduction was intentionally not run.
  The canonical Fresh object prefix was deleted and seed executions `visavoice-seed-j2hcw` and
  `visavoice-seed-b5rlq` restored production state.
- [x] §10.4 - `PASS`: the app-wide design revamp, 32 committed responsive screenshots, hard-ban,
  contrast, and reduced-motion evidence are complete. The deployed gallery passed all four screen
  groups; asynchronous owner review remains queued and non-blocking.
- [ ] §10.5 - `DEFERRED`: clean Priya and mismatched Rohit DS-160 states, exact receipts, and
  exposure behavior passed deployed Playwright at desktop and mobile. The real-import 1280 px case
  timed out waiting for review after authentication, and deployed `m35-e` could not reach Rohit
  because Smart Turn interrupted the first Priya fixture.
- [x] §10.6 - `PASS`: final immutable application SHA
  `fb59a00058e6cd90ebfc6675a741ed3a5812844f`, CI `30005531975`, deploy `30006050428`, and
  independent `infra/gcp/verify.sh` are green. The release's full `make verify` passed 619 backend
  tests plus 27 skips, 158 tools tests, 242 frontend tests, the production Next.js build, and all
  35 infrastructure/workflow contracts.
- [x] §10.7 - `PASS`: owner listening/transcript-fidelity review and the before/after gallery plus
  Window/verdict feel review remain explicitly queued in the Phase A and D ledgers. They are not
  represented as completed automated evidence.

### Open M3.5 blockers accepted for this closeout handoff

- Smart Turn can commit after roughly 3.36 seconds of applicant speech and start officer audio
  while a 10.13475-second fixture is still streaming. Exact-release reproductions:
  `visavoice-voice-harness-kgldw` and `visavoice-voice-harness-9xddr`. The next fix should bind
  response eligibility to the active input-audio/commit boundary, then rerun C/E and the fresh
  two-session closeout once each.
- Judge output repair/failover can exhaust the report deadline after a correct canonical transcript.
  `m35-a` report `a2a4b79734dc4f5c913fa23e342f7e1a` failed two `gemini-3.6-flash` validations and one
  `gemini-3.1-pro-preview` grounding validation, becoming delayed around 86.5 seconds after session
  end. A later owner-run session exposed a separate pre-provider failure: report
  `a6dad18a7ecb4c87a2baada843681f33` raised `ValueError` while building/sanitizing the persisted
  interview-plan snapshot, so no judge attempt ran. The next fix must validate the stored plan
  snapshot at reservation/persistence time, make judge-input construction total over valid persisted
  plans, and keep model repair/failover within the remaining deadline budget.
- Judge failures are not sufficiently diagnosable without exposing interview content. Production
  logging must retain a stable stage/subcode, a redacted exception message or validation path, and
  the sanitized traceback chain. It must never log transcript, case-file, plan, or provider-output
  payloads. Add a regression proving an operator can identify the offending invariant from logs
  without accessing applicant content.
- Delayed-report recovery is tied to the transient `pending_report` URL parameter. Persist or derive
  the latest recoverable session from authenticated history, render an honest terminal-delayed state,
  and expose the retry action from both Dashboard and History until the report becomes ready or
  permanently failed. Do not label a terminal `delayed` report as merely "still processing."
- Browser acceptance should compare stable object identity/page fragments rather than entire
  expiring GCS signed URLs, and the DS-160 import gate should await authentication explicitly before
  installing its review-response waiter. These are test-harness reliability changes; the observed
  page action, clean DS-160 state, and Rohit mismatch UI were correct.

## M4 - Drill and progress

- [ ] Report finding opens a one-category drill with three to five escalating variations.
- [ ] Coach interludes use the clean audio treatment and remain under 15 seconds.
- [ ] Mini-report updates the category score and dashboard delta.
- [ ] Dashboard, history, progress charts, countdown, and quotas work locally and deployed.
- [ ] Owner feel test queued with deployed URL and listening checklist.

## M5 - Superadmin and operations

- [ ] All admin APIs enforce server-side allowlist and role checks.
- [ ] Officer model swaps from the panel without a deploy.
- [ ] Prompt/rubric rollback and registry cache invalidation work.
- [ ] Question bank, personas, users/tenants, quotas, flags, and limits are manageable.
- [ ] A live session is monitored without affecting the live path.
- [ ] Any historical session can be inspected across plan, transcript, audio, events, judge I/O, latency, and cost.
- [ ] Operational dashboards and Cloud Monitoring alerts are active.

## M6 - Polish and demo

- [ ] Landing page uses real product output and all required legal framing.
- [ ] Product-wide copy audit passes PRD section 14.6.
- [ ] Motion/reduced-motion audit passes.
- [ ] Every flow passes at 375 px and desktop.
- [ ] WCAG AA, keyboard, focus, and ARIA-live checks pass.
- [ ] Empty, loading, partial, delayed, quota, disconnect, and error states are verified.
- [ ] `docs/testing.md` is accurate against deployed credentials and test-phone fixtures.
- [ ] `docs/demo.md` runs as a verified ten-minute deployed demo.
- [ ] Twenty-session harness burn-in completes with zero lost sessions.
- [ ] Final owner feel-test queue contains deployed URL and what-to-listen-for checklist.

## Final acceptance path

- [ ] Fresh browser login using `docs/testing.md` credentials.
- [ ] Mock profile opens a live spoken interview.
- [ ] Harness confirms ramble interruption and spectral glass DSP.
- [ ] Results contain playable transcript-referenced findings.
- [ ] Drill completes and updates dashboard progress.
- [ ] Superadmin live monitor and inspector operate end to end.
- [ ] Seed command is idempotent locally and deployed.
