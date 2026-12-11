"use client";

import { useId } from "react";
import { Plus, Trash2 } from "lucide-react";

import type { Ds160JsonValue } from "@/lib/ds160-api";

interface StructuredColumn {
  key: string;
  label: string;
  placeholder: string;
  type?: "date" | "text";
}

interface Ds160StructuredListProps {
  describedBy?: string;
  disabled?: boolean;
  fieldId: string;
  label: string;
  onChange: (value: Ds160JsonValue) => void;
  value: Ds160JsonValue | undefined;
}

const STRUCTURED_COLUMNS: Record<string, readonly StructuredColumn[]> = {
  "family.immediate_relatives_in_us": [
    { key: "name", label: "Legal name", placeholder: "Anjali Nair" },
    { key: "relationship", label: "Relationship", placeholder: "Sister" },
    { key: "city", label: "U.S. city", placeholder: "Chicago" },
    { key: "status", label: "Immigration status", placeholder: "H-1B" },
  ],
  "work_education.employment_history": [
    { key: "employer", label: "Employer", placeholder: "Example Labs" },
    { key: "role", label: "Role", placeholder: "Analyst" },
    {
      key: "start_date",
      label: "Start date",
      placeholder: "2024-07-01",
      type: "date",
    },
    {
      key: "end_date",
      label: "End date",
      placeholder: "2026-05-31",
      type: "date",
    },
  ],
  "work_education.education_history": [
    {
      key: "institution",
      label: "Institution",
      placeholder: "Example University",
    },
    { key: "degree", label: "Degree", placeholder: "BSc Computer Science" },
    {
      key: "start_date",
      label: "Start date",
      placeholder: "2021-08-01",
      type: "date",
    },
    {
      key: "end_date",
      label: "End date",
      placeholder: "2024-05-31",
      type: "date",
    },
  ],
  "history.prior_us_travel": [
    {
      key: "arrival_date",
      label: "Arrival date",
      placeholder: "2024-06-10",
      type: "date",
    },
    { key: "visa_type", label: "Visa type", placeholder: "B1/B2" },
    { key: "purpose", label: "Purpose", placeholder: "Conference" },
    { key: "duration", label: "Length of stay", placeholder: "12 days" },
  ],
  "history.prior_visa_refusals": [
    {
      key: "date",
      label: "Refusal date",
      placeholder: "2026-02-19",
      type: "date",
    },
    { key: "location", label: "Post", placeholder: "New Delhi" },
    { key: "visa_type", label: "Visa type", placeholder: "F-1" },
    { key: "section", label: "Section, if known", placeholder: "214(b)" },
  ],
  "social.identifiers": [
    { key: "platform", label: "Platform", placeholder: "LinkedIn" },
    { key: "identifier", label: "Identifier", placeholder: "priya-nair" },
  ],
};

const FALLBACK_COLUMNS: readonly StructuredColumn[] = [
  { key: "value", label: "Entry", placeholder: "Enter the filed detail" },
];

export function structuredColumnsFor(
  fieldId: string,
): readonly StructuredColumn[] {
  return STRUCTURED_COLUMNS[fieldId] ?? FALLBACK_COLUMNS;
}

export function normalizeStructuredRows(
  value: Ds160JsonValue | undefined,
  fieldId = "",
): Array<Record<string, Ds160JsonValue>> {
  if (!Array.isArray(value)) return [];
  return value.flatMap((row) => {
    if (isJsonRecord(row)) return [{ ...row }];
    if (
      fieldId === "social.identifiers" &&
      (typeof row === "string" || typeof row === "number")
    ) {
      return [{ platform: "", identifier: String(row) }];
    }
    return [];
  });
}

