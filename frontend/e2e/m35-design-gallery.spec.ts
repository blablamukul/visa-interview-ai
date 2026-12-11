import fs from "node:fs";
import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import type { InterviewReport } from "../lib/report-api";

type FixtureAccount = Readonly<{
  email: string;
  kind: string;
  profile_slug?: string;
}>;

type FixtureManifest = Readonly<{
  authentication_fixtures: Readonly<{
    accounts: readonly FixtureAccount[];
  }>;
}>;

type GalleryViewport = Readonly<{
  height: number;
  label: "1280x900" | "375x812";
  width: number;
}>;

type InterviewPlan = Readonly<{
  plan_id: string;
  session_id: string;
  status: "pending" | "ready";
}>;

type HistoryPayload = Readonly<{
  items: ReadonlyArray<Readonly<{ session_id: string }>>;
}>;

type ReviewClaim = Readonly<{
  currency?: string | null;
  entity_key?: string | null;
  field_key: string;
  id: string;
  value: unknown;
}> & Record<string, unknown>;

type ReviewPayload = Readonly<{
  claims: ReviewClaim[];
  conflicts: Array<Record<string, unknown>>;
}> & Record<string, unknown>;

interface GalleryHarnessWindow extends Window {
  __m35GallerySocket?: Readonly<{
    emit: (data: string | ArrayBuffer) => void;
    readyState: () => number;
  }>;
}

const repositoryRoot = path.resolve(__dirname, "../..");
const galleryRoot = path.join(repositoryRoot, "docs", "design", "m3.5", "after");
const fixtureManifest = JSON.parse(
  fs.readFileSync(
    path.join(repositoryRoot, "assets", "mock-profiles", "manifest.json"),
    "utf8",
  ),
) as FixtureManifest;
const arjunFixture = fixtureManifest.authentication_fixtures.accounts.find(
  (account) => account.profile_slug === "arjun-mehta",
);
if (!arjunFixture) {
  throw new Error("The M3.5 gallery requires the seeded Arjun fixture.");
}
const arjun: FixtureAccount = arjunFixture;

const baseUrl = normalizedBaseUrl(
  process.env.VISAVOICE_M35_BASE_URL?.trim() ||
    process.env.VISAVOICE_M2_BASE_URL?.trim() ||
    "http://127.0.0.1:3000",
);
const arjunEmail =
  process.env.VISAVOICE_M35_ARJUN_EMAIL?.trim() ||
  process.env.VISAVOICE_M2_ARJUN_EMAIL?.trim() ||
  arjun.email;
const arjunPassword =
  process.env.VISAVOICE_M35_ARJUN_PASSWORD ||
  process.env.VISAVOICE_M2_ARJUN_PASSWORD ||
  "";
const approvedSessionId =
  process.env.VISAVOICE_M35_APPROVED_SESSION_ID?.trim() || "";
const refusedSessionId =
  process.env.VISAVOICE_M35_REFUSED_SESSION_ID?.trim() || "";

const viewports: readonly GalleryViewport[] = [
  { height: 900, label: "1280x900", width: 1280 },
  { height: 812, label: "375x812", width: 375 },
];

test.use({
  screenshot: "off",
  trace: "off",
  video: "off",
});

function normalizedBaseUrl(raw: string): string {
  const url = new URL(raw);
  if (!new Set(["http:", "https:"]).has(url.protocol)) {
    throw new Error("VISAVOICE_M35_BASE_URL must use HTTP or HTTPS.");
  }
  url.hash = "";
  url.search = "";
  url.pathname = url.pathname.replace(/\/+$/, "") || "/";
  return url.toString().replace(/\/$/, "");
}

function targetUrl(pathname: string): string {
  return new URL(pathname, `${baseUrl}/`).toString();
}

function screenshotPath(world: "paper" | "window", state: string, label: string) {
  return path.join(galleryRoot, world, `${state}-${label}.png`);
}

