import { describe, expect, it } from "vitest";

import {
  createGapFieldUpdate,
  createGapFieldUpdates,
} from "@/components/intake/intake-state";

describe("gap-field persistence", () => {
  it("trims whitespace and emits an explicit clear without a value", () => {
    const update = createGapFieldUpdate("ties.post_study_plan", "  \n\t ");

    expect(update).toEqual({
      field_key: "ties.post_study_plan",
      operation: "clear",
      source_context: "gap_fill",
    });
    expect(update).not.toHaveProperty("value");
  });

  it("trims and persists a non-empty gap value", () => {
    expect(
      createGapFieldUpdate(
        "ties.post_study_plan",
        "  Return to India for health-tech roles.  ",
      ),
    ).toEqual({
      field_key: "ties.post_study_plan",
      operation: "set",
      source_context: "gap_fill",
      value: "Return to India for health-tech roles.",
    });
  });

  it("links a prefilled extracted value when gap filling confirms it", () => {
    expect(
      createGapFieldUpdate("finances.education_loan", " 78 lakh ", {
        claimIds: ["claim-loan"],
        confidence: 0.98,
        currency: "INR",
        dirty: false,
        entityKey: "bank-of-ashwapur",
        fieldKey: "finances.education_loan",
        label: "Education loan",
        provenance: "extracted:doc-loan",
        sourceDocumentId: "doc-loan",
        value: "₹78 lakh",
      }),
    ).toEqual({
      currency: "INR",
      entity_key: "bank-of-ashwapur",
      field_key: "finances.education_loan",
      operation: "set",
      resolves_claim_ids: ["claim-loan"],
      source_context: "gap_fill",
      value: "78 lakh",
    });
  });

  it("keeps a no-surname passport unambiguous while projecting legacy name keys", () => {
    const existingName = {
      claimIds: ["claim-name"],
      confidence: 0.99,
      currency: null,
      dirty: false,
      entityKey: null,
      fieldKey: "identity.name",
      label: "Passport name",
      provenance: "extracted:passport",
      sourceDocumentId: "passport",
      value: "Sujal Kumar",
    };

    expect(
      createGapFieldUpdates(
        "identity.surname",
        "",
        {
          "identity.given_names": "Sujal Kumar",
          "identity.surname": "",
        },
        { "identity.name": existingName },
      ),
    ).toEqual([
      {
        field_key: "identity.surname",
        operation: "clear",
        source_context: "gap_fill",
      },
      {
        currency: null,
        entity_key: null,
        field_key: "identity.name",
        operation: "set",
        resolves_claim_ids: ["claim-name"],
        source_context: "gap_fill",
        value: "Sujal Kumar",
      },
      {
        field_key: "identity.full_name",
        operation: "set",
        source_context: "gap_fill",
        value: "Sujal Kumar",
      },
    ]);
  });

  it("projects the sanctioned loan amount with currency and resolution receipts", () => {
    const existingLoan = {
      claimIds: ["claim-loan"],
      confidence: 0.98,
      currency: "INR",
      dirty: false,
      entityKey: "sbi",
      fieldKey: "finances.education_loan",
      label: "Education loan",
      provenance: "extracted:loan-letter",
      sourceDocumentId: "loan-letter",
      value: "₹78 lakh",
    };

    expect(
      createGapFieldUpdates(
        "finances.education_loan_sanctioned_amount",
        "78 lakh",
        {
          "finances.education_loan_currency": "INR",
          "finances.education_loan_sanctioned_amount": "78 lakh",
        },
        { "finances.education_loan": existingLoan },
      ),
    ).toEqual([
      {
        currency: "INR",
        field_key: "finances.education_loan_sanctioned_amount",
        operation: "set",
        source_context: "gap_fill",
        value: "78 lakh",
      },
      {
        currency: "INR",
        entity_key: "sbi",
        field_key: "finances.education_loan",
        operation: "set",
        resolves_claim_ids: ["claim-loan"],
        source_context: "gap_fill",
        value: "78 lakh",
      },
    ]);
  });
});
