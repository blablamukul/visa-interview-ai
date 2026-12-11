import type { Route } from "next";
import Link from "next/link";

type BrandProps = {
  className?: string;
  href?: Route;
  inverse?: boolean;
};

export function Brand({
  className = "",
  href = "/",
  inverse = false,
}: BrandProps) {
  return (
    <Link
      aria-label="VisaVoice home"
      className={`inline-flex rounded-sm font-display text-[1.375rem]/none font-semibold tracking-[-0.02em] ${inverse ? "text-window-text" : "text-ink"} ${className}`}
      href={href}
    >
      VisaVoice
    </Link>
  );
}
