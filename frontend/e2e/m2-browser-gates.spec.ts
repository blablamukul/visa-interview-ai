import fs from "node:fs";
import path from "node:path";

import { expect, test, type Browser, type Page } from "@playwright/test";

type ProfileKey = "arjun" | "fresh" | "priya" | "rohit";
type SeededAccountKey = ProfileKey | "superadmin";

type FixtureAccount = Readonly<{
  email: string;
  firebase_uid: string;
  kind: "fresh" | "profile" | "superadmin";
  organization_id: string;
  profile_slug?: string;
  role: "member" | "superadmin";
  user_id: string;
}>;

type FixtureManifest = Readonly<{
  authentication_fixtures: Readonly<{
    accounts: FixtureAccount[];
  }>;
}>;

type AccountCredential = Readonly<{
  email: string;
  password: string;
}>;

type AuthenticatedUser = Readonly<{
  display_name: string | null;
  email: string | null;
  email_verified: boolean;
  firebase_uid: string;
  org_id: string;
  role: string;
  user_id: string;
}>;

type InterviewPlanResponse = Readonly<{
  plan_id: string;
  session_id: string;
  status: "pending" | "ready";
}>;

const repositoryRoot = path.resolve(__dirname, "../..");
const fixtureManifest = JSON.parse(
  fs.readFileSync(
    path.join(repositoryRoot, "assets", "mock-profiles", "manifest.json"),
    "utf8",
  ),
) as FixtureManifest;
const arjunDocumentDirectory = path.join(
  repositoryRoot,
  "assets",
  "mock-profiles",
  "arjun-mehta",
);
const arjunDocumentPaths = fs
  .readdirSync(arjunDocumentDirectory)
  .filter((filename) => filename.endsWith(".pdf"))
  .sort()
  .map((filename) => path.join(arjunDocumentDirectory, filename));

const desktopViewport = { height: 900, width: 1440 } as const;
const mobileViewport = { height: 812, width: 375 } as const;
const rawBaseUrl = process.env.VISAVOICE_M2_BASE_URL?.trim() ?? "";
const baseUrl = rawBaseUrl ? normalizedBaseUrl(rawBaseUrl) : null;
const extractionTimeoutMs = positiveMilliseconds(
  "VISAVOICE_M2_EXTRACTION_TIMEOUT_MS",
  12 * 60_000,
);
const plannerTimeoutMs = positiveMilliseconds(
  "VISAVOICE_M2_PLANNER_TIMEOUT_MS",
  3 * 60_000,
);

const fixtureKeys: Record<SeededAccountKey, string> = {
  arjun: "arjun-mehta",
  fresh: "fresh",
  priya: "priya-nair",
  rohit: "rohit-sharma",
  superadmin: "superadmin",
};

const credentialEnvironment: Record<
  SeededAccountKey,
  Readonly<{ email: string; password: string }>
> = {
  arjun: {
    email: "VISAVOICE_M2_ARJUN_EMAIL",
    password: "VISAVOICE_M2_ARJUN_PASSWORD",
  },
  fresh: {
    email: "VISAVOICE_M2_FRESH_EMAIL",
    password: "VISAVOICE_M2_FRESH_PASSWORD",
  },
  priya: {
    email: "VISAVOICE_M2_PRIYA_EMAIL",
    password: "VISAVOICE_M2_PRIYA_PASSWORD",
  },
  rohit: {
    email: "VISAVOICE_M2_ROHIT_EMAIL",
    password: "VISAVOICE_M2_ROHIT_PASSWORD",
  },
  superadmin: {
    email: "VISAVOICE_M2_SUPERADMIN_EMAIL",
    password: "VISAVOICE_M2_SUPERADMIN_PASSWORD",
  },
};

test.use({
  screenshot: "off",
  trace: "off",
  video: "off",
});

function normalizedBaseUrl(rawUrl: string): string {
  const url = new URL(rawUrl);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("VISAVOICE_M2_BASE_URL must use http or https.");
  }
  url.hash = "";
  url.search = "";
  url.pathname = url.pathname.replace(/\/+$/, "") || "/";
  return url.toString().replace(/\/$/, "");
}

function positiveMilliseconds(name: string, fallback: number): number {
  const raw = process.env[name]?.trim();
  if (!raw) return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) {
    throw new Error(`${name} must be a positive number of milliseconds.`);
  }
  return value;
}

function targetUrl(pathname: string): string {
  if (!baseUrl) {
    throw new Error("VISAVOICE_M2_BASE_URL is required for the M2 browser gate.");
  }
  return new URL(pathname, `${baseUrl}/`).toString();
}

function fixtureAccount(key: SeededAccountKey): FixtureAccount {
  const fixtureKey = fixtureKeys[key];
  const account = fixtureManifest.authentication_fixtures.accounts.find(
    (candidate) =>
      candidate.profile_slug === fixtureKey || candidate.kind === fixtureKey,
  );
  if (!account) {
    throw new Error(`Fixture manifest is missing the ${key} account.`);
  }
  return account;
}

function accountCredential(key: SeededAccountKey): AccountCredential | null {
  const names = credentialEnvironment[key];
  const email = process.env[names.email]?.trim();
  const password = process.env[names.password];
  if (!email || !password) return null;
  return { email, password };
}

function credentialSkipReason(key: SeededAccountKey): string {
  const names = credentialEnvironment[key];
  return `Set ${names.email} and ${names.password} to run this credential-gated test.`;
}

function isApiResponse(responseUrl: string, pathname: string): boolean {
  const url = new URL(responseUrl);
  return url.pathname === pathname;
}

