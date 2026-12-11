import { describe, expect, it } from "vitest";

import {
  buildSectionUpdateBatch,
  createDs160Drafts,
  isDs160ValuePresent,
  mergeReloadedDs160Drafts,
  mergeSavedDs160Drafts,
  sectionProgress,
} from "@/components/ds160/ds160-form-state";
import type {
  Ds160CurrentResponse,
  Ds160SchemaResponse,
} from "@/lib/ds160-api";

const SCHEMA: Ds160SchemaResponse = {
  schema_version: 1,
  disclaimer: "Interview practice only. This does not file a DS-160.",
  sections: [
    {
      id: "personal",
      title: "Personal",
      description: "Identity",
      fields: [
        {
          id: "personal.given_names",
          field_key: "ds160.personal.given_names",
          section_id: "personal",
          label: "Given name(s)",
          what: "Passport given names",
          expected_format: "Plain text",
          example: "Priya",
          ds160_item: "Personal Information 1 — Given Names",
          document_sources: ["Passport"],
          value_kind: "text",
          reconcile_field_key: "identity.given_names",
          required: true,
          editable: true,
        },
        {
          id: "personal.surname",
          field_key: "ds160.personal.surname",
          section_id: "personal",
          label: "Surname",
          what: "Passport surname",
          expected_format: "Plain text or blank",
          example: "Nair",
          ds160_item: "Personal Information 1 — Surnames",
          document_sources: ["Passport"],
          value_kind: "text",
          reconcile_field_key: "identity.surname",
          required: false,
          editable: true,
        },
      ],
    },
    {
      id: "funding",
      title: "Funding",
      description: "Funding declarations",
      fields: [
        {
          id: "funding.loan",
          field_key: "ds160.funding.loan",
          section_id: "funding",
          label: "Education loan sanctioned",
          what: "Loan amount",
          expected_format: "Amount plus currency",
          example: "INR 78 lakh",
          ds160_item: "Funding — Education loan",
          document_sources: ["Loan sanction letter"],
          value_kind: "money",
          reconcile_field_key: "finances.education_loan_sanctioned_amount",
          required: false,
          editable: true,
        },
      ],
    },
  ],
};

const CURRENT: Ds160CurrentResponse = {
  form: { id: "form-1", case_file_id: "case-1", schema_version: 1 },
  case_version: 4,
  status: "in_progress",
  completion: 50,
  disclaimer: SCHEMA.disclaimer,
  values: {},
  conflicts: [],
};

