"use client";

import { useEffect, useRef } from "react";
import { FileSearch, X } from "lucide-react";

interface DocumentPreviewProps {
  error: string | null;
  loading: boolean;
  onClose: () => void;
  page: number | null;
  url: string | null;
}

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "iframe",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

export function DocumentPreview({
  error,
  loading,
  onClose,
  page,
  url,
}: DocumentPreviewProps) {
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const siblings = Array.from(dialog.parentElement?.children ?? [])
      .filter(
        (element): element is HTMLElement =>
          element instanceof HTMLElement && element !== dialog,
      )
      .map((element) => ({
        ariaHidden: element.getAttribute("aria-hidden"),
        element,
        inert: element.hasAttribute("inert"),
      }));

    for (const sibling of siblings) {
      sibling.element.setAttribute("aria-hidden", "true");
      sibling.element.setAttribute("inert", "");
    }

    const previousOverflow = document.body.style.overflow;
    const previousPaddingRight = document.body.style.paddingRight;
    const scrollbarWidth = window.innerWidth - document.documentElement.clientWidth;
    document.body.style.overflow = "hidden";
    if (scrollbarWidth > 0) document.body.style.paddingRight = `${scrollbarWidth}px`;

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;

      const focusable = Array.from(
        dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter(
        (element) => element.tabIndex >= 0 && !element.hasAttribute("aria-hidden"),
      );
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }

      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !dialog.contains(active))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || !dialog.contains(active))) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    closeButtonRef.current?.focus();
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      document.body.style.paddingRight = previousPaddingRight;
      for (const sibling of siblings) {
        if (sibling.ariaHidden === null) sibling.element.removeAttribute("aria-hidden");
        else sibling.element.setAttribute("aria-hidden", sibling.ariaHidden);
        if (!sibling.inert) sibling.element.removeAttribute("inert");
      }
      window.requestAnimationFrame(() => previouslyFocused?.focus());
    };
  }, []);

  const pageUrl = url && page ? `${url}#page=${page}&view=FitH` : url;

  return (
    <div
      aria-labelledby="document-preview-title"
      aria-modal="true"
      className="fixed inset-0 z-20 grid overscroll-contain place-items-center bg-[rgb(22_21_15/0.4)] p-4"
      ref={dialogRef}
      role="dialog"
      tabIndex={-1}
    >
      <div className="flex h-[min(760px,90dvh)] w-full max-w-[920px] flex-col overflow-hidden overscroll-contain rounded-2xl border border-line bg-surface shadow-[0_4px_16px_rgb(22_21_15/0.08),0_1px_2px_rgb(22_21_15/0.04)]">
        <header className="flex h-14 shrink-0 items-center justify-between border-b border-line px-4 sm:px-5">
          <div>
            <p className="micro-label">
              Source document{page ? ` · page ${page}` : ""}
            </p>
            <h2 className="sr-only" id="document-preview-title">
              Document preview
            </h2>
          </div>
          <button
            aria-label="Close document preview"
            className="grid size-10 place-items-center rounded-lg text-ink-2 transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-sunk hover:text-ink active:scale-[0.98]"
            onClick={onClose}
            ref={closeButtonRef}
            type="button"
          >
            <X aria-hidden="true" size={20} strokeWidth={1.5} />
          </button>
        </header>
        <div className="min-h-0 flex-1 bg-surface-sunk p-3 sm:p-4">
          {loading ? (
            <div
              aria-live="polite"
              className="grid h-full place-items-center rounded-xl border border-line bg-surface"
              role="status"
            >
              <div className="text-center">
                <FileSearch
                  aria-hidden="true"
                  className="mx-auto text-ink-3"
                  size={24}
                  strokeWidth={1.5}
                />
                <p className="mt-3 text-[14px]/[21px] text-ink-2">
                  Opening the source page…
                </p>
              </div>
            </div>
          ) : null}
          {error ? (
            <div
              className="grid h-full place-items-center rounded-xl border border-line bg-surface px-6 text-center"
              role="alert"
            >
              <div>
                <p className="text-[15px]/[22px] font-medium text-ink">
                  The preview could not open.
                </p>
                <p className="mt-2 text-[13px]/[19px] text-ink-2">{error}</p>
              </div>
            </div>
          ) : null}
          {pageUrl && !loading && !error ? (
            <iframe
              className="h-full w-full rounded-xl border border-line bg-surface"
              src={pageUrl}
              title={page ? `Uploaded document, page ${page}` : "Uploaded document"}
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}