async function settlePage(
  page: Page,
  options: Readonly<{ resetScroll?: boolean }> = {},
): Promise<void> {
  await page.emulateMedia({ reducedMotion: "reduce" });
  expect(
    await page.evaluate(() =>
      window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    ),
  ).toBe(true);
  await page.evaluate(async ({ resetScroll }) => {
    await document.fonts.ready;
    if (resetScroll) window.scrollTo({ left: 0, top: 0 });
  }, { resetScroll: options.resetScroll ?? true });
  await page.addStyleTag({
    content: `
      *, *::before, *::after { caret-color: transparent !important; }
      html { scroll-behavior: auto !important; }
    `,
  });
  await page.waitForTimeout(75);
}

async function capture(
  page: Page,
  world: "paper" | "window",
  state: string,
  viewport: GalleryViewport,
  options: Readonly<{ resetScroll?: boolean }> = {},
): Promise<void> {
  await page.setViewportSize({ height: viewport.height, width: viewport.width });
  await settlePage(page, options);
  const output = screenshotPath(world, state, viewport.label);
  fs.mkdirSync(path.dirname(output), { recursive: true });
  await page.screenshot({
    animations: "disabled",
    caret: "hide",
    fullPage: false,
    path: output,
  });
}

async function captureBoth(
  page: Page,
  world: "paper" | "window",
  state: string,
  options: Readonly<{
    beforeCapture?: (viewport: GalleryViewport) => Promise<void>;
    resetScroll?: boolean;
  }> = {},
): Promise<void> {
  for (const viewport of viewports) {
    await page.setViewportSize({ height: viewport.height, width: viewport.width });
    await options.beforeCapture?.(viewport);
    await capture(page, world, state, viewport, {
      resetScroll: options.resetScroll,
    });
  }
}

async function signInWithSeededArjun(page: Page): Promise<void> {
  expect(arjunEmail).toBe(arjun.email);
  await page.goto(targetUrl("/login?next=/app"), {
    waitUntil: "domcontentloaded",
  });
  await page.getByText("Use a test account", { exact: true }).click();
  await page.getByLabel("Email", { exact: true }).fill(arjunEmail);
  await page.getByLabel("Password", { exact: true }).fill(arjunPassword);
  await Promise.all([
    page.waitForURL((url) => url.pathname === "/app", {
      waitUntil: "domcontentloaded",
    }),
    page
      .getByRole("button", { name: "Sign in to test account" })
      .click(),
  ]);
  await expect(
    page.getByRole("heading", { level: 1, name: "Arjun Mehta" }),
  ).toBeVisible();
}

async function authorizationHeader(page: Page): Promise<string> {
  const historyRequest = page.waitForRequest(
    (request) =>
      new URL(request.url()).pathname === "/api/interview-sessions" &&
      request.method() === "GET",
    { timeout: 30_000 },
  );
  await page.goto(targetUrl("/app/history"), {
    waitUntil: "domcontentloaded",
  });
  const authorization = (await (await historyRequest).allHeaders()).authorization;
  expect(authorization).toMatch(/^Bearer\s+\S+$/);
  if (!authorization) throw new Error("Authenticated gallery request had no bearer token.");
  return authorization;
}

async function createRealInterviewPlan(
  page: Page,
  authorization: string,
): Promise<InterviewPlan> {
  const result = await page.evaluate(
    async ({ bearer }) => {
      const response = await fetch("/api/interview-plans", {
        body: JSON.stringify({
          persona_id: "neutral",
          realism_level: "standard",
          session_kind: "interview",
        }),
        headers: {
          Accept: "application/json",
          Authorization: bearer,
          "Content-Type": "application/json",
        },
        method: "POST",
      });
      return {
        body: (await response.json()) as InterviewPlan,
        status: response.status,
      };
    },
    { bearer: authorization },
  );
  expect(result.status).toBe(201);
  expect(result.body.status).toBe("ready");
  expect(result.body.plan_id).not.toBe("");
  expect(result.body.session_id).not.toBe("");
  return result.body;
}

