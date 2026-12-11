export const DEFAULT_AUTH_REDIRECT = "/app";

type BrowserLocationParts = Readonly<
  Pick<Location, "hash" | "pathname" | "search">
>;

export function safeAuthRedirect(
  requestedPath: string | null | undefined,
  fallback = DEFAULT_AUTH_REDIRECT,
): string {
  const candidate = requestedPath?.trim();
  if (
    !candidate ||
    !candidate.startsWith("/") ||
    candidate.startsWith("//") ||
    candidate.includes("\\")
  ) {
    return fallback;
  }

  try {
    const resolved = new URL(candidate, "https://visavoice.local");
    if (resolved.origin !== "https://visavoice.local") {
      return fallback;
    }
    if (resolved.pathname === "/login") {
      return fallback;
    }
    return `${resolved.pathname}${resolved.search}${resolved.hash}`;
  } catch {
    return fallback;
  }
}

export function safeAuthRedirectFromLocation(
  fallbackPathname: string,
  location?: BrowserLocationParts,
): string {
  const requestedPath = location
    ? `${location.pathname}${location.search}${location.hash}`
    : fallbackPathname;

  return safeAuthRedirect(requestedPath);
}
