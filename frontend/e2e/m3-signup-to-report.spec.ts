import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import {
  advanceGapFlowToStory,
  arjunDocumentPaths,
  decodeFindingAudio,
  exactFreshFixture,
  manifestUids,
  type M3Identity,
  type M3Report,
  type M3Reservation,
  normalizedBaseUrl,
  recordFixtureState,
  runVoiceAgainstReservation,
  targetUrl,
  waitForFiveDocuments,
} from "./m3-acceptance-helpers";
import {
  installPhoneAuthTestTokenMarker,
  phoneAuthTestMarkerInstall,
} from "../lib/phone-auth-test-marker";

const rawBaseUrl = process.env.VISAVOICE_M3_BASE_URL?.trim() ?? "";
const baseUrl = rawBaseUrl ? normalizedBaseUrl(rawBaseUrl) : null;
const phoneAuthTestToken =
  process.env.VISAVOICE_M3_PHONE_TEST_TOKEN?.trim() ?? "";
delete process.env.VISAVOICE_M3_PHONE_TEST_TOKEN;
const email = process.env.VISAVOICE_M3_EMAIL?.trim() ?? "";
const emailPassword = process.env.VISAVOICE_M3_EMAIL_PASSWORD ?? "";
const emailAuthRequired = process.env.VISAVOICE_M3_EMAIL_AUTH_REQUIRED === "1";
if (Boolean(email) !== Boolean(emailPassword)) {
  throw new Error("M3 email acceptance credentials are incomplete.");
}
if (emailAuthRequired && (!email || !emailPassword)) {
  throw new Error("M3 email acceptance credentials did not reach the test worker.");
}
const extractionTimeoutMs = Number(
  process.env.VISAVOICE_M3_EXTRACTION_TIMEOUT_MS ?? 12 * 60_000,
);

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

