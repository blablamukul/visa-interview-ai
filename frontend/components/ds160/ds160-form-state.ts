import type {
  Ds160CurrentResponse,
  Ds160FieldSpec,
  Ds160FieldUpdate,
  Ds160JsonValue,
  Ds160SchemaResponse,
  Ds160SectionSpec,
} from "@/lib/ds160-api";

export interface Ds160FieldDraft {
  confirmationPending?: boolean;
  currency: string;
  dirty: boolean;
  value: Ds160JsonValue | undefined;
}

export type Ds160Drafts = Record<string, Ds160FieldDraft>;

export interface SectionProgress {
  complete: boolean;
  completed: number;
  total: number;
}

export interface SectionUpdateBatch {
  errors: Record<string, string>;
  updates: Ds160FieldUpdate[];
}

export function createDs160Drafts(
  schema: Ds160SchemaResponse,
  current: Ds160CurrentResponse,
): Ds160Drafts {
  const drafts: Ds160Drafts = {};
  for (const section of schema.sections) {
    for (const field of section.fields) {
      const saved = current.values[field.id];
      drafts[field.id] = {
        confirmationPending:
          field.editable && saved?.claim.source.kind === "ds160_extracted",
        currency: saved?.currency ?? defaultCurrency(field),
        dirty: false,
        value: saved?.value,
      };
    }
  }
  return drafts;
}

export function mergeSavedDs160Drafts({
  current,
  previous,
  savedFieldIds,
  schema,
}: {
  current: Ds160CurrentResponse;
  previous: Ds160Drafts;
  savedFieldIds: ReadonlySet<string>;
  schema: Ds160SchemaResponse;
}): Ds160Drafts {
  const next = createDs160Drafts(schema, current);
  for (const [fieldId, draft] of Object.entries(previous)) {
    if (draft.dirty && !savedFieldIds.has(fieldId) && fieldId in next) {
      next[fieldId] = draft;
    }
  }
  return next;
}

export function mergeReloadedDs160Drafts({
  current,
  previous,
  previousFormId,
  schema,
}: {
  current: Ds160CurrentResponse;
  previous: Ds160Drafts;
  previousFormId: string | null;
  schema: Ds160SchemaResponse;
}): Ds160Drafts {
  if (previousFormId !== current.form.id) {
    return createDs160Drafts(schema, current);
  }
  return mergeSavedDs160Drafts({
    current,
    previous,
    savedFieldIds: new Set(),
    schema,
  });
}

export function sectionProgress(
  section: Ds160SectionSpec,
  drafts: Ds160Drafts,
): SectionProgress {
  const requiredFields = section.fields.filter((field) => field.required);
  const trackedFields =
    requiredFields.length > 0 ? requiredFields : section.fields.filter(hasEditableField);
  const completed = trackedFields.reduce(
    (count, field) => {
      const draft = drafts[field.id];
      const confirmed =
        draft !== undefined &&
        !draft.confirmationPending &&
        isDs160ValuePresent(field, draft.value);
      return count + (confirmed ? 1 : 0);
    },
    0,
  );
  return {
    complete: trackedFields.length === 0 || completed === trackedFields.length,
    completed,
    total: trackedFields.length,
  };
}

export function buildSectionUpdateBatch(
  section: Ds160SectionSpec,
  drafts: Ds160Drafts,
): SectionUpdateBatch {
  const errors: Record<string, string> = {};
  const updates: Ds160FieldUpdate[] = [];

  for (const field of section.fields) {
    const draft = drafts[field.id];
    if (!field.editable) continue;

    if (!draft) {
      if (field.required) errors[field.id] = `${field.label} is required.`;
      continue;
    }

    let normalizedValue = draft.value;
    if (
      field.value_kind === "json" &&
      draft.value !== undefined &&
      draft.value !== null
    ) {
      const normalizedJson = normalizeJsonList(field, draft.value);
      if (normalizedJson.error) {
        errors[field.id] = normalizedJson.error;
        continue;
      }
      normalizedValue = normalizedJson.value;
    }

    if (!isDs160ValuePresent(field, normalizedValue)) {
      if (field.required) {
        errors[field.id] = `${field.label} is required.`;
      } else if (draft.dirty) {
        updates.push({ field_id: field.id, operation: "clear" });
      }
      continue;
    }

    if (!draft.dirty && !draft.confirmationPending) continue;

    if (
      field.value_kind === "date" &&
      (typeof normalizedValue !== "string" || !isValidIsoDate(normalizedValue))
    ) {
      errors[field.id] = "Use a valid date in YYYY-MM-DD format.";
      continue;
    }

    if (field.value_kind === "money" && !draft.currency.trim()) {
      errors[field.id] = "Add the three-letter currency code for this amount.";
      continue;
    }

    updates.push({
      field_id: field.id,
      operation: "set",
      value: normalizedValue,
      ...(field.value_kind === "money"
        ? { currency: draft.currency.trim().toUpperCase() }
        : {}),
    });
  }

  return { errors, updates };
}

