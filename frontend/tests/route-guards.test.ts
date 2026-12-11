import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { safeAuthRedirectFromLocation } from "@/lib/auth-redirect";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("sensitive route guards", () => {
  it("protects every admin route with the backend-role boundary", () => {
    const adminLayout = source("../app/admin/layout.tsx");
    const adminGuard = source(
      "../components/auth/require-superadmin.tsx",
    );

    expect(adminLayout).toContain(
      "<RequireSuperadmin>{children}</RequireSuperadmin>",
    );
    expect(adminGuard).toContain("fetchAuthenticatedUser({");
    expect(adminGuard).toContain(
      "hasVerifiedSuperadminRole(authenticatedUser, firebaseUid)",
    );
    expect(adminGuard).not.toContain("NEXT_PUBLIC_ADMIN");
    expect(adminGuard).toContain("This area is restricted");
    expect(adminGuard).toContain("Return to dashboard");
  });

  it("requires Firebase auth for processing and preserves its session query", () => {
    const processingPage = source(
      "../app/interview/processing/page.tsx",
    );
    const nextPath = safeAuthRedirectFromLocation("/interview/processing", {
      pathname: "/interview/processing",
      search: "?session=session-23&answers=17&partial=1",
      hash: "",
    });

    expect(processingPage).toContain("<RequireAuth>");
    expect(processingPage).toContain("sessionId={sessionId}");
    expect(nextPath).toBe(
      "/interview/processing?session=session-23&answers=17&partial=1",
    );
  });
});
