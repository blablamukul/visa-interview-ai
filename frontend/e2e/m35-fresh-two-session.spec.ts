import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import {
  arjunDocumentPaths,
  decodeFindingAudio,
  exactFreshFixture,
  manifestUids,
  type M3Identity,
  type M3Report,
  type M3Reservation,
  normalizedBaseUrl,
  repositoryRoot,
  runVoiceAgainstReservation,
  targetUrl,
  waitForFiveDocuments,
} from "./m3-acceptance-helpers";
import {
  installPhoneAuthTestTokenMarker,
  phoneAuthTestMarkerInstall,
} from "../lib/phone-auth-test-marker";

type CloseoutReport = M3Report &
  Readonly<{
    schema_version: "report.v1";
    transcript: ReadonlyArray<{
      role: "officer" | "user";
      start_ms: number;
      end_ms: number;
      transcript: string;
      turn_id: string;
    }>;
    verdict: Readonly<{
      outcome: "approved" | "refused_214b";
    }>;
  }>;

type HistoryItem = Readonly<{
  persona: string;
  replay_path: string | null;
  report_path: string | null;
  report_status: string | null;
  session_id: string;
  session_status: string;
  verdict: "approved" | "refused_214b" | null;
}>;

type HistoryPayload = Readonly<{
  items: ReadonlyArray<HistoryItem>;
  next_cursor: string | null;
}>;

const rawBaseUrl = process.env.VISAVOICE_M35_BASE_URL?.trim() ?? "";
const baseUrl = rawBaseUrl ? normalizedBaseUrl(rawBaseUrl) : null;
const websocketUrl = process.env.VISAVOICE_M35_WS_URL?.trim() ?? "";
const statePath = process.env.VISAVOICE_M35_STATE_FILE?.trim() ?? "";
const phoneAuthTestToken =
  process.env.VISAVOICE_M35_PHONE_TEST_TOKEN?.trim() ?? "";
const email = process.env.VISAVOICE_M35_EMAIL?.trim() ?? "";
const emailPassword = process.env.VISAVOICE_M35_EMAIL_PASSWORD ?? "";
const emailAuthRequired =
  process.env.VISAVOICE_M35_EMAIL_AUTH_REQUIRED === "1";
const extractionTimeoutMs = Number(
  process.env.VISAVOICE_M35_EXTRACTION_TIMEOUT_MS ?? 12 * 60_000,
);

if (Boolean(email) !== Boolean(emailPassword)) {
  throw new Error("M3.5 closeout email credentials are incomplete.");
}
if (emailAuthRequired && (!email || !emailPassword)) {
  throw new Error("M3.5 closeout email credentials did not reach the test worker.");
}
if (websocketUrl) process.env.VISAVOICE_M3_WS_URL = websocketUrl;
delete process.env.VISAVOICE_M35_PHONE_TEST_TOKEN;

test.use({ screenshot: "off", trace: "off", video: "off" });

function apiResponse(
  page: Page,
  pathname: string,
  method: string,
  timeout = 10_000,
) {
  return page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === pathname &&
      response.request().method() === method,
    { timeout },
  );
}

function runChild(
  executable: string,
  args: string[],
  options: Readonly<{
    cwd: string;
    environment: NodeJS.ProcessEnv;
    input: string;
  }>,
): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(executable, args, {
      cwd: options.cwd,
      env: options.environment,
      stdio: ["pipe", "pipe", "ignore"],
    });
    const chunks: Buffer[] = [];
    let size = 0;
    child.stdout.on("data", (chunk: Buffer) => {
      size += chunk.length;
      if (size > 1024 * 1024) {
        child.kill();
        reject(new Error("M3.5 closeout evidence exceeded the sanitized limit."));
        return;
      }
      chunks.push(chunk);
    });
    child.on("error", () =>
      reject(new Error("M3.5 closeout fixture process could not start.")),
    );
    child.on("close", (code) => {
      if (code !== 0) {
        reject(
          new Error(
            "M3.5 closeout fixture command failed; inspect protected service logs.",
          ),
        );
        return;
      }
      resolve(Buffer.concat(chunks).toString("utf8"));
    });
    child.stdin.end(options.input);
  });
}

