# M3.5 Case File & Window gallery

Status: required 1280px and 375px screenshot evidence is captured for every listed screen/state;
the before/after gallery is queued asynchronously, and owner review is non-blocking.

This gallery is the Phase D visual evidence set required by `PRD-M3.5.md` §8.4. Canonical
after captures are viewport screenshots at exactly **1280×900** and **375×812**, with reduced
motion, fonts loaded, the caret hidden, and screenshot animations disabled. The responsive captures
are the required build evidence; baseline images support the asynchronously queued before/after
gallery and are not a prerequisite for owner review or the release gate.

## Gallery matrix

| World | Screen / state | Route | Fixture | Before 1280 (async) | After 1280 | Before 375 (async) | After 375 | Status / note |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Case File | Landing | `/` | Public | Re-capture method below | [1280](after/paper/landing-1280x900.png) | Re-capture method below | [375](after/paper/landing-375x812.png) | Captured |
| Case File | Login | `/login` | Public | Re-capture method below | [1280](after/paper/login-1280x900.png) | Re-capture method below | [375](after/paper/login-375x812.png) | Captured; test-account details remain closed |
| Case File | Dashboard | `/app` | Seeded Arjun | Re-capture method below | [1280](after/paper/dashboard-1280x900.png) | Re-capture method below | [375](after/paper/dashboard-375x812.png) | Captured; ready case |
| Case File | History | `/app/history` | Real ended session | N/A — route did not exist at baseline | [1280](after/paper/history-1280x900.png) | N/A — route did not exist at baseline | [375](after/paper/history-375x812.png) | Captured from the same ended session as processing |
| Case File | Intake — upload list | `/app/intake` | Seeded Arjun, five real documents | Re-capture method below | [1280](after/paper/intake-upload-list-1280x900.png) | Re-capture method below | [375](after/paper/intake-upload-list-375x812.png) | Captured |
| Case File | Intake — provenance open | `/app/intake` | Seeded Arjun claims | Re-capture method below | [1280](after/paper/intake-provenance-open-1280x900.png) | Re-capture method below | [375](after/paper/intake-provenance-open-375x812.png) | Captured; verbatim receipt open |
| Case File | Intake — genuine loan conflict | `/app/intake` | Seeded Arjun 38/40 lakh claims | Re-capture method below | [1280](after/paper/intake-genuine-conflict-1280x900.png) | Re-capture method below | [375](after/paper/intake-genuine-conflict-375x812.png) | Captured; no resolution submitted |
| Case File | DS-160 — clean form | `/app/ds-160` | Seeded Priya, zero conflicts | N/A — structured module did not exist at baseline | [1280](after/paper/ds160-clean-1280x900.png) | N/A — structured module did not exist at baseline | [375](after/paper/ds160-clean-375x812.png) | Captured; expanded four-part field guide |
| Case File | DS-160 — import receipt | `/app/ds-160` | Confirmation-document import fixture | N/A — structured module did not exist at baseline | [1280](after/paper/ds160-import-receipt-1280x900.png) | N/A — structured module did not exist at baseline | [375](after/paper/ds160-import-receipt-375x812.png) | Captured; imported value and source receipt visible |
| Case File | DS-160 — mismatch conflict | `/app/ds-160` | Seeded Rohit university mismatch | N/A — structured module did not exist at baseline | [1280](after/paper/ds160-mismatch-conflict-1280x900.png) | N/A — structured module did not exist at baseline | [375](after/paper/ds160-mismatch-conflict-375x812.png) | Captured; both values and receipts visible |
| Threshold | Pre-interview | `/app/pre-interview` | Seeded Arjun ready case | Re-capture method below | [1280](after/paper/pre-interview-1280x900.png) | Re-capture method below | [375](after/paper/pre-interview-375x812.png) | Captured; default saved preference, no plan created |
| Window | Live — officer speaking | `/interview?...` | Real plan/session + test-only socket observer | Re-capture method below | [1280](after/window/live-officer-speaking-1280x900.png) | Re-capture method below | [375](after/window/live-officer-speaking-375x812.png) | Captured; real WebSocket plus observed protocol audio |
| Window | Live — interruption | `/interview?...` | Same real session; protocol event observer | Re-capture method below | [1280](after/window/live-interruption-1280x900.png) | Re-capture method below | [375](after/window/live-interruption-375x812.png) | Captured; no production UI hook |
| Window | Processing | `/interview/processing?session=…` | Same real ended session | Re-capture method below | [1280](after/window/processing-1280x900.png) | Re-capture method below | [375](after/window/processing-375x812.png) | Captured from the real pipeline immediately after ending the session |
| Window | Results — approved | `/reports/<session>` | Contract-valid deterministic gallery report | [Synthetic 1440 supplement](before/window/test-only/results-approved-synthetic-1440x900.png) | [1280](after/window/results-approved-1280x900.png) | [Synthetic 375 supplement](before/window/test-only/results-approved-synthetic-375x812.png) | [375](after/window/results-approved-375x812.png) | Captured; fallback fixture is explicit because no retained approved local report existed |
| Window | Results — refused | `/reports/<session>` | Contract-valid deterministic gallery report | [1440 supplement](before/window/results-refused-supplemental-1440x900.png) | [1280](after/window/results-refused-1280x900.png) | [375](before/window/results-refused-375x812.png) | [375](after/window/results-refused-375x812.png) | Captured; historical before remains real, after uses the explicit fallback fixture |

