import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  APP_NAV_ITEMS,
  isAppNavItemActive,
} from "@/components/app/app-navigation";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("authenticated app navigation", () => {
  it("keeps direct routes to home, the case file, DS-160, history, and interview setup", () => {
    expect(APP_NAV_ITEMS).toEqual([
      { href: "/app", label: "Home" },
      { href: "/app/intake", label: "Case file" },
      { href: "/app/ds-160", label: "DS-160" },
      { href: "/app/history", label: "History" },
      { href: "/app/pre-interview", label: "Start interview" },
    ]);
  });

  it("marks exactly one current destination for every app route", () => {
    expect(
      APP_NAV_ITEMS.map((item) =>
        isAppNavItemActive("/app", item.href),
      ),
    ).toEqual([true, false, false, false, false]);
    expect(
      APP_NAV_ITEMS.map((item) =>
        isAppNavItemActive("/app/intake/review", item.href),
      ),
    ).toEqual([false, true, false, false, false]);
    expect(
      APP_NAV_ITEMS.map((item) =>
        isAppNavItemActive("/app/ds-160/personal", item.href),
      ),
    ).toEqual([false, false, true, false, false]);
    expect(
      APP_NAV_ITEMS.map((item) =>
        isAppNavItemActive("/app/history", item.href),
      ),
    ).toEqual([false, false, false, true, false]);
    expect(
      APP_NAV_ITEMS.map((item) =>
        isAppNavItemActive("/app/pre-interview", item.href),
      ),
    ).toEqual([false, false, false, false, true]);
  });

  it("renders one shared shell with case readiness and an identified logout menu", () => {
    const layout = source("../app/app/layout.tsx");
    const shell = source("../components/app/app-shell.tsx");

    expect(layout).toContain("<AppShell>{children}</AppShell>");
    expect(shell).toContain('<Brand href="/app" />');
    expect(shell).toContain('href="#main-content"');
    expect(shell).toContain('aria-current={active ? "page" : undefined}');
    expect(shell).toContain('aria-haspopup="dialog"');
    expect(shell).toContain("applicantLabel(user)");
    expect(shell).toContain("getCurrentReview()");
    expect(shell).toContain("<SignOutButton");
    expect(shell).toContain('label="Log out"');
  });
});