async function recordCloseoutState(
  command: "record-closeout" | "record-identity" | "record-reservation",
  payload: Record<string, unknown>,
): Promise<void> {
  const output = await runChild(
    "uv",
    ["run", "python", "-m", "backend.scripts.m35_closeout_fixture", command],
    {
      cwd: path.join(repositoryRoot, "backend"),
      environment: process.env,
      input: JSON.stringify(payload),
    },
  );
  const result = JSON.parse(output) as { status?: string };
  expect(result.status).toBe("ok");
  expect(fs.statSync(statePath).mode & 0o777).toBe(0o600);
  const serialized = fs.readFileSync(statePath, "utf8").toLowerCase();
  for (const forbidden of ["phone", "otp", "token", "password", "secret"]) {
    expect(serialized).not.toContain(forbidden);
  }
}

async function signUpFreshAccount(
  page: Page,
): Promise<Readonly<{ bearer: string; identity: M3Identity }>> {
  const fresh = exactFreshFixture();
  if (email && emailPassword) {
    await page.goto(targetUrl(baseUrl!, "/login"), { waitUntil: "networkidle" });
    await page.getByText("Use a test account", { exact: true }).click();
    await page.getByLabel("Email", { exact: true }).fill(email);
    await page.getByLabel("Password", { exact: true }).fill(emailPassword);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/app", {
        waitUntil: "domcontentloaded",
      }),
      page.getByRole("button", { name: "Sign in to test account" }).click(),
    ]);
  } else {
    const firstDigit = page.getByLabel("Verification code digit 1 of 6");
    let codeReady = false;
    const attemptLimit = phoneAuthTestToken ? 1 : 3;
    for (let attempt = 0; attempt < attemptLimit && !codeReady; attempt += 1) {
      await page.goto(targetUrl(baseUrl!, "/login"), { waitUntil: "networkidle" });
      if (phoneAuthTestToken) {
        expect(
          await page.evaluate(
            installPhoneAuthTestTokenMarker,
            phoneAuthTestMarkerInstall(phoneAuthTestToken),
          ),
        ).toBe(true);
      }
      await page
        .getByRole("textbox", { name: /Mobile number/ })
        .fill(fresh.phone_test_fixture.number.replace(/\D/g, "").slice(-10));
      await page.getByRole("button", { name: "Send code" }).click();
      codeReady = await firstDigit
        .waitFor({ state: "visible", timeout: 150_000 })
        .then(() => true)
        .catch(() => false);
      if (!codeReady) await page.waitForTimeout(10_000);
    }
    expect(codeReady).toBe(true);
    await firstDigit.fill(fresh.phone_test_fixture.otp);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/app", {
        waitUntil: "domcontentloaded",
      }),
      page.getByRole("button", { name: "Verify code" }).click(),
    ]);
  }

  const identityResponse = apiResponse(page, "/api/auth/me", "GET", 120_000);
  await page.goto(targetUrl(baseUrl!, "/admin"), {
    waitUntil: "domcontentloaded",
  });
  const response = await identityResponse;
  expect(response.status()).toBe(200);
  const identity = (await response.json()) as M3Identity;
  expect(identity.firebase_uid).not.toBe(fresh.firebase_uid);
  expect(manifestUids().has(identity.firebase_uid)).toBe(false);
  const bearer = (await response.request().allHeaders()).authorization;
  expect(bearer).toMatch(/^Bearer \S+$/);
  await recordCloseoutState("record-identity", {
    uid: identity.firebase_uid,
    user_id: identity.user_id,
    org_id: identity.org_id,
  });
  return { bearer: bearer!, identity };
}

