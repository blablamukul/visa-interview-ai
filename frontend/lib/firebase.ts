import { getApp, getApps, initializeApp, type FirebaseApp } from "firebase/app";
import { getAuth, type Auth } from "firebase/auth";

import {
  firebaseClientConfig,
  firebaseClientConfigStatus,
} from "@/lib/firebase-client-config";
import {
  PHONE_AUTH_TEST_PRODUCTION_HOSTNAME,
  PHONE_AUTH_TEST_TOKEN_SESSION_KEY,
  consumePhoneAuthTestTokenMarker,
} from "@/lib/phone-auth-test-marker";

const M3_PHONE_AUTH_TEST_TOKEN_SHA256 =
  "8b7ea4c635286ce726a7a729f231fde9eda18774612e1ebdf7c265d821f0bf92";

export { PHONE_AUTH_TEST_TOKEN_SESSION_KEY };

type ProductionPhoneAppVerificationContext = Readonly<{
  hostname: string;
  nodeEnvironment: string | undefined;
  token: string | null;
  webdriver: boolean;
}>;

export type PhoneAppVerificationLease = Readonly<{
  auth: Auth;
  release: () => void;
}>;

export class FirebaseClientConfigurationError extends Error {
  readonly code = "auth/client-not-configured";

  constructor(readonly missingFields: readonly string[]) {
    super(
      `Firebase client configuration is missing: ${missingFields.join(", ")}`,
    );
    this.name = "FirebaseClientConfigurationError";
  }
}

function assertBrowser(): void {
  if (typeof window === "undefined") {
    throw new Error("Firebase Auth is only available in the browser.");
  }
}

export function getFirebaseClientApp(): FirebaseApp {
  assertBrowser();

  if (!firebaseClientConfigStatus.configured) {
    throw new FirebaseClientConfigurationError(
      firebaseClientConfigStatus.missing,
    );
  }

  return getApps().length > 0
    ? getApp()
    : initializeApp(firebaseClientConfig);
}

export function shouldDisablePhoneAppVerification(
  nodeEnvironment: string | undefined,
  testMode: string | undefined,
): boolean {
  return nodeEnvironment !== "production" && testMode === "1";
}

async function sha256Hex(value: string): Promise<string | null> {
  try {
    const digest = await globalThis.crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(value),
    );
    return Array.from(new Uint8Array(digest), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  } catch {
    return null;
  }
}

export async function shouldDisableProductionPhoneAppVerification(
  context: ProductionPhoneAppVerificationContext,
  expectedTokenSha256 = M3_PHONE_AUTH_TEST_TOKEN_SHA256,
): Promise<boolean> {
  if (
    context.nodeEnvironment !== "production" ||
    context.hostname !== PHONE_AUTH_TEST_PRODUCTION_HOSTNAME ||
    context.webdriver !== true ||
    !context.token
  ) {
    return false;
  }

  return (await sha256Hex(context.token)) === expectedTokenSha256;
}

export function getFirebaseAuth(): Auth {
  const auth = getAuth(getFirebaseClientApp());
  if (
    shouldDisablePhoneAppVerification(
      process.env.NODE_ENV,
      process.env.NEXT_PUBLIC_FIREBASE_AUTH_TEST_MODE,
    )
  ) {
    auth.settings.appVerificationDisabledForTesting = true;
  }
  return auth;
}

export async function acquirePhoneAppVerificationLease(): Promise<PhoneAppVerificationLease> {
  const auth = getFirebaseAuth();
  const nodeEnvironment = process.env.NODE_ENV;

  if (nodeEnvironment !== "production") {
    return { auth, release: () => undefined };
  }

  const hostname = window.location.hostname;
  const webdriver = window.navigator.webdriver === true;
  let token: string | null = null;

  if (hostname === PHONE_AUTH_TEST_PRODUCTION_HOSTNAME && webdriver) {
    token = consumePhoneAuthTestTokenMarker(window.sessionStorage);
  }

  const productionTestMode =
    await shouldDisableProductionPhoneAppVerification({
      hostname,
      nodeEnvironment,
      token,
      webdriver,
    });

  if (productionTestMode) {
    auth.settings.appVerificationDisabledForTesting = true;
  }

  let released = false;
  return {
    auth,
    release: () => {
      if (released) {
        return;
      }
      released = true;

      if (productionTestMode) {
        auth.settings.appVerificationDisabledForTesting = false;
      }
    },
  };
}
