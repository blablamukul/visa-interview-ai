import { describe, expect, it, vi } from "vitest";

import {
  DS160_SCHEMA_CENSUS,
  fetchCurrentDs160,
  fetchDs160Schema,
  patchCurrentDs160,
  patchCurrentDs160WithVersionRebase,
  type Ds160CurrentResponse,
  type Ds160SchemaResponse,
} from "@/lib/ds160-api";

const SCHEMA: Ds160SchemaResponse = {
  schema_version: 1,
  disclaimer:
    "VisaVoice models selected DS-160 answers for interview practice only.",
  sections: Object.entries(DS160_SCHEMA_CENSUS).map(
    ([sectionId, fieldIds]) => ({
      description: `${sectionId} answers exactly as filed.`,
      fields: fieldIds.map((fieldId) => ({
        document_sources: ["Supporting record"],
        ds160_item: `DS-160 — ${fieldId}`,
        editable: sectionId !== "confirmation",
        example: fieldId === "personal.given_names" ? "Priya" : "Example",
        expected_format: "Exact filed value.",
        field_key: `ds160.${fieldId}`,
        id: fieldId,
        label:
          fieldId === "personal.given_names" ? "Given name(s)" : fieldId,
        reconcile_field_key:
          fieldId === "personal.given_names" ? "identity.given_names" : null,
        required: fieldId === "personal.given_names",
        section_id: sectionId,
        value_kind: "text",
        what: `The ${fieldId} answer from the filed DS-160.`,
      })),
      id: sectionId,
      title: sectionId.replaceAll("_", " "),
    }),
  ),
};

const CLAIM = {
  id: "claim-1",
  field_key: "ds160.personal.given_names",
  value: "Priya",
  currency: null,
  confidence: 1,
  page: null,
  verbatim: null,
  provenance: "ds160_manual",
  source: {
    kind: "ds160_manual",
    document_id: null,
    extraction_run_id: null,
    context: "ds160:manual",
  },
};

function currentResponse(caseVersion = 7): Ds160CurrentResponse {
  return {
    form: {
      id: "ds160-form-1",
      case_file_id: "case-1",
      schema_version: 1,
    },
    case_version: caseVersion,
    status: "in_progress",
    completion: 20,
    disclaimer: SCHEMA.disclaimer,
    values: {
      "personal.given_names": {
        value: "Priya",
        currency: null,
        claim: CLAIM,
        receipts: [],
      },
    },
    conflicts: [],
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
    status,
  });
}

