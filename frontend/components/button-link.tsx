import type { Route } from "next";
import Link from "next/link";
import type { ReactNode } from "react";

type ButtonLinkProps = {
  children: ReactNode;
  className?: string;
  href: Route;
  icon?: ReactNode;
  variant?: "primary" | "secondary" | "ghost";
};

const variants = {
  primary: "bg-accent text-accent-ink hover:opacity-90 active:translate-y-px",
  secondary:
    "border border-line bg-surface text-ink hover:bg-surface-sunk active:translate-y-px",
  ghost:
    "text-ink-2 hover:bg-surface-sunk hover:text-ink active:translate-y-px",
} as const;

export function ButtonLink({
  children,
  className = "",
  href,
  icon,
  variant = "primary",
}: ButtonLinkProps) {
  return (
    <Link
      className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-[6px] px-4 text-[0.875rem]/5 font-medium transition-[background-color,color,opacity,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] sm:min-h-10 ${variants[variant]} ${className}`}
      href={href}
    >
      <span>{children}</span>
      {icon}
    </Link>
  );
}
