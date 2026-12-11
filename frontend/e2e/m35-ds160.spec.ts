import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import {
  expect,
  test,
  type Page,
  type Request,
  type Response,
} from "@playwright/test";

type ProfileKey = "fresh" | "priya" | "rohit";

type FixtureAccount = Readonly<{
  email: string;
  kind: "fresh" | "profile";
  phone_test_fixture?: Readonly<{
    number: string;
    otp: string;
  }>;
  profile_slug?: string;
}>;

type FixtureManifest = Readonly<{
  authentication_fixtures: Readonly<{
    accounts: readonly FixtureAccount[];
  }>;
  browser_fixtures: Readonly<{
    ds160_confirmation: Ds160ConfirmationFixture;
  }>;
}>;

type AccountCredential = Readonly<{
  email: string;
  password: string;
}>;

type JsonRecord = Record<string, unknown>;

type Ds160FixtureClaim = Readonly<{
  field_key: string;
  page: number;
  value: string;
  verbatim: string;
}>;

type Ds160ConfirmationFixture = Readonly<{
  document_id: string;
  expected_claims: readonly Ds160FixtureClaim[];
  filename: string;
  kind: "ds160_confirmation";
  page_count: number;
  path: string;
  pdf_sha256: string;
}>;

type BrowserViewport = Readonly<{
  height: number;
  label: "1280" | "375";
  width: number;
}>;

const repositoryRoot = path.resolve(__dirname, "../..");
const fixtureManifest = JSON.parse(
  fs.readFileSync(
    path.join(repositoryRoot, "assets", "mock-profiles", "manifest.json"),
    "utf8",
  ),
) as FixtureManifest;
const confirmationFixture = fixtureManifest.browser_fixtures.ds160_confirmation;
const confirmationFixturePath = path.join(
  repositoryRoot,
  "assets",
  "mock-profiles",
  confirmationFixture.path,
);
const confirmationFixtureBytes = fs.readFileSync(confirmationFixturePath);
const confirmationFixtureName = confirmationFixture.filename.replace(/\.pdf$/i, "");
const captureEvidence = process.env.VISAVOICE_M35_CAPTURE_EVIDENCE === "1";
const realImport = process.env.VISAVOICE_M35_REAL_IMPORT === "1";
const evidenceDirectory = path.join(
  repositoryRoot,
  "docs",
  "design",
  "m3.5",
  "after",
  "paper",
);
const rawBaseUrl =
  process.env.VISAVOICE_M35_BASE_URL?.trim() ||
  process.env.VISAVOICE_M2_BASE_URL?.trim() ||
  "";
const baseUrl = rawBaseUrl ? normalizedBaseUrl(rawBaseUrl) : null;
const viewports: readonly BrowserViewport[] = [
  { height: 900, label: "1280", width: 1280 },
  { height: 812, label: "375", width: 375 },
];

const fixtureSlugs: Record<ProfileKey, string> = {
  fresh: "fresh",
  priya: "priya-nair",
  rohit: "rohit-sharma",
};

function normalizedBaseUrl(raw: string): string {
  const url = new URL(raw);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("VISAVOICE_M35_BASE_URL must use HTTP or HTTPS.");
  }
  url.hash = "";
  url.search = "";
  url.pathname = url.pathname.replace(/\/+$/, "") || "/";
  return url.toString().replace(/\/$/, "");
}

function targetUrl(pathname: string): string {
  if (!baseUrl) throw new Error("VISAVOICE_M35_BASE_URL is required.");
  return new URL(pathname, `${baseUrl}/`).toString();
}

function fixtureAccount(key: ProfileKey): FixtureAccount {
  const slug = fixtureSlugs[key];
  const account = fixtureManifest.authentication_fixtures.accounts.find(
    (candidate) =>
      candidate.profile_slug === slug ||
      (slug === "fresh" && candidate.kind === "fresh"),
  );
  if (!account) throw new Error(`Fixture manifest is missing ${key}.`);
  return account;
}

function credential(key: ProfileKey): AccountCredential | null {
  const suffix = key.toUpperCase();
  const email =
    process.env[`VISAVOICE_M35_${suffix}_EMAIL`]?.trim() ||
    process.env[`VISAVOICE_M2_${suffix}_EMAIL`]?.trim();
  const password =
    process.env[`VISAVOICE_M35_${suffix}_PASSWORD`] ||
    process.env[`VISAVOICE_M2_${suffix}_PASSWORD`];
  if (!email || !password) return null;
  return { email, password };
}

