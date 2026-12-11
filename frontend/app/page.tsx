import { ArrowRight } from "lucide-react";
import Link from "next/link";

import { Brand } from "@/components/brand";
import { WindowPreview } from "@/components/design/window-preview";

export default function HomePage() {
  return (
    <div className="flex min-h-[100dvh] flex-col bg-paper">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>

      <header className="border-b border-line">
        <div className="mx-auto flex h-16 w-full max-w-[1120px] items-center justify-between px-4 sm:px-6">
          <Brand />
          <Link
            className="inline-flex min-h-11 items-center rounded-[6px] px-3 text-[0.875rem]/5 font-medium text-ink-2 transition-colors duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:bg-surface-sunk hover:text-ink sm:min-h-10"
            href="/login"
          >
            Sign in
          </Link>
        </div>
      </header>

      <main
        className="page-enter flex flex-1 items-center py-8 sm:py-12 lg:py-16"
        id="main-content"
      >
        <div className="mx-auto grid w-full max-w-[1120px] items-center gap-12 px-4 sm:px-6 lg:grid-cols-[1.18fr_0.82fr] lg:gap-20">
          <section aria-labelledby="landing-title" className="max-w-[680px]">
            <p className="micro-label mb-5">F1 visa interview practice</p>
            <h1
              className="max-w-[660px] font-display text-[3rem]/[0.98] font-semibold tracking-[-0.02em] text-ink sm:text-[4.5rem]/[0.95]"
              id="landing-title"
            >
              The window is brutal. Practice makes it boring.
            </h1>
            <p className="mt-7 max-w-[58ch] text-[1rem]/[1.6] text-ink-2 sm:text-[1.125rem]/[1.6]">
              Rehearse against your own case file, then see which answer held up,
              where your story changed, and what to say more clearly next time.
            </p>
            <Link
              className="mt-9 inline-flex min-h-11 items-center justify-center gap-2 rounded-[6px] bg-accent px-5 text-[0.875rem]/5 font-medium text-accent-ink transition-[background-color,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:bg-accent/90 active:translate-y-px sm:min-h-10"
              href="/login"
            >
              Try your first interview
              <ArrowRight aria-hidden="true" size={18} strokeWidth={1.5} />
            </Link>
          </section>

          <div className="mx-auto w-full max-w-[380px] lg:mx-0 lg:justify-self-end">
            <WindowPreview
              description="A focused F1 interview, grounded in your case file."
              eyebrow="The window"
              title="Your officer is waiting"
            />
          </div>
        </div>
      </main>

      <footer className="border-t border-line">
        <div className="mx-auto flex w-full max-w-[1120px] flex-col gap-2 px-4 py-6 text-[0.75rem]/5 text-ink-2 sm:px-6 lg:flex-row lg:items-center lg:justify-between">
          <p>
            VisaVoice is a practice simulation and is not affiliated with any
            government.
          </p>
          <p>Simulated outcomes do not predict real visa decisions.</p>
        </div>
      </footer>
    </div>
  );
}
