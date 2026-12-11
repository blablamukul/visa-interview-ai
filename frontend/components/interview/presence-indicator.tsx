import type { CSSProperties } from "react";

import styles from "./interview-room.module.css";

interface PresenceIndicatorProps {
  interrupted: boolean;
  level: number;
  speaking: boolean;
}

type PresenceStyle = CSSProperties & {
  "--presence-opacity": string;
  "--presence-scale": string;
};

export function PresenceIndicator({
  interrupted,
  level,
  speaking,
}: PresenceIndicatorProps) {
  const normalizedLevel = speaking
    ? Math.max(0, Math.min(1, level * 4))
    : 0;
  const style: PresenceStyle = {
    "--presence-opacity": (0.15 + normalizedLevel * 0.15).toFixed(3),
    "--presence-scale": (0.96 + normalizedLevel * 0.04).toFixed(3),
  };

  return (
    <div
      aria-label={speaking ? "Officer speaking" : "Officer waiting"}
      aria-valuemax={100}
      aria-valuemin={0}
      aria-valuenow={speaking ? Math.round(normalizedLevel * 100) : 0}
      className={styles.presenceRoot}
      data-interrupted={interrupted ? "true" : "false"}
      data-testid="officer-level"
      role="meter"
      style={style}
    >
      <span aria-hidden="true" className={styles.presenceGlow} />
      <span
        aria-hidden="true"
        className={`${styles.interruptionGlow} ${
          interrupted ? styles.interruptionGlowActive : ""
        }`}
      />
      <span aria-hidden="true" className={styles.presenceGlass} />
    </div>
  );
}
