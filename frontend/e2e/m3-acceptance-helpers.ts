import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";

import { expect, type Page } from "@playwright/test";

export type M3Identity = Readonly<{
  firebase_uid: string;
  org_id: string;
  user_id: string;
}>;

export type M3Reservation = Readonly<{
  plan_id: string;
  session_id: string;
  status: "ready";
}>;

export type M3ReportReference = Readonly<{
  audio_ref_id: string;
  turn_id: string;
}>;

export type M3Report = Readonly<{
  session_id: string;
  dimensions: ReadonlyArray<{
    findings: ReadonlyArray<{
      id: string;
      text: string;
      refs: ReadonlyArray<M3ReportReference>;
    }>;
  }>;
  audio_refs: Readonly<
    Record<
      string,
      Readonly<{
        id: string;
        path: string;
      }>
    >
  >;
  judge_meta: Readonly<{
    provider: string;
    model: string;
    attempts: number;
    latency_ms: number;
    cost_microusd: number;
  }>;
}>;

type FreshFixture = Readonly<{
  firebase_uid: string;
  organization_id: string;
  phone_test_fixture: Readonly<{ number: string; otp: string }>;
  user_id: string;
}>;

type FixtureManifest = Readonly<{
  authentication_fixtures: Readonly<{
    accounts: ReadonlyArray<
      FreshFixture & Readonly<{ kind: string; firebase_uid: string }>
    >;
  }>;
}>;

export const repositoryRoot = path.resolve(__dirname, "../..");
export const arjunDocumentPaths = fs
  .readdirSync(path.join(repositoryRoot, "assets", "mock-profiles", "arjun-mehta"))
  .filter((filename) => filename.endsWith(".pdf"))
  .sort()
  .map((filename) =>
    path.join(repositoryRoot, "assets", "mock-profiles", "arjun-mehta", filename),
  );

const manifest = JSON.parse(
  fs.readFileSync(path.join(repositoryRoot, "assets", "mock-profiles", "manifest.json"), "utf8"),
) as FixtureManifest;

export function exactFreshFixture(): FreshFixture {
  const matches = manifest.authentication_fixtures.accounts.filter(
    (account) => account.kind === "fresh",
  );
  if (matches.length !== 1) {
    throw new Error("M3 requires exactly one Fresh fixture account.");
  }
  return matches[0];
}

export function manifestUids(): ReadonlySet<string> {
  return new Set(
    manifest.authentication_fixtures.accounts.map((account) => account.firebase_uid),
  );
}

export function normalizedBaseUrl(raw: string): string {
  const url = new URL(raw);
  if (!new Set(["http:", "https:"]).has(url.protocol)) {
    throw new Error("VISAVOICE_M3_BASE_URL must use HTTP or HTTPS.");
  }
  url.hash = "";
  url.search = "";
  url.pathname = url.pathname.replace(/\/+$/, "") || "/";
  return url.toString().replace(/\/$/, "");
}

export function targetUrl(baseUrl: string, pathname: string): string {
  return new URL(pathname, `${baseUrl}/`).toString();
}

function runChild(
  executable: string,
  args: string[],
  options: Readonly<{
    cwd: string;
    environment: NodeJS.ProcessEnv;
    input?: string;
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
        reject(new Error("M3 child output exceeded the sanitized evidence limit."));
        return;
      }
      chunks.push(chunk);
    });
    child.on("error", () => reject(new Error("M3 child process could not start.")));
    child.on("close", (code) => {
      if (code !== 0) {
        let diagnostic = "";
        try {
          const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8")) as {
            error_location?: unknown;
            error_type?: unknown;
            status?: unknown;
          };
          if (
            parsed.status === "failed" &&
            typeof parsed.error_type === "string" &&
            /^[A-Za-z][A-Za-z0-9_]{0,79}$/.test(parsed.error_type) &&
            typeof parsed.error_location === "string" &&
            /^[A-Za-z0-9_.-]+:\d{1,6}$/.test(parsed.error_location)
          ) {
            diagnostic = ` (${parsed.error_type} at ${parsed.error_location})`;
          }
        } catch {
          diagnostic = "";
        }
        reject(
          new Error(
            `M3 child process failed${diagnostic}; inspect protected service logs.`,
          ),
        );
        return;
      }
      resolve(Buffer.concat(chunks).toString("utf8"));
    });
    child.stdin.end(options.input);
  });
}

