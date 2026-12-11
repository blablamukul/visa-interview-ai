"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ChevronDown } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { SignOutButton } from "@/components/auth/sign-out-button";
import {
  applicantInitials,
  applicantLabel,
} from "@/components/auth/user-label";
import { Brand } from "@/components/brand";
import { StatusChip } from "@/components/status-chip";
import {
  getConfiguredCaseApi,
  subscribeToCaseApi,
  type CaseApi,
  type CaseReviewResponse,
} from "@/lib/case-api";

import { APP_NAV_ITEMS, isAppNavItemActive } from "./app-navigation";

type CaseLoadState = "loading" | "ready" | "error";

type CaseLoad = Readonly<{
  ownerUid: string | null;
  review: CaseReviewResponse | null;
  state: CaseLoadState;
}>;

function completenessPercent(value: number): number {
  const percentage = value <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, Math.round(percentage)));
}

export function AppShell({ children }: Readonly<{ children: ReactNode }>) {
  const pathname = usePathname();
  const { user } = useAuth();
  const [api, setApi] = useState<CaseApi | null>(() => getConfiguredCaseApi());
  const [caseLoad, setCaseLoad] = useState<CaseLoad>({
    ownerUid: null,
    review: null,
    state: "loading",
  });
  const [profileOpen, setProfileOpen] = useState(false);
  const profileId = useId();
  const profileButtonRef = useRef<HTMLButtonElement>(null);
  const profileContainerRef = useRef<HTMLDivElement>(null);
  const userUid = user?.uid ?? null;

  useEffect(() => subscribeToCaseApi(setApi), []);

  useEffect(() => {
    if (!api || !userUid) {
      return;
    }

    let cancelled = false;
    setCaseLoad({ ownerUid: userUid, review: null, state: "loading" });
    void api
      .getCurrentReview()
      .then((review) => {
        if (!cancelled) {
          setCaseLoad({ ownerUid: userUid, review, state: "ready" });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCaseLoad({ ownerUid: userUid, review: null, state: "error" });
        }
      });

    return () => {
      cancelled = true;
    };
  }, [api, pathname, userUid]);

  useEffect(() => {
    setProfileOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (!profileOpen) {
      return;
    }

    function closeFromOutside(event: PointerEvent): void {
      if (
        event.target instanceof Node &&
        !profileContainerRef.current?.contains(event.target)
      ) {
        setProfileOpen(false);
      }
    }

    function closeFromKeyboard(event: KeyboardEvent): void {
      if (event.key === "Escape") {
        setProfileOpen(false);
        profileButtonRef.current?.focus();
      }
    }

    document.addEventListener("pointerdown", closeFromOutside);
    document.addEventListener("keydown", closeFromKeyboard);
    return () => {
      document.removeEventListener("pointerdown", closeFromOutside);
      document.removeEventListener("keydown", closeFromKeyboard);
    };
  }, [profileOpen]);

  const activeCaseLoad =
    caseLoad.ownerUid === userUid
      ? caseLoad
      : { ownerUid: userUid, review: null, state: "loading" as const };
  const caseFile = activeCaseLoad.review?.case_file ?? null;
  const completeness = caseFile
    ? completenessPercent(caseFile.completeness)
    : null;
  const caseLabel =
    activeCaseLoad.state === "loading"
      ? "Checking case file…"
      : activeCaseLoad.state === "error"
        ? "Case file unavailable"
        : `Case file · ${completeness ?? 0}%`;
  const compactCaseLabel =
    activeCaseLoad.state === "loading"
      ? "Checking…"
      : activeCaseLoad.state === "error"
        ? "Unavailable"
        : `Case · ${completeness ?? 0}%`;
  const caseReady = caseFile?.status === "ready";
  const userLabel = applicantLabel(user);
  const contactLabel = user?.email?.trim() || user?.phoneNumber?.trim() || null;

  return (
    <div className="min-h-[100dvh] bg-paper">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <header className="border-b border-line bg-paper">
        <div className="mx-auto grid w-full max-w-[1120px] grid-cols-[auto_minmax(0,1fr)_auto] items-center px-4 sm:h-16 sm:px-6">
          <div className="flex h-16 items-center">
            <Brand href="/app" />
          </div>

          <nav
            aria-label="Primary navigation"
            className="col-span-3 row-start-2 -mx-4 flex h-11 items-stretch gap-1 overflow-x-auto border-t border-line px-4 sm:col-span-1 sm:row-start-1 sm:mx-6 sm:h-16 sm:border-t-0 sm:px-0"
          >
            {APP_NAV_ITEMS.map((item) => {
              const active = isAppNavItemActive(pathname, item.href);
              return (
                <Link
                  aria-current={active ? "page" : undefined}
                  className={`relative inline-flex shrink-0 items-center rounded-sm px-3 text-[13px]/[18px] font-medium transition-colors duration-150 ease-out after:absolute after:inset-x-3 after:bottom-0 after:h-0.5 after:rounded-full after:bg-accent after:transition-opacity after:duration-150 ${
                    active
                      ? "text-accent after:opacity-100"
                      : "text-ink-2 after:opacity-0 hover:text-ink"
                  }`}
                  href={item.href}
                  key={item.href}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>

          <div
            className="relative col-start-3 row-start-1 flex h-16 items-center gap-2 sm:gap-3"
            ref={profileContainerRef}
          >
            <span aria-label={caseLabel} aria-live="polite" role="status">
              <StatusChip tone={caseReady ? "accent" : "neutral"}>
                <span className="sm:hidden">{compactCaseLabel}</span>
                <span className="hidden sm:inline">{caseLabel}</span>
              </StatusChip>
            </span>
            <button
              aria-controls={profileId}
              aria-expanded={profileOpen}
              aria-haspopup="dialog"
              aria-label={`Open profile for ${userLabel}`}
              className="inline-flex size-11 shrink-0 items-center justify-center gap-1 rounded-lg text-ink-2 transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:w-auto sm:min-w-10 sm:px-0.5"
              onClick={() => setProfileOpen((open) => !open)}
              ref={profileButtonRef}
              type="button"
            >
              <span className="grid size-9 place-items-center rounded-full border border-line-strong bg-surface font-mono text-[11px]/[16px] font-medium tabular">
                {applicantInitials(user)}
              </span>
              <ChevronDown
                aria-hidden="true"
                className="hidden sm:block"
                size={14}
                strokeWidth={1.5}
              />
            </button>

            {profileOpen ? (
              <div
                aria-label="Profile"
                className="absolute right-0 top-28 z-20 w-72 max-w-[calc(100vw-2rem)] rounded-xl border border-line bg-surface p-2 shadow-[0_4px_16px_rgb(22_21_15/0.08),0_1px_2px_rgb(22_21_15/0.04)] sm:top-15"
                id={profileId}
                role="dialog"
              >
                <div className="px-3 pb-3 pt-2">
                  <p className="micro-label">Signed in as</p>
                  <p className="mt-1 truncate text-[14px]/[20px] font-medium text-ink">
                    {userLabel}
                  </p>
                  {contactLabel && contactLabel !== userLabel ? (
                    <p className="mt-0.5 truncate text-[12px]/[18px] text-ink-2">
                      {contactLabel}
                    </p>
                  ) : null}
                </div>
                <div className="border-t border-line pt-1">
                  <SignOutButton
                    align="start"
                    className="w-full"
                    label="Log out"
                    pendingLabel="Logging out"
                  />
                </div>
              </div>
            ) : null}
          </div>
        </div>
      </header>
      {children}
    </div>
  );
}
