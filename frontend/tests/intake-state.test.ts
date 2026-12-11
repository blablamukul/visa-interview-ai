import { describe, expect, it, vi } from "vitest";
import {
  Children,
  createElement,
  isValidElement,
  type ReactElement,
  type ReactNode,
} from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  calculateLocalCompleteness,
  createReviewSaveBatch,
  createInitialIntakeDraft,
  detectDocumentType,
  GAP_CHUNKS,
  intakeStorageKey,
  isAcceptedIntakeFile,
  isValidCaseVersion,
  mergeConflictResolutionIntoDraft,
  mergeReviewIntoDraft,
  navigateIntakeDraft,
  parseStoredIntakeDraft,
  reconcileSavedReviewFields,
  SUMMARY_SECTIONS,
  valueForField,
} from "@/components/intake/intake-state";
import { ProgressRail } from "@/components/intake/progress-rail";
import { ReviewStep } from "@/components/intake/review-step";
import { SummaryStep } from "@/components/intake/summary-step";
import { UploadStep } from "@/components/intake/upload-step";
import { WelcomeStep } from "@/components/intake/welcome-step";

function nodeText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (!isValidElement<{ children?: ReactNode }>(node)) return "";
  return Children.toArray(node.props.children).map(nodeText).join("");
}

function buttonWithText(
  node: ReactNode,
  text: string,
): ReactElement<{ children?: ReactNode; onClick?: () => void }> | null {
  if (!isValidElement<{ children?: ReactNode; onClick?: () => void }>(node)) {
    return null;
  }
  if (node.type === "button" && nodeText(node).includes(text)) return node;
  for (const child of Children.toArray(node.props.children)) {
    const match = buttonWithText(child, text);
    if (match) return match;
  }
  return null;
}