describe("DS-160 API", () => {
  it("pins the complete Phase E section and field census with four-part specs", () => {
    expect(DS160_SCHEMA_CENSUS).toEqual({
      confirmation: [
        "confirmation.application_id",
        "confirmation.confirmation_number",
      ],
      contact: ["contact.name", "contact.organization", "contact.relationship"],
      family: ["family.immediate_relatives_in_us"],
      funding: [
        "funding.payer_name",
        "funding.payer_relationship",
        "funding.payer_annual_income",
        "funding.liquid_funds",
        "funding.education_loan_sanctioned",
        "funding.scholarship",
      ],
      history: ["history.prior_us_travel", "history.prior_visa_refusals"],
      personal: [
        "personal.given_names",
        "personal.surname",
        "personal.date_of_birth",
        "personal.passport_country",
        "personal.passport_number",
      ],
      social: ["social.identifiers"],
      student_exchange: [
        "student_exchange.school_name",
        "student_exchange.course_of_study",
        "student_exchange.degree_level",
        "student_exchange.program_start_date",
        "student_exchange.sevis_id",
      ],
      travel: [
        "travel.purpose",
        "travel.intended_arrival_date",
        "travel.intended_stay_duration",
        "travel.us_address",
      ],
      work_education: [
        "work_education.primary_occupation",
        "work_education.current_employer",
        "work_education.employment_history",
        "work_education.education_history",
      ],
    });
    expect(SCHEMA.sections).toHaveLength(10);
    expect(SCHEMA.sections.flatMap((section) => section.fields)).toHaveLength(33);
    for (const section of SCHEMA.sections) {
      for (const field of section.fields) {
        expect(field).toMatchObject({
          ds160_item: expect.any(String),
          example: expect.any(String),
          expected_format: expect.any(String),
          what: expect.any(String),
        });
        expect(field.ds160_item.trim()).not.toBe("");
        expect(field.example.trim()).not.toBe("");
        expect(field.expected_format.trim()).not.toBe("");
        expect(field.what.trim()).not.toBe("");
      }
    }
  });

  it("loads the versioned field specification with authentication", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(SCHEMA));

    await expect(
      fetchDs160Schema({ fetchImpl, idToken: "firebase-token" }),
    ).resolves.toEqual(SCHEMA);
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/ds160/schema",
      expect.objectContaining({
        cache: "no-store",
        headers: expect.any(Headers),
      }),
    );
    const headers = fetchImpl.mock.calls[0]?.[1]?.headers as Headers;
    expect(headers.get("Authorization")).toBe("Bearer firebase-token");
  });

  it("rejects a partial schema instead of silently dropping a DS-160 field", async () => {
    const partial = structuredClone(SCHEMA);
    partial.sections
      .find((section) => section.id === "social")
      ?.fields.pop();
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(partial));

    await expect(
      fetchDs160Schema({ fetchImpl, idToken: "firebase-token" }),
    ).rejects.toMatchObject({ code: "invalid_ds160_response", status: 502 });
  });

  it("accepts typed values and provenance-carrying claims", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(currentResponse()));

    const current = await fetchCurrentDs160({
      fetchImpl,
      idToken: "firebase-token",
    });

    expect(current.values["personal.given_names"]?.claim.source).toEqual({
      kind: "ds160_manual",
      document_id: null,
      extraction_run_id: null,
      context: "ds160:manual",
    });
    expect(current.values["personal.given_names"]?.receipts).toEqual([]);
  });

  it("accepts extracted values only when their document receipt is complete", async () => {
    const extractedClaim = {
      ...CLAIM,
      id: "claim-extracted",
      page: 1,
      provenance: "ds160_extracted:document-1",
      source: {
        context: "ds160:confirmation_import",
        document_id: "document-1",
        extraction_run_id: "run-1",
        kind: "ds160_extracted",
      },
      verbatim: "Given Names: PRIYA",
    };
    const response = currentResponse();
    response.values["personal.given_names"] = {
      claim: extractedClaim,
      currency: null,
      receipts: [extractedClaim],
      value: "Priya",
    };
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(response));

    await expect(
      fetchCurrentDs160({ fetchImpl, idToken: "firebase-token" }),
    ).resolves.toMatchObject({
      values: {
        "personal.given_names": {
          claim: { page: 1, verbatim: "Given Names: PRIYA" },
        },
      },
    });

    const incompleteClaim = { ...extractedClaim, verbatim: null };
    response.values["personal.given_names"] = {
      claim: incompleteClaim,
      currency: null,
      receipts: [incompleteClaim],
      value: "Priya",
    };
    fetchImpl.mockResolvedValueOnce(jsonResponse(response));
    await expect(
      fetchCurrentDs160({ fetchImpl, idToken: "firebase-token" }),
    ).rejects.toMatchObject({ code: "invalid_ds160_response" });
  });

  it("refreshes authentication once for safe reads", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ detail: "Authentication is required" }, 401))
      .mockResolvedValueOnce(jsonResponse(currentResponse()));
    const refreshIdToken = vi.fn().mockResolvedValue("fresh-token");

    await fetchCurrentDs160({
      fetchImpl,
      idToken: "stale-token",
      refreshIdToken,
    });

    expect(refreshIdToken).toHaveBeenCalledOnce();
    const firstHeaders = fetchImpl.mock.calls[0]?.[1]?.headers as Headers;
    const secondHeaders = fetchImpl.mock.calls[1]?.[1]?.headers as Headers;
    expect(firstHeaders.get("Authorization")).toBe("Bearer stale-token");
    expect(secondHeaders.get("Authorization")).toBe("Bearer fresh-token");
  });

  it("writes a versioned manual update to the current form", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(currentResponse(8)));

    await patchCurrentDs160({
      fetchImpl,
      idToken: "firebase-token",
      payload: {
        base_version: 7,
        updates: [
          {
            field_id: "personal.given_names",
            operation: "set",
            value: "Priya Devi",
          },
        ],
      },
    });

    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/ds160/current",
      expect.objectContaining({
        body: JSON.stringify({
          base_version: 7,
          updates: [
            {
              field_id: "personal.given_names",
              operation: "set",
              value: "Priya Devi",
            },
          ],
        }),
        method: "PATCH",
      }),
    );
  });

  it("does not replay a versioned write after a 401", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse({ detail: "Authentication is required" }, 401));
    const refreshIdToken = vi.fn().mockResolvedValue("fresh-token");

    await expect(
      patchCurrentDs160({
        fetchImpl,
        idToken: "stale-token",
        refreshIdToken,
        payload: {
          base_version: 7,
          updates: [{ field_id: "personal.surname", value: "Nair" }],
        },
      }),
    ).rejects.toMatchObject({
      code: "auth_required",
      message: "Authentication is required",
    });
    expect(fetchImpl).toHaveBeenCalledOnce();
    expect(refreshIdToken).not.toHaveBeenCalled();
  });

  it("rebases the same edits after a concurrent case-file update", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse(
          {
            detail: {
              code: "case_version_conflict",
              retryable: false,
            },
          },
          409,
        ),
      )
      .mockResolvedValueOnce(jsonResponse(currentResponse(8)))
      .mockResolvedValueOnce(jsonResponse(currentResponse(9)));

    const saved = await patchCurrentDs160WithVersionRebase({
      fetchImpl,
      idToken: "firebase-token",
      payload: {
        base_version: 7,
        updates: [
          {
            field_id: "funding.education_loan_sanctioned",
            value: "78 lakh",
            currency: "INR",
          },
        ],
      },
    });

    expect(saved.case_version).toBe(9);
    const firstPatch = JSON.parse(
      String(fetchImpl.mock.calls[0]?.[1]?.body),
    ) as { base_version: number };
    const rebasedPatch = JSON.parse(
      String(fetchImpl.mock.calls[2]?.[1]?.body),
    ) as { base_version: number };
    expect(firstPatch.base_version).toBe(7);
    expect(rebasedPatch.base_version).toBe(8);
  });

  it("rejects malformed state instead of rendering untrusted values", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({
        ...currentResponse(),
        completion: 108,
      }),
    );

    await expect(
      fetchCurrentDs160({ fetchImpl, idToken: "firebase-token" }),
    ).rejects.toMatchObject({
      code: "invalid_ds160_response",
      status: 502,
    });
  });

  it("requires the receipt collection returned by the DS-160 contract", async () => {
    const malformed = currentResponse();
    const value = malformed.values["personal.given_names"];
    if (!value) throw new Error("test fixture is missing the personal name");
    const withoutReceipts = {
      claim: value.claim,
      currency: value.currency,
      value: value.value,
    };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      jsonResponse({
        ...malformed,
        values: { "personal.given_names": withoutReceipts },
      }),
    );

    await expect(
      fetchCurrentDs160({ fetchImpl, idToken: "firebase-token" }),
    ).rejects.toMatchObject({ code: "invalid_ds160_response", status: 502 });
  });

  it("preserves string validation detail from the backend", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse({ detail: "value must not be blank" }, 422));

    await expect(
      patchCurrentDs160({
        fetchImpl,
        idToken: "firebase-token",
        payload: {
          base_version: 7,
          updates: [{ field_id: "personal.given_names", value: "" }],
        },
      }),
    ).rejects.toMatchObject({
      message: "value must not be blank",
      status: 422,
    });
  });
});
