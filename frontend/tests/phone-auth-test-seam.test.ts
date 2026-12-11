import { beforeEach, describe, expect, it, vi } from "vitest";

const harness = vi.hoisted(() => ({
  acquireLease: vi.fn(),
  auth: { name: "phone-auth-test" },
  confirmation: { confirm: vi.fn() },
  getFirebaseAuth: vi.fn(),
  release: vi.fn(),
  signInWithPhoneNumber: vi.fn(),
  verifierAuth: null as unknown,
  verifierShouldThrow: false,
}));

vi.mock("firebase/auth", () => ({
  GoogleAuthProvider: class {
    setCustomParameters(): void {}
  },
  RecaptchaVerifier: class {
    constructor(auth: unknown) {
      if (harness.verifierShouldThrow) {
        throw new Error("verifier construction failed");
      }
      harness.verifierAuth = auth;
    }
  },
  getIdToken: vi.fn(),
  signInWithEmailAndPassword: vi.fn(),
  signInWithPhoneNumber: harness.signInWithPhoneNumber,
  signInWithPopup: vi.fn(),
  signOut: vi.fn(),
}));

vi.mock("@/lib/firebase", () => ({
  acquirePhoneAppVerificationLease: harness.acquireLease,
  getFirebaseAuth: harness.getFirebaseAuth,
}));

import {
  createPhoneRecaptcha,
  requestPhoneOtp,
} from "@/lib/auth";

function deferred<T>(): {
  promise: Promise<T>;
  reject: (reason: unknown) => void;
  resolve: (value: T) => void;
} {
  let rejectPromise!: (reason: unknown) => void;
  let resolvePromise!: (value: T) => void;
  return {
    promise: new Promise<T>((resolve, reject) => {
      resolvePromise = resolve;
      rejectPromise = reject;
    }),
    reject: rejectPromise,
    resolve: resolvePromise,
  };
}

describe("production phone app-verification lease", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    harness.verifierAuth = null;
    harness.verifierShouldThrow = false;
    harness.acquireLease.mockResolvedValue({
      auth: harness.auth,
      release: harness.release,
    });
    harness.getFirebaseAuth.mockReturnValue(harness.auth);
  });

  it("keeps the lease until a successful OTP request settles", async () => {
    const pending = deferred<typeof harness.confirmation>();
    harness.signInWithPhoneNumber.mockReturnValue(pending.promise);
    const verifier = await createPhoneRecaptcha("recaptcha-container");

    expect(harness.verifierAuth).toBe(harness.auth);
    expect(harness.release).not.toHaveBeenCalled();

    const request = requestPhoneOtp("9876543210", verifier);
    expect(harness.release).not.toHaveBeenCalled();

    pending.resolve(harness.confirmation);
    await expect(request).resolves.toBe(harness.confirmation);
    expect(harness.release).toHaveBeenCalledOnce();
  });

  it("releases the lease after a failed OTP request settles", async () => {
    const pending = deferred<typeof harness.confirmation>();
    harness.signInWithPhoneNumber.mockReturnValue(pending.promise);
    const verifier = await createPhoneRecaptcha("recaptcha-container");
    const request = requestPhoneOtp("9876543210", verifier);

    pending.reject(new Error("OTP request failed"));
    await expect(request).rejects.toThrow("OTP request failed");
    expect(harness.release).toHaveBeenCalledOnce();
  });

  it("releases the lease when verifier construction fails", async () => {
    harness.verifierShouldThrow = true;

    await expect(
      createPhoneRecaptcha("recaptcha-container"),
    ).rejects.toThrow("verifier construction failed");
    expect(harness.release).toHaveBeenCalledOnce();
    expect(harness.signInWithPhoneNumber).not.toHaveBeenCalled();
  });
});
