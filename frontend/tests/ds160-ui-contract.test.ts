import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  ds160ImportStateFromDocuments,
  isAcceptedDs160File,
} from "@/components/ds160/ds160-import";
import {
  ds160ClaimForProvenance,
  ds160ConflictForReview,
  ds160ReceiptsForDisplay,
} from "@/components/ds160/ds160-provenance";
import {
  normalizeStructuredRows,
  structuredColumnsFor,
} from "@/components/ds160/ds160-structured-list";

function source(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8");
}

describe("DS-160 UI contract", () => {
  it("keeps manual entry primary while import uses the existing extraction path", () => {
    const workspace = source("../components/ds160/ds160-workspace.tsx");
    const importer = source("../components/ds160/ds160-import.tsx");

    expect(workspace).toContain('declaredDocumentType: "ds160_confirmation"');
    expect(workspace).toContain("fetchCurrentDs160");
    expect(workspace).toContain("createDs160Drafts");
    expect(workspace).toContain("mergeReloadedDs160Drafts");
    expect(workspace).toContain("ds160ImportStateFromDocuments");
    expect(workspace).toContain("Confirm & save section");
    expect(importer).toContain("Every section below remains available for manual entry.");
    expect(importer).toContain("attach source receipts");
  });

  it("renders the four-part field specification and real DS-160 cross-reference", () => {
    const field = source("../components/ds160/ds160-field.tsx");

    expect(field).toContain('label="What we want"');
    expect(field).toContain('label="Exact format"');
    expect(field).toContain('label="Worked example"');
    expect(field).toContain('label="DS-160 item"');
    expect(field).toContain("field.ds160_item");
    expect(field).toContain("field.document_sources");
    expect(field).toContain("<ProvenanceChip");
    expect(field).toContain("ds160ReceiptsForDisplay");
    expect(field).toContain("Imported answer awaiting your confirmation.");
  });

  it("uses structured repeatable rows instead of asking applicants for JSON", () => {
    const structured = source(
      "../components/ds160/ds160-structured-list.tsx",
    );

    expect(structuredColumnsFor("family.immediate_relatives_in_us")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ key: "name", label: "Legal name" }),
        expect.objectContaining({ key: "status", label: "Immigration status" }),
      ]),
    );
    expect(structuredColumnsFor("social.identifiers")).toEqual([
      { key: "platform", label: "Platform", placeholder: "LinkedIn" },
      {
        key: "identifier",
        label: "Identifier",
        placeholder: "priya-nair",
      },
    ]);
    expect(
      normalizeStructuredRows([
        { platform: "LinkedIn", identifier: "priya-nair" },
        "legacy-handle",
      ], "social.identifiers"),
    ).toEqual([
      { platform: "LinkedIn", identifier: "priya-nair" },
      { platform: "", identifier: "legacy-handle" },
    ]);
    expect(structured).not.toContain("<textarea");
    expect(structured).toContain("No entries to report");
  });

  it("reuses provenance, exact-page preview, and honest conflict machinery", () => {
    const workspace = source("../components/ds160/ds160-workspace.tsx");

    expect(workspace).toContain("<ConflictReview");
    expect(workspace).toContain("recordConflictExposure");
    expect(workspace).toContain("resolveConflict");
    expect(workspace).toContain("<DocumentPreview");
    expect(workspace).toContain("getDocumentPreview");
  });

  it("adapts DS-160 source kinds for shared receipt and conflict components", () => {
    const manualClaim = {
      id: "manual-claim",
      field_key: "ds160.personal.given_names",
      value: "Priya",
      source: {
        kind: "ds160_manual",
        document_id: null,
        extraction_run_id: null,
        context: "ds160:manual",
      },
    };
    const extractedClaim = {
      ...manualClaim,
      id: "extracted-claim",
      page: 2,
      verbatim: "Given Names: PRIYA",
      source: {
        kind: "ds160_extracted",
        document_id: "document-1",
        extraction_run_id: "run-1",
        context: "ds160:import",
      },
    };

    expect(ds160ClaimForProvenance(manualClaim)).toMatchObject({
      provenance: "user_entered",
      source: { kind: "user_entered" },
    });
    expect(ds160ClaimForProvenance(extractedClaim)).toMatchObject({
      page: 2,
      verbatim: "Given Names: PRIYA",
      source: { kind: "extracted", document_id: "document-1" },
    });
    expect(
      ds160ConflictForReview({
        field_key: "identity.given_names",
        status: "unresolved",
        claims: [manualClaim, extractedClaim],
        options: [
          {
            value: "Priya",
            currency: null,
            selected_claim_id: "manual-claim",
            claims: [manualClaim],
          },
          {
            value: "PRIYA",
            currency: null,
            selected_claim_id: "extracted-claim",
            claims: [extractedClaim],
          },
        ],
      }).options?.map((option) => option.claims[0]?.source?.kind),
    ).toEqual(["user_entered", "extracted"]);
    expect(
      ds160ReceiptsForDisplay({
        claim: manualClaim,
        currency: null,
        receipts: [extractedClaim, extractedClaim],
        value: "Priya",
      }).map((claim) => claim.id),
    ).toEqual(["manual-claim", "extracted-claim"]);
  });

  it("restores a confirmation import so extraction polling survives reload", () => {
    const baseDocument = {
      filename: "AA00ABC123.pdf",
      id: "document-1",
      media_type: "application/pdf",
      size_bytes: 512_000,
    };

    expect(
      ds160ImportStateFromDocuments([
        {
          ...baseDocument,
          document_type: "ds160_confirmation",
          status: "extracting",
        },
      ]),
    ).toMatchObject({
      document: { id: "document-1" },
      phase: "extracting",
    });
    expect(
      ds160ImportStateFromDocuments([
        {
          ...baseDocument,
          document_type: "ds160_confirmation",
          status: "done",
        },
      ]),
    ).toMatchObject({ phase: "ready", progress: 100 });
  });

  it("keeps non-filing and non-legal-advice copy visible on the form", () => {
    const workspace = source("../components/ds160/ds160-workspace.tsx");

    expect(workspace).toContain("This is not a filing tool.");
    expect(workspace).toContain("does not file, amend, or provide legal advice");
    expect(workspace).toContain("{current.disclaimer}");
    expect(workspace).toContain("{schema.disclaimer}");
  });

  it("fails closed when receipt metadata cannot load and offers a retry", () => {
    const workspace = source("../components/ds160/ds160-workspace.tsx");

    expect(workspace).toContain("caseApi.getCurrentReview()");
    expect(workspace).not.toContain("getCurrentReview().catch");
    expect(workspace).toContain("<Ds160LoadError");
    expect(workspace).toContain("Load form again");
  });

  it("uses the defined focus token and removes DS-160 transitions for reduced motion", () => {
    const sources = [
      source("../components/ds160/ds160-field.tsx"),
      source("../components/ds160/ds160-import.tsx"),
      source("../components/ds160/ds160-structured-list.tsx"),
      source("../components/ds160/ds160-workspace.tsx"),
    ];
    expect(sources.join("\n")).not.toContain("--focus-ring-soft");
    const unguardedTransitions = sources.flatMap((contents) =>
      contents
        .split("\n")
        .filter(
          (line) =>
            line.includes("transition") &&
            !line.includes("motion-reduce:transition-none"),
        ),
    );
    expect(unguardedTransitions).toEqual([]);
  });

  it("accepts supported artifacts and rejects oversized or unsafe files", () => {
    expect(
      isAcceptedDs160File({
        name: "AA00ABC123.pdf",
        size: 512_000,
        type: "application/pdf",
      }),
    ).toBe(true);
    expect(
      isAcceptedDs160File({
        name: "confirmation.exe",
        size: 512_000,
        type: "application/octet-stream",
      }),
    ).toBe(false);
    expect(
      isAcceptedDs160File({
        name: "large.pdf",
        size: 21 * 1024 * 1024,
        type: "application/pdf",
      }),
    ).toBe(false);
  });
});