describe("intake draft state", () => {
  it("restores the last valid wizard step and rejects corrupt storage", () => {
    const restored = parseStoredIntakeDraft(
      JSON.stringify({
        ...createInitialIntakeDraft(),
        currentStep: 4,
        gapChunkIndex: 6,
        gapFields: { "ties.post_study_plan": "Return to India" },
      }),
    );

    expect(restored.currentStep).toBe(4);
    expect(restored.gapChunkIndex).toBe(6);
    expect(restored.gapFields["ties.post_study_plan"]).toBe(
      "Return to India",
    );
    expect(parseStoredIntakeDraft("not-json").currentStep).toBe(1);
  });

  it("offers explicit resume and document-skip paths", () => {
    const welcome = renderToStaticMarkup(
      createElement(WelcomeStep, {
        existingDocumentCount: 2,
        onContinue: () => undefined,
        onResume: () => undefined,
        onSelectionChange: () => undefined,
        selectedDocumentTypes: [],
      }),
    );
    const emptyUpload = renderToStaticMarkup(
      createElement(UploadStep, {
        actionByDocumentId: {},
        documents: [],
        onBack: () => undefined,
        onContinueToReview: () => undefined,
        onFiles: () => undefined,
        onReextract: () => undefined,
        onRemove: () => undefined,
        onRetry: () => undefined,
        onSkipToGapFill: () => undefined,
        selectedDocumentTypes: [],
      }),
    );

    expect(welcome).toContain("Resume saved case");
    expect(welcome).toContain("Add more documents");
    expect(emptyUpload).toContain("Fill details manually");
    expect(emptyUpload).not.toContain("Review extracted details");
  });

  it("distinguishes a finalized summary from updating the case file", () => {
    const draft = createInitialIntakeDraft();
    draft.caseStatus = "ready";
    draft.currentStep = 5;
    const finalize = vi.fn();
    const startInterview = vi.fn();
    const summary = SummaryStep({
      completeness: 82,
      draft,
      finalizeError: null,
      isFinalized: true,
      isFinalizing: false,
      onBack: () => undefined,
      onEditStep: () => undefined,
      onFinalize: finalize,
      onReturnDashboard: () => undefined,
      onStartInterview: startInterview,
    });
    const markup = renderToStaticMarkup(
      summary,
    );

    expect(markup).toContain("Start interview");
    expect(markup).toContain("Update case file");
    expect(markup).toContain("Return to dashboard");
    expect(markup).not.toContain("Finalize and start interview");
    buttonWithText(summary, "Start interview")?.props.onClick?.();
    expect(startInterview).toHaveBeenCalledOnce();
    expect(finalize).not.toHaveBeenCalled();
  });

  it("uses distinct local draft keys for each Firebase account", () => {
    expect(intakeStorageKey("firebase-user-a")).toBe(
      "visavoice:intake-draft:v1:firebase-user-a",
    );
    expect(intakeStorageKey("firebase-user-a")).not.toBe(
      intakeStorageKey("firebase-user-b"),
    );
    expect(intakeStorageKey("user/with spaces")).toBe(
      "visavoice:intake-draft:v1:user%2Fwith%20spaces",
    );
  });

  it("treats an authenticated fresh case at version zero as patchable", () => {
    expect(isValidCaseVersion(0)).toBe(true);
    expect(isValidCaseVersion(1)).toBe(true);
    expect(isValidCaseVersion(-1)).toBe(false);
    expect(isValidCaseVersion(1.5)).toBe(false);
  });

  it("defines nine navigable sections and a four-part specification for every field", () => {
    const presentedFields = GAP_CHUNKS.flatMap((chunk) =>
      chunk.fields.map((field) => field.fieldKey),
    );
    const summaryFields = SUMMARY_SECTIONS.flatMap(
      (section) => section.fieldKeys,
    );

    expect(GAP_CHUNKS).toHaveLength(9);
    expect(GAP_CHUNKS.every((chunk) => chunk.fields.length > 0)).toBe(true);
    expect(new Set(presentedFields).size).toBe(presentedFields.length);
    expect(
      GAP_CHUNKS.every((chunk) =>
        chunk.fields.every((field) =>
          [
            field.spec.what,
            field.spec.format,
            field.spec.example,
            field.spec.source,
          ].every((part) => part.trim().length > 0),
        ),
      ),
    ).toBe(true);
    expect(presentedFields).toEqual(
      expect.arrayContaining([
        "identity.given_names",
        "identity.surname",
        "finances.education_loan_currency",
        "finances.education_loan_sanctioned_amount",
        "finances.education_loan_disbursed_amount",
        "finances.loan_cosigner_name",
        "finances.loan_cosigner_relationship",
        "finances.sponsor_name",
        "finances.sponsor_relationship",
        "academics.english_test_name",
        "academics.english_test_score",
        "vetting.social_media_platforms",
        "vetting.social_media_identifiers",
      ]),
    );
    expect(presentedFields).not.toContain("identity.name");
    expect(presentedFields).not.toContain("finances.education_loan");
    expect(presentedFields).not.toContain("finances.loan_cosigner");
    expect(summaryFields.toSorted()).toEqual(
      [...presentedFields, "admission.ranking_tier"].toSorted(),
    );
  });

  it("prefills gap-fill fields from extraction until the user edits them", () => {
    const draft = createInitialIntakeDraft();
    draft.reviewFields["identity.name"] = {
      claimIds: ["claim-name"],
      confidence: 0.99,
      currency: null,
      dirty: false,
      entityKey: null,
      fieldKey: "identity.name",
      label: "Passport name",
      provenance: "extracted:doc-passport",
      sourceDocumentId: "doc-passport",
      value: "Arjun Mehta",
    };
    draft.reviewFields["finances.education_loan"] = {
      claimIds: ["claim-loan"],
      confidence: 0.98,
      currency: "INR",
      dirty: false,
      entityKey: null,
      fieldKey: "finances.education_loan",
      label: "Education loan",
      provenance: "extracted:doc-1",
      sourceDocumentId: "doc-1",
      value: "78 lakh",
    };

    expect(valueForField(draft, "identity.given_names")).toBe("Arjun Mehta");
    expect(
      valueForField(draft, "finances.education_loan_sanctioned_amount"),
    ).toBe("78 lakh");
    draft.gapFields["identity.given_names"] = "Arjun";
    draft.gapFields["finances.education_loan_sanctioned_amount"] = "80 lakh";
    expect(valueForField(draft, "identity.given_names")).toBe("Arjun");
    expect(
      valueForField(draft, "finances.education_loan_sanctioned_amount"),
    ).toBe("80 lakh");
  });

  it("reconciles a conflict choice back into decomposed gap fields", () => {
    const draft = createInitialIntakeDraft();
    draft.gapFields["finances.education_loan_sanctioned_amount"] = "₹42 lakh";

    const merged = mergeConflictResolutionIntoDraft(
      draft,
      {
        case_file: {
          completeness: 1,
          data: { finances: { education_loan: "38,00,000" } },
          id: "case-loan-resolution",
          intake_step: 4,
          status: "draft",
          version: 7,
          visa_type: "F1",
        },
        claims: [
          {
            confidence: 0.99,
            currency: "INR",
            field_key: "finances.education_loan",
            id: "claim-selected-loan",
            page: 1,
            provenance: "extracted:doc-loan",
            source: {
              document_id: "doc-loan",
              kind: "extracted",
            },
            value: "38,00,000",
            verbatim: "INR 38,00,000",
          },
        ],
        conflicts: [],
        documents: [
          {
            document_type: "loan_sanction",
            filename: "loan.pdf",
            id: "doc-loan",
            media_type: "application/pdf",
            size_bytes: 2048,
            status: "done",
          },
        ],
      },
      "finances.education_loan",
    );

    expect(
      merged.gapFields["finances.education_loan_sanctioned_amount"],
    ).toBeUndefined();
    expect(
      valueForField(merged, "finances.education_loan_sanctioned_amount"),
    ).toBe("38,00,000");
  });

  it("detects common document types from practical filenames", () => {
    expect(detectDocumentType("Arjun_I-20.pdf")).toBe("i20");
    expect(detectDocumentType("Bank-of-Ashwapur-statement.jpg")).toBe(
      "bank_statement",
    );
    expect(detectDocumentType("education-loan-sanction.pdf")).toBe(
      "loan_sanction",
    );
    expect(detectDocumentType("semester_marksheet.png")).toBe(
      "academic_transcript",
    );
  });

  it("merges source claims while preserving unsynced user edits", () => {
    const draft = createInitialIntakeDraft();
    draft.currentStep = 3;
    draft.reviewFields["admission.university"] = {
      claimIds: ["claim-old"],
      confidence: null,
      currency: null,
      dirty: true,
      entityKey: null,
      fieldKey: "admission.university",
      label: "University",
      provenance: "user_entered",
      sourceDocumentId: "doc-1",
      value: "Corrected University",
    };

    const merged = mergeReviewIntoDraft(draft, {
      case_file: {
        completeness: 0.61,
        data: { identity: { name: "Arjun Mehta" } },
        id: "case-1",
        status: "draft",
        intake_step: 2,
        version: 6,
        visa_type: "F1",
      },
      claims: [
        {
          confidence: 0.66,
          field_key: "admission.university",
          id: "claim-new",
          provenance: "extracted:doc-1",
          source_document_id: "doc-1",
          value: "Misread University",
        },
      ],
      conflicts: [],
      documents: [
        {
          document_type: "admit_letter",
          filename: "admit.pdf",
          id: "doc-1",
          media_type: "application/pdf",
          size_bytes: 2048,
          status: "needs_review",
        },
      ],
    });

    expect(merged.currentStep).toBe(3);
    expect(merged.completeness).toBe(61);
    expect(merged.reviewFields["admission.university"].value).toBe(
      "Corrected University",
    );
    expect(merged.reviewFields["identity.name"].value).toBe("Arjun Mehta");
  });

  it("opens a finalized case at its summary and preserves document action tokens", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.92,
        data: { identity: { name: "Arjun Mehta" } },
        id: "case-ready",
        intake_step: 3,
        status: "ready",
        version: 8,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [
        {
          document_type: "i20",
          filename: "i20.pdf",
          id: "document-1",
          latest_extraction: {
            id: "run-current",
            status: "succeeded",
          },
          media_type: "application/pdf",
          size_bytes: 2048,
          status: "done",
        },
      ],
    });

    expect(merged.caseStatus).toBe("ready");
    expect(merged.currentStep).toBe(5);
    expect(merged.documents[0].latestExtractionRunId).toBe("run-current");
  });

  it("keeps the completed summary reachable while a ready case is viewed for edits", () => {
    const readyDraft = createInitialIntakeDraft();
    readyDraft.caseStatus = "ready";
    readyDraft.currentStep = 5;
    readyDraft.furthestStep = 5;

    const editNavigation = navigateIntakeDraft(readyDraft, 4);
    const summaryNavigation = navigateIntakeDraft(editNavigation.draft, 5);

    expect(editNavigation.stepToPersist).toBeNull();
    expect(editNavigation.draft).toMatchObject({
      caseStatus: "ready",
      currentStep: 4,
      furthestStep: 5,
    });
    expect(summaryNavigation.stepToPersist).toBeNull();
    expect(summaryNavigation.draft.currentStep).toBe(5);

    const rail = renderToStaticMarkup(
      createElement(ProgressRail, {
        availableThrough: editNavigation.draft.furthestStep,
        currentStep: editNavigation.draft.currentStep,
        onStepSelect: () => undefined,
        saveLabel: "Synced with case file",
      }),
    );
    const storyButton = rail.match(
      /<button aria-current="step" aria-label="Complete your profile, current stage"[\s\S]*?<\/button>/,
    )?.[0];
    expect(storyButton).toBeDefined();
    expect(storyButton).not.toContain(' disabled=""');
  });

  it("keeps a failed local upload available when reconciliation finds no server document", () => {
    const draft = createInitialIntakeDraft();
    draft.documents.push({
      documentType: "bank_statement",
      error: "The upload was interrupted. The file remains on this device.",
      filename: "bank-statement.pdf",
      id: "local-bank",
      mediaType: "application/pdf",
      progress: 99,
      sha256: "a".repeat(64),
      sizeBytes: 2048,
      status: "failed",
    });

    const merged = mergeReviewIntoDraft(draft, {
      case_file: {
        completeness: 0,
        data: {},
        id: "case-1",
        status: "draft",
        intake_step: 2,
        version: 0,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [],
    });

    expect(merged.documents).toEqual(draft.documents);
  });

  it("replaces a failed local upload when reconciliation finds the committed document", () => {
    const draft = createInitialIntakeDraft();
    draft.documents.push({
      documentType: "bank_statement",
      error: "The upload was interrupted. The file remains on this device.",
      filename: "bank-statement.pdf",
      id: "local-bank",
      mediaType: "application/pdf",
      progress: 99,
      sha256: "a".repeat(64),
      sizeBytes: 2048,
      status: "failed",
    });

    const merged = mergeReviewIntoDraft(draft, {
      case_file: {
        completeness: 0.1,
        data: {},
        id: "case-1",
        status: "draft",
        intake_step: 2,
        version: 1,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [
        {
          document_type: "bank_statement",
          filename: "bank-statement.pdf",
          id: "server-bank",
          media_type: "application/pdf",
          sha256: "a".repeat(64),
          size_bytes: 2048,
          status: "done",
        },
      ],
    });

    expect(merged.documents).toEqual([
      expect.objectContaining({
        error: undefined,
        id: "server-bank",
        status: "done",
      }),
    ]);
  });

  it("does not collapse a same-name same-size upload with a different digest", () => {
    const draft = createInitialIntakeDraft();
    draft.documents.push({
      documentType: "bank_statement",
      error: "The upload was interrupted. The file remains on this device.",
      filename: "bank-statement.pdf",
      id: "local-bank",
      mediaType: "application/pdf",
      progress: 99,
      sha256: "a".repeat(64),
      sizeBytes: 2048,
      status: "failed",
    });

    const merged = mergeReviewIntoDraft(draft, {
      case_file: {
        completeness: 0.1,
        data: {},
        id: "case-1",
        status: "draft",
        intake_step: 2,
        version: 1,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [
        {
          document_type: "bank_statement",
          filename: "bank-statement.pdf",
          id: "server-bank",
          media_type: "application/pdf",
          sha256: "b".repeat(64),
          size_bytes: 2048,
          status: "done",
        },
      ],
    });

    expect(merged.documents).toHaveLength(2);
    expect(merged.documents.map((document) => document.id)).toEqual([
      "server-bank",
      "local-bank",
    ]);
  });

  it("retains overlapping extracted fields on each source document tab", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.4,
        data: {},
        id: "case-1",
        intake_step: 3,
        status: "draft",
        version: 2,
        visa_type: "F1",
      },
      claims: [
        {
          confidence: 0.98,
          field_key: "admission.university",
          id: "claim-i20-university",
          provenance: "extracted:doc-i20",
          source_document_id: "doc-i20",
          value: "Middlebrook State University",
        },
        {
          confidence: 0.94,
          field_key: "admission.university",
          id: "claim-admit-university",
          provenance: "extracted:doc-admit",
          source_document_id: "doc-admit",
          value: "Middlebrook State University — Graduate School",
        },
      ],
      conflicts: [],
      documents: [
        {
          document_type: "i20",
          filename: "i20.pdf",
          id: "doc-i20",
          latest_extraction: { id: "run-i20", status: "succeeded" },
          media_type: "application/pdf",
          size_bytes: 2048,
          status: "done",
        },
        {
          document_type: "admit_letter",
          filename: "admit.pdf",
          id: "doc-admit",
          latest_extraction: { id: "run-admit", status: "succeeded" },
          media_type: "application/pdf",
          size_bytes: 2048,
          status: "done",
        },
      ],
    });
    const renderReview = (documents: typeof merged.documents) =>
      renderToStaticMarkup(
        createElement(ReviewStep, {
          actionByDocumentId: {},
          conflicts: [],
          documentReviewFields: merged.documentReviewFields,
          documents,
          onBack: () => undefined,
          onContinue: () => undefined,
          onFieldChange: () => undefined,
          onLoadPreview: async () => null,
          onOpenPreview: () => undefined,
          onReextract: () => undefined,
          onRemove: () => undefined,
          onResolveConflict: async () => undefined,
          onSave: () => undefined,
          reviewFields: merged.reviewFields,
          saveState: "idle" as const,
        }),
      );

    expect(merged.documentReviewFields["doc-i20"][0].value).toBe(
      "Middlebrook State University",
    );
    expect(merged.documentReviewFields["doc-admit"][0].value).toBe(
      "Middlebrook State University — Graduate School",
    );
    expect(renderReview(merged.documents)).toContain(
      'value="Middlebrook State University"',
    );
    expect(renderReview(merged.documents.toReversed())).toContain(
      'value="Middlebrook State University — Graduate School"',
    );
  });

  it("keeps a reviewed field grouped with the extracted source document", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.2,
        data: {},
        id: "case-1",
        status: "draft",
        intake_step: 3,
        version: 2,
        visa_type: "F1",
      },
      claims: [
        {
          confidence: 0.99,
          field_key: "identity.name",
          id: "claim-extracted-name",
          provenance: "extracted:doc-1",
          source: {
            document_id: "doc-1",
            extraction_run_id: "run-1",
            kind: "extracted",
          },
          value: "Arjun Mehta",
        },
        {
          confidence: 1,
          field_key: "identity.name",
          id: "claim-reviewed-name",
          provenance: "user_entered",
          resolves_claim_ids: ["claim-extracted-name"],
          source: {
            document_id: null,
            extraction_run_id: null,
            kind: "user_entered",
          },
          value: "Arjun Mehta reviewed",
        },
      ],
      conflicts: [],
      documents: [
        {
          document_type: "i20",
          filename: "i20.pdf",
          id: "doc-1",
          media_type: "application/pdf",
          size_bytes: 2048,
          status: "done",
        },
      ],
    });

    expect(merged.reviewFields["identity.name"]).toMatchObject({
      provenance: "user_entered",
      sourceDocumentId: "doc-1",
      value: "Arjun Mehta reviewed",
    });
  });

  it("treats API claim envelopes as one editable field", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.2,
        data: {
          "admission.university": {
            claim_id: "claim-university",
            currency: null,
            entity_key: null,
            provenance: "extracted:doc-1",
            value: "Middlebrook State University",
          },
        },
        id: "case-1",
        status: "draft",
        intake_step: 3,
        version: 1,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [],
    });

    expect(Object.keys(merged.reviewFields)).toEqual([
      "admission.university",
    ]);
    expect(merged.reviewFields["admission.university"].value).toBe(
      "Middlebrook State University",
    );
  });

  it("keeps a server-derived ranking available to the summary", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.2,
        data: {
          "admission.ranking_tier": {
            claim_id: "claim-ranking",
            currency: null,
            entity_key: null,
            provenance: "system_derived",
            value: "tier_2",
          },
        },
        id: "case-1",
        status: "draft",
        intake_step: 4,
        version: 1,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [],
    });

    expect(
      GAP_CHUNKS.some((chunk) =>
        chunk.fields.some(
          (field) => field.fieldKey === "admission.ranking_tier",
        ),
      ),
    ).toBe(false);
    expect(valueForField(merged, "admission.ranking_tier")).toBe("tier_2");
  });

  it("unwraps entity-scoped claim envelopes without exposing metadata", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0.2,
        data: {
          finances: {
            sponsor: [
              {
                claim_id: "claim-father",
                confidence: 0.98,
                currency: "INR",
                entity_key: "father",
                provenance: "extracted:doc-1",
                value: "Father, pharmacist, INR 1,400,000 annual income",
              },
              {
                claim_id: "claim-mother",
                confidence: 0.96,
                currency: "INR",
                entity_key: "mother",
                provenance: "extracted:doc-2",
                value: "Mother, teacher, INR 900,000 annual income",
              },
            ],
          },
        },
        id: "case-1",
        status: "draft",
        intake_step: 3,
        version: 1,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [],
    });

    expect(Object.keys(merged.reviewFields)).toEqual(["finances.sponsor"]);
    expect(merged.reviewFields["finances.sponsor"].value).toBe(
      "Father, pharmacist, INR 1,400,000 annual income, Mother, teacher, INR 900,000 annual income",
    );
    expect(merged.reviewFields["finances.sponsor"].value).not.toContain(
      "claim_id",
    );
    expect(merged.reviewFields["finances.sponsor"].value).not.toContain(
      "provenance",
    );
  });

  it("keeps a newer edit dirty when an older save finishes", () => {
    const originalField = {
      claimIds: ["claim-1"],
      confidence: null,
      currency: null,
      dirty: true,
      entityKey: null,
      fieldKey: "admission.university",
      label: "University",
      provenance: "user_entered",
      sourceDocumentId: null,
      value: "Older University",
    };
    const firstBatch = createReviewSaveBatch({
      "admission.university": originalField,
    });
    const editedWhileSaving = {
      ...originalField,
      value: "Newer University",
    };

    const reconciled = reconcileSavedReviewFields(
      { "admission.university": editedWhileSaving },
      firstBatch.submittedValues,
    );
    const secondBatch = createReviewSaveBatch(reconciled);

    expect(reconciled["admission.university"]).toBe(editedWhileSaving);
    expect(reconciled["admission.university"].dirty).toBe(true);
    expect(firstBatch.updates).toMatchObject([
      { field_key: "admission.university", value: "Older University" },
    ]);
    expect(secondBatch.updates).toMatchObject([
      { field_key: "admission.university", value: "Newer University" },
    ]);
  });

  it("serializes a whitespace-only review value as an explicit clear without a value", () => {
    const batch = createReviewSaveBatch({
      "ties.property": {
        claimIds: ["claim-property"],
        confidence: 0.82,
        currency: null,
        dirty: true,
        entityKey: null,
        fieldKey: "ties.property",
        label: "Property or business ties",
        provenance: "user_entered",
        sourceDocumentId: "document-1",
        value: "  \n\t ",
      },
    });

    expect(batch.updates).toEqual([
      {
        currency: null,
        entity_key: null,
        field_key: "ties.property",
        operation: "clear",
        resolves_claim_ids: ["claim-property"],
        source_document_id: "document-1",
        source_context: "review",
      },
    ]);
    expect(batch.updates[0]).not.toHaveProperty("value");
  });

  it("shows a failed extraction's nested safe message with a retry action", () => {
    const safeMessage =
      "We could not read this document. Try again or upload a clearer copy.";
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0,
        data: {},
        id: "case-1",
        status: "draft",
        intake_step: 2,
        version: 1,
        visa_type: "F1",
      },
      claims: [],
      conflicts: [],
      documents: [
        {
          document_type: "bank_statement",
          filename: "unreadable-bank-statement.pdf",
          id: "document-1",
          latest_extraction: {
            error: {
              code: "document_extraction_failed",
              message: safeMessage,
              retryable: true,
            },
            id: "extraction-1",
            status: "failed",
          },
          media_type: "application/pdf",
          size_bytes: 4096,
          status: "failed",
        },
      ],
    });

    expect(merged.documents[0]).toMatchObject({
      error: safeMessage,
      status: "failed",
    });

    const markup = renderToStaticMarkup(
      createElement(UploadStep, {
        actionByDocumentId: {},
        documents: merged.documents,
        onBack: () => undefined,
        onContinueToReview: () => undefined,
        onFiles: () => undefined,
        onReextract: () => undefined,
        onRemove: () => undefined,
        onRetry: () => undefined,
        onSkipToGapFill: () => undefined,
        selectedDocumentTypes: [],
      }),
    );
    expect(markup).toContain(safeMessage);
    expect(markup).toContain("Extract again");
    expect(markup).toContain("Remove from case");
    expect(markup).toContain("The original remains retained");
  });

  it("counts locally entered core fields without overstating completeness", () => {
    const draft = createInitialIntakeDraft();
    draft.gapFields = {
      "ties.family_in_india": "Parents in Nashik",
      "ties.post_study_plan": "Return for a product security role",
      "vetting.social_media_identifiers": "LinkedIn — arjunm",
    };

    expect(calculateLocalCompleteness(draft)).toBe(10);
  });

  it("allows a complete manually entered case to reach 100 without documents", () => {
    const draft = createInitialIntakeDraft();
    for (const field of GAP_CHUNKS.flatMap((chunk) => chunk.fields)) {
      draft.gapFields[field.fieldKey] = "Provided by applicant";
    }

    expect(draft.documents).toEqual([]);
    expect(calculateLocalCompleteness(draft)).toBe(100);
  });

  it("keeps a cleared server field absent instead of resurrecting an older claim", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 0,
        data: {},
        id: "case-1",
        status: "draft",
        version: 2,
        visa_type: "F1",
      },
      claims: [
        {
          field_key: "ties.property",
          id: "claim-value",
          operation: "set",
          provenance: "extracted:doc-1",
          value: "Family apartment in Pune",
        },
        {
          field_key: "ties.property",
          id: "claim-clear",
          operation: "clear",
          provenance: "user_entered",
          value: null,
        },
      ],
      conflicts: [],
      documents: [],
    });

    expect(merged.reviewFields["ties.property"]).toBeUndefined();
  });

  it("activates newly extracted evidence appended after a clear", () => {
    const merged = mergeReviewIntoDraft(createInitialIntakeDraft(), {
      case_file: {
        completeness: 8,
        data: {
          finances: {
            education_loan: { value: "3800000", currency: "INR" },
          },
        },
        id: "case-1",
        status: "draft",
        version: 3,
        visa_type: "F1",
      },
      claims: [
        {
          field_key: "finances.education_loan",
          id: "claim-old",
          operation: "set",
          provenance: "extracted:doc-1",
          value: "3800000",
        },
        {
          field_key: "finances.education_loan",
          id: "claim-clear",
          operation: "clear",
          provenance: "user_entered",
          value: null,
        },
        {
          field_key: "finances.education_loan",
          id: "claim-new-extraction",
          operation: "set",
          provenance: "extracted:doc-1",
          value: "3800000",
        },
      ],
      conflicts: [],
      documents: [],
    });

    expect(merged.reviewFields["finances.education_loan"]).toMatchObject({
      claimIds: ["claim-new-extraction"],
      provenance: "extracted:doc-1",
      value: "3800000",
    });
  });

  it("accepts HEIC and HEIF mobile files with empty or vendor MIME values", () => {
    expect(
      isAcceptedIntakeFile({ name: "camera.HEIC", size: 1024, type: "" }),
    ).toBe(true);
    expect(
      isAcceptedIntakeFile({
        name: "camera.heif",
        size: 1024,
        type: "image/x-heif",
      }),
    ).toBe(true);
    expect(
      isAcceptedIntakeFile({
        name: "camera.heic",
        size: 1024,
        type: "image/heic-sequence",
      }),
    ).toBe(true);
    expect(
      isAcceptedIntakeFile({ name: "not-an-image.exe", size: 1024, type: "" }),
    ).toBe(false);
  });
});
