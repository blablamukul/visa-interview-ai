import type { Route } from "next";

export type AppNavigationItem = Readonly<{
  href: Route;
  label: string;
}>;

export const APP_NAV_ITEMS: readonly AppNavigationItem[] = [
  { href: "/app", label: "Home" },
  { href: "/app/intake", label: "Case file" },
  { href: "/app/ds-160", label: "DS-160" },
  { href: "/app/history", label: "History" },
  { href: "/app/pre-interview", label: "Start interview" },
];

export function isAppNavItemActive(pathname: string, href: Route): boolean {
  if (href === "/app") {
    return pathname === href;
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}
