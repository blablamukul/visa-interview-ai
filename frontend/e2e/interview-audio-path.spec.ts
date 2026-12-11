import { expect, test, type Page } from "@playwright/test";

const interviewTestUrl = process.env.INTERVIEW_TEST_URL;
const playbackTestUrl = process.env.INTERVIEW_PLAYBACK_TEST_URL;
const testEmail = process.env.VISAVOICE_TEST_EMAIL;
const testPassword = process.env.VISAVOICE_TEST_PASSWORD;

async function openAuthenticatedInterview(
  page: Page,
  rawUrl: string,
): Promise<void> {
  const target = new URL(rawUrl);
  target.searchParams.delete("token");
  const targetPath = `${target.pathname}${target.search}${target.hash}`;
  const loginUrl = new URL("/login", target.origin);
  loginUrl.searchParams.set("next", targetPath);

  await page.goto(loginUrl.toString(), { waitUntil: "networkidle" });
  await page.getByText("Use a test account", { exact: true }).click();
  await page.getByLabel("Email", { exact: true }).fill(testEmail!);
  await page.getByLabel("Password", { exact: true }).fill(testPassword!);
  await Promise.all([
    page.waitForURL(
      (url) =>
        url.origin === target.origin &&
        `${url.pathname}${url.search}${url.hash}` === targetPath,
      { waitUntil: "networkidle" },
    ),
    page.getByRole("button", { name: "Sign in to test account" }).click(),
  ]);

  expect(new URL(page.url()).searchParams.has("token")).toBe(false);
}

async function waitForAutomaticInterviewStart(page: Page): Promise<void> {
  const connection = page.getByTestId("connection-status");
  const browserRetry = page.getByTestId("startup-retry");
  const connectionRetry = page.getByTestId("connection-retry");

  await expect
    .poll(
      async () => {
        if ((await connection.textContent())?.includes("Connected")) {
          return "connected";
        }
        if (await browserRetry.isVisible().catch(() => false)) {
          return "browser-retry";
        }
        if (await connectionRetry.isVisible().catch(() => false)) {
          return "connection-retry";
        }
        return "waiting";
      },
      { timeout: 20_000 },
    )
    .not.toBe("waiting");

  if (await browserRetry.isVisible().catch(() => false)) {
    await browserRetry.click();
  } else if (await connectionRetry.isVisible().catch(() => false)) {
    await connectionRetry.click();
  }
  await expect(connection).toContainText("Connected", { timeout: 20_000 });
}

interface PlaybackHarnessWindow extends Window {
  __mockInterviewSocket?: {
    emit: (data: string | ArrayBuffer) => void;
  };
  __playbackHarness?: {
    createdSources: number;
    fadeOuts: number;
    sourceStops: number;
  };
}