function fixtureClaim(fieldKey: string): Ds160FixtureClaim {
  const claim = confirmationFixture.expected_claims.find(
    (candidate) => candidate.field_key === fieldKey,
  );
  if (!claim) {
    throw new Error(`DS-160 fixture is missing ${fieldKey}.`);
  }
  return claim;
}

function isApiRequest(request: Request, pathname: string, method: string): boolean {
  return (
    new URL(request.url()).pathname === pathname && request.method() === method
  );
}

async function signIn(page: Page, key: ProfileKey): Promise<void> {
  const account = fixtureAccount(key);
  const accountCredential = credential(key);

  const url = new URL(targetUrl("/login"));
  url.searchParams.set("next", "/app/ds-160");
  await page.goto(url.toString(), { waitUntil: "networkidle" });
  if (accountCredential) {
    expect(accountCredential.email).toBe(account.email);
    await page.getByText("Use a test account", { exact: true }).click();
    const email = page.getByLabel("Email", { exact: true });
    const password = page.getByLabel("Password", { exact: true });
    await email.fill(accountCredential.email);
    await password.fill(accountCredential.password);
    await expect(email).toHaveValue(accountCredential.email);
    await expect(password).toHaveValue(accountCredential.password);
    await Promise.all([
      page.waitForURL((candidate) => candidate.pathname === "/app/ds-160", {
        waitUntil: "domcontentloaded",
      }),
      page
        .getByRole("button", { name: "Sign in to test account" })
        .click(),
    ]);
    return;
  }

  const phone = account.phone_test_fixture;
  if (!phone) throw new Error(`Missing ${key} test authentication fixture.`);
  const firstDigit = page.getByLabel("Verification code digit 1 of 6");
  let codeReady = false;
  for (let attempt = 0; attempt < 3 && !codeReady; attempt += 1) {
    if (attempt > 0) {
      await page.goto(url.toString(), { waitUntil: "domcontentloaded" });
    }
    await page
      .getByRole("textbox", { name: /Mobile number/ })
      .fill(phone.number.replace(/\D/g, "").slice(-10));
    await page.getByRole("button", { name: "Send code" }).click();
    codeReady = await firstDigit
      .waitFor({ state: "visible", timeout: 12_000 })
      .then(() => true)
      .catch(() => false);
    if (!codeReady) await page.waitForTimeout(3_000);
  }
  expect(codeReady).toBe(true);
  await firstDigit.fill(phone.otp);
  await Promise.all([
    page.waitForURL((candidate) => candidate.pathname === "/app/ds-160", {
      waitUntil: "domcontentloaded",
    }),
    page.getByRole("button", { name: "Verify code" }).click(),
  ]);
}

function ds160Response(page: Page): Promise<Response> {
  return page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/ds160/current" &&
      response.request().method() === "GET" &&
      response.ok(),
    { timeout: 90_000 },
  );
}

async function signInAndLoadDs160(
  page: Page,
  key: ProfileKey,
): Promise<JsonRecord> {
  const responsePromise = ds160Response(page);
  await signIn(page, key);
  const response = await responsePromise;
  await expect(
    page.getByRole("heading", { level: 1, name: "Your DS-160 record" }),
  ).toBeVisible();
  return (await response.json()) as JsonRecord;
}

async function assertNoHorizontalOverflow(page: Page): Promise<void> {
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    ),
  ).toBe(true);
}

async function captureDs160Evidence(
  page: Page,
  state: "clean" | "import-receipt" | "mismatch-conflict",
  viewport: BrowserViewport,
): Promise<void> {
  if (!captureEvidence) return;
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.evaluate(async () => {
    await document.fonts.ready;
  });
  await page.addStyleTag({
    content: "*, *::before, *::after { caret-color: transparent !important; }",
  });
  await page.waitForTimeout(75);
  fs.mkdirSync(evidenceDirectory, { recursive: true });
  await page.screenshot({
    animations: "disabled",
    caret: "hide",
    fullPage: false,
    path: path.join(
      evidenceDirectory,
      `ds160-${state}-${viewport.width}x${viewport.height}.png`,
    ),
  });
}

