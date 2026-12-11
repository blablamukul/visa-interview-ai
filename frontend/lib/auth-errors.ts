const AUTH_ERROR_MESSAGES: Readonly<Record<string, string>> = Object.freeze({
  "auth/app-not-authorized":
    "This domain is not authorized for sign-in. Check the Firebase project settings.",
  "auth/captcha-check-failed":
    "The reCAPTCHA check expired. Send a new code and try again.",
  "auth/client-not-configured":
    "Firebase sign-in is not configured for this environment.",
  "auth/code-expired": "That code has expired. Send a new code and try again.",
  "auth/internal-error": "Sign-in could not be completed. Try again.",
  "auth/invalid-app-credential":
    "The reCAPTCHA check could not be verified. Send a new code and try again.",
  "auth/invalid-api-key":
    "Firebase sign-in is not configured for this environment.",
  "auth/invalid-credential":
    "The email or password does not match a test account.",
  "auth/invalid-email": "Enter a valid email address.",
  "auth/invalid-phone-number":
    "Enter a valid 10-digit Indian mobile number.",
  "auth/invalid-verification-code":
    "That code is not correct. Check the six digits and try again.",
  "auth/missing-password": "Enter the test account password.",
  "auth/network-request-failed":
    "The network request failed. Check your connection and try again.",
  "auth/operation-not-allowed":
    "This sign-in method is not enabled for this Firebase project.",
  "auth/popup-blocked":
    "Your browser blocked the Google sign-in window. Allow pop-ups and try again.",
  "auth/popup-closed-by-user":
    "Google sign-in was closed before it finished.",
  "auth/too-many-requests":
    "Too many attempts were made from this device. Wait a few minutes and try again.",
  "auth/unauthorized-domain":
    "This domain is not authorized for sign-in. Check the Firebase project settings.",
  "auth/user-disabled": "This account has been disabled.",
  "auth/user-not-found":
    "The email or password does not match a test account.",
  "auth/weak-password": "The test account password is not valid.",
  "auth/wrong-password":
    "The email or password does not match a test account.",
});

type ErrorWithCode = Readonly<{ code?: unknown; message?: unknown }>;

export function authErrorMessage(error: unknown): string {
  if (error instanceof Error && !extractErrorCode(error)) {
    if (error.message === "Enter a valid 10-digit Indian mobile number.") {
      return error.message;
    }
  }

  const code = extractErrorCode(error);
  return (
    (code ? AUTH_ERROR_MESSAGES[code] : undefined) ??
    "Sign-in could not be completed. Try again."
  );
}

function extractErrorCode(error: unknown): string | null {
  if (typeof error !== "object" || error === null) {
    return null;
  }
  const code = (error as ErrorWithCode).code;
  return typeof code === "string" ? code : null;
}
