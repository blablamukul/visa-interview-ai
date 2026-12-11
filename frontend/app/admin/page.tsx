import type { Metadata } from "next";
import { Activity, Database, ShieldCheck, SlidersHorizontal } from "lucide-react";

import { Brand } from "@/components/brand";
import { StatusChip } from "@/components/status-chip";

export const metadata: Metadata = {
  title: "Superadmin",
};

const navItems = [
  { label: "Overview", icon: Activity },
  { label: "Sessions", icon: Database },
  { label: "Configuration", icon: SlidersHorizontal },
] as const;

export default function AdminPage() {
  return (
    <div className="min-h-[100dvh] lg:grid lg:grid-cols-[220px_1fr]">
      <aside className="border-b border-line bg-surface px-4 py-4 lg:border-r lg:border-b-0 lg:px-5 lg:py-6">
        <div className="flex items-center justify-between gap-4 lg:block">
          <Brand />
          <StatusChip>Superadmin</StatusChip>
        </div>
        <nav aria-label="Admin sections" className="mt-5 lg:mt-10">
          <ul className="flex flex-wrap gap-2 lg:grid">
            {navItems.map(({ icon: Icon, label }, index) => (
              <li key={label}>
                <span
                  aria-current={index === 0 ? "page" : undefined}
                  className={`flex min-h-10 items-center gap-2 rounded-lg px-3 text-[13px]/[18px] font-medium ${
                    index === 0
                      ? "bg-accent-soft text-accent"
                      : "text-ink-2"
                  }`}
                >
                  <Icon aria-hidden="true" size={17} strokeWidth={1.5} />
                  {label}
                </span>
              </li>
            ))}
          </ul>
        </nav>
      </aside>

      <main className="page-enter px-4 py-10 sm:px-6 lg:px-8 lg:py-12">
        <div className="mx-auto w-full max-w-[900px]">
          <div className="flex flex-col gap-4 border-b border-line pb-6 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <p className="micro-label mb-3">Operations</p>
              <h1 className="text-[28px]/[32px] font-semibold tracking-[-0.02em]">
                Admin shell
              </h1>
              <p className="mt-3 max-w-[56ch] text-ink-2">
                The bootstrap route is in place. Live controls and inspection
                tools connect after the interview runtime is verified.
              </p>
            </div>
            <StatusChip tone="accent">Frontend healthy</StatusChip>
          </div>

          <section aria-labelledby="services-title" className="mt-8">
            <div className="mb-3 flex items-center gap-2">
              <ShieldCheck
                aria-hidden="true"
                className="text-accent"
                size={18}
                strokeWidth={1.5}
              />
              <h2
                className="font-sans text-[15px]/[22px] font-semibold"
                id="services-title"
              >
                Bootstrap services
              </h2>
            </div>
            <div className="surface-card overflow-hidden">
              <dl className="divide-y divide-line text-[13px]/[18px]">
                {[
                  ["Application shell", "Ready"],
                  ["Local API rewrite", "Configured"],
                  ["Local WebSocket rewrite", "Configured"],
                  ["Firebase client environment", "Reserved"],
                ].map(([label, value]) => (
                  <div
                    className="grid grid-cols-[1fr_auto] gap-4 px-4 py-3.5 sm:px-5"
                    key={label}
                  >
                    <dt className="text-ink-2">{label}</dt>
                    <dd className="font-mono text-[12px]/[18px] text-ink tabular">
                      {value}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}