const deterministicReportSessionIds = {
  approved: "gallery-approved",
  refused_214b: "gallery-refused",
} as const;

function deterministicReport(
  outcome: "approved" | "refused_214b",
): InterviewReport {
  const approved = outcome === "approved";
  const sessionId = deterministicReportSessionIds[outcome];
  const score = approved ? 88 : 58;
  const reference = {
    audio_ref_id: `${sessionId}-audio`,
    end_ms: 12_400,
    start_ms: 6_200,
    turn_id: `${sessionId}-answer`,
  };
  const dimensions: ReadonlyArray<
    readonly [InterviewReport["dimensions"][number]["key"], number, number]
  > = approved
    ? [
        ["intent_to_return", 91, 0.3],
        ["financial_credibility", 88, 0.2],
        ["academic_purpose_credibility", 90, 0.2],
        ["consistency", 86, 0.15],
        ["delivery", 82, 0.15],
      ]
    : [
        ["intent_to_return", 56, 0.3],
        ["financial_credibility", 48, 0.2],
        ["academic_purpose_credibility", 68, 0.2],
        ["consistency", 51, 0.15],
        ["delivery", 72, 0.15],
      ];

  return {
    audio_refs: {
      [reference.audio_ref_id]: {
        end_ms: reference.end_ms,
        id: reference.audio_ref_id,
        path: `/api/reports/${sessionId}/audio/${reference.audio_ref_id}`,
        peaks: [18, 31, 46, 58, 64, 52, 37, 22],
        start_ms: reference.start_ms,
        track: "caller",
        turn_id: reference.turn_id,
      },
    },
    band: approved ? "interview_ready" : "borderline",
    delivery_metrics: {
      avg_answer_duration_ms: 8_200,
      avg_response_latency_ms: 1_300,
      barge_ins: 0,
      dead_air_count: approved ? 0 : 1,
      filler_count: approved ? 1 : 4,
      interruptions_received: approved ? 0 : 1,
      longest_monologue_sec: approved ? 17.2 : 28.4,
      longest_response_latency_ms: approved ? 2_400 : 4_800,
      wpm: approved ? 128 : 116,
    },
    dimensions: dimensions.map(([key, dimensionScore, weight], index) => ({
      findings: [
        {
          corpus_grounding: [
            {
              corroboration_tier: index === 0 ? "high" : "medium",
              direction: approved ? "raises" : "lowers",
              heuristic_id: `${sessionId}-${key}`,
              language: approved
                ? "The answer stayed specific and consistent when the officer re-checked it."
                : "A material answer changed when the officer asked for the same fact again.",
            },
          ],
          drill_category: key,
          id: `${sessionId}-finding-${index + 1}`,
          model_answer: approved
            ? "My program directly extends my current work. I will return to India to apply it with my employer."
            : "My sanctioned education loan is INR 38 lakh. My father is the co-signer listed in the submitted letter.",
          refs: [reference],
          severity: approved ? "good" : index === 1 ? "critical" : "warning",
          text: approved
            ? "The answer led with the requested fact and matched the submitted case file."
            : "State the documented fact first and keep it unchanged when the officer probes.",
        },
      ],
      key,
      score: dimensionScore,
      summary: approved
        ? "Specific answers stayed aligned with the case file under follow-up."
        : "The core story was understandable, but key details did not stay stable.",
      weight,
    })),
    disclaimer:
      "VisaVoice is a practice tool with no government affiliation. Simulation outcomes do not predict real outcomes.",
    drill_recommendations: [
      {
        category: approved ? "delivery" : "financial_credibility",
        priority: 1,
        reason: approved
          ? "Keep the same direct pace in a fresh simulation."
          : "Rehearse the sanctioned amount and funding source as one stable answer.",
      },
    ],
    judge_meta: {
      attempts: 1,
      cost_microusd: 0,
      input_tokens: 0,
      latency_ms: 0,
      model: "deterministic-gallery-fixture",
      model_registry_version: null,
      output_tokens: 0,
      prompt_key: "judge",
      prompt_version: 2,
      provider: "test-fixture",
      rubric_key: "f1.v1",
      rubric_version: 1,
    },
    key_moments: [
      {
        ref: reference,
        text: approved
          ? "The return plan remained concrete under follow-up."
          : "The stated loan amount changed under follow-up.",
        type: approved ? "strong_answer" : "contradiction",
      },
    ],
    readiness_score: score,
    schema_version: "report.v1",
    session_id: sessionId,
    transcript: [
      {
        annotations: dimensions.map(([key], index) => ({
          finding_id: `${sessionId}-finding-${index + 1}`,
          label: approved ? `${key} held` : `${key} needs repair`,
          severity: approved ? "good" : index === 1 ? "critical" : "warning",
        })),
        end_ms: reference.end_ms,
        interrupted: !approved,
        role: "user",
        sequence: 1,
        start_ms: reference.start_ms,
        transcript: approved
          ? "My employer has approved study leave, and I will return to lead the same product team after this program."
          : "The loan is INR 40 lakh, though the sanction letter in my file records INR 38 lakh.",
        turn_id: reference.turn_id,
      },
    ],
    traps: [
      {
        applicant_statement: approved
          ? "I will return to my current employer after the program."
          : "The loan is INR 40 lakh.",
        case_file_statement: approved
          ? "Employer letter confirms approved study leave and return role."
          : "The sanction letter records INR 38 lakh.",
        detail: approved
          ? "The return plan matched the case file."
          : "The education-loan amount changed.",
        id: `${sessionId}-trap`,
        outcome: approved ? "passed" : "contradicted",
        refs: [reference],
      },
    ],
    verdict: {
      framing: approved
        ? "In this simulation, the officer approved the application."
        : "In this simulation, the officer refused the application under 214(b).",
      officer_note: approved
        ? "The applicant gave direct, document-aligned answers. The return plan remained credible when tested."
        : "The funding explanation changed under follow-up. That inconsistency weakened the overall case.",
      outcome,
      turning_point_ref: reference,
    },
  };
}