async function signInWithEmail(
  page: Page,
  fixture: FixtureAccount,
  credential: AccountCredential,
): Promise<void> {
  expect(credential.email).toBe(fixture.email);
  const loginUrl = new URL(targetUrl("/login"));
  loginUrl.searchParams.set("next", "/app");

  await page.goto(loginUrl.toString(), { waitUntil: "domcontentloaded" });
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByText("Use a test account", { exact: true }).click();
  await page.getByLabel("Email", { exact: true }).fill(credential.email);
  await page.getByLabel("Password", { exact: true }).fill(credential.password);

  await Promise.all([
    page.waitForURL(
      (url) =>
        url.origin === new URL(targetUrl("/")).origin &&
        url.pathname === "/app",
      { waitUntil: "domcontentloaded" },
    ),
    page
      .getByRole("button", { name: "Sign in to test account" })
      .click(),
  ]);
  expect(new URL(page.url()).searchParams.has("token")).toBe(false);
}

async function probeAuthenticatedIdentity(
  page: Page,
  fixture: FixtureAccount,
): Promise<AuthenticatedUser> {
  const responsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/auth/me" &&
      response.request().method() === "GET" &&
      response.ok(),
  );
  await page.goto(targetUrl("/admin"), { waitUntil: "domcontentloaded" });
  const response = await responsePromise;
  expect(response.status()).toBe(200);
  const identity = (await response.json()) as AuthenticatedUser;

  expect(identity).toMatchObject({
    email: fixture.email,
    email_verified: true,
    firebase_uid: fixture.firebase_uid,
    org_id: fixture.organization_id,
    role: fixture.role,
    user_id: fixture.user_id,
  });

  if (fixture.role === "superadmin") {
    await expect(
      page.getByRole("heading", { name: "Admin shell" }),
    ).toBeVisible();
    await expect(page.getByText("Superadmin", { exact: true })).toBeVisible();
  } else {
    await expect(
      page.getByRole("heading", { name: "This area is restricted" }),
    ).toBeVisible();
    await expect(
      page.getByRole("link", { name: "Return to dashboard" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Admin shell" }),
    ).toHaveCount(0);
  }

  return identity;
}

async function assertSeededDashboard(page: Page): Promise<void> {
  await page.goto(targetUrl("/app"), { waitUntil: "domcontentloaded" });
  await expect(page.getByText("Case file ready", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Your first officer is waiting." }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Prepare interview" }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Update case file" }),
  ).toBeVisible();
}

async function assertFreshDashboard(page: Page): Promise<void> {
  await page.goto(targetUrl("/app"), { waitUntil: "domcontentloaded" });
  await expect(
    page.getByRole("heading", { name: "Assemble your case file" }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Start case intake" }),
  ).toBeVisible();
}

async function assertNoPageOverflow(page: Page): Promise<void> {
  await expect
    .poll(() =>
      page.evaluate(() => {
        const root = document.documentElement;
        return root.scrollWidth <= root.clientWidth + 1;
      }),
    )
    .toBe(true);
}

async function expectMobileIntakeStage(
  page: Page,
  stage: number,
  heading: string,
): Promise<void> {
  await page.setViewportSize(mobileViewport);
  const stageLabels = [
    "Upload & extract",
    "Confirm extracted details",
    "Complete your profile",
  ] as const;
  const currentStage = page
    .locator('aside[aria-label="Case intake progress"]')
    .getByRole("button", {
      name: `${stageLabels[stage - 1]}, current stage`,
    });
  await expect(currentStage).toHaveAttribute("aria-current", "step");
  await expect(page.getByRole("heading", { name: heading })).toBeVisible();
  await assertNoPageOverflow(page);
}

function waitForCasePatch(page: Page) {
  return page.waitForResponse(
    (response) =>
      isApiResponse(response.url(), "/api/case-files/current") &&
      response.request().method() === "PATCH" &&
      response.ok(),
  );
}

async function injectGenuineLoanConflict(
  page: Page,
  authorization: string,
): Promise<void> {
  const result = await page.evaluate(
    async ({ bearer }) => {
      const headers = {
        Authorization: bearer,
        "Content-Type": "application/json",
      };
      const reviewResponse = await fetch("/api/case-files/current/review", {
        cache: "no-store",
        headers,
      });
      if (!reviewResponse.ok) {
        throw new Error(`review setup failed: ${reviewResponse.status}`);
      }
      const review = (await reviewResponse.json()) as {
        case_file: { version: number };
        claims: Array<{
          currency?: string | null;
          entity_key?: string | null;
          field_key: string;
          provenance?: string | null;
        }>;
      };
      const extractedLoan = review.claims.find(
        (claim) =>
          claim.field_key === "finances.education_loan" &&
          claim.provenance?.startsWith("extracted:"),
      );
      if (!extractedLoan) throw new Error("loan extraction claim is missing");
      const patchResponse = await fetch("/api/case-files/current", {
        body: JSON.stringify({
          base_version: review.case_file.version,
          updates: [
            {
              currency: extractedLoan.currency ?? "INR",
              entity_key: extractedLoan.entity_key ?? null,
              field_key: "finances.education_loan",
              source_context: "gap_fill",
              value: "4000000",
            },
          ],
        }),
        headers,
        method: "PATCH",
      });
      return { ok: patchResponse.ok, status: patchResponse.status };
    },
    { bearer: authorization },
  );
  expect(result).toEqual({ ok: true, status: 200 });
}

async function reloadAtHeading(page: Page, heading: string): Promise<void> {
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.getByRole("heading", { name: heading })).toBeVisible();
}

async function waitForUploadedDocuments(page: Page): Promise<void> {
  await expect(page.getByText("5 added", { exact: true })).toBeVisible();
  for (const documentPath of arjunDocumentPaths) {
    const filename = path.basename(documentPath);
    const row = page.getByRole("listitem").filter({
      has: page.getByText(filename, { exact: true }),
    });
    await expect(row).toHaveCount(1);
    await expect(
      row.getByText(/^(done|done · review required)$/),
    ).toBeVisible({ timeout: extractionTimeoutMs });
  }
  await expect(
    page.getByRole("listitem").getByText(
      /^(?:uploading · \d+%|uploaded · waiting to read|reading(?: document| · \d+ pages?))$/,
    ),
  ).toHaveCount(0);
  await expect(page.getByText("failed", { exact: true })).toHaveCount(0);
}

async function assertSourceLinkedReviewAndDocumentActions(
  page: Page,
): Promise<void> {
  const review = page.locator(
    'section[aria-labelledby="intake-review-title"]',
  );
  const documentTabs = review.getByRole("tablist", {
    name: "Uploaded documents",
  });

  for (const documentPath of arjunDocumentPaths) {
    const filename = path.basename(documentPath);
    const documentTab = documentTabs
      .getByRole("tab")
      .filter({ hasText: filename });
    await expect(documentTab).toHaveCount(1);
    await documentTab.click();
    await expect(documentTab).toHaveAttribute("aria-selected", "true");
    const thumbnail = review.getByTitle(`${filename} thumbnail`);
    await expect(thumbnail).toBeVisible();
    const thumbnailSrc = await thumbnail.getAttribute("src");
    expect(thumbnailSrc).toContain("#toolbar=0");
    const selectedDocumentUrl = new URL(thumbnailSrc!);

    const fieldCountLabel = review.getByText(/^\d+ fields$/, { exact: true });
    await expect(fieldCountLabel).toBeVisible();
    const fieldCount = Number.parseInt(
      (await fieldCountLabel.innerText()).split(" ", 1)[0] ?? "0",
      10,
    );
    expect(
      fieldCount,
      `${filename} should retain its own extracted fields`,
    ).toBeGreaterThan(0);

    const fieldInputs = review.locator('input[id^="review-"]');
    await expect(fieldInputs).toHaveCount(fieldCount);
    expect(
      await fieldInputs.evaluateAll((inputs) =>
        inputs.every(
          (input) =>
            input instanceof HTMLInputElement && input.value.trim().length > 0,
        ),
      ),
      `${filename} should show non-empty values from that source`,
    ).toBe(true);

    for (let fieldIndex = 0; fieldIndex < fieldCount; fieldIndex += 1) {
      const fieldRow = fieldInputs.nth(fieldIndex).locator("xpath=..");
      const receipt = fieldRow.locator("details > summary");
      await expect(receipt).toHaveCount(1);
      const receiptText = (await receipt.innerText()).trim();
      expect(receiptText).toContain(path.parse(filename).name);
      expect(receiptText).toMatch(/ · p\.\d+$/);
    }

    const firstReceipt = fieldInputs.first().locator("xpath=..").locator("details");
    if (!(await firstReceipt.evaluate((element) => (element as HTMLDetailsElement).open))) {
      await firstReceipt.locator("summary").press("Enter");
    }
    await expect(firstReceipt).toHaveJSProperty("open", true);
    const quote = firstReceipt.locator("blockquote");
    await expect(quote).toBeVisible();
    expect((await quote.innerText()).trim().length).toBeGreaterThan(2);

    const openPage = firstReceipt.getByRole("button", { name: /^Open page \d+$/ });
    const openPageLabel = await openPage.innerText();
    const citedPage = Number.parseInt(openPageLabel.replace(/\D+/g, ""), 10);
    expect(citedPage).toBeGreaterThan(0);
    await openPage.click();

    const preview = page.getByRole("dialog", { name: "Document preview" });
    await expect(preview).toBeVisible();
    const previewFrame = preview.getByTitle(`Uploaded document, page ${citedPage}`);
    await expect(previewFrame).toBeVisible();
    const previewSrc = await previewFrame.getAttribute("src");
    expect(previewSrc).not.toBeNull();
    const previewUrl = new URL(previewSrc!);
    expect({ origin: previewUrl.origin, pathname: previewUrl.pathname }).toEqual({
      origin: selectedDocumentUrl.origin,
      pathname: selectedDocumentUrl.pathname,
    });
    expect(previewUrl.hash).toBe(`#page=${citedPage}&view=FitH`);
    await preview
      .getByRole("button", { name: "Close document preview" })
      .click();
    await expect(preview).toHaveCount(0);
  }

  const firstFilename = path.basename(arjunDocumentPaths[0]);
  const firstDocument = documentTabs
    .getByRole("tab")
    .filter({ hasText: firstFilename });
  await firstDocument.click();
  await expect(
    review.getByRole("button", { name: "Extract again" }),
  ).toBeEnabled();

  const remove = review.getByRole("button", {
    name: "Remove from case",
    exact: true,
  });
  await expect(remove).toBeEnabled();
  await remove.click();
  const confirmation = review.getByLabel(
    `Confirm removal of ${firstFilename}`,
  );
  await expect(confirmation).toBeVisible();
  await expect(
    confirmation.getByText(
      /original remains retained\./i,
    ),
  ).toBeVisible();
  await expect(
    confirmation.getByRole("button", {
      name: "Remove from case",
      exact: true,
    }),
  ).toBeVisible();
  await confirmation.getByRole("button", { name: "Cancel" }).click();
  await expect(confirmation).toHaveCount(0);
}

async function exerciseReviewStep(page: Page): Promise<void> {
  const firstFilename = path.basename(arjunDocumentPaths[0]);
  const documentTabs = page.getByRole("tablist", {
    name: "Uploaded documents",
  });
  const firstDocument = documentTabs
    .getByRole("tab")
    .filter({ hasText: firstFilename });
  await firstDocument.click();

  const firstFieldLabel = page.locator('label[for^="review-"]').first();
  await expect(firstFieldLabel).toBeVisible();
  const label = (await firstFieldLabel.innerText()).trim();
  const field = page.getByLabel(label, { exact: true }).first();
  const originalValue = await field.inputValue();
  expect(originalValue.trim().length).toBeGreaterThan(0);
  const changedValue = `${originalValue.trim()} — browser review verified`;
  expect(changedValue).not.toBe(originalValue);
  await field.fill(changedValue);
  await expect(
    field.locator("xpath=..").getByText(/You (?:entered|confirmed or edited) this/),
  ).toBeVisible();

  const saveResponse = waitForCasePatch(page);
  await page.getByRole("button", { name: /^Save 1 edit$/ }).click();
  await saveResponse;

  await reloadAtHeading(page, "Confirm what we read from each page.");
  await firstDocument.click();
  const persistedField = page.getByLabel(label, { exact: true }).first();
  await expect(persistedField).toHaveValue(changedValue);
  await expect(
    persistedField
      .locator("xpath=..")
      .getByText(/You (?:entered|confirmed or edited) this/),
  ).toBeVisible();

  await persistedField.fill(originalValue);
  const restoreResponse = waitForCasePatch(page);
  await page.getByRole("button", { name: /^Save 1 edit$/ }).click();
  await restoreResponse;

  const finalDocument = documentTabs
    .getByRole("tab")
    .filter({ hasText: path.basename(arjunDocumentPaths.at(-1)!) });
  await finalDocument.scrollIntoViewIfNeeded();
  await expect(finalDocument).toBeVisible();
}

async function advanceToLoanField(page: Page): Promise<void> {
  const profileSections = page.getByRole("tablist", {
    name: "Profile sections",
  });
  const sectionTabs = profileSections.getByRole("tab");
  await expect(sectionTabs).toHaveCount(9);
  for (let index = 0; index < 9; index += 1) {
    await expect(sectionTabs.nth(index)).toContainText(
      /(?:done|\d+\/\d+)/i,
    );
  }
  await profileSections.getByRole("tab", { name: /Funding numbers/ }).click();
  await expect(
    page.getByLabel("Loan sanctioned amount", { exact: true }),
  ).toBeVisible();
}

async function advanceToStory(
  page: Page,
  expectPersistence = false,
): Promise<void> {
  const profileSections = page.getByRole("tablist", {
    name: "Profile sections",
  });
  await profileSections.getByRole("tab", { name: /Travel and vetting/ }).click();
  const reviewProfile = page.getByRole("button", { name: "Review your profile" });
  if (expectPersistence) {
    const patchResponse = waitForCasePatch(page);
    await reviewProfile.click();
    await patchResponse;
  } else {
    await reviewProfile.click();
  }
}

async function completeMicCheck(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Run mic check" }).click();
  const playEcho = page.getByRole("button", { name: "Play echo to finish" });
  await expect(playEcho).toBeVisible({ timeout: 20_000 });
  await playEcho.click();
  await expect(page.getByText("Mic ready", { exact: true })).toBeVisible({
    timeout: 20_000,
  });
}

async function createPlanThroughUi(
  page: Page,
  options: Readonly<{
    personaDisplayName: string;
    personaId: string;
    realismId: "clean" | "full_consulate" | "standard";
    realismLabel: "Clean" | "Full" | "Standard";
  }>,
  startFromCurrentPage = false,
): Promise<InterviewPlanResponse> {
  if (!startFromCurrentPage) {
    await page.goto(targetUrl("/app/pre-interview"), {
      waitUntil: "domcontentloaded",
    });
  } else {
    expect(new URL(page.url()).pathname).toBe("/app/pre-interview");
  }
  await expect(
    page.getByRole("heading", {
      name: "Set the room before you enter it.",
    }),
  ).toBeVisible();
  await expect(
    page.getByText("Preferences saved", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("banner").getByRole("status", {
      name: /^Case file · \d+%$/,
    }),
  ).toBeVisible();
  const personaCard = page.locator("label").filter({
    has: page.getByRole("heading", {
      level: 3,
      name: options.personaDisplayName,
      exact: true,
    }),
  });
  await expect(personaCard).toHaveCount(1);
  await personaCard.click();
  await expect(personaCard.getByRole("radio")).toBeChecked();
  await page
    .getByRole("radio", { name: options.realismLabel, exact: true })
    .click();
  if ((page.viewportSize()?.width ?? desktopViewport.width) <= mobileViewport.width) {
    await expect(
      page.getByRole("radiogroup", { name: "Interview realism level" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Make sure your answer sounds clear." }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Enter the interview" }),
    ).toBeVisible();
    await assertNoPageOverflow(page);
  }
  await completeMicCheck(page);
  await expect(
    page.getByRole("button", { name: "Enter the interview" }),
  ).toBeEnabled();

  const planResponsePromise = page.waitForResponse(
    (response) =>
      isApiResponse(response.url(), "/api/interview-plans") &&
      response.request().method() === "POST",
    { timeout: plannerTimeoutMs },
  );
  await page.getByRole("button", { name: "Enter the interview" }).click();
  const planResponse = await planResponsePromise;
  expect(planResponse.status()).toBe(201);
  const requestBody = planResponse.request().postDataJSON() as Record<
    string,
    unknown
  >;
  expect(requestBody).toMatchObject({
    persona_id: options.personaId,
    realism_level: options.realismId,
    session_kind: "interview",
  });
  const plan = (await planResponse.json()) as InterviewPlanResponse;
  expect(plan).toMatchObject({ status: "ready" });
  expect(plan.plan_id.trim().length).toBeGreaterThan(0);
  expect(plan.session_id.trim().length).toBeGreaterThan(0);
  const authorization = (await planResponse.request().allHeaders())[
    "authorization"
  ];
  expect(authorization?.startsWith("Bearer ")).toBe(true);

  await page.waitForURL(
    (url) =>
      url.pathname === "/interview" &&
      url.searchParams.get("plan") === plan.plan_id &&
      url.searchParams.get("session") === plan.session_id &&
      url.searchParams.get("realism") === options.realismId,
    { timeout: plannerTimeoutMs, waitUntil: "domcontentloaded" },
  );
  const interviewUrl = new URL(page.url());
  expect(interviewUrl.searchParams.has("token")).toBe(false);

  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(
    page.getByRole("button", { name: "Start interview" }),
  ).toBeVisible();
  const resumedUrl = new URL(page.url());
  expect(resumedUrl.searchParams.get("plan")).toBe(plan.plan_id);
  expect(resumedUrl.searchParams.get("session")).toBe(plan.session_id);
  expect(resumedUrl.searchParams.get("realism")).toBe(options.realismId);
  expect(resumedUrl.searchParams.has("token")).toBe(false);

  const persistedPlanResponse = await page.evaluate(
    async ({ bearer, planPath }) => {
      const response = await fetch(planPath, {
        cache: "no-store",
        headers: {
          Accept: "application/json",
          Authorization: bearer,
        },
      });
      return {
        body: (await response.json()) as InterviewPlanResponse,
        status: response.status,
      };
    },
    {
      bearer: authorization!,
      planPath: `/api/interview-plans/${encodeURIComponent(plan.plan_id)}`,
    },
  );
  expect(persistedPlanResponse.status).toBe(200);
  expect(persistedPlanResponse.body).toEqual(plan);
  return plan;
}

async function googleContext(browser: Browser, storageStatePath: string) {
  return browser.newContext({
    storageState: storageStatePath,
    viewport: desktopViewport,
  });
}

test.describe("M2 authenticated browser gates", () => {
  test.skip(
    baseUrl === null,
    "Set VISAVOICE_M2_BASE_URL to the local or deployed frontend origin.",
  );

  test("shared shell supports desktop and mobile navigation, ready-case editing, profile, and logout", async ({
    page,
  }) => {
    const credential = accountCredential("arjun");
    test.skip(!credential, credentialSkipReason("arjun"));
    const fixture = fixtureAccount("arjun");

    await page.setViewportSize(desktopViewport);
    await signInWithEmail(page, fixture, credential!);
    await assertSeededDashboard(page);

    const primaryNavigation = page.getByRole("navigation", {
      name: "Primary navigation",
    });
    const homeLink = primaryNavigation.getByRole("link", {
      name: "Home",
      exact: true,
    });
    const caseFileLink = primaryNavigation.getByRole("link", {
      name: "Case file",
      exact: true,
    });
    const startInterviewLink = primaryNavigation.getByRole("link", {
      name: "Start interview",
      exact: true,
    });
    await expect(homeLink).toHaveAttribute("aria-current", "page");
    await expect(caseFileLink).toBeVisible();
    await expect(startInterviewLink).toBeVisible();

    const profileButton = page.getByRole("button", {
      name: /Open profile for/,
    });
    await profileButton.click();
    const desktopProfile = page.getByRole("dialog", { name: "Profile" });
    await expect(desktopProfile).toBeVisible();
    await expect(
      desktopProfile.getByText("Signed in as", { exact: true }),
    ).toBeVisible();
    await expect(
      desktopProfile.getByRole("button", { name: "Log out" }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(desktopProfile).toHaveCount(0);
    await expect(profileButton).toBeFocused();

    await caseFileLink.click();
    await page.waitForURL((url) => url.pathname === "/app/intake", {
      waitUntil: "domcontentloaded",
    });
    await expect(
      page.getByRole("heading", { name: "Read it like an officer would." }),
    ).toBeVisible();
    await expect(caseFileLink).toHaveAttribute("aria-current", "page");

    await page
      .getByRole("button", { name: "Update case file", exact: true })
      .click();
    await page.setViewportSize(mobileViewport);
    await expect(page.getByText("Stage 3 of 3", { exact: true })).toBeVisible();
    await advanceToStory(page);
    await expect(
      page.getByRole("heading", { name: "Read it like an officer would." }),
    ).toBeVisible();
    await expect(page.getByText("Stage 3 of 3", { exact: true })).toBeVisible();
    await expect(primaryNavigation).toBeVisible();
    await assertNoPageOverflow(page);

    await startInterviewLink.click();
    await page.waitForURL((url) => url.pathname === "/app/pre-interview", {
      waitUntil: "domcontentloaded",
    });
    await expect(startInterviewLink).toHaveAttribute("aria-current", "page");
    await expect(
      page.getByRole("heading", {
        name: "Set the room before you enter it.",
      }),
    ).toBeVisible();

    await homeLink.click();
    await page.waitForURL((url) => url.pathname === "/app", {
      waitUntil: "domcontentloaded",
    });
    await expect(homeLink).toHaveAttribute("aria-current", "page");
    await assertNoPageOverflow(page);

    await profileButton.click();
    const mobileProfile = page.getByRole("dialog", { name: "Profile" });
    await expect(mobileProfile).toBeVisible();
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/login", {
        waitUntil: "domcontentloaded",
      }),
      mobileProfile.getByRole("button", { name: "Log out" }).click(),
    ]);
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  });

  test("fresh account completes the three-stage intake and resumes every persisted screen", async ({
    page,
  }) => {
    const credential = accountCredential("fresh");
    test.skip(!credential, credentialSkipReason("fresh"));
    test.setTimeout(extractionTimeoutMs + 5 * 60_000);
    const fixture = fixtureAccount("fresh");

    await page.setViewportSize(desktopViewport);
    await signInWithEmail(page, fixture, credential!);
    await assertFreshDashboard(page);
    await probeAuthenticatedIdentity(page, fixture);
    await assertFreshDashboard(page);
    const initialReviewRequest = page.waitForRequest(
      (request) =>
        isApiResponse(request.url(), "/api/case-files/current/review") &&
        request.method() === "GET",
    );
    await page.getByRole("link", { name: "Start case intake" }).click();
    const authorization = (await (await initialReviewRequest).allHeaders())[
      "authorization"
    ];
    expect(authorization).toMatch(/^Bearer\s+\S+$/);
    if (!authorization) throw new Error("Authenticated intake request had no bearer token.");

    await expectMobileIntakeStage(
      page,
      1,
      "Start with the documents you already have.",
    );
    await page.setViewportSize(desktopViewport);
    await expect(
      page
        .locator('aside[aria-label="Case intake progress"]')
        .getByText("Synced with case file", { exact: true }),
    ).toBeVisible();
    const stepTwoPatch = waitForCasePatch(page);
    await page.getByRole("button", { name: "Choose documents" }).click();
    await stepTwoPatch;
    await reloadAtHeading(page, "Add what is ready today.");
    await expectMobileIntakeStage(page, 1, "Add what is ready today.");

    await page.setViewportSize(desktopViewport);
    expect(arjunDocumentPaths).toHaveLength(5);
    const resetFilename = "03-bank-statement-specimen.pdf";
    const resetDocumentBytes = fs.readFileSync(
      path.join(arjunDocumentDirectory, resetFilename),
    );
    const uploadRoute = "**/api/case-documents";
    let committedUploadReset = false;
    await page.route(uploadRoute, async (route) => {
      if (
        route.request().headers()["x-filename"] !== resetFilename ||
        committedUploadReset
      ) {
        await route.continue();
        return;
      }
      const request = route.request();
      const committedResponse = await route.fetch({
        headers: request.headers(),
        method: request.method(),
        postData: resetDocumentBytes,
        timeout: extractionTimeoutMs,
      });
      const committedBody = await committedResponse.text();
      expect(committedResponse.status(), committedBody).toBe(202);
      committedUploadReset = true;
      await route.abort("failed");
      await committedResponse.dispose();
    });
    await page
      .locator('input[name="case-documents"]')
      .setInputFiles(arjunDocumentPaths);
    await waitForUploadedDocuments(page);
    await page.unroute(uploadRoute);
    expect(committedUploadReset).toBe(true);
    await expectMobileIntakeStage(page, 1, "Add what is ready today.");
    await reloadAtHeading(page, "Add what is ready today.");
    await waitForUploadedDocuments(page);

    const stepThreePatch = waitForCasePatch(page);
    await page
      .getByRole("region", { name: "Add what is ready today." })
      .getByRole("button", { name: "Confirm extracted details" })
      .click();
    await stepThreePatch;
    await reloadAtHeading(page, "Confirm what we read from each page.");
    await expectMobileIntakeStage(
      page,
      2,
      "Confirm what we read from each page.",
    );
    await expect(page.getByText("Review differences", { exact: true })).toHaveCount(0);
    await assertSourceLinkedReviewAndDocumentActions(page);
    await exerciseReviewStep(page);
    await assertNoPageOverflow(page);
    await reloadAtHeading(page, "Confirm what we read from each page.");
    await injectGenuineLoanConflict(page, authorization);
    await reloadAtHeading(page, "Confirm what we read from each page.");
    await expect(page.getByText("Review differences", { exact: true })).toBeVisible();

    const stepFourPatch = waitForCasePatch(page);
    await page
      .locator('section[aria-labelledby="intake-review-title"]')
      .getByRole("button", { name: "Complete your profile" })
      .click();
    await stepFourPatch;
    await expectMobileIntakeStage(
      page,
      3,
      "Enter your passport identity",
    );
    await advanceToLoanField(page);
    const loanField = page.getByLabel("Loan sanctioned amount", { exact: true });
    await expect(loanField).toBeVisible();
    await expect(loanField).toHaveValue("4000000");
    await assertNoPageOverflow(page);

    await advanceToStory(page, true);
    await expectMobileIntakeStage(page, 3, "Read it like an officer would.");
    const completeness = page.getByRole("progressbar", {
      name: /Case file \d+% complete/,
    });
    await expect(completeness).toBeVisible();
    expect(Number(await completeness.getAttribute("aria-valuenow"))).toBeGreaterThan(0);
    await expect(
      page.getByText(/detail(?:s)? need(?:s)? a final check/),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Review differences" }),
    ).toBeVisible();
    await reloadAtHeading(page, "Read it like an officer would.");
    await expect(loanField).toHaveCount(0);
    await expect(
      page.getByText(/detail(?:s)? need(?:s)? a final check/),
    ).toBeVisible();

    await page.getByRole("button", { name: "Review differences" }).click();
    await expect(
      page.getByRole("heading", {
        name: "Confirm what we read from each page.",
      }),
    ).toBeVisible();
    const loanConflict = page.getByRole("group", {
      name: "Which education loan is correct?",
    });
    await expect(loanConflict).toBeVisible();
    const conflictOptions = loanConflict.getByRole("radio");
    expect(await conflictOptions.count()).toBeGreaterThanOrEqual(2);
    await expect(
      loanConflict.getByText("Provenance", { exact: true }),
    ).toHaveCount(await conflictOptions.count());
    await loanConflict
      .getByRole("radio", { name: /4000000/ })
      .check({ force: true });
    const resolutionResponsePromise = page.waitForResponse(
      (response) =>
        isApiResponse(
          response.url(),
          "/api/case-files/current/conflict-resolutions",
        ) &&
        response.request().method() === "POST",
    );
    await loanConflict
      .getByRole("button", { name: "Confirm this value" })
      .click();
    expect((await resolutionResponsePromise).ok()).toBe(true);
    await expect(loanConflict).toHaveCount(0);
    await expect(page.getByText("Review differences", { exact: true })).toHaveCount(0);

    await page
      .locator('section[aria-labelledby="intake-review-title"]')
      .getByRole("button", { name: "Complete your profile" })
      .click();
    await advanceToLoanField(page);
    await expect(loanField).toHaveValue("4000000");
    await advanceToStory(page);
    await expect(
      page.getByRole("heading", { name: "Read it like an officer would." }),
    ).toBeVisible();
    await expect(
      page.getByText(/detail(?:s)? need(?:s)? a final check/),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Review differences" }),
    ).toHaveCount(0);

    const finalizeResponsePromise = page.waitForResponse(
      (response) =>
        isApiResponse(
          response.url(),
          "/api/case-files/current/finalize",
        ) &&
        response.request().method() === "POST",
    );
    const finalizedReviewPromise = page.waitForResponse(
      (response) =>
        isApiResponse(response.url(), "/api/case-files/current/review") &&
        response.request().method() === "GET" &&
        response.ok(),
    );
    await page
      .getByRole("button", { name: "Start your first interview" })
      .click();
    const finalizeResponse = await finalizeResponsePromise;
    expect(finalizeResponse.ok()).toBe(true);
    const finalizedCase = (await finalizeResponse.json()) as {
      data: Record<string, unknown>;
      status: string;
    };
    expect(finalizedCase.status).toBe("ready");
    expect(finalizedCase.data["finances.education_loan"]).toMatchObject({
      value: "4000000",
    });
    expect(
      finalizedCase.data["finances.education_loan_sanctioned_amount"],
    ).toMatchObject({ value: "4000000" });
    await page.waitForURL(
      (url) => url.pathname === "/app/pre-interview",
      { waitUntil: "domcontentloaded" },
    );
    const finalizedReview = (await (
      await finalizedReviewPromise
    ).json()) as {
      claims: Array<{
        field_key: string;
        provenance?: string | null;
        value: unknown;
      }>;
      conflicts: Array<{ field_key: string; status?: string }>;
    };
    const loanClaims = finalizedReview.claims.filter(
      (claim) => claim.field_key === "finances.education_loan",
    );
    expect(
      loanClaims.some(
        (claim) =>
          claim.provenance === "user_entered" && claim.value === "4000000",
      ),
    ).toBe(true);
    const extractedLoanText = loanClaims
      .filter((claim) => claim.provenance?.startsWith("extracted:"))
      .map((claim) => String(claim.value))
      .join(" ")
      .replace(/[\s,₹]/g, "")
      .toLowerCase();
    expect(extractedLoanText).toMatch(/(?:3800000|38lakh)/);
    expect(finalizedReview.conflicts).toEqual([]);
    await expect(
      page.getByRole("heading", {
        name: "Set the room before you enter it.",
      }),
    ).toBeVisible();
    await assertNoPageOverflow(page);
  });

  const planningProfiles: ReadonlyArray<
    Readonly<{
      key: "arjun" | "priya" | "rohit";
      label: string;
      mobile: boolean;
      personaDisplayName: string;
      personaId: string;
      realismId: "clean" | "full_consulate" | "standard";
      realismLabel: "Clean" | "Full" | "Standard";
    }>
  > = [
    {
      key: "arjun",
      label: "Arjun",
      mobile: true,
      personaDisplayName: "Strict",
      personaId: "strict",
      realismId: "standard",
      realismLabel: "Standard",
    },
    {
      key: "priya",
      label: "Priya",
      mobile: false,
      personaDisplayName: "Warm-but-probing",
      personaId: "warm_probing",
      realismId: "clean",
      realismLabel: "Clean",
    },
    {
      key: "rohit",
      label: "Rohit",
      mobile: false,
      personaDisplayName: "Neutral",
      personaId: "neutral",
      realismId: "full_consulate",
      realismLabel: "Full",
    },
  ];

  for (const profile of planningProfiles) {
    test(`${profile.label} creates a ready, persisted interview reservation`, async ({
      page,
    }) => {
      const credential = accountCredential(profile.key);
      test.skip(!credential, credentialSkipReason(profile.key));
      test.setTimeout(plannerTimeoutMs + 60_000);
      const fixture = fixtureAccount(profile.key);

      await page.setViewportSize(
        profile.mobile ? mobileViewport : desktopViewport,
      );
      await signInWithEmail(page, fixture, credential!);
      await assertSeededDashboard(page);
      await probeAuthenticatedIdentity(page, fixture);
      await assertSeededDashboard(page);
      if (profile.key === "arjun") {
        const caseFileLink = page
          .getByRole("navigation", { name: "Primary navigation" })
          .getByRole("link", { name: "Case file", exact: true });
        await caseFileLink.click();
        await page.waitForURL((url) => url.pathname === "/app/intake", {
          waitUntil: "domcontentloaded",
        });
        await expect(
          page.getByRole("heading", { name: "Read it like an officer would." }),
        ).toBeVisible();
        await Promise.all([
          page.waitForURL(
            (url) => url.pathname === "/app/pre-interview",
            { waitUntil: "domcontentloaded" },
          ),
          page
            .getByRole("button", { name: "Start interview", exact: true })
            .click(),
        ]);
      }
      const plan = await createPlanThroughUi(
        page,
        profile,
        profile.key === "arjun",
      );
      expect(plan.status).toBe("ready");

      if (profile.mobile) {
        await assertNoPageOverflow(page);
      }
    });
  }

  test("member and superadmin routes are separated by the verified server role", async ({
    page,
  }) => {
    const credential = accountCredential("superadmin");
    test.skip(!credential, credentialSkipReason("superadmin"));
    const fixture = fixtureAccount("superadmin");

    await page.setViewportSize(mobileViewport);
    await signInWithEmail(page, fixture, credential!);
    await probeAuthenticatedIdentity(page, fixture);
    await expect(page.getByText("Overview", { exact: true })).toBeVisible();
    await expect(page.getByText("Sessions", { exact: true })).toBeVisible();
    await expect(
      page.getByText("Configuration", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("Frontend healthy", { exact: true }),
    ).toBeVisible();
    await assertNoPageOverflow(page);
  });
});

test.describe("M2 separately gated identity providers", () => {
  test.skip(
    baseUrl === null,
    "Set VISAVOICE_M2_BASE_URL to the local or deployed frontend origin.",
  );

  test("Firebase test-phone OTP resolves the selected seeded identity", async ({
    page,
  }) => {
    test.skip(
      process.env.VISAVOICE_M2_RUN_PHONE !== "1",
      "Set VISAVOICE_M2_RUN_PHONE=1 with the phone gate environment to run this test.",
    );
    const profile = process.env.VISAVOICE_M2_PHONE_PROFILE?.trim() as
      | ProfileKey
      | undefined;
    const phoneNumber =
      process.env.VISAVOICE_M2_PHONE_NUMBER?.replace(/\D/g, "").slice(-10) ??
      "";
    const otp = process.env.VISAVOICE_M2_PHONE_OTP?.replace(/\D/g, "") ?? "";
    expect(["arjun", "fresh", "priya", "rohit"]).toContain(profile);
    expect(phoneNumber).toMatch(/^[6-9]\d{9}$/);
    expect(otp).toMatch(/^\d{6}$/);
    const fixture = fixtureAccount(profile!);

    await page.setViewportSize(mobileViewport);
    await page.goto(targetUrl("/login"), { waitUntil: "domcontentloaded" });
    await page.getByRole("textbox", { name: /Mobile number/ }).fill(phoneNumber);
    await page.getByRole("button", { name: "Send code" }).click();
    const firstDigit = page.getByLabel("Verification code digit 1 of 6");
    await expect(firstDigit).toBeVisible({ timeout: 30_000 });
    await firstDigit.fill(otp);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/app", {
        waitUntil: "domcontentloaded",
      }),
      page.getByRole("button", { name: "Verify code" }).click(),
    ]);
    await probeAuthenticatedIdentity(page, fixture);
  });

  test("Google popup uses a controlled pre-authenticated account without inheriting seeded data", async ({
    browser,
  }) => {
    test.skip(
      process.env.VISAVOICE_M2_RUN_GOOGLE !== "1",
      "Set VISAVOICE_M2_RUN_GOOGLE=1 with the Google gate environment to run this test.",
    );
    const storageStatePath =
      process.env.VISAVOICE_M2_GOOGLE_STORAGE_STATE?.trim() ?? "";
    const expectedEmail =
      process.env.VISAVOICE_M2_GOOGLE_EXPECTED_EMAIL?.trim() ?? "";
    expect(storageStatePath.length).toBeGreaterThan(0);
    expect(fs.existsSync(storageStatePath)).toBe(true);
    expect(expectedEmail).toMatch(/^[^@\s]+@[^@\s]+$/);

    const context = await googleContext(browser, storageStatePath);
    const page = await context.newPage();
    try {
      await page.goto(targetUrl("/login"), { waitUntil: "domcontentloaded" });
      const popupPromise = page
        .waitForEvent("popup", { timeout: 15_000 })
        .catch(() => null);
      await page
        .getByRole("button", { name: "Continue with Google" })
        .click();
      const popup = await popupPromise;
      if (popup && !popup.isClosed()) {
        const accountChoice = popup
          .getByText(expectedEmail, { exact: true })
          .first();
        if (await accountChoice.isVisible().catch(() => false)) {
          await accountChoice.click();
        }
      }
      await page.waitForURL((url) => url.pathname === "/app", {
        timeout: 60_000,
        waitUntil: "domcontentloaded",
      });

      const responsePromise = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === "/api/auth/me" &&
          response.request().method() === "GET" &&
          response.ok(),
      );
      await page.goto(targetUrl("/admin"), { waitUntil: "domcontentloaded" });
      const identity = (await (
        await responsePromise
      ).json()) as AuthenticatedUser;
      expect(identity.email).toBe(expectedEmail);
      expect(identity.email_verified).toBe(true);
      expect(identity.role).toBe("member");
      expect(
        fixtureManifest.authentication_fixtures.accounts.map(
          (account) => account.firebase_uid,
        ),
      ).not.toContain(identity.firebase_uid);
      expect(
        fixtureManifest.authentication_fixtures.accounts.map(
          (account) => account.organization_id,
        ),
      ).not.toContain(identity.org_id);
      await expect(
        page.getByRole("heading", { name: "This area is restricted" }),
      ).toBeVisible();
      await assertFreshDashboard(page);
    } finally {
      await context.close();
    }
  });
});
