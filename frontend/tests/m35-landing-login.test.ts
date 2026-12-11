import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("M3.5 landing and login design contracts", () => {
  it("keeps the landing page to one message, one primary action, and the Window motif", () => {
    const landing = source("../app/page.tsx");
    const motif = source("../components/design/window-preview.tsx");

    expect(landing).toContain("F1 visa interview practice");
    expect(landing).toContain(
      "The window is brutal. Practice makes it boring.",
    );
    expect(landing).toContain("Try your first interview");
    expect(landing.match(/bg-accent px-/g)).toHaveLength(1);
    expect(landing).toContain("<WindowPreview");
    expect(landing).toContain('eyebrow="The window"');
    expect(landing).toContain('title="Your officer is waiting"');
    expect(landing).not.toContain("StatusChip");
    expect(landing).not.toContain("practiceSequence");
    expect(landing).not.toContain("surface-card");

    expect(motif).toContain("styles.windowPreview");
    expect(motif).toContain("styles.windowPreviewGlow");
    expect(motif).toContain("styles.windowPreviewGlass");
  });

  it("uses a minimal hairline login card with the two public auth options", () => {
    const login = source("../app/login/page.tsx");
    const auth = source("../components/auth/login-card.tsx");

    expect(login).toContain("rounded-[10px] border border-line bg-surface");
    expect(login).not.toContain("surface-card");
    expect(login).not.toContain("marketing");
    expect(auth.match(/data-auth-option=/g)).toHaveLength(2);
    expect(auth).toContain('data-auth-option="google"');
    expect(auth).toContain('data-auth-option="phone"');
    expect(auth).toContain("Continue with Google");
    expect(auth).toContain("Use your mobile number");
    expect(auth).toContain("Use a test account");
    expect(auth).not.toContain("rounded-lg");
  });

  it("keeps both pages responsive and keyboard reachable", () => {
    const landing = source("../app/page.tsx");
    const login = source("../app/login/page.tsx");
    const auth = source("../components/auth/login-card.tsx");

    for (const page of [landing, login]) {
      expect(page).toContain('className="skip-link"');
      expect(page).toContain('href="#main-content"');
      expect(page).toContain('id="main-content"');
      expect(page).toContain("min-h-[100dvh]");
    }

    expect(landing).toContain("lg:grid-cols-");
    expect(landing).toContain("px-4 sm:px-6");
    expect(login).toContain("max-w-[440px]");
    expect(auth).toContain("focus-within:ring-2");
    expect(auth).toContain("min-h-11");
  });
});