export function isDs160ValuePresent(
  field: Ds160FieldSpec,
  value: Ds160JsonValue | undefined,
): boolean {
  if (value === undefined || value === null) return false;
  if (field.value_kind === "boolean") return typeof value === "boolean";
  if (field.value_kind === "json") {
    if (!Array.isArray(value)) {
      return typeof value === "object" && Object.keys(value).length > 0;
    }
    if (value.length === 0) return true;
    return value.some(isMeaningfulJsonEntry);
  }
  if (typeof value === "string") return value.trim().length > 0;
  return typeof value === "number" && Number.isFinite(value);
}

export function firstIncompleteSectionId(
  schema: Ds160SchemaResponse,
  drafts: Ds160Drafts,
): string {
  return (
    schema.sections.find((section) => !sectionProgress(section, drafts).complete)
      ?.id ??
    schema.sections[0]?.id ??
    ""
  );
}

function defaultCurrency(field: Ds160FieldSpec): string {
  if (field.value_kind !== "money") return "";
  const exampleCurrency = field.example.trim().match(/^([A-Za-z]{3})\b/)?.[1];
  return exampleCurrency?.toUpperCase() ?? "INR";
}

function hasEditableField(field: Ds160FieldSpec): boolean {
  return field.editable;
}

function isValidIsoDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00.000Z`);
  return !Number.isNaN(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === value;
}

const REQUIRED_STRUCTURED_KEYS: Record<string, readonly string[]> = {
  "family.immediate_relatives_in_us": ["name", "relationship"],
  "work_education.employment_history": ["employer", "role", "start_date"],
  "work_education.education_history": ["institution", "degree"],
  "history.prior_us_travel": ["arrival_date", "visa_type", "purpose"],
  "history.prior_visa_refusals": ["date", "location", "visa_type"],
  "social.identifiers": ["platform", "identifier"],
};

function normalizeJsonList(
  field: Ds160FieldSpec,
  value: Ds160JsonValue | undefined,
): { error?: string; value: Ds160JsonValue } {
  if (!Array.isArray(value)) {
    return {
      error: `${field.label} must use the structured entries shown here.`,
      value: [],
    };
  }
  if (value.length === 0) return { value: [] };

  const requiredKeys = REQUIRED_STRUCTURED_KEYS[field.id] ?? [];
  const normalizedRows: Array<Record<string, Ds160JsonValue>> = [];
  for (const [index, entry] of value.entries()) {
    if (!isJsonRecord(entry)) {
      return {
        error: `Review ${field.label.toLowerCase()} entry ${index + 1}.`,
        value: [],
      };
    }
    const normalized = Object.fromEntries(
      Object.entries(entry)
        .map(([key, item]) => [
          key,
          typeof item === "string" ? item.trim() : item,
        ] as const)
        .filter(([, item]) => item !== "" && item !== null),
    );
    if (Object.keys(normalized).length === 0) {
      return {
        error: `Complete or remove ${field.label.toLowerCase()} entry ${index + 1}.`,
        value: [],
      };
    }
    const missingKey = requiredKeys.find(
      (key) => !isMeaningfulJsonEntry(normalized[key]),
    );
    if (missingKey) {
      return {
        error: `Complete ${field.label.toLowerCase()} entry ${index + 1} before saving.`,
        value: [],
      };
    }
    const invalidDate = Object.entries(normalized).find(
      ([key, item]) =>
        (key === "date" || key.endsWith("_date")) &&
        typeof item === "string" &&
        !isValidIsoDate(item),
    );
    if (invalidDate) {
      return {
        error: `Use valid YYYY-MM-DD dates in ${field.label.toLowerCase()} entry ${index + 1}.`,
        value: [],
      };
    }
    normalizedRows.push(normalized);
  }
  return { value: normalizedRows };
}

function isMeaningfulJsonEntry(value: Ds160JsonValue | undefined): boolean {
  if (value === undefined || value === null) return false;
  if (typeof value === "string") return value.trim().length > 0;
  if (typeof value === "number" || typeof value === "boolean") return true;
  if (Array.isArray(value)) return value.length > 0;
  return Object.values(value).some(isMeaningfulJsonEntry);
}

function isJsonRecord(
  value: Ds160JsonValue,
): value is Record<string, Ds160JsonValue> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
