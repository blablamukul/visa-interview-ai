import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

const frontendDirectory = __dirname;
const repositoryRoot = path.resolve(frontendDirectory, "..");
const fakeAudioPath =
  process.env.VOICE_CAPTURE_WAV ??
  path.join(repositoryRoot, "assets", "test-audio", "ramble_30s.wav");
const allowedBrowserEnvironment = new Set([
  "__CF_USER_TEXT_ENCODING",
  "DISPLAY",
  "HOME",
  "LANG",
  "LOGNAME",
  "PATH",
  "SHELL",
  "TMPDIR",
  "USER",
  "WAYLAND_DISPLAY",
]);
const browserEnvironment = Object.fromEntries(
  Object.entries(process.env).filter(
    (entry): entry is [string, string] =>
      entry[1] !== undefined &&
      (allowedBrowserEnvironment.has(entry[0]) ||
        entry[0].startsWith("LC_") ||
        entry[0].startsWith("XDG_")),
  ),
);

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 70_000,
  expect: {
    timeout: 15_000,
  },
  outputDir: path.join(repositoryRoot, "output", "playwright"),
  reporter: [["line"]],
  use: {
    ...devices["Desktop Chrome"],
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    actionTimeout: 10_000,
    launchOptions: {
      env: browserEnvironment,
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${fakeAudioPath}`,
      ],
    },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    video: "off",
  },
});
