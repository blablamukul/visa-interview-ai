import {
  GoogleAuthProvider,
  RecaptchaVerifier,
  getIdToken,
  signInWithEmailAndPassword,
  signInWithPhoneNumber,
  signInWithPopup,
  signOut,
  type Auth,
  type ConfirmationResult,
  type User,
  type UserCredential,
} from "firebase/auth";

import { toIndianE164Phone } from "@/lib/auth-phone";
import {
  acquirePhoneAppVerificationLease,
  getFirebaseAuth,
} from "@/lib/firebase";

const googleProvider = new GoogleAuthProvider();
googleProvider.setCustomParameters({ prompt: "select_account" });

export type PhoneOtpConfirmation = ConfirmationResult;

type PhoneRecaptchaLease = Readonly<{
  auth: Auth;
  release: () => void;
}>;

const phoneRecaptchaLeases = new WeakMap<
  RecaptchaVerifier,
  PhoneRecaptchaLease
>();

export async function createPhoneRecaptcha(
  container: HTMLElement | string,
): Promise<RecaptchaVerifier> {
  const lease = await acquirePhoneAppVerificationLease();
  try {
    const verifier = new RecaptchaVerifier(lease.auth, container, {
      size: "invisible",
    });
    phoneRecaptchaLeases.set(verifier, lease);
    return verifier;
  } catch (error) {
    lease.release();
    throw error;
  }
}

export function signInWithGoogle(): Promise<UserCredential> {
  return signInWithPopup(getFirebaseAuth(), googleProvider);
}

export async function requestPhoneOtp(
  mobile: string,
  verifier: RecaptchaVerifier,
): Promise<PhoneOtpConfirmation> {
  const lease = phoneRecaptchaLeases.get(verifier);
  try {
    return await signInWithPhoneNumber(
      lease?.auth ?? getFirebaseAuth(),
      toIndianE164Phone(mobile),
      verifier,
    );
  } finally {
    phoneRecaptchaLeases.delete(verifier);
    lease?.release();
  }
}

export function confirmPhoneOtp(
  confirmation: PhoneOtpConfirmation,
  code: string,
): Promise<UserCredential> {
  return confirmation.confirm(code);
}

export function signInWithTestAccount(
  email: string,
  password: string,
): Promise<UserCredential> {
  return signInWithEmailAndPassword(
    getFirebaseAuth(),
    email.trim(),
    password,
  );
}

export function firebaseIdToken(
  user: User,
  forceRefresh = false,
): Promise<string> {
  return getIdToken(user, forceRefresh);
}

export function signOutFromFirebase(): Promise<void> {
  return signOut(getFirebaseAuth());
}