export async function recordFixtureState(
  command: "record-identity" | "record-reservation" | "record-completion",
  payload: Record<string, string | number>,
): Promise<void> {
  const statePath = process.env.VISAVOICE_M3_STATE_FILE?.trim();
  if (!statePath) throw new Error("VISAVOICE_M3_STATE_FILE is required.");
  const output = await runChild(
    "uv",
    ["run", "python", "-m", "backend.scripts.m3_fixture", command],
    {
      cwd: path.join(repositoryRoot, "backend"),
      environment: process.env,
      input: JSON.stringify(payload),
    },
  );
  const result = JSON.parse(output) as { status?: string };
  if (result.status !== "ok") throw new Error("M3 fixture state update failed.");
  const mode = fs.statSync(statePath).mode & 0o777;
  expect(mode).toBe(0o600);
  const serialized = fs.readFileSync(statePath, "utf8").toLowerCase();
  for (const forbidden of ["phone", "otp", "token", "password", "secret"]) {
    expect(serialized).not.toContain(forbidden);
  }
}

export async function runVoiceAgainstReservation(options: Readonly<{
  bearer: string;
  reservation: M3Reservation;
}>): Promise<Record<string, unknown>> {
  const websocketUrl = process.env.VISAVOICE_M3_WS_URL?.trim();
  if (!websocketUrl) throw new Error("VISAVOICE_M3_WS_URL is required.");
  if (!/^Bearer \S+$/.test(options.bearer)) {
    throw new Error("M3 UI authorization header is invalid.");
  }
  const idToken = options.bearer.slice("Bearer ".length);
  const output = await runChild(
    "uv",
    ["run", "python", "-m", "tools.voice_harness.existing_reservation"],
    {
      cwd: path.join(repositoryRoot, "backend"),
      environment: {
        ...process.env,
        PYTHONPATH: repositoryRoot,
        VISAVOICE_M3_BEARER: idToken,
        VISAVOICE_M3_PLAN_ID: options.reservation.plan_id,
        VISAVOICE_M3_SESSION_ID: options.reservation.session_id,
        VISAVOICE_M3_WS_URL: websocketUrl,
      },
    },
  );
  const result = JSON.parse(output) as Record<string, unknown>;
  expect(result.status).toBe("ok");
  expect(result.ui_reservation_verified).toBe(true);
  expect(result.persisted_session_status).toBe("completed");
  expect(result.plan_id).toBe(options.reservation.plan_id);
  expect(result.session_id).toBe(options.reservation.session_id);
  expect(
    Object.keys(result).some((key) =>
      ["authorization", "credential", "password", "secret", "token"].some((part) =>
        key.toLowerCase().includes(part),
      ),
    ),
  ).toBe(false);
  return result;
}

export async function waitForFiveDocuments(page: Page, timeoutMs: number): Promise<void> {
  expect(arjunDocumentPaths).toHaveLength(5);
  await expect(page.getByText("5 added", { exact: true })).toBeVisible();
  const deadline = Date.now() + timeoutMs;
  const retryCounts = new Map<string, number>();
  while (Date.now() < deadline) {
    let completed = 0;
    for (const documentPath of arjunDocumentPaths) {
      const filename = path.basename(documentPath);
      const row = page.getByRole("listitem").filter({
        has: page.getByText(filename, { exact: true }),
      });
      await expect(row).toHaveCount(1);
      if (await row.getByText(/^(done|done · review required)$/i).isVisible()) {
        completed += 1;
        continue;
      }
      if (await row.getByText(/^failed$/i).isVisible()) {
        const retries = retryCounts.get(filename) ?? 0;
        if (retries >= 2) {
          throw new Error(`${filename} extraction failed after two UI retries.`);
        }
        const retry = row.getByRole("button", {
          name: "Extract again",
          exact: true,
        });
        if ((await retry.isVisible()) && (await retry.isEnabled())) {
          await retry.click();
          retryCounts.set(filename, retries + 1);
        }
      }
    }
    if (completed === arjunDocumentPaths.length) return;
    await page.waitForTimeout(500);
  }
  throw new Error("Five-document extraction did not finish before the acceptance deadline.");
}