describe("DS-160 form state", () => {
  it("tracks required completion without forcing an optional surname", () => {
    const drafts = createDs160Drafts(SCHEMA, CURRENT);
    expect(sectionProgress(SCHEMA.sections[0]!, drafts)).toEqual({
      complete: false,
      completed: 0,
      total: 1,
    });

    drafts["personal.given_names"] = {
      currency: "",
      dirty: true,
      value: "Priya",
    };
    expect(sectionProgress(SCHEMA.sections[0]!, drafts)).toEqual({
      complete: true,
      completed: 1,
      total: 1,
    });
  });

  it("builds set and clear operations while preserving money currency", () => {
    const drafts = createDs160Drafts(SCHEMA, CURRENT);
    drafts["personal.given_names"] = {
      currency: "",
      dirty: true,
      value: "Priya Devi",
    };
    drafts["personal.surname"] = {
      currency: "",
      dirty: true,
      value: "",
    };
    drafts["funding.loan"] = {
      currency: "inr",
      dirty: true,
      value: "78 lakh",
    };

    expect(buildSectionUpdateBatch(SCHEMA.sections[0]!, drafts)).toEqual({
      errors: {},
      updates: [
        {
          field_id: "personal.given_names",
          operation: "set",
          value: "Priya Devi",
        },
        { field_id: "personal.surname", operation: "clear" },
      ],
    });
    expect(buildSectionUpdateBatch(SCHEMA.sections[1]!, drafts)).toEqual({
      errors: {},
      updates: [
        {
          field_id: "funding.loan",
          operation: "set",
          value: "78 lakh",
          currency: "INR",
        },
      ],
    });
  });

  it("keeps unsaved edits in other sections after a successful save", () => {
    const previous = createDs160Drafts(SCHEMA, CURRENT);
    previous["personal.given_names"] = {
      currency: "",
      dirty: true,
      value: "Priya",
    };
    previous["funding.loan"] = {
      currency: "INR",
      dirty: true,
      value: "78 lakh",
    };
    const saved: Ds160CurrentResponse = {
      ...CURRENT,
      case_version: 5,
      values: {
        "personal.given_names": {
          value: "Priya",
          currency: null,
          claim: {
            id: "claim-1",
            field_key: "ds160.personal.given_names",
            value: "Priya",
            source: {
              kind: "ds160_manual",
              document_id: null,
              extraction_run_id: null,
              context: "ds160:manual",
            },
          },
          receipts: [],
        },
      },
    };

    const merged = mergeSavedDs160Drafts({
      current: saved,
      previous,
      savedFieldIds: new Set(["personal.given_names"]),
      schema: SCHEMA,
    });

    expect(merged["personal.given_names"]?.dirty).toBe(false);
    expect(merged["funding.loan"]).toMatchObject({
      dirty: true,
      value: "78 lakh",
    });
  });

  it("preserves dirty fields when an auth-token refresh reloads the same form", () => {
    const previous = createDs160Drafts(SCHEMA, CURRENT);
    previous["personal.given_names"] = {
      currency: "",
      dirty: true,
      value: "Unsaved Priya",
    };
    const refreshed = mergeReloadedDs160Drafts({
      current: {
        ...CURRENT,
        case_version: 5,
        values: {
          "personal.given_names": {
            value: "Saved Priya",
            currency: null,
            claim: {
              id: "claim-refresh",
              field_key: "ds160.personal.given_names",
              value: "Saved Priya",
              source: {
                kind: "ds160_manual",
                document_id: null,
                extraction_run_id: null,
                context: "ds160:manual",
              },
            },
            receipts: [],
          },
        },
      },
      previous,
      previousFormId: "form-1",
      schema: SCHEMA,
    });

    expect(refreshed["personal.given_names"]).toMatchObject({
      dirty: true,
      value: "Unsaved Priya",
    });
  });

  it("preserves meaningful false, zero, and empty-list answers", () => {
    const baseField = SCHEMA.sections[0]!.fields[0]!;

    expect(
      isDs160ValuePresent({ ...baseField, value_kind: "boolean" }, false),
    ).toBe(true);
    expect(
      isDs160ValuePresent({ ...baseField, value_kind: "money" }, 0),
    ).toBe(true);
    expect(
      isDs160ValuePresent({ ...baseField, value_kind: "json" }, []),
    ).toBe(true);
  });

  it("marks editable imported answers for explicit confirmation", () => {
    const imported: Ds160CurrentResponse = {
      ...CURRENT,
      values: {
        "personal.given_names": {
          value: "PRIYA",
          currency: null,
          claim: {
            id: "claim-imported",
            field_key: "ds160.personal.given_names",
            value: "PRIYA",
            page: 1,
            verbatim: "Given Names: PRIYA",
            source: {
              kind: "ds160_extracted",
              document_id: "document-1",
              extraction_run_id: "run-1",
              context: "ds160:confirmation_import",
            },
          },
          receipts: [],
        },
      },
    };

    const drafts = createDs160Drafts(SCHEMA, imported);
    expect(drafts["personal.given_names"]).toMatchObject({
      confirmationPending: true,
      dirty: false,
      value: "PRIYA",
    });
    expect(sectionProgress(SCHEMA.sections[0]!, drafts)).toEqual({
      complete: false,
      completed: 0,
      total: 1,
    });
    expect(buildSectionUpdateBatch(SCHEMA.sections[0]!, drafts)).toEqual({
      errors: {},
      updates: [
        {
          field_id: "personal.given_names",
          operation: "set",
          value: "PRIYA",
        },
      ],
    });
  });

  it("lets a newer import replace an unedited pending confirmation", () => {
    const importedValue = (value: string, claimId: string) => ({
      claim: {
        field_key: "ds160.personal.given_names",
        id: claimId,
        source: {
          context: "ds160:confirmation_import",
          document_id: "document-1",
          extraction_run_id: "run-1",
          kind: "ds160_extracted",
        },
        value,
      },
      currency: null,
      receipts: [],
      value,
    });
    const first = {
      ...CURRENT,
      values: {
        "personal.given_names": importedValue("PRIYA", "claim-import-1"),
      },
    } satisfies Ds160CurrentResponse;
    const second = {
      ...CURRENT,
      case_version: 5,
      values: {
        "personal.given_names": importedValue(
          "PRIYA DEVI",
          "claim-import-2",
        ),
      },
    } satisfies Ds160CurrentResponse;

    const merged = mergeSavedDs160Drafts({
      current: second,
      previous: createDs160Drafts(SCHEMA, first),
      savedFieldIds: new Set(),
      schema: SCHEMA,
    });

    expect(merged["personal.given_names"]).toMatchObject({
      confirmationPending: true,
      dirty: false,
      value: "PRIYA DEVI",
    });
  });

  it("does not silently accept an untouched missing required answer", () => {
    const drafts = createDs160Drafts(SCHEMA, CURRENT);

    expect(buildSectionUpdateBatch(SCHEMA.sections[0]!, drafts)).toEqual({
      errors: { "personal.given_names": "Given name(s) is required." },
      updates: [],
    });
  });

  it("never writes read-only confirmation fields", () => {
    const readOnlySection = {
      id: "confirmation",
      title: "Confirmation",
      description: "Imported metadata",
      fields: [
        {
          ...SCHEMA.sections[0]!.fields[0]!,
          id: "confirmation.application_id",
          field_key: "ds160.confirmation.application_id",
          section_id: "confirmation",
          editable: false,
          required: false,
        },
      ],
    };
    expect(
      buildSectionUpdateBatch(readOnlySection, {
        "confirmation.application_id": {
          currency: "",
          dirty: true,
          value: "AA00ABC123",
        },
      }),
    ).toEqual({ errors: {}, updates: [] });
  });

  it("rejects calendar-invalid dates before calling the API", () => {
    const dateField = {
      ...SCHEMA.sections[0]!.fields[0]!,
      id: "personal.date_of_birth",
      field_key: "ds160.personal.date_of_birth",
      label: "Date of birth",
      value_kind: "date" as const,
    };
    expect(
      buildSectionUpdateBatch(
        {
          id: "personal",
          title: "Personal",
          description: "Identity",
          fields: [dateField],
        },
        {
          "personal.date_of_birth": {
            currency: "",
            dirty: true,
            value: "2026-02-31",
          },
        },
      ),
    ).toEqual({
      errors: {
        "personal.date_of_birth": "Use a valid date in YYYY-MM-DD format.",
      },
      updates: [],
    });
  });

  it("rejects empty structured rows while keeping an intentional empty list", () => {
    const socialField = {
      ...SCHEMA.sections[0]!.fields[0]!,
      id: "social.identifiers",
      field_key: "ds160.social.identifiers",
      label: "Social media identifiers",
      value_kind: "json" as const,
    };
    const socialSection = {
      id: "social",
      title: "Social media",
      description: "Filed identifiers",
      fields: [socialField],
    };

    expect(
      buildSectionUpdateBatch(socialSection, {
        "social.identifiers": {
          currency: "",
          dirty: true,
          value: [{ platform: "", identifier: "" }],
        },
      }),
    ).toEqual({
      errors: {
        "social.identifiers":
          "Complete or remove social media identifiers entry 1.",
      },
      updates: [],
    });
    expect(
      buildSectionUpdateBatch(socialSection, {
        "social.identifiers": {
          currency: "",
          dirty: true,
          value: [],
        },
      }),
    ).toEqual({
      errors: {},
      updates: [
        {
          field_id: "social.identifiers",
          operation: "set",
          value: [],
        },
      ],
    });
  });
});
