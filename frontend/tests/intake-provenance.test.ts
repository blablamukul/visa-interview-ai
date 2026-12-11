import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import {
  ConflictReview,
  conflictExposurePayloads,
} from "@/components/intake/conflict-review";
import { DocumentPreview } from "@/components/intake/document-preview";
import { ProvenanceChip } from "@/components/intake/provenance-chip";
import {
  createInitialIntakeDraft,
  mergeReviewIntoDraft,
} from "@/components/intake/intake-state";
import type { CaseClaim, CaseConflict } from "@/lib/case-api";

const document = {
  documentType: "loan_sanction",
  filename: "Loan sanction note.pdf",
  id: "doc-loan",
  mediaType: "application/pdf",
  progress: 100,
  sizeBytes: 2048,
  status: "done" as const,
};

const extractedClaim: CaseClaim = {
  currency: "INR",
  field_key: "finances.education_loan",
  id: "claim-extracted",
  page: 2,
  provenance: "extracted:doc-loan",
  source: {
    context: "document_extraction",
    document_id: "doc-loan",
    kind: "extracted",
  },
  value: "₹78 lakh",
  verbatim: "Sanctioned education loan amount: INR 78,00,000",
};

const manualClaim: CaseClaim = {
  currency: "INR",
  field_key: "finances.education_loan",
  id: "claim-manual",
  provenance: "user_entered",
  source: { context: "gap_fill", kind: "user_entered" },
  value: "₹70 lakh",
};

const conflict: CaseConflict = {
  entity_key: null,
  field_key: "finances.education_loan",
  options: [
    {
      claims: [extractedClaim],
      currency: "INR",
      selected_claim_id: extractedClaim.id,
      value: extractedClaim.value,
    },
    {
      claims: [manualClaim],
      currency: "INR",
      selected_claim_id: manualClaim.id,
      value: manualClaim.value,
    },
  ],
  status: "unresolved",
};

describe("intake provenance and conflict presentation", () => {
  it("shows filename, page, expandable quote, and a source-page action", () => {
    const markup = renderToStaticMarkup(
      createElement(ProvenanceChip, {
        claim: extractedClaim,
        document,
        onOpenDocument: () => undefined,
      }),
    );

    expect(markup).toContain("Loan sanction note · p.2");
    expect(markup).toContain("Sanctioned education loan amount");
    expect(markup).toContain("Open page 2");
  });

  it("opens a cited PDF at the exact receipt page", () => {
    const markup = renderToStaticMarkup(
      createElement(DocumentPreview, {
        error: null,
        loading: false,
        onClose: () => undefined,
        page: 2,
        url: "https://storage.example.test/loan.pdf?signature=abc",
      }),
    );

    expect(markup).toContain("#page=2&amp;view=FitH");
    expect(markup).toContain('title="Uploaded document, page 2"');
    const wizardSource = readFileSync(
      path.join(process.cwd(), "components/intake/intake-wizard.tsx"),
      "utf8",
    );
    expect(wizardSource).toMatch(
      /onOpenPreview=\{\(documentId, page\) =>[\s\S]*?openPreview\(documentId, page\)/,
    );
  });

  it("labels gap-fill values as manual and renders semantic options side by side", () => {
    const manualMarkup = renderToStaticMarkup(
      createElement(ProvenanceChip, { claim: manualClaim }),
    );
    const conflictMarkup = renderToStaticMarkup(
      createElement(ConflictReview, {
        conflicts: [conflict],
        documents: [document],
        onConfirm: async () => undefined,
        onOpenDocument: () => undefined,
      }),
    );

    expect(manualMarkup).toContain("You entered this during gap filling");
    expect(conflictMarkup).toContain("₹78 lakh");
    expect(conflictMarkup).toContain("₹70 lakh");
    expect(conflictMarkup).toContain("Loan sanction note · p.2");
    expect(conflictMarkup).toContain("You entered this during gap filling");
    expect(conflictMarkup).toContain("Confirm this value");
    expect(conflictMarkup).toContain("sm:grid-cols-2");
  });

  it("preserves receipts and keeps only actionable differences in intake state", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.2,
        data: {},
        id: "case-1",
        intake_step: 3,
        status: "draft",
        version: 4,
        visa_type: "F1",
      },
      claims: [extractedClaim],
      conflicts: [
        conflict,
        {
          ...conflict,
          field_key: "finances.savings",
          status: "resolved",
        },
      ],
      documents: [
        {
          document_type: "loan_sanction",
          filename: document.filename,
          id: document.id,
          media_type: document.mediaType,
          page_count: 3,
          size_bytes: document.sizeBytes,
          status: "done",
        },
      ],
    });

    expect(merged.reviewFields["finances.education_loan"]).toMatchObject({
      page: 2,
      sourceContext: "document_extraction",
      sourceDocumentId: "doc-loan",
    });
    expect(merged.documentReviewFields["doc-loan"][0]).toMatchObject({
      page: 2,
      verbatim: "Sanctioned education loan amount: INR 78,00,000",
    });
    expect(merged.documents[0].pageCount).toBe(3);
    expect(merged.conflicts).toEqual([conflict]);
  });

  it("renders no Review differences surface for a clean case", () => {
    const markup = renderToStaticMarkup(
      createElement(ConflictReview, {
        conflicts: [],
        documents: [],
        onConfirm: async () => undefined,
      }),
    );

    expect(markup).not.toContain("Review differences");
  });

  it("defers per-conflict exposure recording until the conflict UI commits", () => {
    const onExpose = vi.fn();
    renderToStaticMarkup(
      createElement(ConflictReview, {
        conflicts: [conflict],
        documents: [document],
        onConfirm: async () => undefined,
        onExpose,
      }),
    );

    expect(onExpose).not.toHaveBeenCalled();
    expect(
      conflictExposurePayloads([
        conflict,
        { ...conflict, field_key: "finances.savings", status: "resolved" },
      ]),
    ).toEqual([
      {
        claimIds: ["claim-extracted", "claim-manual"],
        entityKey: null,
        fieldKey: "finances.education_loan",
      },
    ]);
    const conflictSource = readFileSync(
      path.join(process.cwd(), "components/intake/conflict-review.tsx"),
      "utf8",
    );
    const wizardSource = readFileSync(
      path.join(process.cwd(), "components/intake/intake-wizard.tsx"),
      "utf8",
    );
    expect(conflictSource).toContain("useEffect(() => {");
    expect(conflictSource).toContain("onExpose(exposure)");
    expect(wizardSource).toContain("recordConflictExposure({");
    expect(wizardSource).toContain("onExposeConflict={exposeConflict}");
  });
});
