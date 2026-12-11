"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { onIdTokenChanged, type User } from "firebase/auth";

import { authErrorMessage } from "@/lib/auth-errors";
import {
  firebaseIdToken,
  signOutFromFirebase,
} from "@/lib/auth";
import {
  clearCaseApiAuth,
  configureCaseApiAuth,
} from "@/lib/case-api";
import { getFirebaseAuth } from "@/lib/firebase";

const TOKEN_REFRESH_INTERVAL_MS = 50 * 60 * 1_000;

export type AuthStatus =
  | "loading"
  | "authenticated"
  | "unauthenticated"
  | "error";

export type AuthContextValue = Readonly<{
  status: AuthStatus;
  user: User | null;
  idToken: string | null;
  error: string | null;
  refreshIdToken: () => Promise<string | null>;
  signOut: () => Promise<void>;
}>;

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const parent = useContext(AuthContext);
  if (parent) {
    return children;
  }

  return <AuthProviderState>{children}</AuthProviderState>;
}

function AuthProviderState({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<User | null>(null);
  const [idToken, setIdToken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const authEpochRef = useRef(0);
  const currentUserRef = useRef<User | null>(null);

  useEffect(() => {
    let active = true;
    let tokenRequest = 0;
    let unsubscribe: () => void = () => undefined;

    try {
      unsubscribe = onIdTokenChanged(
        getFirebaseAuth(),
        (nextUser) => {
          if (!active) {
            return;
          }
          const request = ++tokenRequest;
          const authEpoch = ++authEpochRef.current;
          currentUserRef.current = nextUser;
          clearCaseApiAuth();
          setUser(nextUser);
          setError(null);

          if (!nextUser) {
            setIdToken(null);
            setStatus("unauthenticated");
            return;
          }

          void firebaseIdToken(nextUser)
            .then((token) => {
              if (
                !active ||
                request !== tokenRequest ||
                authEpoch !== authEpochRef.current ||
                currentUserRef.current !== nextUser
              ) {
                return;
              }
              configureCaseApiAuth(async (forceRefresh = false) => {
                if (
                  !active ||
                  request !== tokenRequest ||
                  authEpoch !== authEpochRef.current ||
                  currentUserRef.current !== nextUser
                ) {
                  throw new Error("The authenticated user changed.");
                }
                const currentToken = await firebaseIdToken(
                  nextUser,
                  forceRefresh,
                );
                if (
                  !active ||
                  request !== tokenRequest ||
                  authEpoch !== authEpochRef.current ||
                  currentUserRef.current !== nextUser
                ) {
                  throw new Error("The authenticated user changed.");
                }
                return currentToken;
              });
              setIdToken(token);
              setStatus("authenticated");
            })
            .catch((tokenError: unknown) => {
              if (
                !active ||
                request !== tokenRequest ||
                authEpoch !== authEpochRef.current ||
                currentUserRef.current !== nextUser
              ) {
                return;
              }
              currentUserRef.current = null;
              authEpochRef.current += 1;
              clearCaseApiAuth();
              setUser(null);
              setIdToken(null);
              setError(authErrorMessage(tokenError));
              setStatus("error");
            });
        },
        (observerError) => {
          if (!active) {
            return;
          }
          tokenRequest += 1;
          currentUserRef.current = null;
          authEpochRef.current += 1;
          setUser(null);
          setIdToken(null);
          clearCaseApiAuth();
          setError(authErrorMessage(observerError));
          setStatus("error");
        },
      );
    } catch (setupError) {
      currentUserRef.current = null;
      authEpochRef.current += 1;
      clearCaseApiAuth();
      setUser(null);
      setIdToken(null);
      setError(authErrorMessage(setupError));
      setStatus("error");
    }

    return () => {
      active = false;
      tokenRequest += 1;
      currentUserRef.current = null;
      authEpochRef.current += 1;
      unsubscribe();
      clearCaseApiAuth();
    };
  }, []);

  const refreshIdToken = useCallback(async (): Promise<string | null> => {
    const refreshUser = currentUserRef.current;
    const authEpoch = authEpochRef.current;
    if (!refreshUser) {
      setIdToken(null);
      return null;
    }

    try {
      const token = await firebaseIdToken(refreshUser, true);
      if (
        currentUserRef.current !== refreshUser ||
        authEpochRef.current !== authEpoch
      ) {
        return null;
      }
      setIdToken(token);
      setError(null);
      setStatus("authenticated");
      return token;
    } catch (refreshError) {
      if (
        currentUserRef.current !== refreshUser ||
        authEpochRef.current !== authEpoch
      ) {
        return null;
      }
      const message = authErrorMessage(refreshError);
      setIdToken(null);
      setError(message);
      setStatus("error");
      throw refreshError;
    }
  }, []);

  useEffect(() => {
    if (!user) {
      return;
    }

    const interval = window.setInterval(() => {
      void refreshIdToken().catch(() => undefined);
    }, TOKEN_REFRESH_INTERVAL_MS);

    return () => window.clearInterval(interval);
  }, [refreshIdToken, user]);

  const signOut = useCallback(async (): Promise<void> => {
    await signOutFromFirebase();
    currentUserRef.current = null;
    authEpochRef.current += 1;
    clearCaseApiAuth();
    setUser(null);
    setIdToken(null);
    setError(null);
    setStatus("unauthenticated");
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      idToken,
      error,
      refreshIdToken,
      signOut,
    }),
    [error, idToken, refreshIdToken, signOut, status, user],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used inside AuthProvider.");
  }
  return context;
}

export function useAuthToken(): Pick<
  AuthContextValue,
  "idToken" | "status" | "refreshIdToken"
> {
  const { idToken, status, refreshIdToken } = useAuth();
  return { idToken, status, refreshIdToken };
}