async function installDeterministicReportFixtures(page: Page): Promise<void> {
  const reports = new Map(
    (["approved", "refused_214b"] as const).map((outcome) => {
      const report = deterministicReport(outcome);
      return [report.session_id, report] as const;
    }),
  );
  const historyItems = [...reports.values()].map((report, index) => ({
    duration_ms: 164_000 + index * 18_000,
    ended_at: `2026-07-${21 - index}T10:14:00.000Z`,
    persona: index === 0 ? "Neutral" : "Skeptical",
    replay_path: `/reports/${report.session_id}#transcript`,
    report_path: `/reports/${report.session_id}`,
    report_status: "ready",
    score: report.readiness_score,
    session_id: report.session_id,
    session_status: "complete",
    started_at: `2026-07-${21 - index}T10:10:00.000Z`,
    verdict: report.verdict.outcome,
  }));

  await page.route("**/api/interview-sessions?*", async (route) => {
    await route.fulfill({ json: { items: historyItems, next_cursor: null } });
  });
  await page.route("**/api/reports/*", async (route) => {
    const sessionId = decodeURIComponent(
      new URL(route.request().url()).pathname.split("/").at(-1) ?? "",
    );
    const report = reports.get(sessionId);
    if (!report) {
      await route.fallback();
      return;
    }
    await route.fulfill({ json: report });
  });
}

