"use client";

import { useId } from "react";
import { ChevronRight, LockKeyhole } from "lucide-react";

import { ProvenanceChip } from "@/components/intake/provenance-chip";
import type { IntakeDocumentDraft } from "@/components/intake/intake-state";
import type {
  Ds160FieldSpec,
  Ds160FieldValue,
  Ds160JsonValue,
} from "@/lib/ds160-api";

import type { Ds160FieldDraft } from "./ds160-form-state";
import {
  ds160ClaimForProvenance,
  ds160ReceiptsForDisplay,
} from "./ds160-provenance";
import { Ds160StructuredList } from "./ds160-structured-list";

interface Ds160FieldProps {
  documentsById?: ReadonlyMap<string, IntakeDocumentDraft>;
  draft: Ds160FieldDraft;
  error?: string;
  field: Ds160FieldSpec;
  onChange: (draft: Ds160FieldDraft) => void;
  onOpenDocument?: (documentId: string, page: number | null) => void;
  saved?: Ds160FieldValue;
  saving?: boolean;
}

const INPUT_CLASS =
  "min-h-11 w-full rounded-md border border-line-strong bg-surface px-3 text-[14px]/[20px] text-ink outline-none transition-[border-color,box-shadow] duration-150 ease-[var(--ease-interface)] motion-reduce:transition-none placeholder:text-ink-3 focus:border-focus-ring focus:shadow-[0_0_0_2px_var(--focus-ring)] disabled:bg-surface-sunk disabled:text-ink-2";

export function Ds160Field({
  documentsById,
  draft,
  error,
  field,
  onChange,
  onOpenDocument,
  saved,
  saving = false,
}: Ds160FieldProps) {
  const id = useId().replaceAll(":", "");
  const inputId = `ds160-${id}`;
  const guideId = `${inputId}-guide`;
  const errorId = `${inputId}-error`;
  const disabled = saving || !field.editable;
  const descriptionIds = `${guideId}${error ? ` ${errorId}` : ""}`;
  const receipts = saved ? ds160ReceiptsForDisplay(saved) : [];

  const setValue = (value: Ds160JsonValue | undefined) => {
    onChange({ ...draft, dirty: true, value });
  };

  return (
    <div className="py-6 first:pt-0 last:pb-0">
      <div className="grid gap-2">
        <div className="flex flex-wrap items-start justify-between gap-3">
          {field.value_kind === "json" ? (
            <p className="text-[14px]/[20px] font-medium text-ink">
              {field.label}
              <FieldRequirement required={field.required} />
            </p>
          ) : (
            <label
              className="text-[14px]/[20px] font-medium text-ink"
              htmlFor={inputId}
            >
              {field.label}
              <FieldRequirement required={field.required} />
            </label>
          )}
          {!field.editable ? (
            <span className="inline-flex items-center gap-1.5 font-mono text-[10px]/[16px] uppercase tracking-[0.06em] text-ink-2">
              <LockKeyhole aria-hidden="true" size={12} strokeWidth={1.5} />
              From import
            </span>
          ) : null}
        </div>

        <p className="max-w-[66ch] text-[13px]/[20px] text-ink-2">
          {field.what}
        </p>

        <FieldInput
          describedBy={descriptionIds}
          disabled={disabled}
          draft={draft}
          field={field}
          id={inputId}
          setDraft={onChange}
          setValue={setValue}
        />

        {error ? (
          <p
            className="border-l-2 border-bad pl-3 text-[12px]/[18px] text-bad"
            id={errorId}
            role="alert"
          >
            {error}
          </p>
        ) : null}

        {receipts.length > 0 ? (
          <div className="mt-1 grid gap-2">
            {draft.confirmationPending ? (
              <p className="font-mono text-[11px]/[16px] text-ink-2">
                Imported answer awaiting your confirmation.
              </p>
            ) : null}
            <div className="flex flex-wrap items-center gap-2">
              <span className="micro-label">
                {receipts.length === 1 ? "Receipt" : "Receipts"}
              </span>
              {receipts.map((claim) => {
                const documentId = claim.source.document_id;
                return (
                  <ProvenanceChip
                    claim={ds160ClaimForProvenance(claim)}
                    document={
                      documentId ? documentsById?.get(documentId) : null
                    }
                    key={claim.id}
                    onOpenDocument={onOpenDocument}
                  />
                );
              })}
            </div>
          </div>
        ) : draft.dirty ? (
          <p className="mt-1 font-mono text-[11px]/[16px] text-ink-2">
            Unsaved manual entry
          </p>
        ) : null}

        <details className="group mt-1" id={guideId}>
          <summary className="inline-flex min-h-11 cursor-pointer list-none items-center gap-1.5 rounded-md px-2 text-[12px]/[18px] font-medium text-accent transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none sm:min-h-9">
            <ChevronRight
              aria-hidden="true"
              className="transition-transform duration-150 group-open:rotate-90 motion-reduce:transform-none motion-reduce:transition-none"
              size={13}
              strokeWidth={1.5}
            />
            Field guide
          </summary>
          <dl className="mt-2 grid border-y border-line text-[12px]/[19px] sm:grid-cols-[9rem_minmax(0,1fr)]">
            <SpecRow label="What we want" value={field.what} />
            <SpecRow label="Exact format" value={field.expected_format} />
            <SpecRow label="Worked example" mono value={field.example} />
            <SpecRow label="DS-160 item" value={field.ds160_item} />
            <SpecRow
              label="Supporting records"
              value={field.document_sources.join(" · ") || "Manual entry"}
            />
          </dl>
        </details>
      </div>
    </div>
  );
}

