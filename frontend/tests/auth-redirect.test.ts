import { describe, expect, it } from "vitest";

import {
  DEFAULT_AUTH_REDIRECT,
  safeAuthRedirect,
  safeAuthRedirectFromLocation,
} from "@/lib/auth-redirect";

describe("post-auth redirects", () => {
  it("preserves safe same-origin application paths", () => {
    expect(safeAuthRedirect("/app/intake?step=documents#upload")).toBe(
      "/app/intake?step=documents#upload",
    );
  });

  it("preserves protected-route plan, session, realism, and hash state", () => {
    const nextPath = safeAuthRedirectFromLocation("/app/pre-interview", {
      pathname: "/app/pre-interview",
      search: "?plan=plan-42&session=session-17&realism=full",
      hash: "#mic-check",
    });
    const loginUrl = new URL(
      `/login?next=${encodeURIComponent(nextPath)}`,
      "https://visavoice.local",
    );

    expect(safeAuthRedirect(loginUrl.searchParams.get("next"))).toBe(
      "/app/pre-interview?plan=plan-42&session=session-17&realism=full#mic-check",
    );
  });

  it("falls back to the router pathname when browser location is unavailable", () => {
    expect(safeAuthRedirectFromLocation("/app/intake")).toBe("/app/intake");
  });

  it("rejects external, protocol-relative, and login-loop targets", () => {
    expect(safeAuthRedirect("https://attacker.example/path")).toBe(
      DEFAULT_AUTH_REDIRECT,
    );
    expect(safeAuthRedirect("//attacker.example/path")).toBe(
      DEFAULT_AUTH_REDIRECT,
    );
    expect(safeAuthRedirect("/\\attacker.example/path")).toBe(
      DEFAULT_AUTH_REDIRECT,
    );
    expect(safeAuthRedirect("/login?next=/app")).toBe(DEFAULT_AUTH_REDIRECT);
  });
});