export function Ds160StructuredList({
  describedBy,
  disabled = false,
  fieldId,
  label,
  onChange,
  value,
}: Ds160StructuredListProps) {
  const generatedId = useId().replaceAll(":", "");
  const columns = structuredColumnsFor(fieldId);
  const rows = normalizeStructuredRows(value, fieldId);
  const confirmedEmpty = Array.isArray(value) && value.length === 0;

  const updateCell = (rowIndex: number, key: string, nextValue: string) => {
    const nextRows = rows.map((row, index) =>
      index === rowIndex ? { ...row, [key]: nextValue } : row,
    );
    onChange(nextRows);
  };

  const addRow = () => {
    const row = Object.fromEntries(columns.map((column) => [column.key, ""]));
    onChange([...rows, row]);
  };

  const removeRow = (rowIndex: number) => {
    onChange(rows.filter((_, index) => index !== rowIndex));
  };

  return (
    <div
      aria-describedby={describedBy}
      aria-label={label}
      className="mt-4 border-y border-line"
      role="group"
    >
      {rows.length > 0 ? (
        <ol aria-label={`${label} entries`} className="divide-y divide-line">
          {rows.map((row, rowIndex) => (
            <li className="py-5" key={`${generatedId}-${rowIndex}`}>
              <div className="mb-4 flex items-center justify-between gap-4">
                <p className="micro-label">
                  Entry {String(rowIndex + 1).padStart(2, "0")}
                </p>
                <button
                  aria-label={`Remove ${label} entry ${rowIndex + 1}`}
                  className="inline-flex min-h-11 items-center gap-1.5 rounded-md px-2.5 text-[12px]/[18px] font-medium text-bad transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
                  disabled={disabled}
                  onClick={() => removeRow(rowIndex)}
                  type="button"
                >
                  <Trash2 aria-hidden="true" size={14} strokeWidth={1.5} />
                  Remove
                </button>
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                {columns.map((column) => {
                  const inputId = `${generatedId}-${rowIndex}-${column.key}`;
                  return (
                    <div className="grid gap-2" key={column.key}>
                      <label
                        className="text-[13px]/[18px] font-medium text-ink"
                        htmlFor={inputId}
                      >
                        {column.label}
                      </label>
                      <input
                        className="min-h-11 w-full rounded-md border border-line-strong bg-surface px-3 text-[14px]/[20px] text-ink outline-none transition-[border-color,box-shadow] duration-150 motion-reduce:transition-none focus:border-focus-ring focus:shadow-[0_0_0_2px_var(--focus-ring)] disabled:bg-surface-sunk disabled:text-ink-2"
                        disabled={disabled}
                        id={inputId}
                        onChange={(event) =>
                          updateCell(rowIndex, column.key, event.target.value)
                        }
                        placeholder={column.placeholder}
                        type={column.type ?? "text"}
                        value={cellText(row[column.key])}
                      />
                    </div>
                  );
                })}
              </div>
            </li>
          ))}
        </ol>
      ) : (
        <div className="py-5">
          <p className="text-[13px]/[20px] text-ink-2">
            {confirmedEmpty
              ? "You confirmed that there are no entries to report."
              : "No entry has been recorded yet."}
          </p>
        </div>
      )}

      <div className="flex flex-wrap gap-2 border-t border-line py-3">
        <button
          className="inline-flex min-h-11 items-center gap-2 rounded-md border border-line-strong bg-surface px-3 text-[13px]/[19px] font-medium text-ink transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
          disabled={disabled}
          onClick={addRow}
          type="button"
        >
          <Plus aria-hidden="true" size={15} strokeWidth={1.5} />
          Add entry
        </button>
        <button
          className="inline-flex min-h-11 items-center rounded-md px-3 text-[13px]/[19px] font-medium text-ink-2 transition-[background-color,transform] duration-150 ease-[var(--ease-interface)] hover:bg-surface-sunk hover:text-ink active:scale-[0.98] motion-reduce:transform-none motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-45 sm:min-h-10"
          disabled={disabled}
          onClick={() => onChange([])}
          type="button"
        >
          No entries to report
        </button>
      </div>
    </div>
  );
}

function cellText(value: Ds160JsonValue | undefined): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return "";
}

function isJsonRecord(
  value: Ds160JsonValue,
): value is Record<string, Ds160JsonValue> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
