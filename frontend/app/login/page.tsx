import type { Metadata } from "next";

import { Brand } from "@/components/brand";
import { AuthProvider } from "@/components/auth/auth-provider";
import { LoginCard } from "@/components/auth/login-card";
import { safeAuthRedirect } from "@/lib/auth-redirect";

export const metadata: Metadata = {
  title: "Sign in",
};

type LoginPageProps = Readonly<{
  searchParams: Promise<Readonly<{ next?: string | string[] }>>;
}>;

export default async function LoginPage({ searchParams }: LoginPageProps) {
  const params = await searchParams;
  const requestedNext = Array.isArray(params.next) ? params.next[0] : params.next;
  const nextPath = safeAuthRedirect(requestedNext);

  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <main
        className="page-enter grid min-h-[100dvh] place-items-center bg-paper px-4 py-8 sm:px-6 sm:py-12"
        id="main-content"
      >
        <section
          aria-labelledby="login-title"
          className="w-full max-w-[440px] rounded-[10px] border border-line bg-surface p-6 shadow-[0_1px_2px_rgb(29_27_22/0.05)] sm:p-8"
        >
          <Brand />
          <header className="mt-10 border-b border-line pb-6">
            <p className="micro-label">Your case file</p>
            <h1
              className="mt-2 font-display text-[2.25rem]/[1.02] font-semibold tracking-[-0.02em] text-ink"
              id="login-title"
            >
              Sign in
            </h1>
          </header>
          <AuthProvider>
            <LoginCard nextPath={nextPath} />
          </AuthProvider>
        </section>
      </main>
    </>
  );
}