function FieldInput({
  describedBy,
  disabled,
  draft,
  field,
  id,
  setDraft,
  setValue,
}: {
  describedBy: string;
  disabled: boolean;
  draft: Ds160FieldDraft;
  field: Ds160FieldSpec;
  id: string;
  setDraft: (draft: Ds160FieldDraft) => void;
  setValue: (value: Ds160JsonValue | undefined) => void;
}) {
  if (field.value_kind === "json") {
    return (
      <Ds160StructuredList
        describedBy={describedBy}
        disabled={disabled}
        fieldId={field.id}
        label={field.label}
        onChange={setValue}
        value={draft.value}
      />
    );
  }

  if (field.value_kind === "boolean") {
    const value =
      typeof draft.value === "boolean" ? String(draft.value) : "";
    return (
      <select
        aria-describedby={describedBy}
        className={INPUT_CLASS}
        disabled={disabled}
        id={id}
        onChange={(event) => {
          const nextValue = event.target.value;
          setValue(nextValue === "" ? undefined : nextValue === "true");
        }}
        value={value}
      >
        <option value="">Choose an answer</option>
        <option value="true">Yes</option>
        <option value="false">No</option>
      </select>
    );
  }

  if (field.value_kind === "money") {
    return (
      <div className="grid gap-2 sm:grid-cols-[7rem_minmax(0,1fr)]">
        <div className="grid gap-1">
          <label className="sr-only" htmlFor={`${id}-currency`}>
            {field.label} currency
          </label>
          <input
            aria-describedby={describedBy}
            autoCapitalize="characters"
            className={`${INPUT_CLASS} font-mono uppercase`}
            disabled={disabled}
            id={`${id}-currency`}
            list={`${id}-currencies`}
            maxLength={3}
            onChange={(event) =>
              setDraft({
                ...draft,
                currency: event.target.value.toUpperCase(),
                dirty: true,
              })
            }
            placeholder="INR"
            value={draft.currency}
          />
          <datalist id={`${id}-currencies`}>
            <option value="INR" />
            <option value="USD" />
          </datalist>
        </div>
        <input
          aria-describedby={describedBy}
          className={INPUT_CLASS}
          disabled={disabled}
          id={id}
          inputMode="decimal"
          onChange={(event) => setValue(event.target.value)}
          placeholder={field.example.replace(/^[A-Za-z]{3}\s+/, "")}
          type="text"
          value={textValue(draft.value)}
        />
      </div>
    );
  }

  return (
    <input
      aria-describedby={describedBy}
      autoComplete={autoCompleteFor(field.id)}
      className={INPUT_CLASS}
      disabled={disabled}
      id={id}
      onChange={(event) => setValue(event.target.value)}
      placeholder={field.example}
      type={field.value_kind === "date" ? "date" : "text"}
      value={textValue(draft.value)}
    />
  );
}

function SpecRow({
  label,
  mono = false,
  value,
}: {
  label: string;
  mono?: boolean;
  value: string;
}) {
  return (
    <>
      <dt className="border-b border-line py-2.5 font-medium text-ink sm:pr-4">
        {label}
      </dt>
      <dd
        className={`border-b border-line py-2.5 text-ink-2 ${
          mono ? "font-mono text-[11px]/[18px]" : ""
        }`}
      >
        {value}
      </dd>
    </>
  );
}

function FieldRequirement({ required }: { required: boolean }) {
  return (
    <span className="ml-2 font-mono text-[10px]/[16px] uppercase tracking-[0.06em] text-ink-2">
      {required ? "required" : "optional"}
    </span>
  );
}

function textValue(value: Ds160JsonValue | undefined): string {
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  return "";
}

function autoCompleteFor(fieldId: string): string | undefined {
  switch (fieldId) {
    case "personal.given_names":
      return "given-name";
    case "personal.surname":
      return "family-name";
    case "personal.date_of_birth":
      return "bday";
    case "travel.us_address":
      return "street-address";
    default:
      return undefined;
  }
}
