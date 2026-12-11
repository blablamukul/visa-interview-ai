export type FirebaseClientConfig = Readonly<{
  apiKey: string;
  authDomain: string;
  projectId: string;
  storageBucket: string;
  messagingSenderId: string;
  appId: string;
  measurementId?: string;
}>;

export const firebaseClientConfig: FirebaseClientConfig = Object.freeze({
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY ?? "",
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN ?? "",
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ?? "",
  storageBucket: process.env.NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET ?? "",
  messagingSenderId:
    process.env.NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID ?? "",
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID ?? "",
  measurementId: process.env.NEXT_PUBLIC_FIREBASE_MEASUREMENT_ID || undefined,
});

const requiredFields = [
  "apiKey",
  "authDomain",
  "projectId",
  "storageBucket",
  "messagingSenderId",
  "appId",
] as const satisfies readonly (keyof FirebaseClientConfig)[];

export function getMissingFirebaseClientFields(
  config: FirebaseClientConfig,
): (typeof requiredFields)[number][] {
  return requiredFields.filter((field) => config[field].trim().length === 0);
}

export const firebaseClientConfigStatus = Object.freeze({
  configured: getMissingFirebaseClientFields(firebaseClientConfig).length === 0,
  missing: getMissingFirebaseClientFields(firebaseClientConfig),
});
