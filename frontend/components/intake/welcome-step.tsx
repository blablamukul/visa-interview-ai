import { Camera, Check, FileStack, ShieldCheck } from "lucide-react";

import {
  RuledList,
  RuledListItem,
} from "@/components/design/ruled-list";

import { DOCUMENT_CHECKLIST } from "./intake-state";

interface WelcomeStepProps {
  existingDocumentCount: number;
  onContinue: () => void;
  onResume: () => void;
  onSelectionChange: (documentType: string) => void;
  selectedDocumentTypes: string[];
}

const HANDLING_NOTES = [
  {
    icon: FileStack,
    text: "PDFs and common image formats are accepted.",
  },
  {
    icon: Camera,
    text: "Clear phone photos are fine when the full page is visible.",
  },
  {
    icon: ShieldCheck,
    text: "Your file plans practice questions; it never makes a visa decision.",
  },
] as const;

export function WelcomeStep({
  existingDocumentCount,
  onContinue,
  onResume,
  onSelectionChange,
  selectedDocumentTypes,
}: WelcomeStepProps) {
  return (
    <section aria-labelledby="intake-welcome-title" className="page-enter max-w-[760px]">
      <p className="micro-label mb-3">Upload &amp; extract</p>
      <h1
        className="max-w-[620px] font-display text-[36px]/[38px] font-semibold tracking-[-0.02em]"
        id="intake-welcome-title"
      >
        Start with the documents you already have.
      </h1>
      <p className="mt-4 max-w-[62ch] text-[15px]/[24px] text-ink-2">
        Uploading documents is faster than typing your application from memory. You can skip any item and return later.
      </p>

      {existingDocumentCount > 0 ? (
        <div className="mt-6 grid gap-1 border-y border-line py-3 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-5">
          <span className="micro-label">Case register</span>
          <div>
            <p className="text-[14px]/[20px] font-medium text-ink">
              {existingDocumentCount} saved file{existingDocumentCount === 1 ? "" : "s"}
            </p>
            <p className="mt-1 text-[13px]/[19px] text-ink-2">
              Resume where you left off, or attach another document first.
            </p>
          </div>
        </div>
      ) : null}

      <div className="mt-10 grid gap-9 md:grid-cols-[minmax(0,1fr)_220px] md:gap-12">
        <fieldset>
          <legend className="text-[14px]/[20px] font-medium text-ink">
            Select what you plan to upload
          </legend>
          <RuledList className="mt-3">
            {DOCUMENT_CHECKLIST.map((document) => {
              const selected = selectedDocumentTypes.includes(document.id);
              return (
                <RuledListItem className="py-0" key={document.id}>
                  <label className="flex min-h-12 cursor-pointer items-center gap-3 py-3 text-[15px]/[22px] focus-within:ring-2 focus-within:ring-focus-ring focus-within:ring-offset-2">
                    <input
                      checked={selected}
                      className="sr-only"
                      name="planned-documents"
                      onChange={() => onSelectionChange(document.id)}
                      type="checkbox"
                    />
                    <span
                      aria-hidden="true"
                      className={`grid size-5 place-items-center rounded-[4px] border transition-[background-color,border-color] duration-150 ease-[var(--ease-interface)] ${
                        selected
                          ? "border-ink bg-ink text-surface"
                          : "border-line-strong bg-surface text-transparent"
                      }`}
                    >
                      <Check size={12} strokeWidth={2} />
                    </span>
                    <span className={selected ? "text-ink" : "text-ink-2"}>
                      {document.label}
                    </span>
                  </label>
                </RuledListItem>
              );
            })}
          </RuledList>
          <p className="mt-3 text-[13px]/[19px] text-ink-2">
            Nothing here is required to continue.
          </p>
        </fieldset>

        <aside className="border-t border-line pt-5 md:border-l md:border-t-0 md:pl-6 md:pt-0" aria-label="Document handling notes">
          <p className="micro-label mb-2">Handling notes</p>
          <RuledList>
            {HANDLING_NOTES.map(({ icon: Icon, text }) => (
              <RuledListItem className="flex gap-3 text-[13px]/[19px] text-ink-2" key={text}>
                <Icon aria-hidden="true" className="mt-0.5 shrink-0" size={17} strokeWidth={1.5} />
                <span>{text}</span>
              </RuledListItem>
            ))}
          </RuledList>
        </aside>
      </div>

      <div className="mt-10 flex flex-wrap items-center gap-3 border-t border-line pt-6">
        {existingDocumentCount > 0 ? (
          <button
            className="min-h-11 rounded-md bg-accent px-4 text-[14px]/[20px] font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[var(--ease-interface)] hover:opacity-90 active:scale-[0.98] sm:min-h-10"
            onClick={onResume}
            type="button"
          >
            Resume saved case
          </button>
        ) : null}
        <button
          className={`${existingDocumentCount > 0 ? "border border-line-strong bg-surface text-ink hover:bg-surface-sunk" : "bg-accent text-accent-ink hover:opacity-90"} min-h-11 rounded-md px-4 text-[14px]/[20px] font-medium transition-[background-color,opacity,transform] duration-150 ease-[var(--ease-interface)] active:scale-[0.98] sm:min-h-10`}
          onClick={onContinue}
          type="button"
        >
          {existingDocumentCount > 0 ? "Add more documents" : "Choose documents"}
        </button>
        {existingDocumentCount === 0 ? (
          <button
            className="min-h-11 rounded-md px-4 text-[14px]/[20px] font-medium text-ink-2 transition-[background-color,color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10"
            onClick={onResume}
            type="button"
          >
            Continue without documents
          </button>
        ) : null}
      </div>
    </section>
  );
}
