import type { ReactNode } from "react";

import styles from "./design-system.module.css";

type StampProps = {
  children: ReactNode;
  className?: string;
  size?: "large" | "small";
  tone: "approved" | "pending" | "refused";
  world?: "paper" | "window";
};

const toneClasses = {
  approved: styles.stampApproved,
  pending: styles.stampPending,
  refused: styles.stampRefused,
} as const;

export function Stamp({
  children,
  className = "",
  size = "small",
  tone,
  world = "paper",
}: StampProps) {
  return (
    <span
      className={`${styles.stamp} ${size === "large" ? styles.stampLarge : styles.stampSmall} ${toneClasses[tone]} ${world === "window" ? styles.stampWindow : ""} ${className}`}
      data-tone={tone}
    >
      {children}
    </span>
  );
}