async function assertEveryExtractedReceipt(page: Page): Promise<void> {
  const review = page.locator('section[aria-labelledby="intake-review-title"]');
  const documentTabs = review.getByRole("tablist", {
    name: "Uploaded documents",
  });
  for (const documentPath of arjunDocumentPaths) {
    const filename = path.basename(documentPath);
    const tab = documentTabs.getByRole("tab").filter({ hasText: filename });
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
    const thumbnail = review.getByTitle(`${filename} thumbnail`);
    await expect(thumbnail).toBeVisible();
    const thumbnailSrc = await thumbnail.getAttribute("src");
    expect(thumbnailSrc).not.toBeNull();
    const sourceUrl = new URL(thumbnailSrc!);
    const fieldCountLabel = review.getByText(/^[1-9]\d* fields$/, {
      exact: true,
    });
    await expect(fieldCountLabel).toBeVisible();
    const fieldCount = Number.parseInt(
      (await fieldCountLabel.innerText()).split(" ", 1)[0] ?? "0",
      10,
    );
    const inputs = review.locator('input[id^="review-"]');
    await expect(inputs).toHaveCount(fieldCount);
    for (let index = 0; index < fieldCount; index += 1) {
      const receipt = inputs.nth(index).locator("xpath=..").locator("details");
      const summary = receipt.locator("summary");
      await expect(summary).toHaveCount(1);
      expect((await summary.innerText()).trim()).toMatch(/ · p\.\d+$/);
      await receipt.evaluate((element) => {
        (element as HTMLDetailsElement).open = true;
      });
      await expect(receipt).toHaveJSProperty("open", true);
      await expect(receipt.locator("blockquote")).not.toHaveText(/^\s*[“”]?\s*$/);
      await receipt.evaluate((element) => {
        (element as HTMLDetailsElement).open = false;
      });
      await expect(receipt).toHaveJSProperty("open", false);
    }
    const firstReceipt = inputs.first().locator("xpath=..").locator("details");
    await firstReceipt.evaluate((element) => {
      (element as HTMLDetailsElement).open = true;
    });
    await expect(firstReceipt).toHaveJSProperty("open", true);
    const openPage = firstReceipt.getByRole("button", {
      name: /^Open page \d+$/,
    });
    const citedPage = Number.parseInt(
      (await openPage.innerText()).replace(/\D+/g, ""),
      10,
    );
    await openPage.click();
    const preview = page.getByRole("dialog", { name: "Document preview" });
    await expect(preview).toBeVisible();
    const previewFrame = preview.getByTitle(`Uploaded document, page ${citedPage}`);
    const previewSrc = await previewFrame.getAttribute("src");
    expect(previewSrc).not.toBeNull();
    const previewUrl = new URL(previewSrc!);
    expect({ origin: previewUrl.origin, pathname: previewUrl.pathname }).toEqual({
      origin: sourceUrl.origin,
      pathname: sourceUrl.pathname,
    });
    expect(previewUrl.hash).toBe(`#page=${citedPage}&view=FitH`);
    await preview
      .getByRole("button", { name: "Close document preview" })
      .click();
  }
}

async function assertFieldSpecificationsAndSaveCleanLoan(page: Page) {
  const tablist = page.getByRole("tablist", { name: "Profile sections" });
  const sectionLabels = [
    "Identity",
    "Study plan",
    "Admission record",
    "Academic record",
    "Tests and experience",
    "Funding numbers",
    "Funding sources",
    "Home plans",
    "Travel and vetting",
  ] as const;
  for (const label of sectionLabels) {
    const tab = tablist.getByRole("tab").filter({ hasText: label });
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
    const panel = page.locator("#profile-section-panel");
    const controls = panel.locator("input, textarea");
    expect(await controls.count()).toBeGreaterThan(0);
    for (let index = 0; index < (await controls.count()); index += 1) {
      const helperId = await controls.nth(index).getAttribute("aria-describedby");
      expect(helperId).toBeTruthy();
      const helper = page.locator(`[id="${helperId}"]`);
      await expect(helper.locator("p")).not.toHaveText("");
      await expect(
        helper.getByText("Format, example, and source", { exact: true }),
      ).toBeVisible();
      await expect(helper).toContainText("Format:");
      await expect(helper).toContainText("Example:");
      await expect(helper).toContainText("Source:");
      expect(await helper.textContent()).toMatch(/Source:\s*\S/);
    }
  }

  await tablist.getByRole("tab").filter({ hasText: "Funding numbers" }).click();
  const loanField = page.getByLabel("Loan sanctioned amount", { exact: true });
  await loanField.fill("₹38 lakh");
  const saved = apiResponse(page, "/api/case-files/current", "PATCH");
  await loanField.blur();
  expect((await saved).ok()).toBe(true);
  await expect(
    loanField.locator("xpath=ancestor::li[1]").getByText(
      "You entered this during gap filling",
      { exact: true },
    ),
  ).toBeVisible();
  await tablist
    .getByRole("tab")
    .filter({ hasText: "Travel and vetting" })
    .click();
  const reviewed = apiResponse(page, "/api/case-files/current", "PATCH");
  await page.getByRole("button", { name: "Review your profile" }).click();
  expect((await reviewed).ok()).toBe(true);
}

