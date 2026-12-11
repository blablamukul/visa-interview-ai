"use client";

import { useEffect, useRef } from "react";

import styles from "./interview-room.module.css";

interface EndInterviewDialogProps {
  onCancel: () => void;
  onConfirm: () => void;
  open: boolean;
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function EndInterviewDialog({
  onCancel,
  onConfirm,
  open,
}: EndInterviewDialogProps) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }

    previousFocusRef.current = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    cancelRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
        return;
      }
      if (event.key !== "Tab") {
        return;
      }

      const focusable = Array.from(
        dialogRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR) ??
          [],
      );
      const first = focusable[0];
      const last = focusable.at(-1);
      if (!first || !last) {
        event.preventDefault();
        return;
      }
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
      previousFocusRef.current?.focus();
    };
  }, [onCancel, open]);

  if (!open) {
    return null;
  }

  return (
    <div
      className={styles.dialogBackdrop}
      onMouseDown={(event) => {
        if (event.currentTarget === event.target) {
          onCancel();
        }
      }}
    >
      <div
        aria-describedby="end-interview-description"
        aria-labelledby="end-interview-title"
        aria-modal="true"
        className={`${styles.dialogPanel} ${styles.dialogEnter}`}
        ref={dialogRef}
        role="dialog"
      >
        <p className={styles.dialogEyebrow}>Interview in progress</p>
        <h2 className={styles.dialogTitle} id="end-interview-title">
          End this interview?
        </h2>
        <p className={styles.dialogCopy} id="end-interview-description">
          Your answers so far will be saved and reviewed as an interview that
          ended early.
        </p>
        <div className={styles.dialogActions}>
          <button
            className={styles.dialogSecondaryButton}
            onClick={onCancel}
            ref={cancelRef}
            type="button"
          >
            Continue interview
          </button>
          <button
            className={styles.dialogPrimaryButton}
            onClick={onConfirm}
            type="button"
          >
            End interview
          </button>
        </div>
      </div>
    </div>
  );
}