The results capture prefers real approved and refused session IDs owned by the seeded account when
both are supplied. The local Arjun history had no completed report at closeout, so the committed
after images use the spec's deterministic, contract-valid `report.v1` fixtures. The fixture routes
exist only inside Playwright, are named `gallery-approved` / `gallery-refused`, and are recorded here
instead of being represented as production data. They exercise the real authenticated Results UI,
report parser, verdict sequence, reduced-motion end state, and responsive layout without a product
switch or database mutation.

The conflict capture uses the real seeded Arjun claims and provenance. If another shared test has
already marked the canonical 38/40 lakh conflict resolved, the E2E route adapter reconstructs the
unresolved view from those same disagreeing claims without changing the database or adding a
production-only switch.

## Capture commands and fixture requirements

Requirements:

- Frontend: `http://127.0.0.1:3000`
- Backend: `http://127.0.0.1:8000`
- Seeded fixture: `arjun.test@visavoice.test`
- Password source: Secret Manager secret `visavoice-test-arjun-password` in project
  `visavoice-gcp-project`; the password must never be printed or committed.

```bash
cd frontend

npx playwright test e2e/m35-design-gallery.spec.ts --list
npx eslint e2e/m35-design-gallery.spec.ts --max-warnings=0

VISAVOICE_M35_BASE_URL=http://127.0.0.1:3000 \
  npx playwright test e2e/m35-design-gallery.spec.ts \
  --grep "public Case File entry"

ARJUN_PASSWORD="$(gcloud secrets versions access latest \
  --secret=visavoice-test-arjun-password \
  --project=visavoice-gcp-project)" \
VISAVOICE_M35_BASE_URL=http://127.0.0.1:3000 \
VISAVOICE_M35_ARJUN_EMAIL=arjun.test@visavoice.test \
VISAVOICE_M35_ARJUN_PASSWORD="$ARJUN_PASSWORD" \
  npx playwright test e2e/m35-design-gallery.spec.ts \
  --grep "seeded Case File workspace"

ARJUN_PASSWORD="$(gcloud secrets versions access latest \
  --secret=visavoice-test-arjun-password \
  --project=visavoice-gcp-project)" \
VISAVOICE_M35_BASE_URL=http://127.0.0.1:3000 \
VISAVOICE_M35_ARJUN_EMAIL=arjun.test@visavoice.test \
VISAVOICE_M35_ARJUN_PASSWORD="$ARJUN_PASSWORD" \
  npx playwright test e2e/m35-design-gallery.spec.ts \
  --grep "real reserved live session"
```

The results test runs with the explicit deterministic fallback by default. To recapture against real
retained reports, supply both IDs:

```bash
VISAVOICE_M35_APPROVED_SESSION_ID=<real-approved-session> \
VISAVOICE_M35_REFUSED_SESSION_ID=<real-refused-session> \
  npx playwright test e2e/m35-design-gallery.spec.ts \
  --grep "approved and refused report states"
```

Targeted evidence on July 22, 2026:

- Spec listing: 4 tests discovered.
- File-scoped TypeScript compilation: passed.
- File-scoped ESLint: passed.
- Public Case File capture: passed, 1 test.
- Seeded dashboard/intake/pre-interview capture: passed, 1 test.
- Real live/officer-speaking/interruption/processing/history capture: passed, 1 test.
- Approved/refused responsive capture: passed, 1 test using the documented deterministic fallback.
- DS-160 responsive evidence: six PNGs covering clean, import-receipt, and mismatch-conflict states.
- Canonical after evidence: 32 PNGs, each verified as exactly 1280×900 or 375×812.

## Optional baseline capture for the asynchronous gallery

The clean pre-M3.5 UI baseline is commit
`5291d0a2d9accead35c7253d9c47e997aea94907`. The frontend at that commit matches the final M3
deployed frontend. These supporting captures can be added for the asynchronous owner gallery; they
are not required responsive evidence under §8.4. Do not capture “before” images from the current dirty
worktree.

