import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

describe("protected application layout", () => {
  it("mounts one root auth provider and guards authenticated routes", () => {
    const rootLayout = readFileSync(
      new URL("../app/layout.tsx", import.meta.url),
      "utf8",
    );
    const appLayout = readFileSync(
      new URL("../app/app/layout.tsx", import.meta.url),
      "utf8",
    );
    const loginPage = readFileSync(
      new URL("../app/login/page.tsx", import.meta.url),
      "utf8",
    );
    const interviewPage = readFileSync(
      new URL("../app/interview/page.tsx", import.meta.url),
      "utf8",
    );
    const authProvider = readFileSync(
      new URL("../components/auth/auth-provider.tsx", import.meta.url),
      "utf8",
    );
    const requireAuth = readFileSync(
      new URL("../components/auth/require-auth.tsx", import.meta.url),
      "utf8",
    );

    expect(rootLayout).toContain("<AuthProvider>{children}</AuthProvider>");
    expect(appLayout).toContain("<RequireAuth>");
    expect(appLayout).toContain("<AppShell>{children}</AppShell>");
    expect(interviewPage).toContain("<RequireAuth>");
    expect(rootLayout).not.toContain("<RequireAuth>");
    expect(loginPage).toContain("<AuthProvider>");
    expect(requireAuth).toContain("<AuthProvider>");
    expect(authProvider).toContain("const parent = useContext(AuthContext)");
    expect(authProvider).toContain("if (parent)");
  });

  it("keeps the protected journey intact across login and dashboard entry", () => {
    const requireAuth = readFileSync(
      new URL("../components/auth/require-auth.tsx", import.meta.url),
      "utf8",
    );
    const appPage = readFileSync(
      new URL("../app/app/page.tsx", import.meta.url),
      "utf8",
    );
    const appJourney = readFileSync(
      new URL("../components/pre-interview/app-journey.tsx", import.meta.url),
      "utf8",
    );

    expect(requireAuth).toContain(
      "safeAuthRedirectFromLocation(pathname, window.location)",
    );
    expect(appPage).toContain("<AppJourney pendingReportId=");
    expect(appJourney).toContain("getCurrentReview()");
    expect(appJourney).toContain("href={journey.href}");
    expect(appPage).not.toContain('href="/login"');
  });

  it("keeps ready case files editable and re-extractable from the dashboard", () => {
    const appJourney = readFileSync(
      new URL("../components/pre-interview/app-journey.tsx", import.meta.url),
      "utf8",
    );

    expect(appJourney).toContain('href="/app/intake"');
    expect(appJourney).toContain("Update case file");
    expect(appJourney).toContain("re-run extraction");
  });

  it(
    "sources interview authentication from the root provider, never URL parameters",
    () => {
      const interviewPage = readFileSync(
        new URL("../app/interview/page.tsx", import.meta.url),
        "utf8",
      );
      const interviewRoom = readFileSync(
        new URL("../components/interview/interview-room.tsx", import.meta.url),
        "utf8",
      );
      const interviewE2e = readFileSync(
        new URL("../e2e/interview-audio-path.spec.ts", import.meta.url),
        "utf8",
      );

      expect(interviewPage).not.toContain("params.token");
      expect(interviewRoom).toContain("const { idToken } = useAuthToken();");
      expect(interviewRoom).toContain("token: idToken ?? undefined");
      expect(interviewE2e).toContain("VISAVOICE_TEST_EMAIL");
      expect(interviewE2e).toContain("VISAVOICE_TEST_PASSWORD");
      expect(interviewE2e).not.toContain('searchParams.set("token"');
    },
  );

  it("binds the case API to the active Firebase user and clears it safely", () => {
    const authProvider = readFileSync(
      new URL("../components/auth/auth-provider.tsx", import.meta.url),
      "utf8",
    );

    expect(authProvider).toContain(
      "configureCaseApiAuth(async (forceRefresh = false) =>",
    );
    expect(authProvider).toMatch(
      /firebaseIdToken\(\s*nextUser,\s*forceRefresh,\s*\)/,
    );
    expect(authProvider).toMatch(
      /if \(!nextUser\) \{[\s\S]*?setIdToken\(null\);[\s\S]*?setStatus\("unauthenticated"\)/,
    );
    expect(authProvider).toMatch(
      /return \(\) => \{[\s\S]*?unsubscribe\(\);[\s\S]*?clearCaseApiAuth\(\);/,
    );
    expect(authProvider).toMatch(
      /await signOutFromFirebase\(\);[\s\S]*?clearCaseApiAuth\(\);/,
    );
  });
});