async function completeFreshIntake(page: Page, bearer: string): Promise<void> {
  await page.goto(targetUrl(baseUrl!, "/app"), {
    waitUntil: "domcontentloaded",
  });
  await expect(
    page.getByRole("heading", { name: "Assemble your case file" }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Start case intake" }).click();
  await expect(
    page.getByText(
      "We read your documents → you confirm what we read → you fill what documents can't tell us.",
      { exact: true },
    ),
  ).toBeVisible();
  await Promise.all([
    apiResponse(page, "/api/case-files/current", "PATCH"),
    page.getByRole("button", { name: "Choose documents" }).click(),
  ]);
  await page.locator('input[name="case-documents"]').setInputFiles(arjunDocumentPaths);
  await waitForFiveDocuments(page, extractionTimeoutMs);
  await Promise.all([
    apiResponse(page, "/api/case-files/current", "PATCH"),
    page
      .getByRole("region", { name: "Add what is ready today." })
      .getByRole("button", { name: "Confirm extracted details" })
      .click(),
  ]);
  await expect(
    page.getByRole("heading", { name: "Confirm what we read from each page." }),
  ).toBeVisible();
  await expect(page.getByText("Review differences", { exact: true })).toHaveCount(0);
  await assertEveryExtractedReceipt(page);
  await Promise.all([
    apiResponse(page, "/api/case-files/current", "PATCH"),
    page
      .locator('section[aria-labelledby="intake-review-title"]')
      .getByRole("button", { name: "Complete your profile" })
      .click(),
  ]);
  await assertFieldSpecificationsAndSaveCleanLoan(page);
  await expect(
    page.getByRole("heading", { name: "Read it like an officer would." }),
  ).toBeVisible();
  await expect(page.getByText("Review differences", { exact: true })).toHaveCount(0);
  const cleanReview = await page.evaluate(async (authorization) => {
    const response = await fetch("/api/case-files/current/review", {
      cache: "no-store",
      headers: { Authorization: authorization },
    });
    if (!response.ok) throw new Error("M3.5 clean review fetch failed");
    return response.json() as Promise<{ conflicts: unknown[] }>;
  }, bearer);
  expect(cleanReview.conflicts).toEqual([]);
  const finalized = apiResponse(
    page,
    "/api/case-files/current/finalize",
    "POST",
  );
  await page.getByRole("button", { name: "Start your first interview" }).click();
  expect((await finalized).ok()).toBe(true);
  await page.waitForURL((url) => url.pathname === "/app/pre-interview", {
    waitUntil: "domcontentloaded",
  });
}

async function completeMicCheck(page: Page): Promise<void> {
  const microphoneTab = page
    .getByRole("tablist", { name: "Pre-interview setup sections" })
    .getByRole("tab")
    .filter({ hasText: "Microphone" });
  await microphoneTab.click();
  await expect(microphoneTab).toHaveAttribute("aria-selected", "true");
  await page.getByRole("button", { name: "Run mic check" }).click();
  const echo = page.getByRole("button", { name: "Play echo to finish" });
  await expect(echo).toBeVisible({ timeout: 20_000 });
  await echo.click();
  await expect(page.getByText("Mic ready", { exact: true })).toBeVisible({
    timeout: 20_000,
  });
}

async function runInterview(
  page: Page,
  options: Readonly<{
    bearer: string;
    identity: M3Identity;
    personaDisplayName: "Neutral" | "Strict";
    personaId: "neutral" | "strict";
  }>,
): Promise<Readonly<{ report: CloseoutReport; reservation: M3Reservation }>> {
  await page.goto(targetUrl(baseUrl!, "/app/pre-interview"), {
    waitUntil: "domcontentloaded",
  });
  const persona = page.locator("label").filter({
    has: page.getByRole("heading", { name: options.personaDisplayName }),
  });
  await persona.click();
  await expect(persona.getByRole("radio")).toBeChecked();
  await completeMicCheck(page);
  const planResponse = apiResponse(
    page,
    "/api/interview-plans",
    "POST",
    120_000,
  );
  await page.getByRole("button", { name: "Enter the interview" }).click();
  const response = await planResponse;
  expect(response.status()).toBe(201);
  expect(response.request().postDataJSON()).toMatchObject({
    persona_id: options.personaId,
    realism_level: "standard",
    session_kind: "interview",
  });
  const reservation = (await response.json()) as M3Reservation;
  expect((await response.request().allHeaders()).authorization).toBe(
    options.bearer,
  );
  await recordCloseoutState("record-reservation", {
    uid: options.identity.firebase_uid,
    plan_id: reservation.plan_id,
    session_id: reservation.session_id,
    persona_id: options.personaId,
  });
  await runVoiceAgainstReservation({
    bearer: options.bearer,
    reservation,
  });
  await page.goto(
    targetUrl(
      baseUrl!,
      `/interview/processing?session=${encodeURIComponent(reservation.session_id)}`,
    ),
    { waitUntil: "domcontentloaded" },
  );
  await page.waitForURL(
    (url) => url.pathname === `/reports/${reservation.session_id}`,
    { timeout: 90_000, waitUntil: "domcontentloaded" },
  );
  const report = await page.evaluate(
    async ({ authorization, sessionId }) => {
      const response = await fetch(`/api/reports/${encodeURIComponent(sessionId)}`, {
        cache: "no-store",
        headers: { Authorization: authorization },
      });
      if (!response.ok) throw new Error("M3.5 closeout report fetch failed");
      return response.json() as Promise<CloseoutReport>;
    },
    { authorization: options.bearer, sessionId: reservation.session_id },
  );
  expect(report.schema_version).toBe("report.v1");
  expect(report.session_id).toBe(reservation.session_id);
  expect(report.transcript.some((turn) => turn.role === "officer")).toBe(true);
  expect(report.transcript.some((turn) => turn.role === "user")).toBe(true);
  await expect(
    page.getByRole("heading", {
      name: /Simulated outcome: (?:Approved|Refused under 214\(b\))/,
    }),
  ).toBeVisible();
  const viewFile = page.getByRole("button", { name: "View your file" });
  await expect(viewFile).toBeVisible({ timeout: 10_000 });
  await viewFile.click();
  await expect(
    page.getByRole("heading", {
      name: "Every judgment stays attached to what you said.",
    }),
  ).toBeVisible();
  await decodeFindingAudio(page, report, options.bearer);
  return { report, reservation };
}

test.describe("M3.5 fresh-account two-session closeout", () => {
  test.skip(
    baseUrl === null || !websocketUrl || !statePath,
    "Run through the guarded M3.5 closeout wrapper.",
  );

  test("new account reaches two diverse canonical reports and history", async ({
    page,
  }) => {
    test.setTimeout(35 * 60_000);
    await page.routeWebSocket(/\/ws\/browser\//, async (websocket) => {
      await websocket.close({
        code: 1000,
        reason: "M3.5 acceptance uses the external voice harness",
      });
    });
    delete process.env.VISAVOICE_M35_EMAIL;
    delete process.env.VISAVOICE_M35_EMAIL_PASSWORD;
    delete process.env.VISAVOICE_M35_EMAIL_AUTH_REQUIRED;

    const { bearer, identity } = await signUpFreshAccount(page);
    await completeFreshIntake(page, bearer);
    const strict = await runInterview(page, {
      bearer,
      identity,
      personaDisplayName: "Strict",
      personaId: "strict",
    });
    const neutral = await runInterview(page, {
      bearer,
      identity,
      personaDisplayName: "Neutral",
      personaId: "neutral",
    });
    expect(strict.reservation.session_id).not.toBe(
      neutral.reservation.session_id,
    );
    expect(strict.reservation.plan_id).not.toBe(neutral.reservation.plan_id);

    const historyResponse = apiResponse(
      page,
      "/api/interview-sessions",
      "GET",
      120_000,
    );
    await page.goto(targetUrl(baseUrl!, "/app/history"), {
      waitUntil: "domcontentloaded",
    });
    const history = (await (await historyResponse).json()) as HistoryPayload;
    const sessionIds = new Set([
      strict.reservation.session_id,
      neutral.reservation.session_id,
    ]);
    const closeoutItems = history.items.filter((item) =>
      sessionIds.has(item.session_id),
    );
    expect(closeoutItems).toHaveLength(2);
    expect(new Set(closeoutItems.map((item) => item.persona))).toEqual(
      new Set(["Strict", "Neutral"]),
    );
    for (const item of closeoutItems) {
      expect(item.session_status).toBe("completed");
      expect(item.report_status).toBe("ready");
      expect(item.verdict).not.toBeNull();
      expect(item.report_path).toBe(`/reports/${item.session_id}`);
      expect(item.replay_path).toBe(`/reports/${item.session_id}#transcript`);
      await expect(
        page.locator(`a[href="/reports/${item.session_id}"]`),
      ).toBeVisible();
      await expect(
        page.locator(`a[href="/reports/${item.session_id}#transcript"]`),
      ).toBeVisible();
    }
    await recordCloseoutState("record-closeout", {
      uid: identity.firebase_uid,
      history_session_ids: closeoutItems.map((item) => item.session_id),
    });
  });
});