test.describe("M3 literal signup acceptance", () => {
  test.skip(
    baseUrl === null || !process.env.VISAVOICE_M3_STATE_FILE || !process.env.VISAVOICE_M3_WS_URL,
    "Run through the guarded M3 wrapper with base URL, WS URL, and prepared state.",
  );

  test("Fresh signup reaches a fully playable report and history in budget", async ({
    page,
  }) => {
    test.setTimeout(20 * 60_000);
    // Playwright may load this module before it forks the test worker. Keep the
    // values available until the worker starts, then remove them before any
    // page code runs. The browser process also receives an explicit allowlist
    // from playwright.config.ts, so these values never enter Chrome's env.
    delete process.env.VISAVOICE_M3_EMAIL;
    delete process.env.VISAVOICE_M3_EMAIL_PASSWORD;
    delete process.env.VISAVOICE_M3_EMAIL_AUTH_REQUIRED;
    const runStarted = performance.now();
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
      const otpAttemptLimit = phoneAuthTestToken ? 1 : 3;
      for (
        let attempt = 0;
        attempt < otpAttemptLimit && !codeReady;
        attempt += 1
      ) {
        await page.goto(targetUrl(baseUrl!, "/login"), { waitUntil: "networkidle" });
        if (phoneAuthTestToken) {
          const markerInstalled = await page.evaluate(
            installPhoneAuthTestTokenMarker,
            phoneAuthTestMarkerInstall(phoneAuthTestToken),
          );
          expect(markerInstalled).toBe(true);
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
    await page.goto(targetUrl(baseUrl!, "/admin"), { waitUntil: "domcontentloaded" });
    const identityResult = await identityResponse;
    expect(identityResult.status()).toBe(200);
    const identity = (await identityResult.json()) as M3Identity;
    expect(identity.firebase_uid).not.toBe(fresh.firebase_uid);
    expect(manifestUids().has(identity.firebase_uid)).toBe(false);
    const bearer = (await identityResult.request().allHeaders()).authorization;
    expect(bearer).toMatch(/^Bearer \S+$/);
    await recordFixtureState("record-identity", {
      uid: identity.firebase_uid,
      user_id: identity.user_id,
      org_id: identity.org_id,
    });

    await page.goto(targetUrl(baseUrl!, "/app"), { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "Assemble your case file" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Start case intake" })).toBeVisible();
    await expect(page.getByText("Case file ready", { exact: true })).toHaveCount(0);
    await page.getByRole("link", { name: "Start case intake" }).click();

    await expect(
      page.getByRole("heading", { name: "Start with the documents you already have." }),
    ).toBeVisible();
    await Promise.all([
      apiResponse(page, "/api/case-files/current", "PATCH"),
      page.getByRole("button", { name: "Choose documents" }).click(),
    ]);
    await expect(page.getByRole("heading", { name: "Add what is ready today." })).toBeVisible();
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
    for (const documentPath of arjunDocumentPaths) {
      const filename = path.basename(documentPath);
      const document = page
        .getByRole("tablist", { name: "Uploaded documents" })
        .getByRole("tab")
        .filter({ hasText: filename });
      await document.click();
      await expect(page.getByText(/^[1-9]\d* fields$/, { exact: true })).toBeVisible();
      await expect(page.locator('input[id^="review-"]').first()).not.toHaveValue("");
    }
    await Promise.all([
      apiResponse(page, "/api/case-files/current", "PATCH"),
      page
        .locator('section[aria-labelledby="intake-review-title"]')
        .getByRole("button", { name: "Complete your profile" })
        .click(),
    ]);
    await advanceGapFlowToStory(page);
    await expect(page.getByRole("heading", { name: "Read it like an officer would." })).toBeVisible();

    const finalized = apiResponse(page, "/api/case-files/current/finalize", "POST");
    await page.getByRole("button", { name: "Start your first interview" }).click();
    expect((await finalized).ok()).toBe(true);
    await page.waitForURL((url) => url.pathname === "/app/pre-interview", {
      waitUntil: "domcontentloaded",
    });
    await page.locator("label").filter({ hasText: "Strict" }).first().click();
    await expect(page.getByRole("radio", { name: "Standard", exact: true })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await page.getByRole("button", { name: "Run mic check" }).click();
    const echo = page.getByRole("button", { name: "Play echo to finish" });
    await expect(echo).toBeVisible({ timeout: 20_000 });
    await echo.click();
    await expect(page.getByText("Mic ready", { exact: true })).toBeVisible({ timeout: 20_000 });

    const planResponse = apiResponse(page, "/api/interview-plans", "POST", 120_000);
    await page.getByRole("button", { name: "Enter the interview" }).click();
    const planResult = await planResponse;
    expect(planResult.status()).toBe(201);
    const reservation = (await planResult.json()) as M3Reservation;
    expect(reservation.status).toBe("ready");
    const planBearer = (await planResult.request().allHeaders()).authorization;
    expect(planBearer).toBe(bearer);
    await recordFixtureState("record-reservation", {
      uid: identity.firebase_uid,
      plan_id: reservation.plan_id,
      session_id: reservation.session_id,
    });

    await runVoiceAgainstReservation({ bearer, reservation });
    const voiceCompleted = performance.now();
    await page.goto(
      targetUrl(
        baseUrl!,
        `/interview/processing?session=${encodeURIComponent(reservation.session_id)}`,
      ),
      { waitUntil: "domcontentloaded" },
    );
    await expect(
      page.getByRole("heading", { name: "The officer is completing your file." }),
    ).toBeVisible();
    await page.waitForURL(
      (url) => url.pathname === `/reports/${reservation.session_id}`,
      { timeout: 179_999, waitUntil: "domcontentloaded" },
    );
    const reportReady = performance.now();
    const reportReadyAfterVoiceMs = Math.round(reportReady - voiceCompleted);
    expect(reportReadyAfterVoiceMs).toBeLessThan(180_000);
    await expect(page.getByText(`SESSION ${reservation.session_id}`, { exact: true })).toBeVisible();

    const report = await page.evaluate(
      async ({ authorization, sessionId }) => {
        const response = await fetch(`/api/reports/${encodeURIComponent(sessionId)}`, {
          cache: "no-store",
          headers: { Authorization: authorization },
        });
        if (!response.ok) throw new Error("report fetch failed");
        return response.json() as Promise<M3Report>;
      },
      { authorization: bearer, sessionId: reservation.session_id },
    );
    expect(report.session_id).toBe(reservation.session_id);
    const findingCount = report.dimensions.reduce(
      (count, dimension) => count + dimension.findings.length,
      0,
    );
    const uniqueAudioCount = await decodeFindingAudio(page, report, bearer);
    await page.goto(targetUrl(baseUrl!, "/app/history"), {
      waitUntil: "domcontentloaded",
    });
    await expect(
      page.getByRole("heading", { name: "Interview history" }),
    ).toBeVisible();
    await expect(
      page.locator(`a[href="/reports/${reservation.session_id}"]`),
    ).toBeVisible();
    await expect(
      page.locator(
        `a[href="/reports/${reservation.session_id}#transcript"]`,
      ),
    ).toBeVisible();
    const totalMonotonicMs = Math.round(performance.now() - runStarted);
    expect(totalMonotonicMs).toBeLessThan(20 * 60_000);
    await recordFixtureState("record-completion", {
      uid: identity.firebase_uid,
      total_monotonic_ms: totalMonotonicMs,
      report_ready_after_voice_ms: reportReadyAfterVoiceMs,
      finding_count: findingCount,
      unique_audio_count: uniqueAudioCount,
      judge_provider: report.judge_meta.provider,
      judge_model: report.judge_meta.model,
      judge_attempts: report.judge_meta.attempts,
      judge_latency_ms: report.judge_meta.latency_ms,
      judge_cost_microusd: report.judge_meta.cost_microusd,
    });
  });
});