test.describe("M3.5 DS-160 browser gate", () => {
  test.skip(
    baseUrl === null,
    "Set VISAVOICE_M35_BASE_URL (or VISAVOICE_M2_BASE_URL) to run this gate.",
  );

  for (const viewport of viewports) {
    test(`clean Priya has no differences and complete field guidance at ${viewport.label}px`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      const exposureRequests: Request[] = [];
      page.on("request", (request) => {
        if (
          isApiRequest(
            request,
            "/api/case-files/current/conflict-exposures",
            "POST",
          )
        ) {
          exposureRequests.push(request);
        }
      });
      const current = await signInAndLoadDs160(page, "priya");

      expect((current.conflicts as unknown[]) ?? []).toHaveLength(0);
      await expect(page.getByText("This is not a filing tool.")).toBeVisible();
      await expect(
        page.getByText(/does not file, amend, or provide legal advice/),
      ).toBeVisible();
      await expect(
        page.getByRole("heading", { name: "Import a DS-160 document" }),
      ).toBeVisible();
      await expect(
        page.getByText("Every section below remains available for manual entry."),
      ).toBeVisible();

      const tabs = page.getByRole("tablist", { name: "DS-160 sections" });
      for (const label of [
        "Personal and passport",
        "Travel plans",
        "Student and exchange",
        "U.S. point of contact",
        "Family",
        "Work and education",
        "Sponsor and funding",
        "Prior U.S. travel and refusals",
        "Social media",
        "Confirmation metadata",
      ]) {
        await expect(
          tabs.getByRole("tab", { name: new RegExp(label) }),
        ).toBeVisible();
      }

      await page.getByText("Field guide", { exact: true }).first().click();
      for (const label of [
        "What we want",
        "Exact format",
        "Worked example",
        "DS-160 item",
      ]) {
        await expect(page.getByText(label, { exact: true }).first()).toBeVisible();
      }
      await expect(
        page.getByText("Review differences", { exact: true }),
      ).toHaveCount(0);
      expect(exposureRequests).toHaveLength(0);
      await assertNoHorizontalOverflow(page);
      await page.evaluate(() => window.scrollTo({ left: 0, top: 0 }));
      await captureDs160Evidence(page, "clean", viewport);
    });

    test(`manual DS-160 save and reload persists at ${viewport.label}px`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await signInAndLoadDs160(page, "fresh");
      const personalTab = page
        .getByRole("tablist", { name: "DS-160 sections" })
        .getByRole("tab", { name: /Personal and passport/ });
      await personalTab.click();

      const givenNames = viewport.label === "1280" ? "Asha" : "Asha Mobile";
      const passportNumber = viewport.label === "1280" ? "T1234567" : "T7654321";
      await page.getByLabel(/^Given name\(s\)/).fill(givenNames);
      await page.getByLabel(/^Surname/).fill("Kumar");
      await page.getByLabel(/^Date of birth/).fill("2000-01-02");
      await page.getByLabel(/^Passport country/).fill("India");
      await page.getByLabel(/^Passport number/).fill(passportNumber);
      const saved = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === "/api/ds160/current" &&
          response.request().method() === "PATCH" &&
          response.ok(),
      );
      await page
        .getByRole("button", { name: "Confirm & save section" })
        .click();
      await saved;
      await expect(page.getByText(/Section confirmed and saved/)).toBeVisible();
      await expect(page.getByText("You entered this").first()).toBeVisible();

      const reloaded = ds160Response(page);
      await page.reload({ waitUntil: "domcontentloaded" });
      await reloaded;
      await personalTab.click();
      await expect(page.getByLabel(/^Given name\(s\)/)).toHaveValue(givenNames);
      await expect(page.getByLabel(/^Surname/)).toHaveValue("Kumar");
      await expect(page.getByLabel(/^Date of birth/)).toHaveValue("2000-01-02");
      await expect(page.getByLabel(/^Passport country/)).toHaveValue("India");
      await expect(page.getByLabel(/^Passport number/)).toHaveValue(passportNumber);
      await expect(page.getByText("You entered this").first()).toBeVisible();
      await assertNoHorizontalOverflow(page);
    });

    test(`confirmation import carries page, quote, and page action at ${viewport.label}px`, async ({
      page,
    }) => {
      test.skip(
        realImport && viewport.label === "375",
        "The cloud-backed extraction proof runs once at desktop; responsive receipt proof uses the deterministic route.",
      );
      await page.setViewportSize(viewport);
      expect(
        createHash("sha256").update(confirmationFixtureBytes).digest("hex"),
      ).toBe(confirmationFixture.pdf_sha256);

      await signIn(page, realImport ? "fresh" : "priya");
      await expect(
        page.getByRole("heading", { level: 1, name: "Your DS-160 record" }),
      ).toBeVisible();

      const reviewResponse = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === "/api/case-files/current/review" &&
          response.request().method() === "GET" &&
          response.ok(),
        { timeout: 90_000 },
      );
      const currentResponse = ds160Response(page);
      await page.reload({ waitUntil: "domcontentloaded" });
      const [review, current] = await Promise.all([
        (await reviewResponse).json() as Promise<JsonRecord>,
        (await currentResponse).json() as Promise<JsonRecord>,
      ]);
      await expect(
        page.getByRole("heading", { level: 1, name: "Your DS-160 record" }),
      ).toBeVisible();

      const importedGivenNames = fixtureClaim("ds160.personal.given_names");
      const document = {
        document_type: confirmationFixture.kind,
        filename: confirmationFixture.filename,
        id: confirmationFixture.document_id,
        latest_extraction_run_id: `${confirmationFixture.document_id}-run`,
        media_type: "application/pdf",
        page_count: confirmationFixture.page_count,
        sha256: confirmationFixture.pdf_sha256,
        size_bytes: confirmationFixtureBytes.byteLength,
        status: "done",
      };
      const extractedClaim = {
        confidence: 0.99,
        currency: null,
        entity_key: null,
        field_key: importedGivenNames.field_key,
        id: "ds160-browser-claim",
        operation: "set",
        page: importedGivenNames.page,
        provenance: `ds160_extracted:${document.id}`,
        resolves_claim_ids: [],
        source: {
          context: "ds160:confirmation_import",
          document_id: document.id,
          extraction_run_id: document.latest_extraction_run_id,
          kind: "ds160_extracted",
        },
        value: importedGivenNames.value,
        verbatim: importedGivenNames.verbatim,
      };
      const mockedCurrent = structuredClone(current);
      const values = (mockedCurrent.values ?? {}) as JsonRecord;
      values["personal.given_names"] = {
        claim: extractedClaim,
        currency: null,
        receipts: [extractedClaim],
        value: importedGivenNames.value,
      };
      mockedCurrent.values = values;
      const mockedReview = structuredClone(review);
      mockedReview.documents = [
        ...(((mockedReview.documents as unknown[]) ?? []).filter(
          (item) => (item as { id?: string }).id !== document.id,
        )),
        document,
      ];

      if (!realImport) {
        await page.route("**/api/case-documents", async (route) => {
          const request = route.request();
          expect(request.method()).toBe("POST");
          const headers = await request.allHeaders();
          expect(headers["x-declared-document-type"]).toBe(
            "ds160_confirmation",
          );
          expect(headers["content-type"]).toBe("application/pdf");
          await route.fulfill({
            json: {
              case_file_id: (mockedCurrent.form as { case_file_id: string })
                .case_file_id,
              document,
              extraction_run_id: document.latest_extraction_run_id,
            },
            status: 202,
          });
        });
        await page.route("**/api/ds160/current", async (route) => {
          if (route.request().method() !== "GET") {
            await route.continue();
            return;
          }
          await route.fulfill({ json: mockedCurrent, status: 200 });
        });
        await page.route("**/api/case-files/current/review", async (route) => {
          await route.fulfill({ json: mockedReview, status: 200 });
        });
        await page.route(
          `**/api/case-documents/${document.id}/preview-url`,
          async (route) => {
            await route.fulfill({
              json: {
                url: `https://fixtures.invalid/${confirmationFixture.filename}`,
              },
              status: 200,
            });
          },
        );
      }

      await page
        .locator('input[name="ds160-document"]')
        .setInputFiles(confirmationFixturePath);
      await expect(page.getByText(/Import complete/)).toBeVisible({
        timeout: realImport ? 180_000 : 15_000,
      });
      await page
        .getByRole("tablist", { name: "DS-160 sections" })
        .getByRole("tab", { name: /Personal and passport/ })
        .click();
      await expect(page.getByLabel(/^Given name\(s\)/)).toHaveValue(
        importedGivenNames.value,
      );
      const importNotices = page.getByText(
        "Imported answer awaiting your confirmation.",
      );
      expect(await importNotices.count()).toBeGreaterThan(0);
      await expect(importNotices.first()).toBeVisible();

      const receiptLabel = `${confirmationFixtureName} · p.${importedGivenNames.page}`;
      const receiptCandidates = page
        .locator("details")
        .filter({ hasText: receiptLabel });
      expect(await receiptCandidates.count()).toBeGreaterThan(0);
      const receipt = receiptCandidates.first();
      await expect(receipt.getByText(receiptLabel, { exact: true })).toBeVisible();
      await receipt.getByText(receiptLabel, { exact: true }).click();
      await expect(receipt.getByText("Verbatim source", { exact: true })).toBeVisible();
      await expect(receipt.locator("blockquote")).toContainText(
        realImport ? importedGivenNames.value : importedGivenNames.verbatim,
      );
      await receipt.scrollIntoViewIfNeeded();
      await captureDs160Evidence(page, "import-receipt", viewport);

      const previewRequest = page.waitForRequest((request) => {
        const pathname = new URL(request.url()).pathname;
        return (
          request.method() === "GET" &&
          pathname.startsWith("/api/case-documents/") &&
          pathname.endsWith("/preview-url")
        );
      });
      await receipt
        .getByRole("button", { name: `Open page ${importedGivenNames.page}` })
        .click();
      await previewRequest;
      await expect(page.getByRole("dialog", { name: "Document preview" })).toBeVisible();
      await expect(
        page.getByText(`Source document · page ${importedGivenNames.page}`),
      ).toBeVisible();
      await expect(
        page.getByTitle(`Uploaded document, page ${importedGivenNames.page}`),
      ).toHaveAttribute("src", new RegExp(`#page=${importedGivenNames.page}&view=FitH$`));
      await page.getByRole("button", { name: "Close document preview" }).click();
      await assertNoHorizontalOverflow(page);
    });

    test(`Rohit shows one university conflict with receipts and exposure at ${viewport.label}px`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      const exposurePayloads: JsonRecord[] = [];
      const renderedAtExposure: boolean[] = [];
      await page.route(
        "**/api/case-files/current/conflict-exposures",
        async (route) => {
          renderedAtExposure.push(
            await page
              .getByText("Review differences", { exact: true })
              .isVisible(),
          );
          exposurePayloads.push(route.request().postDataJSON() as JsonRecord);
          await route.continue();
        },
      );
      const exposureResponse = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname ===
            "/api/case-files/current/conflict-exposures" &&
          response.request().method() === "POST" &&
          response.ok(),
        { timeout: 90_000 },
      );
      const current = await signInAndLoadDs160(page, "rohit");
      await exposureResponse;

      const conflicts = (current.conflicts as JsonRecord[]) ?? [];
      expect(conflicts).toHaveLength(1);
      expect(conflicts[0]?.field_key).toBe("admission.university");
      await expect(
        page.getByText("Review differences", { exact: true }),
      ).toBeVisible();
      const conflict = page.getByRole("group", {
        name: "Which university is correct?",
      });
      await expect(conflict).toHaveCount(1);
      await expect(
        conflict.getByText("Cedar Valley University", { exact: true }),
      ).toBeVisible();
      await expect(
        conflict.getByText("Cedar Vale University", { exact: true }),
      ).toBeVisible();
      await expect(
        conflict.getByText("Provenance", { exact: true }),
      ).toHaveCount(2);
      await expect(
        conflict.getByText("You entered this", { exact: true }),
      ).toHaveCount(1);

      for (const receiptLabel of [
        "01-i20-style-specimen · p.1",
        "02-admission-letter-specimen · p.1",
      ]) {
        const receipt = conflict.locator("details").filter({ hasText: receiptLabel });
        await expect(receipt.getByText(receiptLabel, { exact: true })).toBeVisible();
        if ((await receipt.getAttribute("open")) === null) {
          await receipt.locator("summary").click();
        }
        await expect(receipt.getByText("Verbatim source", { exact: true })).toBeVisible();
        await expect(receipt.locator("blockquote")).toContainText(
          "Cedar Vale University",
        );
        await expect(
          receipt.getByRole("button", { name: "Open page 1" }),
        ).toBeVisible();
        await receipt.locator("summary").click();
      }
      await conflict.scrollIntoViewIfNeeded();
      await captureDs160Evidence(page, "mismatch-conflict", viewport);

      expect(exposurePayloads.length).toBeGreaterThanOrEqual(1);
      expect(renderedAtExposure.every(Boolean)).toBe(true);
      for (const payload of exposurePayloads) {
        expect(payload.field_key).toBe("admission.university");
        expect(payload.entity_key).toBeNull();
        expect(payload.claim_ids).toEqual(
          expect.arrayContaining([
            expect.stringMatching(/\S/),
            expect.stringMatching(/\S/),
            expect.stringMatching(/\S/),
          ]),
        );
        expect(new Set(payload.claim_ids as string[]).size).toBe(3);
      }
      await assertNoHorizontalOverflow(page);
    });
  }
});
