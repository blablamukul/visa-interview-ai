export type IdTokenAccessor = (
  forceRefresh?: boolean,
) => Promise<string | null>;

export type AuthenticatedUser = Readonly<{
  firebase_uid: string;
  user_id: string;
  org_id: string;
  email: string | null;
  email_verified: boolean;
  display_name: string | null;
  role: string;
}>;

type FetchAuthenticatedUserOptions = Readonly<{
  fetchImpl?: typeof fetch;
  getIdToken: IdTokenAccessor;
  signal?: AbortSignal;
}>;

export class AuthIdentityError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "AuthIdentityError";
    this.status = status;
  }
}

function parseAuthenticatedUser(value: unknown): AuthenticatedUser {
  if (!value || typeof value !== "object") {
    throw new AuthIdentityError(
      "The server returned an invalid account response.",
      502,
    );
  }

  const user = value as Record<string, unknown>;
  const validNullableString = (field: unknown) =>
    field === null || typeof field === "string";

  if (
    typeof user.firebase_uid !== "string" ||
    typeof user.user_id !== "string" ||
    typeof user.org_id !== "string" ||
    !validNullableString(user.email) ||
    typeof user.email_verified !== "boolean" ||
    !validNullableString(user.display_name) ||
    typeof user.role !== "string"
  ) {
    throw new AuthIdentityError(
      "The server returned an invalid account response.",
      502,
    );
  }

  return user as AuthenticatedUser;
}

async function requestAuthenticatedUser(
  idToken: string,
  fetchImpl: typeof fetch,
  signal?: AbortSignal,
): Promise<Response> {
  try {
    return await fetchImpl("/api/auth/me", {
      cache: "no-store",
      headers: {
        Accept: "application/json",
        Authorization: `Bearer ${idToken}`,
      },
      signal,
    });
  } catch (error) {
    if (signal?.aborted) {
      throw error;
    }
    throw new AuthIdentityError(
      "The account service could not be reached.",
      0,
    );
  }
}

async function requiredIdToken(
  getIdToken: IdTokenAccessor,
  forceRefresh: boolean,
): Promise<string> {
  let token: string | null;
  try {
    token = await getIdToken(forceRefresh);
  } catch {
    throw new AuthIdentityError(
      "Your sign-in could not be verified by the server.",
      401,
    );
  }

  const normalized = token?.trim();
  if (!normalized) {
    throw new AuthIdentityError(
      "Your sign-in could not be verified by the server.",
      401,
    );
  }
  return normalized;
}

export async function fetchAuthenticatedUser({
  fetchImpl = fetch,
  getIdToken,
  signal,
}: FetchAuthenticatedUserOptions): Promise<AuthenticatedUser> {
  let idToken = await requiredIdToken(getIdToken, false);
  let response = await requestAuthenticatedUser(idToken, fetchImpl, signal);

  if (response.status === 401) {
    idToken = await requiredIdToken(getIdToken, true);
    response = await requestAuthenticatedUser(idToken, fetchImpl, signal);
  }

  if (!response.ok) {
    throw new AuthIdentityError(
      response.status === 401
        ? "Your sign-in could not be verified by the server."
        : "Administrator access could not be checked.",
      response.status,
    );
  }

  try {
    return parseAuthenticatedUser(await response.json());
  } catch (error) {
    if (error instanceof AuthIdentityError) {
      throw error;
    }
    throw new AuthIdentityError(
      "The server returned an invalid account response.",
      502,
    );
  }
}

export function hasVerifiedSuperadminRole(
  authenticatedUser: AuthenticatedUser,
  firebaseUid: string,
): boolean {
  return (
    authenticatedUser.firebase_uid === firebaseUid &&
    authenticatedUser.email_verified &&
    authenticatedUser.email !== null &&
    authenticatedUser.email.trim().length > 0 &&
    authenticatedUser.role === "superadmin"
  );
}
