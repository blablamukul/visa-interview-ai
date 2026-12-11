import styles from "./design-system.module.css";

type WindowPreviewProps = {
  className?: string;
  compact?: boolean;
  description: string;
  eyebrow?: string;
  title: string;
};

export function WindowPreview({
  className = "",
  compact = false,
  description,
  eyebrow = "The interview window",
  title,
}: WindowPreviewProps) {
  return (
    <figure
      className={`${styles.windowPreview} ${compact ? styles.windowPreviewCompact : ""} ${className}`}
    >
      <span aria-hidden="true" className={styles.windowPreviewGlow} />
      <span aria-hidden="true" className={styles.windowPreviewGlass} />
      <figcaption className={styles.windowPreviewCaption}>
        <p className={styles.windowPreviewEyebrow}>{eyebrow}</p>
        <p className={styles.windowPreviewTitle}>{title}</p>
        <p className={styles.windowPreviewDescription}>{description}</p>
      </figcaption>
    </figure>
  );
}
