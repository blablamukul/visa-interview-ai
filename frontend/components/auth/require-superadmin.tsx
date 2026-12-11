"use client";

import { useEffect, useState, type ReactNode } from "react";
import { LockKeyhole, RefreshCw, ShieldCheck } from "lucide-react";

import { Brand } from "@/components/brand";
import { ButtonLink } from "@/components/button-link";
import { useAuth } from "@/components/auth/auth-provider";
import { RequireAuth } from "@/components/auth/require-auth";
import { SignOutButton } from "@/components/auth/sign-out-button";
import {
  AuthIdentityError,
  fetchAuthenticatedUser,
  hasVerifiedSuperadminRole,
} from "@/lib/auth-identity";

type RequireSuperadminProps = Readonly<{
  children: ReactNode;
}>;

type AccessState = "checking" | "allowed" | "denied" | "error";

export function RequireSuperadmin({ children }: RequireSuperadminProps) {
  return (
    <RequireAuth fallback={<AdminAccessState state="checking" />}>
      <SuperadminRoleBoundary>{children}</SuperadminRoleBoundary>
    </RequireAuth>
  );
}

function SuperadminRoleBoundary({ children }: RequireSuperadminProps) {
  const { idToken, refreshIdToken, user } = useAuth();
  const firebaseUid = user?.uid ?? "";
  const [accessState, setAccessState] = useState<AccessState>("checking");
  const [retryKey, setRetryKey] = useState(0);

  useEffect(() => {
    if (!idToken || !firebaseUid) {
      return;
    }

    const controller = new AbortController();
    setAccessState("checking");

    void fetchAuthenticatedUser({
      getIdToken: async (forceRefresh = false) =>
        forceRefresh ? refreshIdToken() : idToken,
      signal: controller.signal,
    })
      .then((authenticatedUser) => {
        if (controller.signal.aborted) {
          return;
        }
        setAccessState(
          hasVerifiedSuperadminRole(authenticatedUser, firebaseUid)
            ? "allowed"
            : "denied",
        );
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        setAccessState(
          error instanceof AuthIdentityError && error.status === 403
            ? "denied"
            : "error",
        );
      });

    return () => controller.abort();
  }, [firebaseUid, idToken, refreshIdToken, retryKey]);

  if (accessState === "allowed") {
    return children;
  }

  return (
    <AdminAccessState
      onRetry={
        accessState === "error"
          ? () => setRetryKey((current) => current + 1)
          : undefined
      }
      state={accessState}
    />
  );
}

function AdminAccessState({
  onRetry,
  state,
}: Readonly<{
  onRetry?: () => void;
  state: Exclude<AccessState, "allowed">;
}>) {
  const checking = state === "checking";
  const denied = state === "denied";
  const Icon = checking ? ShieldCheck : LockKeyhole;

  return (
    <div className="flex min-h-[100dvh] flex-col bg-paper">
      <header className="border-b border-line">
        <div className="mx-auto flex h-16 w-full max-w-[1120px] items-center px-4 sm:px-6">
          <Brand />
        </div>
      </header>
      <main className="page-enter grid flex-1 place-items-center px-4 py-12 sm:px-6">
        <section
          aria-busy={checking}
          aria-labelledby="admin-access-title"
          className="surface-card w-full max-w-[520px] p-6 sm:p-8"
          role={checking ? "status" : "alert"}
        >
          <span className="flex size-10 items-center justify-center rounded-lg border border-line-strong bg-surface-sunk text-accent">
            <Icon aria-hidden="true" size={20} strokeWidth={1.5} />
          </span>
          <p className="micro-label mt-6">Administrator access</p>
          <h1
            className="mt-3 text-[28px]/[32px] font-semibold tracking-[-0.02em]"
            id="admin-access-title"
          >
            {checking
              ? "Checking your account"
              : denied
                ? "This area is restricted"
                : "Access could not be verified"}
          </h1>
          <p className="mt-4 max-w-[48ch] text-[14px]/[21px] text-ink-2">
            {checking
              ? "VisaVoice is confirming your administrator role with the account service."
              : denied
                ? "Your account is signed in, but its verified server role does not permit administrator access."
                : "The account service did not confirm access. No administrator information has been shown."}
          </p>

          {checking ? null : (
            <div className="mt-7 flex flex-wrap gap-2">
              <ButtonLink href="/app" variant="secondary">
                Return to dashboard
              </ButtonLink>
              {onRetry ? (
                <button
                  className="inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-4 text-[14px]/[20px] font-medium text-ink-2 transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10"
                  onClick={onRetry}
                  type="button"
                >
                  <RefreshCw aria-hidden="true" size={16} strokeWidth={1.5} />
                  Check again
                </button>
              ) : null}
              <SignOutButton />
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
