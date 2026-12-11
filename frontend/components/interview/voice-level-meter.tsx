import styles from "./interview-room.module.css";

interface VoiceLevelMeterProps {
  level: number;
  muted: boolean;
}

const BAR_HEIGHTS = [8, 12, 16, 12, 8] as const;

export function VoiceLevelMeter({ level, muted }: VoiceLevelMeterProps) {
  const normalizedLevel = muted ? 0 : Math.max(0, Math.min(1, level));
  const visualLevel = Math.min(1, normalizedLevel * 6);
  const activeBars =
    visualLevel === 0 ? 0 : Math.max(1, Math.ceil(visualLevel * BAR_HEIGHTS.length));

  return (
    <div
      aria-label={muted ? "Microphone muted" : "Microphone input level"}
      aria-valuemax={100}
      aria-valuemin={0}
      aria-valuenow={Math.round(normalizedLevel * 100)}
      className={styles.voiceMeter}
      data-testid="mic-level"
      role="meter"
    >
      <span aria-hidden="true" className={styles.voiceBars}>
        {BAR_HEIGHTS.map((height, index) => (
          <span
            className={`${styles.voiceMeterBar} ${
              index < activeBars ? styles.voiceMeterBarActive : ""
            }`}
            data-voice-bar=""
            key={height + index}
            style={{ height }}
          />
        ))}
      </span>
    </div>
  );
}
