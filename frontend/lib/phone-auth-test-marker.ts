export const PHONE_AUTH_TEST_PRODUCTION_HOSTNAME =
  "203-0-113-10.sslip.io";

export const PHONE_AUTH_TEST_TOKEN_SESSION_KEY =
  "visavoice:m3-phone-auth-test-token";

export const PHONE_AUTH_TEST_CONSUMED_SESSION_KEY =
  "visavoice:m3-phone-auth-test-token-consumed";

type PhoneAuthTestMarkerStorage = Pick<
  Storage,
  "getItem" | "removeItem" | "setItem"
>;

export type PhoneAuthTestMarkerInstall = Readonly<{
  consumedSessionKey: string;
  productionHostname: string;
  token: string;
  tokenSessionKey: string;
}>;

export function phoneAuthTestMarkerInstall(
  token: string,
): PhoneAuthTestMarkerInstall {
  return {
    consumedSessionKey: PHONE_AUTH_TEST_CONSUMED_SESSION_KEY,
    productionHostname: PHONE_AUTH_TEST_PRODUCTION_HOSTNAME,
    token,
    tokenSessionKey: PHONE_AUTH_TEST_TOKEN_SESSION_KEY,
  };
}

export function installPhoneAuthTestTokenMarker({
  consumedSessionKey,
  productionHostname,
  token,
  tokenSessionKey,
}: PhoneAuthTestMarkerInstall): boolean {
  if (
    window.top !== window ||
    window.location.hostname !== productionHostname ||
    window.navigator.webdriver !== true
  ) {
    return false;
  }

  try {
    if (window.sessionStorage.getItem(consumedSessionKey) === "1") {
      window.sessionStorage.removeItem(tokenSessionKey);
      return false;
    }
    window.sessionStorage.setItem(tokenSessionKey, token);
    return true;
  } catch {
    return false;
  }
}

export function consumePhoneAuthTestTokenMarker(
  storage: PhoneAuthTestMarkerStorage,
): string | null {
  try {
    if (storage.getItem(PHONE_AUTH_TEST_CONSUMED_SESSION_KEY) === "1") {
      storage.removeItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY);
      return null;
    }

    const token = storage.getItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY);
    if (token === null) {
      return null;
    }

    storage.setItem(PHONE_AUTH_TEST_CONSUMED_SESSION_KEY, "1");
    storage.removeItem(PHONE_AUTH_TEST_TOKEN_SESSION_KEY);
    return token;
  } catch {
    return null;
  }
}
