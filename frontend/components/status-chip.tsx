import type { ReactNode } from "react";

type StatusChipProps = {
  children: ReactNode;
  className?: string;
  tone?: "accent" | "approved" | "neutral" | "pending" | "refused";
};

const toneClasses = {
  accent: "border-line text-ink",
  approved: "border-good text-good",
  neutral: "border-line text-ink-2",
  pending: "border-warn text-ink",
  refused: "border-bad text-bad",
} as const;

export function StatusChip({
  children,
  className = "",
  tone = "neutral",
}: StatusChipProps) {
  return (
    <span
      className={`inline-flex min-h-6 items-center rounded-[6px] border bg-transparent px-2 py-1 font-mono text-[0.75rem]/4 font-medium uppercase tracking-[0.06em] ${toneClasses[tone]} ${className}`}
    >
      {children}
    </span>
  );
}