export async function advanceGapFlowToStory(page: Page): Promise<void> {
  const profileSections = page.getByRole("tablist", { name: "Profile sections" });
  await profileSections.getByRole("tab", { name: /Funding numbers/ }).click();
  const loanField = page.getByLabel("Loan sanctioned amount", { exact: true });
  await expect(loanField).toBeVisible();
  await loanField.fill("₹40 lakh");
  const save = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/case-files/current" &&
      response.request().method() === "PATCH" &&
      response.ok(),
  );
  await loanField.blur();
  await save;
  await profileSections.getByRole("tab", { name: /Travel and vetting/ }).click();
  await Promise.all([
    page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/case-files/current" &&
        response.request().method() === "PATCH" &&
        response.ok(),
    ),
    page.getByRole("button", { name: "Review your profile" }).click(),
  ]);
}

export async function decodeFindingAudio(
  page: Page,
  report: M3Report,
  bearer: string,
): Promise<number> {
  const playMomentName = /^Play (?:this|cited) moment(?: at \d+:\d{2})?$/;
  const pauseMomentName = /^Pause (?:this|cited) moment(?: at \d+:\d{2})?$/;
  const findings = report.dimensions.flatMap((dimension) => dimension.findings);
  expect(findings.length).toBeGreaterThan(0);
  let activeAudioId: string | null = null;
  for (const finding of findings) {
    expect(finding.refs.length).toBeGreaterThan(0);
    const findingReference = finding.refs[0];
    const targetId = `finding-${domIdSegment(finding.id)}-${domIdSegment(findingReference.turn_id)}`;
    const annotation = page.locator(`[id="${targetId}"]`);
    await annotation.scrollIntoViewIfNeeded();
    await expect(annotation).toContainText(finding.text);
    const reference = report.audio_refs[findingReference.audio_ref_id];
    expect(reference).toBeDefined();
    const player = annotation.locator('button[aria-pressed]').first();
    if (activeAudioId === reference.id) {
      await expect(player).toHaveAccessibleName(pauseMomentName);
      await player.click();
      await expect(player).toHaveAccessibleName(playMomentName);
      await player.click();
    } else {
      await expect(player).toHaveAccessibleName(playMomentName);
      const responsePromise = page.waitForResponse(
        (response) => new URL(response.url()).pathname === reference.path && response.ok(),
      );
      await player.click();
      const response = await responsePromise;
      expect(response.headers()["content-type"] ?? "").toMatch(/^audio\/wav(?:;|$)/i);
    }
    activeAudioId = reference.id;
    await expect(player).toHaveAttribute("aria-pressed", "true");
  }

  const paths = [
    ...new Set(
      findings.flatMap((finding) =>
        finding.refs.map((reference) => report.audio_refs[reference.audio_ref_id].path),
      ),
    ),
  ];
  const decoded = await page.evaluate(
    async ({ audioPaths, authorization }) => {
      const context = new AudioContext();
      const durations: number[] = [];
      try {
        for (const audioPath of audioPaths) {
          const response = await fetch(audioPath, {
            cache: "no-store",
            headers: { Authorization: authorization },
          });
          if (!response.ok) throw new Error("audio fetch failed");
          const buffer = await response.arrayBuffer();
          const audio = await context.decodeAudioData(buffer.slice(0));
          durations.push(audio.duration);
        }
      } finally {
        await context.close();
      }
      return durations;
    },
    { audioPaths: paths, authorization: bearer },
  );
  expect(decoded).toHaveLength(paths.length);
  expect(decoded.every((duration) => Number.isFinite(duration) && duration > 0)).toBe(true);
  return paths.length;
}

function domIdSegment(value: string): string {
  return value.replace(/[^a-zA-Z0-9_-]/g, "-");
}