test.describe("barge-in browser playback", () => {
  test.skip(
    !playbackTestUrl || !testEmail || !testPassword,
    "Set INTERVIEW_PLAYBACK_TEST_URL, VISAVOICE_TEST_EMAIL, and VISAVOICE_TEST_PASSWORD.",
  );

  test("stops queued audio once for the assistant_audio_clear and barge_in pair", async ({
    page,
  }) => {
    await page.addInitScript(() => {
      const harnessWindow = window as PlaybackHarnessWindow;
      harnessWindow.__playbackHarness = {
        createdSources: 0,
        fadeOuts: 0,
        sourceStops: 0,
      };

      const originalCreateBufferSource = AudioContext.prototype.createBufferSource;
      AudioContext.prototype.createBufferSource = function createBufferSource() {
        const source = originalCreateBufferSource.call(this);
        harnessWindow.__playbackHarness!.createdSources += 1;
        const originalStop = source.stop.bind(source);
        source.stop = (...args: Parameters<AudioBufferSourceNode["stop"]>) => {
          harnessWindow.__playbackHarness!.sourceStops += 1;
          originalStop(...args);
        };
        return source;
      };

      const originalRamp = AudioParam.prototype.linearRampToValueAtTime;
      AudioParam.prototype.linearRampToValueAtTime = function linearRamp(
        value: number,
        endTime: number,
      ) {
        if (value === 0) {
          harnessWindow.__playbackHarness!.fadeOuts += 1;
        }
        return originalRamp.call(this, value, endTime);
      };

      const NativeWebSocket = window.WebSocket;
      class MockWebSocket {
        static readonly CONNECTING = 0;
        static readonly OPEN = 1;
        static readonly CLOSING = 2;
        static readonly CLOSED = 3;

        binaryType: BinaryType = "blob";
        onclose: ((event: CloseEvent) => void) | null = null;
        onerror: ((event: Event) => void) | null = null;
        onmessage: ((event: MessageEvent) => void) | null = null;
        onopen: ((event: Event) => void) | null = null;
        readyState = MockWebSocket.CONNECTING;

        constructor(readonly url: string) {
          harnessWindow.__mockInterviewSocket = {
            emit: (data) => {
              this.onmessage?.(new MessageEvent("message", { data }));
            },
          };
          queueMicrotask(() => {
            this.readyState = MockWebSocket.OPEN;
            this.onopen?.(new Event("open"));
          });
        }

        close(code = 1000, reason = ""): void {
          this.readyState = MockWebSocket.CLOSED;
          this.onclose?.(new CloseEvent("close", { code, reason }));
        }

        send(): void {}
      }

      Object.defineProperty(window, "WebSocket", {
        configurable: true,
        value: new Proxy(NativeWebSocket, {
          construct(target, args) {
            const url = String(args[0]);
            if (url.includes("/ws/browser/")) {
              return new MockWebSocket(url);
            }
            return Reflect.construct(target, args);
          },
        }),
        writable: true,
      });
    });

    await openAuthenticatedInterview(page, playbackTestUrl!);
    await waitForAutomaticInterviewStart(page);

    await page.evaluate(() => {
      const harnessWindow = window as PlaybackHarnessWindow;
      const samples = new Int16Array(24_000);
      samples.fill(4_096);
      harnessWindow.__mockInterviewSocket!.emit(samples.buffer);
    });
    await expect
      .poll(() =>
        page.evaluate(
          () => (window as PlaybackHarnessWindow).__playbackHarness!.createdSources,
        ),
      )
      .toBe(1);

    await page.evaluate(() => {
      const socket = (window as PlaybackHarnessWindow).__mockInterviewSocket!;
      socket.emit(
        JSON.stringify({
          type: "assistant_audio_clear",
          reason: "barge_in",
        }),
      );
      socket.emit(
        JSON.stringify({
          type: "barge_in",
          reason: "user_speech",
        }),
      );
    });

    await expect
      .poll(() =>
        page.evaluate(
          () => (window as PlaybackHarnessWindow).__playbackHarness!.sourceStops,
        ),
      )
      .toBe(1);
    expect(
      await page.evaluate(
        () => (window as PlaybackHarnessWindow).__playbackHarness!.fadeOuts,
      ),
    ).toBe(1);
  });
});

test.describe("interview browser audio path", () => {
  test.skip(
    !interviewTestUrl || !testEmail || !testPassword,
    "Set INTERVIEW_TEST_URL, VISAVOICE_TEST_EMAIL, and VISAVOICE_TEST_PASSWORD.",
  );

  test("captures the fixture, plays officer audio, and ends gracefully", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") {
        consoleErrors.push(message.text());
      }
    });

    await openAuthenticatedInterview(page, interviewTestUrl!);

    await expect(page.getByTestId("captions-control")).toHaveCount(0);
    await expect(page.getByTestId("officer-caption")).toHaveCount(0);
    await waitForAutomaticInterviewStart(page);

    await expect
      .poll(async () => Number(await page.getByTestId("mic-level").getAttribute("aria-valuenow")))
      .toBeGreaterThan(0);
    await expect
      .poll(async () => Number(await page.getByTestId("officer-level").getAttribute("aria-valuenow")))
      .toBeGreaterThan(0);

    await page.getByTestId("end-control").click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "End interview", exact: true })
      .click();
    await expect(page).toHaveURL(/\/interview\/processing/);
    expect(consoleErrors).toEqual([]);
  });
});
