import { createHash, randomBytes } from "node:crypto";

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  PHONE_AUTH_TEST_TOKEN_SESSION_KEY,
  shouldDisablePhoneAppVerification,
  shouldDisableProductionPhoneAppVerification,
} from "@/lib/firebase";
import {
  PHONE_AUTH_TEST_CONSUMED_SESSION_KEY,
  PHONE_AUTH_TEST_PRODUCTION_HOSTNAME,
  consumePhoneAuthTestTokenMarker,
  installPhoneAuthTestTokenMarker,
  phoneAuthTestMarkerInstall,
} from "@/lib/phone-auth-test-marker";

const productionHostname = PHONE_AUTH_TEST_PRODUCTION_HOSTNAME;

class MemorySessionStorage {
  readonly values = new Map<string, string>();

  getItem(key: string): string | null {
    return this.values.get(key) ?? null;
  }

  removeItem(key: string): void {
    this.values.delete(key);
  }

  setItem(key: string, value: string): void {
    this.values.set(key, value);
  }
}

function browserWindow(
  hostname: string,
  storage: MemorySessionStorage,
  topLevel: boolean,
  webdriver = true,
): Window {
  const stub = {
    location: { hostname },
    navigator: { webdriver },
    sessionStorage: storage,
    top: null as unknown,
  };
  stub.top = topLevel ? stub : {};
  return stub as unknown as Window;
}

function ephemeralCandidate(): string {
  return randomBytes(32).toString("hex");
}

function sha256(value: string): string {
  return createHash("sha256").update(value).digest("hex");
}

describe("Firebase fictional-phone test mode", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("is available only when explicitly enabled outside production", () => {
    expect(shouldDisablePhoneAppVerification("development", "1")).toBe(true);
    expect(shouldDisablePhoneAppVerification("test", "1")).toBe(true);
    expect(shouldDisablePhoneAppVerification("development", undefined)).toBe(false);
    expect(shouldDisablePhoneAppVerification("production", "1")).toBe(false);
  });

  it("uses the dedicated one-time session marker", () => {
    expect(PHONE_AUTH_TEST_TOKEN_SESSION_KEY).toBe(
      "visavoice:m3-phone-auth-test-token",
    );
  });

  it("rejects a matching token on any other host", async () => {
    const token = ephemeralCandidate();

    await expect(
      shouldDisableProductionPhoneAppVerification(
        {
          hostname: `${productionHostname}.example.com`,
          nodeEnvironment: "production",
          token,
          webdriver: true,
        },
        sha256(token),
      ),
    ).resolves.toBe(false);
  });

  it("rejects a matching token outside browser automation", async () => {
    const token = ephemeralCandidate();

    await expect(
      shouldDisableProductionPhoneAppVerification(
        {
          hostname: productionHostname,
          nodeEnvironment: "production",
          token,
          webdriver: false,
        },
        sha256(token),
      ),
    ).resolves.toBe(false);
  });

  it("rejects a missing production token", async () => {
    await expect(
      shouldDisableProductionPhoneAppVerification({
        hostname: productionHostname,
        nodeEnvironment: "production",
        token: null,
        webdriver: true,
      }),
    ).resolves.toBe(false);
  });

  it("rejects a token whose digest does not match", async () => {
    const token = ephemeralCandidate();
    const differentToken = ephemeralCandidate();

    await expect(
      shouldDisableProductionPhoneAppVerification(
        {
          hostname: productionHostname,
          nodeEnvironment: "production",
          token,
          webdriver: true,
        },
        sha256(differentToken),
      ),
    ).resolves.toBe(false);
  });

  it("accepts a matching one-time token only under production automation", async () => {
    const token = ephemeralCandidate();

    await expect(
      shouldDisableProductionPhoneAppVerification(
        {
          hostname: productionHostname,
          nodeEnvironment: "production",
          token,
          webdriver: true,
        },
        sha256(token),
      ),
    ).resolves.toBe(true);
  });

  it("injects the marker only into the exact top-level production document", () => {
    const topLevelStorage = new MemorySessionStorage();
    vi.stubGlobal(
      "window",
      browserWindow(productionHostname, topLevelStorage, true),
    );

    expect(
      installPhoneAuthTestTokenMarker(
        phoneAuthTestMarkerInstall("ephemeral-token"),
      ),
    ).toBe(true);
    expect(topLevelStorage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY)).toBe(
      "ephemeral-token",
    );

    const iframeStorage = new MemorySessionStorage();
    vi.stubGlobal(
      "window",
      browserWindow(productionHostname, iframeStorage, false),
    );
    expect(
      installPhoneAuthTestTokenMarker(
        phoneAuthTestMarkerInstall("iframe-token"),
      ),
    ).toBe(false);
    expect(iframeStorage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY)).toBeNull();

    const otherHostStorage = new MemorySessionStorage();
    vi.stubGlobal(
      "window",
      browserWindow(`${productionHostname}.example.com`, otherHostStorage, true),
    );
    expect(
      installPhoneAuthTestTokenMarker(
        phoneAuthTestMarkerInstall("other-host-token"),
      ),
    ).toBe(false);
    expect(otherHostStorage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY)).toBeNull();

    const normalBrowserStorage = new MemorySessionStorage();
    vi.stubGlobal(
      "window",
      browserWindow(productionHostname, normalBrowserStorage, true, false),
    );
    expect(
      installPhoneAuthTestTokenMarker(
        phoneAuthTestMarkerInstall("normal-browser-token"),
      ),
    ).toBe(false);
    expect(
      normalBrowserStorage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY),
    ).toBeNull();
  });

  it("consumes and removes the marker before a reload can restore it", () => {
    const storage = new MemorySessionStorage();
    vi.stubGlobal("window", browserWindow(productionHostname, storage, true));

    expect(
      installPhoneAuthTestTokenMarker(
        phoneAuthTestMarkerInstall("ephemeral-token"),
      ),
    ).toBe(true);
    expect(consumePhoneAuthTestTokenMarker(storage)).toBe("ephemeral-token");
    expect(storage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY)).toBeNull();
    expect(storage.getItem(PHONE_AUTH_TEST_CONSUMED_SESSION_KEY)).toBe("1");

    storage.setItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY, "stale-token");
    vi.stubGlobal("window", browserWindow(productionHostname, storage, true));
    expect(
      installPhoneAuthTestTokenMarker(
        phoneAuthTestMarkerInstall("restored-token"),
      ),
    ).toBe(false);
    expect(storage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY)).toBeNull();
  });
});