```bash
BASE=5291d0a2d9accead35c7253d9c47e997aea94907
WT=/tmp/visavoice-m35-before-5291d0a

git worktree add --detach "$WT" "$BASE"
cp -p frontend/.env.local "$WT/frontend/.env.local"
cd "$WT/frontend"
npm ci
npm run build
npm run start -- --hostname 127.0.0.1 --port 3100
```

Use a capture-only Playwright spec in that detached worktree with the same seeded Arjun account,
`document.fonts.ready`, `page.emulateMedia({ reducedMotion: "reduce" })`, and:

```ts
await page.screenshot({
  animations: "disabled",
  caret: "hide",
  fullPage: false,
  path: output,
});
```

Capture each applicable route at `1280×900` and `375×812`, copy only sanitized PNG evidence into
`docs/design/m3.5/before/`, then remove the temporary worktree. History is correctly recorded as
N/A at baseline because the route did not exist.

## Hard-ban self-check

The following audit covers all 32 canonical after images above, including the live Window,
processing, both verdicts, history, and all three DS-160 states at both required viewports.

| §8.2 hard ban | Captured after result | Evidence |
| --- | --- | --- |
| Default shadcn/Tailwind aesthetic | Pass | Editorial hierarchy, ruled rows, file tabs, and dossier spacing are visible throughout |
| Inter or system-font-as-design | Pass | Self-hosted Fraunces, General Sans, and JetBrains Mono roles are visibly distinct |
| Purple/indigo gradients | Pass | Paper palette plus archival blue only |
| Glassmorphism | Pass | Paper depth uses hairlines and the single permitted paper shadow; Window surfaces and the officer-presence rectangle are opaque, with no blurred translucent UI panels |
| Emoji as icons | Pass | Lucide line icons only |
| 3-column icon-feature-card grids | Pass | No such pattern appears |
| Walls of equal-weight cards | Pass | Ruled lists and one case-file layer establish hierarchy |
| Skeleton shimmer as decoration | Pass | No decorative shimmer appears |
| More than one accent hue per world | Pass | Archival blue is the only paper interaction accent; semantic colors are status-only |
| Centered-everything layouts | Pass | Primary content is left-anchored; the minimal login card is centered but internally left-aligned as specified |

## Contrast and reduced motion

WCAG contrast was calculated from the code-authoritative §8.2 tokens:

| Pair | Ratio | Result |
| --- | ---: | --- |
| Paper muted `#6F6A5E` on paper `#F6F3EC` | 4.86:1 | AA normal text |
| Paper muted `#6F6A5E` on raised `#FCFAF5` | 5.16:1 | AA normal text |
| Archival blue `#25459A` on paper `#F6F3EC` | 7.91:1 | AAA normal text |
| Approved `#2E6B45` on paper `#F6F3EC` | 5.73:1 | AA normal text |
| Refused `#A93B32` on paper `#F6F3EC` | 5.64:1 | AA normal text |
| Window text `#E9E6DE` on `#0C0E13` | 15.48:1 | AAA normal text |
| Window muted `#8B887E` on `#0C0E13` | 5.44:1 | AA normal text |
| Window approved `#5CB97F` on `#0C0E13` | 8.00:1 | AAA normal text |
| Window refused `#E06055` on `#0C0E13` | 5.49:1 | AA normal text |

Pending amber remains a border/status color; pending-stamp text uses primary ink. Before every
screenshot, the capture helper sets and asserts
`matchMedia("(prefers-reduced-motion: reduce)").matches`, waits for fonts, and disables screenshot
animations. The committed Results images therefore show the verdict, final score, file affordance,
and paper dossier immediately stacked; the live glow and all other captured states remain legible
without motion.

## Owner review queue — non-blocking

- [x] Before/after gallery queued for asynchronous owner review.
  - Gallery queue: this document, the required responsive captures in `after/`, and the optional
    baseline-capture method above.
  - Review now: paper hierarchy, 375px density, provenance readability, side-by-side conflict
    comprehension, pre-interview threshold composition, live/processing Window feel, and both
    verdict treatments.
  - Non-blocking per `PRD-M3.5.md` §8.4; implementation continues without waiting.
- [ ] Owner: complete the asynchronous gallery and Window/verdict feel review. No additional design
  iteration or approval is required for the M3.5 release gate.

Ledger-ready evidence:

```md
- [x] Phase D responsive gallery queued for async owner review (non-blocking).
  - Evidence: `docs/design/m3.5/README.md`; 32 canonical after PNGs covering every §8.3 screen plus
    the Phase E DS-160 clean/import/mismatch states at exactly 1280x900 and 375x812; hard-ban,
    contrast, and reduced-motion audits documented.
- [ ] Owner: complete async gallery plus Window/verdict feel review. This owner-facing item is not a
  release blocker.
```