async function installCanonicalLoanConflictView(page: Page): Promise<void> {
  await page.route("**/api/case-files/current/review", async (route) => {
    const response = await route.fetch();
    if (!response.ok()) {
      await route.fulfill({ response });
      return;
    }
    const review = (await response.json()) as ReviewPayload;
    const fieldKey = "finances.education_loan";
    const existing = review.conflicts.find(
      (conflict) => conflict.field_key === fieldKey,
    );
    if (existing) {
      await route.fulfill({
        json: {
          ...review,
          conflicts: review.conflicts.map((conflict) =>
            conflict === existing
              ? { ...conflict, selected_claim_id: null, status: "unresolved" }
              : conflict,
          ),
        },
        response,
      });
      return;
    }

    const claims = review.claims.filter((claim) => claim.field_key === fieldKey);
    const grouped = new Map<string, ReviewClaim[]>();
    for (const claim of claims) {
      const key = JSON.stringify([claim.value, claim.currency ?? null]);
      grouped.set(key, [...(grouped.get(key) ?? []), claim]);
    }
    const options = [...grouped.values()].map((optionClaims) => ({
      claims: optionClaims,
      currency: optionClaims[0]?.currency ?? null,
      selected_claim_id: optionClaims.at(-1)?.id ?? "",
      value: optionClaims[0]?.value,
    }));
    expect(options.length).toBeGreaterThanOrEqual(2);
    const conflictClaims = options.flatMap((option) => option.claims);
    await route.fulfill({
      json: {
        ...review,
        conflicts: [
          ...review.conflicts,
          {
            claim_ids: conflictClaims.map((claim) => claim.id),
            claims: conflictClaims,
            entity_key: conflictClaims[0]?.entity_key ?? null,
            field_key: fieldKey,
            options,
            selected_claim_id: null,
            status: "unresolved",
          },
        ],
      },
      response,
    });
  });
}

async function installLiveSocketObserver(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const galleryWindow = window as GalleryHarnessWindow;
    const NativeWebSocket = window.WebSocket;
    Object.defineProperty(window, "WebSocket", {
      configurable: true,
      value: new Proxy(NativeWebSocket, {
        construct(target, args) {
          const socket = Reflect.construct(target, args) as WebSocket;
          if (String(args[0]).includes("/ws/browser/")) {
            galleryWindow.__m35GallerySocket = {
              emit: (data) => {
                socket.dispatchEvent(new MessageEvent("message", { data }));
              },
              readyState: () => socket.readyState,
            };
          }
          return socket;
        },
      }),
      writable: true,
    });
  });
}

async function waitForLiveConnection(page: Page): Promise<void> {
  const connection = page.getByTestId("connection-status");
  const startupRetry = page.getByTestId("startup-retry");
  const connectionRetry = page.getByTestId("connection-retry");

  await expect
    .poll(
      async () => {
        if ((await connection.textContent())?.includes("Connected")) {
          return "connected";
        }
        if (await startupRetry.isVisible().catch(() => false)) {
          return "startup-retry";
        }
        if (await connectionRetry.isVisible().catch(() => false)) {
          return "connection-retry";
        }
        return "waiting";
      },
      { timeout: 30_000 },
    )
    .not.toBe("waiting");

  if (await startupRetry.isVisible().catch(() => false)) {
    await startupRetry.click();
  } else if (await connectionRetry.isVisible().catch(() => false)) {
    await connectionRetry.click();
  }
  await expect(connection).toContainText("Connected", { timeout: 30_000 });
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as GalleryHarnessWindow).__m35GallerySocket?.readyState() ??
          WebSocket.CLOSED,
      ),
    )
    .toBe(WebSocket.OPEN);
}

async function emitOfficerAudio(page: Page): Promise<void> {
  await page.evaluate(() => {
    const socket = (window as GalleryHarnessWindow).__m35GallerySocket;
    if (!socket) throw new Error("Gallery WebSocket observer is unavailable.");
    const samples = new Int16Array(72_000);
    samples.fill(4_096);
    socket.emit(JSON.stringify({ type: "assistant_audio_start" }));
    socket.emit(samples.buffer);
  });
  await expect(page.getByTestId("officer-level")).toHaveAttribute(
    "aria-label",
    "Officer speaking",
  );
  await expect
    .poll(async () =>
      Number(await page.getByTestId("officer-level").getAttribute("aria-valuenow")),
    )
    .toBeGreaterThan(0);
}

