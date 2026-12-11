"use client";

import { useEffect, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";

import {
  AuthProvider,
  useAuth,
} from "@/components/auth/auth-provider";
import { safeAuthRedirectFromLocation } from "@/lib/auth-redirect";

type RequireAuthProps = Readonly<{
  children: ReactNode;
  fallback?: ReactNode;
}>;

const defaultFallback = (
  <div
    aria-live="polite"
    className="grid min-h-[40dvh] place-items-center text-[14px]/[20px] text-ink-2"
    role="status"
  >
    Checking your account
  </div>
);

export function RequireAuth({
  children,
  fallback = defaultFallback,
}: RequireAuthProps) {
  return (
    <AuthProvider>
      <RequireAuthConsumer fallback={fallback}>{children}</RequireAuthConsumer>
    </AuthProvider>
  );
}

function RequireAuthConsumer({
  children,
  fallback,
}: Required<RequireAuthProps>) {
  const pathname = usePathname();
  const router = useRouter();
  const { error, status, user } = useAuth();

  useEffect(() => {
    if (status !== "unauthenticated") {
      return;
    }
    const next = safeAuthRedirectFromLocation(pathname, window.location);
    router.replace(`/login?next=${encodeURIComponent(next)}`);
  }, [pathname, router, status]);

  if (status === "error") {
    return (
      <div
        className="mx-auto max-w-md rounded-xl border border-bad/30 bg-bad-soft p-4 text-[14px]/[20px] text-bad"
        role="alert"
      >
        {error ?? "Your account could not be checked. Reload and try again."}
      </div>
    );
  }

  if (status !== "authenticated" || !user) {
    return fallback;
  }

  return children;
}