async function emitOfficerInterruption(page: Page): Promise<void> {
  await page.evaluate(() => {
    const socket = (window as GalleryHarnessWindow).__m35GallerySocket;
    if (!socket) throw new Error("Gallery WebSocket observer is unavailable.");
    socket.emit(
      JSON.stringify({
        reason: "patience_budget",
        type: "officer_interruption",
        user_speech_duration_ms: 8_400,
      }),
    );
  });
  await expect(page.getByTestId("officer-level")).toHaveAttribute(
    "data-interrupted",
    "true",
  );
}

test.describe("M3.5 deterministic design gallery", () => {
  test.describe.configure({ timeout: 6 * 60_000 });

  test("captures the public Case File entry", async ({ page }) => {
    await page.goto(targetUrl("/"), { waitUntil: "domcontentloaded" });
    await expect(
      page.getByRole("heading", {
        name: "The window is brutal. Practice makes it boring.",
      }),
    ).toBeVisible();
    await captureBoth(page, "paper", "landing");

    await page.goto(targetUrl("/login"), { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
    await captureBoth(page, "paper", "login");
  });

  test("captures the seeded Case File workspace and truthful intake states", async ({
    page,
  }) => {
    test.skip(!arjunPassword, "Set the seeded Arjun password to capture authenticated states.");
    test.setTimeout(2 * 60_000);

    await signInWithSeededArjun(page);
    await captureBoth(page, "paper", "dashboard");

    await installCanonicalLoanConflictView(page);
    await page.goto(targetUrl("/app/intake"), { waitUntil: "domcontentloaded" });
    await expect(
      page.getByRole("heading", { name: "Read it like an officer would." }),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "Upload & extract" })
      .click();
    await expect(
      page.getByRole("heading", {
        name: "Start with the documents you already have.",
      }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Add more documents" }).click();
    await expect(
      page.getByRole("heading", { name: "Add what is ready today." }),
    ).toBeVisible();
    await expect(page.getByText("5 added", { exact: true })).toBeVisible();
    await captureBoth(page, "paper", "intake-upload-list");

    await page
      .getByRole("region", { name: "Add what is ready today." })
      .getByRole("button", { name: "Confirm extracted details" })
      .click();
    await expect(
      page.getByRole("heading", {
        name: "Confirm what we read from each page.",
      }),
    ).toBeVisible();
    const review = page.locator('section[aria-labelledby="intake-review-title"]');
    const firstReceipt = review.locator("details").first();
    await expect(firstReceipt.locator("summary")).toBeVisible();
    await captureBoth(page, "paper", "intake-provenance-open", {
      beforeCapture: async () => {
        await firstReceipt.scrollIntoViewIfNeeded();
        if (!(await firstReceipt.evaluate((element) => (element as HTMLDetailsElement).open))) {
          await firstReceipt.locator("summary").click();
        }
        await expect(firstReceipt).toHaveJSProperty("open", true);
        await expect(firstReceipt.getByText("Verbatim source", { exact: true })).toBeVisible();
      },
      resetScroll: false,
    });

    const conflict = page.getByRole("group", {
      name: "Which education loan is correct?",
    });
    await expect(conflict).toBeVisible();
    await captureBoth(page, "paper", "intake-genuine-conflict", {
      beforeCapture: async () => {
        await conflict.scrollIntoViewIfNeeded();
        await expect(conflict.getByText("Source 01", { exact: true })).toBeVisible();
        await expect(conflict.getByText("Source 02", { exact: true })).toBeVisible();
      },
      resetScroll: false,
    });

    await page.unrouteAll({ behavior: "wait" });
    await page.goto(targetUrl("/app/pre-interview"), {
      waitUntil: "domcontentloaded",
    });
    await expect(
      page.getByRole("heading", { name: "Set the room before you enter it." }),
    ).toBeVisible();
    await captureBoth(page, "paper", "pre-interview");
  });

  test("captures a real reserved live session, processing, and populated history", async ({
    page,
  }) => {
    test.skip(!arjunPassword, "Set the seeded Arjun password to capture live states.");
    test.setTimeout(6 * 60_000);

    await signInWithSeededArjun(page);
    const authorization = await authorizationHeader(page);
    const plan = await createRealInterviewPlan(page, authorization);
    await installLiveSocketObserver(page);
    const liveUrl = new URL(targetUrl("/interview"));
    liveUrl.searchParams.set("plan", plan.plan_id);
    liveUrl.searchParams.set("realism", "standard");
    liveUrl.searchParams.set("session", plan.session_id);
    await page.goto(liveUrl.toString(), { waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("interview-room")).toBeVisible();
    await page.getByRole("button", { name: "Start interview" }).click();
    await waitForLiveConnection(page);

    await captureBoth(page, "window", "live-officer-speaking", {
      beforeCapture: async () => emitOfficerAudio(page),
    });
    await captureBoth(page, "window", "live-interruption", {
      beforeCapture: async () => {
        await emitOfficerAudio(page);
        await emitOfficerInterruption(page);
      },
    });

    const processingStatusResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname ===
          `/api/interview-sessions/${plan.session_id}` && response.ok(),
      { timeout: 60_000 },
    );
    await page.getByTestId("end-control").click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "End interview", exact: true })
      .click();
    await page.waitForURL(
      (url) =>
        url.pathname === "/interview/processing" &&
        url.searchParams.get("session") === plan.session_id,
      { timeout: 60_000, waitUntil: "domcontentloaded" },
    );
    expect((await processingStatusResponse).status()).toBe(200);
    await expect(
      page.getByRole("heading", {
        name: "The officer is completing your file.",
      }),
    ).toBeVisible();
    await captureBoth(page, "window", "processing");

    const historyResponse = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/interview-sessions" &&
        response.request().method() === "GET" &&
        response.ok(),
      { timeout: 60_000 },
    );
    await page.goto(targetUrl("/app/history"), {
      waitUntil: "domcontentloaded",
    });
    const history = (await (await historyResponse).json()) as HistoryPayload;
    expect(history.items.some((item) => item.session_id === plan.session_id)).toBe(true);
    await expect(
      page.getByRole("heading", { name: "Interview history" }),
    ).toBeVisible();
    await expect(page.getByText("Loading interview history…")).toHaveCount(0);
    await captureBoth(page, "paper", "history");
  });

  test("captures approved and refused report states", async ({
    page,
  }) => {
    test.skip(
      !arjunPassword,
      "Set the seeded Arjun password to capture authenticated results.",
    );
    test.setTimeout(2 * 60_000);

    await signInWithSeededArjun(page);
    const hasRetainedReports = Boolean(approvedSessionId && refusedSessionId);
    if (!hasRetainedReports) {
      await installDeterministicReportFixtures(page);
    }
    await page.emulateMedia({ reducedMotion: "reduce" });
    for (const report of [
      {
        heading: "Simulated outcome: Approved",
        sessionId:
          approvedSessionId || deterministicReportSessionIds.approved,
        state: "results-approved",
      },
      {
        heading: "Simulated outcome: Refused under 214(b)",
        sessionId:
          refusedSessionId || deterministicReportSessionIds.refused_214b,
        state: "results-refused",
      },
    ] as const) {
      await page.goto(targetUrl(`/reports/${encodeURIComponent(report.sessionId)}`), {
        waitUntil: "domcontentloaded",
      });
      await expect(
        page.getByRole("heading", { name: report.heading }),
      ).toBeVisible();
      await expect(page.getByRole("button", { name: "View your file" })).toBeVisible();
      await captureBoth(page, "window", report.state);
    }
  });
});
