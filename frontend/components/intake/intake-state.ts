import type {
  CaseClaim,
  CaseConflict,
  CaseFieldUpdate,
  CaseReviewResponse,
  DocumentStatus,
} from "@/lib/case-api";

export type IntakeStep = 1 | 2 | 3 | 4 | 5;
export type IntakeDocumentStatus = DocumentStatus | "local" | "uploading";
export type IntakeDocumentAction = "deleting" | "reextracting";

export interface IntakeDocumentDraft {
  id: string;
  filename: string;
  mediaType: string;
  pageCount?: number | null;
  sizeBytes: number;
  sha256?: string;
  latestExtractionRunId?: string;
  documentType: string;
  status: IntakeDocumentStatus;
  progress: number;
  error?: string;
}

export interface ReviewFieldDraft {
  claimIds: string[];
  confidence: number | null;
  currency: string | null;
  dirty: boolean;
  entityKey: string | null;
  fieldKey: string;
  label: string;
  provenance: string;
  page?: number | null;
  sourceContext?: string | null;
  sourceKind?: string | null;
  sourceDocumentId: string | null;
  verbatim?: string | null;
  value: string;
}

export interface IntakeDraft {
  caseFileId: string | null;
  caseStatus: "draft" | "ready";
  caseVersion: number;
  completeness: number;
  conflicts: CaseConflict[];
  currentStep: IntakeStep;
  documentReviewFields: Record<string, ReviewFieldDraft[]>;
  documents: IntakeDocumentDraft[];
  furthestStep: IntakeStep;
  gapChunkIndex: number;
  gapFields: Record<string, string>;
  reviewFields: Record<string, ReviewFieldDraft>;
  schemaVersion: 1;
  selectedDocumentTypes: string[];
  updatedAt: string;
}

export interface GapFieldDefinition {
  autoComplete?: string;
  fallbackFieldKey?: string;
  fieldKey: string;
  inputMode?: "decimal" | "numeric";
  label: string;
  multiline?: boolean;
  optional?: boolean;
  spec: FieldSpecification;
  sourceFieldKey?: string;
}

export interface FieldSpecification {
  example: string;
  format: string;
  source: string;
  what: string;
}

export interface GapChunkDefinition {
  description: string;
  eyebrow: string;
  fields: GapFieldDefinition[];
  title: string;
}

export interface SummarySectionDefinition {
  editStep: IntakeStep;
  fieldKeys: string[];
  title: string;
}

export interface ReviewSaveBatch {
  submittedValues: Record<string, string>;
  updates: CaseFieldUpdate[];
}

export interface GapSectionCompletion {
  complete: boolean;
  completed: number;
  total: number;
}

export const INTAKE_STORAGE_KEY = "visavoice:intake-draft:v1";

export function intakeStorageKey(firebaseUid: string): string {
  return `${INTAKE_STORAGE_KEY}:${encodeURIComponent(firebaseUid)}`;
}

export const INTAKE_STEPS: Array<{ label: string; shortLabel: string }> = [
  { label: "Prepare documents", shortLabel: "Prepare" },
  { label: "Upload & extract", shortLabel: "Extract" },
  { label: "Confirm extracted details", shortLabel: "Confirm" },
  { label: "Complete your profile", shortLabel: "Complete" },
  { label: "Review your profile", shortLabel: "Review" },
];

export const INTAKE_STAGES = [
  {
    description: "We read the documents you choose to upload.",
    label: "Upload & extract",
  },
  {
    description: "You confirm each detail against its source page.",
    label: "Confirm extracted details",
  },
  {
    description: "You fill what documents cannot tell us.",
    label: "Complete your profile",
  },
] as const;

export function intakeStageForStep(step: IntakeStep): 1 | 2 | 3 {
  if (step <= 2) return 1;
  if (step === 3) return 2;
  return 3;
}

export const DOCUMENT_CHECKLIST = [
  { id: "i20", label: "I-20" },
  { id: "admit_letter", label: "Admit letter" },
  { id: "bank_statement", label: "Bank statements" },
  { id: "loan_sanction", label: "Loan sanction letter" },
  { id: "academic_transcript", label: "Academic transcripts" },
  { id: "resume", label: "Resume" },
] as const;

const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;
const DIRECT_UPLOAD_TYPES = new Set([
  "application/pdf",
  "image/heic",
  "image/heif",
  "image/jpeg",
  "image/png",
  "image/webp",
]);
const FALLBACK_UPLOAD_TYPES = new Set([
  "",
  "application/octet-stream",
  "image/heic-sequence",
  "image/heif-sequence",
  "image/x-heic",
  "image/x-heic-sequence",
  "image/x-heif",
  "image/x-heif-sequence",
]);
const SUPPORTED_UPLOAD_EXTENSIONS = new Set([
  ".heic",
  ".heif",
  ".jpeg",
  ".jpg",
  ".pdf",
  ".png",
  ".webp",
]);

export const GAP_CHUNKS: GapChunkDefinition[] = [
  {
    eyebrow: "Identity",
    title: "Enter your passport identity",
    description:
      "Keep given names and surname separate. This avoids guessing when a passport has no surname.",
    fields: [
      {
        autoComplete: "given-name",
        fieldKey: "identity.given_names",
        label: "Given name(s)",
        sourceFieldKey: "identity.name",
        spec: {
          what: "All names printed in the passport's given-name field.",
          format: "Letters and spaces, in passport order.",
          example: "Sujal Kumar",
          source: "Passport biographical page · DS-160: Surnames and Given Names",
        },
      },
      {
        autoComplete: "family-name",
        fieldKey: "identity.surname",
        label: "Surname (optional)",
        optional: true,
        spec: {
          what: "Only the text printed in the passport's surname field. Leave blank if your passport shows no surname.",
          format: "Letters and spaces, exactly as printed, or blank.",
          example: "Kumar",
          source: "Passport biographical page · DS-160: Surnames",
        },
      },
      {
        fieldKey: "identity.age",
        inputMode: "numeric",
        label: "Age",
        spec: {
          what: "Your age in completed years today.",
          format: "Whole number.",
          example: "24",
          source: "Passport date of birth · DS-160: Date of Birth",
        },
      },
      {
        autoComplete: "address-level2",
        fieldKey: "identity.city_state",
        label: "Home city and state",
        spec: {
          what: "The Indian city and state you consider home now.",
          format: "City, State.",
          example: "Nashik, Maharashtra",
          source: "Current address evidence · DS-160: Home Address",
        },
      },
      {
        autoComplete: "country-name",
        fieldKey: "identity.passport_country",
        label: "Passport country",
        spec: {
          what: "The country that issued your current passport.",
          format: "Country name.",
          example: "India",
          source: "Passport biographical page · DS-160: Passport Issuing Country",
        },
      },
    ],
  },
  {
    eyebrow: "Study plan",
    title: "Describe the program you will attend",
    description:
      "Use the wording from your I-20 or admit letter when you have it.",
    fields: [
      {
        fieldKey: "admission.university",
        label: "University",
        spec: {
          what: "The school whose I-20 you will use for this interview.",
          format: "Full official institution name.",
          example: "North Carolina State University",
          source: "I-20 school information · Admit letter · DS-160: Intended School",
        },
      },
      {
        fieldKey: "admission.program_major",
        label: "Program or major",
        spec: {
          what: "The program and field you are admitted to study.",
          format: "Degree name followed by major.",
          example: "Master of Financial Mathematics",
          source: "I-20 program of study · Admit letter · DS-160: Course of Study",
        },
      },
      {
        fieldKey: "admission.degree_level",
        label: "Degree level",
        spec: {
          what: "The academic level of the program.",
          format: "Bachelor's, master's, doctorate, or certificate.",
          example: "Master's",
          source: "I-20 education level · Admit letter",
        },
      },
      {
        fieldKey: "admission.program_start",
        label: "Program start",
        spec: {
          what: "The official program start date.",
          format: "DD Mon YYYY, or Mon YYYY if the exact day is unavailable.",
          example: "19 Aug 2026",
          source: "I-20 program start date · DS-160: Intended Date of Arrival",
        },
      },
      {
        fieldKey: "admission.sevis_id",
        label: "I-20 SEVIS ID",
        optional: true,
        spec: {
          what: "The SEVIS identifier printed on your I-20.",
          format: "N followed by 10 digits, or blank if the I-20 is not available.",
          example: "N0012345678",
          source: "I-20 · DS-160: SEVIS Information",
        },
      },
    ],
  },
  {
    eyebrow: "Admission record",
    title: "Complete the university story",
    description:
      "Officers compare your choice with the rest of your application history.",
    fields: [
      {
        fieldKey: "admission.other_application_institutions",
        label: "Other universities applied to",
        optional: true,
        sourceFieldKey: "admission.other_application",
        spec: {
          what: "Every other US university you applied to for this intake.",
          format: "Comma-separated official school names, or None.",
          example: "Arizona State University, Rutgers University",
          source: "Application portals and decision letters · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "admission.other_application_outcomes",
        label: "Outcomes for other applications",
        optional: true,
        spec: {
          what: "The admit, waitlist, rejection, or pending result for each other school.",
          format: "School — outcome; repeat for each school, or None.",
          example: "Arizona State University — admitted; Rutgers University — rejected",
          source: "Decision letters and application portals · DS-160: not a direct field",
        },
        multiline: true,
      },
      {
        fieldKey: "admission.why_this_university",
        label: "Why this university and program",
        spec: {
          what: "The specific academic reasons this program fits your background and goal.",
          format: "Two or three precise sentences naming curriculum, faculty, or outcomes.",
          example: "Its financial analytics sequence builds on my statistics degree and prepares me for risk roles in India.",
          source: "Admit letter and program curriculum · DS-160: Briefly Describe Your Duties/Plans",
        },
        multiline: true,
      },
    ],
  },
  {
    eyebrow: "Academic record",
    title: "Summarize your academic history",
    description:
      "Keep the numbers exact. The officer may compare them with your transcripts.",
    fields: [
      {
        fieldKey: "academics.degree",
        label: "Degrees and fields of study",
        spec: {
          what: "Each completed or current degree, field, institution, and graduation year.",
          format: "Degree, field — institution — year; one entry per line.",
          example: "BSc, Statistics — University of Delhi — 2024",
          source: "Academic transcripts and degree certificates · DS-160: Previous Education",
        },
        multiline: true,
      },
      {
        fieldKey: "academics.score",
        label: "Scores or grades",
        spec: {
          what: "Your final or current score for each degree.",
          format: "Score with its scale or percentage.",
          example: "8.2/10 CGPA",
          source: "Academic transcripts · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "academics.backlogs_count",
        inputMode: "numeric",
        label: "Backlogs count",
        spec: {
          what: "The total number of subjects ever recorded as backlogs or arrears.",
          format: "Whole number; enter 0 if none.",
          example: "2",
          source: "Academic transcripts and backlog certificate · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "academics.gap_years",
        inputMode: "decimal",
        label: "Gap years",
        spec: {
          what: "Time not covered by education or work after secondary school.",
          format: "Years as a number; enter 0 if none.",
          example: "1.5",
          source: "Education and employment timeline · DS-160: Work/Education History",
        },
      },
      {
        fieldKey: "academics.gap_explanation",
        label: "Gap explanation",
        multiline: true,
        optional: true,
        spec: {
          what: "What you did during each gap and the relevant dates.",
          format: "Date range — activity; or None.",
          example: "Jun 2024–Mar 2025 — prepared for entrance tests and worked on family business accounts.",
          source: "Employment or activity evidence · DS-160: Work/Education History",
        },
      },
    ],
  },
  {
    eyebrow: "Tests and experience",
    title: "Explain the parts around your academics",
    description:
      "Use plain facts. A short, accurate explanation is stronger than a polished one.",
    fields: [
      {
        fieldKey: "academics.english_test_name",
        label: "English test",
        sourceFieldKey: "academics.english_test",
        spec: {
          what: "The English-language exam used for admission.",
          format: "Exam name, or Not taken.",
          example: "IELTS Academic",
          source: "Official score report · Admit requirements · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "academics.english_test_score",
        label: "English test score",
        spec: {
          what: "The overall score and, if relevant, section scores.",
          format: "Overall score; optional section scores.",
          example: "7.0 overall; L 7.5, R 7.0, W 6.5, S 7.0",
          source: "Official score report · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "academics.standardized_test_name",
        label: "GRE, GMAT, or other admission test",
        optional: true,
        sourceFieldKey: "academics.gre_gmat",
        spec: {
          what: "The standardized admission exam you took, if any.",
          format: "Exam name, or Not taken.",
          example: "GRE General Test",
          source: "Official score report · Admit requirements · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "academics.standardized_test_score",
        label: "Admission test score",
        optional: true,
        spec: {
          what: "The total and section scores for that exam.",
          format: "Total and named sections, or blank if not taken.",
          example: "318; Quant 164, Verbal 154, AWA 4.0",
          source: "Official score report · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "history.work_experience",
        label: "Work experience",
        spec: {
          what: "Each role, employer, date range, and the work you performed.",
          format: "Role — employer — dates — one-line duties; one entry per line, or None.",
          example: "Data Analyst — Acme India — Jul 2024–May 2026 — built credit-risk reports.",
          source: "Resume and employment letters · DS-160: Present/Previous Work",
        },
        multiline: true,
      },
    ],
  },
  {
    eyebrow: "Funding numbers",
    title: "Know exactly what the first year costs",
    description:
      "Use one currency per answer and include the currency code or symbol.",
    fields: [
      {
        fieldKey: "finances.first_year_cost",
        label: "Total first-year cost",
        spec: {
          what: "Tuition plus estimated living expenses for the first academic year.",
          format: "Currency code and amount.",
          example: "USD 54,200",
          source: "I-20 estimated average costs · DS-160: Person/Entity Paying for Trip",
        },
      },
      {
        fieldKey: "finances.savings_owner",
        label: "Owner of savings",
        sourceFieldKey: "finances.savings",
        spec: {
          what: "The legal account holder whose savings will fund your studies.",
          format: "Full legal name and relationship.",
          example: "Rajesh Kumar — father",
          source: "Bank statements and sponsorship affidavit · DS-160: Person/Entity Paying",
        },
      },
      {
        fieldKey: "finances.savings_amount",
        label: "Savings available",
        spec: {
          what: "The liquid savings currently available for your education.",
          format: "Currency code and amount; Indian units are accepted.",
          example: "INR 24 lakh",
          source: "Recent bank statements · DS-160: Person/Entity Paying",
        },
      },
      {
        fieldKey: "finances.liquid_funds_owner",
        label: "Owner of other liquid funds",
        optional: true,
        spec: {
          what: "The account holder for liquid funds outside the savings amount above.",
          format: "Full legal name and relationship, or None.",
          example: "Meena Kumar — mother",
          source: "Bank statements, fixed-deposit receipts, or investment statements · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "finances.liquid_funds_amount",
        label: "Other liquid funds amount",
        optional: true,
        spec: {
          what: "The amount that can be converted to cash for study costs.",
          format: "Currency code and amount, or None.",
          example: "INR 12,50,000",
          source: "Bank, deposit, or investment statements · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "finances.liquid_funds_evidence",
        label: "Evidence for liquid funds",
        optional: true,
        spec: {
          what: "The documents that support the liquid-funds amounts.",
          format: "Document type, institution, and statement date; one per line.",
          example: "Fixed deposit receipt — HDFC Bank — 30 Jun 2026",
          source: "Bank and investment evidence · DS-160: not a direct field",
        },
        multiline: true,
      },
      {
        fieldKey: "finances.education_loan_currency",
        label: "Education loan currency",
        optional: true,
        spec: {
          what: "The currency in which the education loan is sanctioned.",
          format: "Three-letter currency code, or None if there is no loan.",
          example: "INR",
          source: "Loan sanction letter · DS-160: Person/Entity Paying",
        },
      },
      {
        fallbackFieldKey: "finances.education_loan",
        fieldKey: "finances.education_loan_sanctioned_amount",
        label: "Loan sanctioned amount",
        optional: true,
        spec: {
          what: "The maximum amount the lender has formally approved, not the amount already released.",
          format: "Amount only; 78 lakh, ₹78,00,000, and 7800000 are all accepted.",
          example: "78 lakh",
          source: "Loan sanction letter · DS-160: Person/Entity Paying",
        },
      },
      {
        fieldKey: "finances.education_loan_disbursed_amount",
        label: "Loan disbursed amount",
        optional: true,
        spec: {
          what: "The amount the lender has actually released so far.",
          format: "Amount only in the loan currency, or 0 if nothing has been disbursed.",
          example: "INR 0",
          source: "Loan account or disbursement statement · DS-160: not a direct field",
        },
      },
    ],
  },
  {
    eyebrow: "Funding sources",
    title: "Explain who is paying and how",
    description:
      "The officer expects you to know the people, institutions, and amounts involved.",
    fields: [
      {
        fieldKey: "finances.loan_bank",
        label: "Education-loan bank",
        optional: true,
        spec: {
          what: "The legal name of the education-loan lender.",
          format: "Full bank or non-bank lender name, or None.",
          example: "State Bank of India",
          source: "Loan sanction letter · DS-160: Person/Entity Paying",
        },
      },
      {
        fieldKey: "finances.loan_cosigner_name",
        label: "Co-signer legal name",
        optional: true,
        sourceFieldKey: "finances.loan_cosigner",
        spec: {
          what: "The full legal name of the loan co-borrower or guarantor.",
          format: "Name exactly as shown in the loan document, or None.",
          example: "Rajesh Kumar",
          source: "Loan sanction letter · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "finances.loan_cosigner_relationship",
        label: "Co-signer relationship",
        optional: true,
        spec: {
          what: "How the loan co-signer is related to you.",
          format: "Relationship only, or None.",
          example: "Father",
          source: "Loan sanction letter and identity evidence · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "finances.sponsor_name",
        label: "Primary sponsor legal name",
        sourceFieldKey: "finances.sponsor",
        spec: {
          what: "The full legal name of the person primarily funding your studies.",
          format: "Name exactly as shown in financial documents.",
          example: "Rajesh Kumar",
          source: "Sponsorship affidavit and bank evidence · DS-160: Person/Entity Paying",
        },
      },
      {
        fieldKey: "finances.sponsor_relationship",
        label: "Sponsor relationship",
        spec: {
          what: "How the primary sponsor is related to you.",
          format: "Relationship only.",
          example: "Father",
          source: "Sponsorship affidavit · DS-160: Relationship to You",
        },
      },
      {
        fieldKey: "finances.sponsor_financials",
        label: "Sponsor occupation, income, and commitment",
        spec: {
          what: "The sponsor's occupation, annual income, and exact amount committed to your studies.",
          format: "Occupation — annual income with currency — committed amount with currency.",
          example: "Pharmacist — INR 18 lakh/year — INR 24 lakh committed",
          source: "Income proof, sponsorship affidavit, and bank evidence · DS-160: Person/Entity Paying",
        },
        multiline: true,
      },
      {
        fieldKey: "finances.scholarship",
        label: "Scholarship details",
        optional: true,
        spec: {
          what: "Each scholarship, assistantship, or fee waiver and its value.",
          format: "Source — currency and amount — duration, or None.",
          example: "Graduate School — USD 8,000 — first academic year",
          source: "Scholarship or assistantship letter · DS-160: Person/Entity Paying",
        },
        multiline: true,
      },
    ],
  },
  {
    eyebrow: "Home plans",
    title: "Make the return story concrete",
    description:
      "Officers probe plans and ties separately. Give specific facts for both.",
    fields: [
      {
        fieldKey: "ties.post_study_plan",
        label: "What you will do after graduation",
        spec: {
          what: "Your concrete plan after the program, including location and work direction.",
          format: "Two or three sentences naming role, industry, and country.",
          example: "I will return to India for quantitative risk roles in Mumbai's banking sector.",
          source: "Your stated plan · DS-160: Briefly Describe Your Duties/Plans",
        },
        multiline: true,
      },
      {
        fieldKey: "ties.target_roles",
        label: "Target roles or employers in India",
        spec: {
          what: "Realistic Indian roles or employers connected to the degree.",
          format: "Comma-separated roles or employer names.",
          example: "Risk analyst, model validation analyst, HDFC Bank, ICICI Bank",
          source: "Your career research · DS-160: not a direct field",
        },
      },
      {
        fieldKey: "ties.family_in_india",
        label: "Immediate family in India",
        spec: {
          what: "Immediate family members based in India and their occupations.",
          format: "Relationship — city — occupation; one per line.",
          example: "Mother — Patna — school teacher",
          source: "Family information · DS-160: Immediate Relatives",
        },
        multiline: true,
      },
      {
        fieldKey: "ties.property",
        label: "Property, business, or other long-term ties",
        optional: true,
        spec: {
          what: "Specific property, business, caregiving, or professional commitments in India.",
          format: "Tie — owner or your role — location; or None.",
          example: "Family pharmacy — parents' business — Patna, Bihar",
          source: "Property or business evidence where available · DS-160: not a direct field",
        },
        multiline: true,
      },
    ],
  },
  {
    eyebrow: "Travel and vetting",
    title: "Finish the record an officer may see",
    description:
      "Accuracy matters more than making the record look clean. Use none where a question does not apply.",
    fields: [
      {
        fieldKey: "ties.family_abroad",
        label: "Family in the US or another country",
        optional: true,
        spec: {
          what: "Relatives outside India relevant to your visa application.",
          format: "Relationship — country — immigration status, or None.",
          example: "Maternal uncle — United States — H-1B",
          source: "Family information · DS-160: Relatives in the United States",
        },
        multiline: true,
      },
      {
        fieldKey: "history.prior_us_refusal",
        label: "Prior US visa refusals",
        spec: {
          what: "Every prior US visa refusal, including the category and date.",
          format: "Visa type — month/year — refusal section if known, or None.",
          example: "F1 — May 2025 — 214(b)",
          source: "Refusal sheet and passport history · DS-160: Previous U.S. Visas",
        },
        multiline: true,
      },
      {
        fieldKey: "history.prior_travel",
        label: "Prior visas and international travel",
        spec: {
          what: "International travel and visas from the recent years.",
          format: "Country — visa type or purpose — month/year; one per line, or None.",
          example: "Singapore — tourism — Dec 2024",
          source: "Passport stamps and visas · DS-160: Previous U.S./International Travel",
        },
        multiline: true,
      },
      {
        fieldKey: "vetting.social_media_platforms",
        label: "Social media platforms listed",
        sourceFieldKey: "vetting.social_media_handles",
        spec: {
          what: "Each platform you will list on the visa application.",
          format: "Comma-separated platform names, or None.",
          example: "LinkedIn, Instagram",
          source: "Your account list · DS-160: Social Media Provider/Platform",
        },
      },
      {
        fieldKey: "vetting.social_media_identifiers",
        label: "Social media identifiers",
        spec: {
          what: "The handle or identifier for each listed platform. This simulator does not view your profiles.",
          format: "Platform — handle; one per line, or None. Do not enter passwords.",
          example: "LinkedIn — sujal-kumar",
          source: "Your account list · DS-160: Social Media Identifier",
        },
        multiline: true,
      },
    ],
  },
];

const GAP_FIELDS_BY_KEY = new Map(
  GAP_CHUNKS.flatMap((chunk) =>
    chunk.fields.map((field) => [field.fieldKey, field] as const),
  ),
);

const CASE_FILE_INPUT_FIELDS = GAP_CHUNKS.flatMap((chunk) =>
  chunk.fields.filter((field) => !field.optional).map((field) => field.fieldKey),
);

export const SUMMARY_SECTIONS: SummarySectionDefinition[] = [
  {
    title: "Identity",
    editStep: 4,
    fieldKeys: [
      "identity.given_names",
      "identity.surname",
      "identity.age",
      "identity.city_state",
      "identity.passport_country",
    ],
  },
  {
    title: "Admission",
    editStep: 4,
    fieldKeys: [
      "admission.university",
      "admission.program_major",
      "admission.degree_level",
      "admission.program_start",
      "admission.sevis_id",
      "admission.other_application_institutions",
      "admission.other_application_outcomes",
      "admission.ranking_tier",
      "admission.why_this_university",
    ],
  },
  {
    title: "Academics",
    editStep: 4,
    fieldKeys: [
      "academics.degree",
      "academics.score",
      "academics.backlogs_count",
      "academics.gap_years",
      "academics.gap_explanation",
      "academics.english_test_name",
      "academics.english_test_score",
      "academics.standardized_test_name",
      "academics.standardized_test_score",
      "history.work_experience",
    ],
  },
  {
    title: "Finances",
    editStep: 4,
    fieldKeys: [
      "finances.first_year_cost",
      "finances.savings_owner",
      "finances.savings_amount",
      "finances.liquid_funds_owner",
      "finances.liquid_funds_amount",
      "finances.liquid_funds_evidence",
      "finances.education_loan_currency",
      "finances.education_loan_sanctioned_amount",
      "finances.education_loan_disbursed_amount",
      "finances.loan_bank",
      "finances.loan_cosigner_name",
      "finances.loan_cosigner_relationship",
      "finances.sponsor_name",
      "finances.sponsor_relationship",
      "finances.sponsor_financials",
      "finances.scholarship",
    ],
  },
  {
    title: "Ties and intent",
    editStep: 4,
    fieldKeys: [
      "ties.post_study_plan",
      "ties.target_roles",
      "ties.family_in_india",
      "ties.family_abroad",
      "ties.property",
    ],
  },
  {
    title: "History and vetting",
    editStep: 4,
    fieldKeys: [
      "history.prior_us_refusal",
      "history.prior_travel",
      "vetting.social_media_platforms",
      "vetting.social_media_identifiers",
    ],
  },
];

const FIELD_LABELS: Record<string, string> = {
  ...Object.fromEntries(
    GAP_CHUNKS.flatMap((chunk) =>
      chunk.fields.map((field) => [field.fieldKey, field.label]),
    ),
  ),
  "identity.name": "Passport name",
  "identity.full_name": "Passport name",
  "admission.other_application": "Other applications",
  "admission.ranking_tier": "University ranking tier",
  "academics.english_test": "English test",
  "academics.gre_gmat": "GRE or GMAT",
  "finances.savings": "Savings",
  "finances.education_loan": "Education loan",
  "finances.loan_cosigner": "Loan co-signer",
  "finances.sponsor": "Sponsor",
};

function nowIso(): string {
  return new Date().toISOString();
}

function stepValue(value: unknown): IntakeStep | null {
  return value === 1 || value === 2 || value === 3 || value === 4 || value === 5
    ? value
    : null;
}

function gapChunkValue(value: unknown): number {
  return typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 0 &&
    value < GAP_CHUNKS.length
    ? value
    : 0;
}

export function isValidCaseVersion(value: number): boolean {
  return Number.isInteger(value) && value >= 0;
}

function textValue(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value.map(textValue).filter(Boolean).join(", ");
  }
  try {
    return JSON.stringify(value);
  } catch {
    return "";
  }
}

function normalizedCompleteness(value: number): number {
  const percentage = value <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, Math.round(percentage)));
}

function claimPriority(claim: CaseClaim): number {
  return claim.provenance === "user_entered" ? 2 : 1;
}

function sourceDocumentForClaim(
  claim: CaseClaim,
  claimsById: ReadonlyMap<string, CaseClaim>,
  visited: ReadonlySet<string> = new Set(),
): string | null {
  const direct = claim.source_document_id ?? claim.source?.document_id ?? null;
  if (direct) return direct;
  if (visited.has(claim.id)) return null;

  const nextVisited = new Set(visited);
  nextVisited.add(claim.id);
  for (const resolvedClaimId of claim.resolves_claim_ids ?? []) {
    const resolvedClaim = claimsById.get(resolvedClaimId);
    if (!resolvedClaim) continue;
    const sourceDocumentId = sourceDocumentForClaim(
      resolvedClaim,
      claimsById,
      nextVisited,
    );
    if (sourceDocumentId) return sourceDocumentId;
  }
  return null;
}

function flattenRecord(
  value: Record<string, unknown>,
  prefix = "",
  output: Record<string, unknown> = {},
): Record<string, unknown> {
  for (const [key, child] of Object.entries(value)) {
    const fieldKey = prefix ? `${prefix}.${key}` : key;
    if (isClaimEnvelope(child)) {
      output[fieldKey] = child.value;
    } else if (
      Array.isArray(child) &&
      child.length > 0 &&
      child.every(isClaimEnvelope)
    ) {
      output[fieldKey] = child.map((claim) => claim.value);
    } else if (child && typeof child === "object" && !Array.isArray(child)) {
      flattenRecord(child as Record<string, unknown>, fieldKey, output);
    } else {
      output[fieldKey] = child;
    }
  }
  return output;
}

function isClaimEnvelope(value: unknown): value is Record<string, unknown> & {
  value: unknown;
} {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  return (
    "value" in record &&
    ["claim_id", "provenance", "currency", "entity_key"].some(
      (key) => key in record,
    )
  );
}

export function fieldLabel(fieldKey: string): string {
  if (FIELD_LABELS[fieldKey]) {
    return FIELD_LABELS[fieldKey];
  }
  const tail = fieldKey.split(".").at(-1) ?? fieldKey;
  return tail
    .split("_")
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function createInitialIntakeDraft(): IntakeDraft {
  return {
    caseFileId: null,
    caseStatus: "draft",
    caseVersion: 0,
    completeness: 0,
    conflicts: [],
    currentStep: 1,
    documentReviewFields: {},
    documents: [],
    furthestStep: 1,
    gapChunkIndex: 0,
    gapFields: {},
    reviewFields: {},
    schemaVersion: 1,
    selectedDocumentTypes: DOCUMENT_CHECKLIST.map((item) => item.id),
    updatedAt: nowIso(),
  };
}

export function parseStoredIntakeDraft(value: string | null): IntakeDraft {
  if (!value) {
    return createInitialIntakeDraft();
  }
  try {
    const parsed = JSON.parse(value) as Partial<IntakeDraft>;
    if (parsed.schemaVersion !== 1) {
      return createInitialIntakeDraft();
    }
    const initial = createInitialIntakeDraft();
    const currentStep = stepValue(parsed.currentStep) ?? 1;
    const furthestStep = stepValue(parsed.furthestStep) ?? currentStep;
    return {
      ...initial,
      ...parsed,
      caseStatus: parsed.caseStatus === "ready" ? "ready" : "draft",
      caseVersion:
        typeof parsed.caseVersion === "number" &&
        isValidCaseVersion(parsed.caseVersion)
          ? parsed.caseVersion
          : 0,
      currentStep,
      documentReviewFields:
        parsed.documentReviewFields &&
        typeof parsed.documentReviewFields === "object"
          ? parsed.documentReviewFields
          : {},
      documents: Array.isArray(parsed.documents) ? parsed.documents : [],
      furthestStep: Math.max(currentStep, furthestStep) as IntakeStep,
      gapChunkIndex: gapChunkValue(parsed.gapChunkIndex),
      gapFields:
        parsed.gapFields && typeof parsed.gapFields === "object"
          ? parsed.gapFields
          : {},
      reviewFields:
        parsed.reviewFields && typeof parsed.reviewFields === "object"
          ? parsed.reviewFields
          : {},
      selectedDocumentTypes: Array.isArray(parsed.selectedDocumentTypes)
        ? parsed.selectedDocumentTypes
        : initial.selectedDocumentTypes,
    };
  } catch {
    return createInitialIntakeDraft();
  }
}

export function detectDocumentType(filename: string): string {
  const normalized = filename.toLowerCase().replace(/[_-]+/g, " ");
  if (/\bi[ -]?20\b/.test(normalized)) return "i20";
  if (normalized.includes("admit") || normalized.includes("admission")) return "admit_letter";
  if (normalized.includes("loan") || normalized.includes("sanction")) return "loan_sanction";
  if (normalized.includes("bank") || normalized.includes("statement")) return "bank_statement";
  if (normalized.includes("transcript") || normalized.includes("marksheet")) return "academic_transcript";
  if (normalized.includes("resume") || normalized.includes("cv")) return "resume";
  return "other";
}

export function documentTypeLabel(documentType: string): string {
  return (
    DOCUMENT_CHECKLIST.find((item) => item.id === documentType)?.label ??
    fieldLabel(documentType)
  );
}

export function isAcceptedIntakeFile(
  file: Pick<File, "name" | "size" | "type">,
): boolean {
  if (file.size <= 0 || file.size > MAX_UPLOAD_BYTES) return false;
  const mediaType = file.type.trim().toLowerCase();
  if (DIRECT_UPLOAD_TYPES.has(mediaType)) return true;
  const filename = file.name.trim().toLowerCase();
  const extension = filename.includes(".")
    ? `.${filename.split(".").at(-1)}`
    : "";
  return (
    FALLBACK_UPLOAD_TYPES.has(mediaType) &&
    SUPPORTED_UPLOAD_EXTENSIONS.has(extension)
  );
}

export function mergeReviewIntoDraft(
  draft: IntakeDraft,
  review: CaseReviewResponse,
): IntakeDraft {
  const claimsByField = new Map<string, CaseClaim[]>();
  const claimsById = new Map(review.claims.map((claim) => [claim.id, claim]));
  for (const claim of review.claims) {
    const history = claimsByField.get(claim.field_key) ?? [];
    history.push(claim);
    claimsByField.set(claim.field_key, history);
  }
  const selectedClaims = new Map<string, CaseClaim>();
  const activeClaims = new Map<string, CaseClaim[]>();
  for (const [fieldKey, history] of claimsByField) {
    const latestClear = history.findLastIndex(
      (claim) => claim.operation === "clear",
    );
    let active = history.filter((claim) => claim.operation !== "clear");
    if (latestClear >= 0) {
      const restoredOffset = history
        .slice(latestClear + 1)
        .findIndex((claim) => claim.operation !== "clear");
      active =
        restoredOffset < 0
          ? []
          : history
              .slice(latestClear + 1 + restoredOffset)
              .filter((claim) => claim.operation !== "clear");
    }
    activeClaims.set(fieldKey, active);
    for (const claim of active) {
      const current = selectedClaims.get(fieldKey);
      if (!current || claimPriority(claim) >= claimPriority(current)) {
        selectedClaims.set(fieldKey, claim);
      }
    }
  }

  const reviewFields: Record<string, ReviewFieldDraft> = {};
  for (const [fieldKey, claim] of selectedClaims) {
    reviewFields[fieldKey] = {
      claimIds: (activeClaims.get(fieldKey) ?? []).map((candidate) => candidate.id),
      confidence: claim.confidence ?? null,
      currency: claim.currency ?? null,
      dirty: false,
      entityKey: claim.entity_key ?? null,
      fieldKey,
      label: claim.display_label || fieldLabel(fieldKey),
      page: claim.page ?? null,
      provenance: claim.provenance || "unknown",
      sourceContext: claim.source?.context ?? null,
      sourceKind: claim.source?.kind ?? null,
      sourceDocumentId: sourceDocumentForClaim(claim, claimsById),
      verbatim: claim.verbatim ?? claim.source_excerpt ?? null,
      value: textValue(claim.value),
    };
  }

  for (const [fieldKey, value] of Object.entries(flattenRecord(review.case_file.data))) {
    if (!reviewFields[fieldKey]) {
      reviewFields[fieldKey] = {
        claimIds: [],
        confidence: null,
        currency: null,
        dirty: false,
        entityKey: null,
        fieldKey,
        label: fieldLabel(fieldKey),
        page: null,
        provenance: "unknown",
        sourceContext: null,
        sourceKind: null,
        sourceDocumentId: null,
        verbatim: null,
        value: textValue(value),
      };
    }
  }

  for (const [fieldKey, localField] of Object.entries(draft.reviewFields)) {
    if (localField.dirty) {
      reviewFields[fieldKey] = localField;
    }
  }

  const selectedDocumentClaims = new Map<
    string,
    { claim: CaseClaim; documentId: string }
  >();
  for (const claims of activeClaims.values()) {
    for (const claim of claims) {
      const documentId = sourceDocumentForClaim(claim, claimsById);
      if (!documentId) continue;
      const key = `${documentId}\u0000${claim.field_key}\u0000${claim.entity_key ?? ""}`;
      const current = selectedDocumentClaims.get(key);
      if (!current || claimPriority(claim) >= claimPriority(current.claim)) {
        selectedDocumentClaims.set(key, { claim, documentId });
      }
    }
  }
  const documentReviewFields: Record<string, ReviewFieldDraft[]> = {};
  for (const { claim, documentId } of selectedDocumentClaims.values()) {
    const rows = documentReviewFields[documentId] ?? [];
    rows.push({
      claimIds: (activeClaims.get(claim.field_key) ?? [])
        .filter(
          (candidate) =>
            (candidate.entity_key ?? null) === (claim.entity_key ?? null),
        )
        .map((candidate) => candidate.id),
      confidence: claim.confidence ?? null,
      currency: claim.currency ?? null,
      dirty: false,
      entityKey: claim.entity_key ?? null,
      fieldKey: claim.field_key,
      label: claim.display_label || fieldLabel(claim.field_key),
      page: claim.page ?? null,
      provenance: claim.provenance || "unknown",
      sourceContext: claim.source?.context ?? null,
      sourceKind: claim.source?.kind ?? null,
      sourceDocumentId: documentId,
      verbatim: claim.verbatim ?? claim.source_excerpt ?? null,
      value: textValue(claim.value),
    });
    documentReviewFields[documentId] = rows;
  }
  for (const localField of Object.values(draft.reviewFields)) {
    if (!localField.dirty || !localField.sourceDocumentId) continue;
    const rows = documentReviewFields[localField.sourceDocumentId] ?? [];
    const index = rows.findIndex(
      (row) =>
        row.fieldKey === localField.fieldKey &&
        row.entityKey === localField.entityKey,
    );
    if (index >= 0) {
      rows[index] = localField;
    } else {
      rows.push(localField);
    }
    documentReviewFields[localField.sourceDocumentId] = rows;
  }

  const serverDocuments = review.documents.map<IntakeDocumentDraft>((document) => ({
    id: document.id,
    filename: document.filename,
    mediaType: document.media_type,
    pageCount: document.page_count,
    sizeBytes: document.size_bytes,
    sha256: document.sha256,
    latestExtractionRunId:
      document.latest_extraction_run_id ?? document.latest_extraction?.id,
    documentType: document.document_type || detectDocumentType(document.filename),
    status: document.status,
    progress: 100,
    error: document.latest_extraction?.error?.message,
  }));
  const localOnly = draft.documents.filter(
    (document) =>
      (document.status === "local" ||
        document.status === "uploading" ||
        (document.status === "failed" && document.id.startsWith("local-"))) &&
      !serverDocuments.some(
        (serverDocument) =>
          serverDocument.id === document.id ||
          (Boolean(document.sha256) &&
            serverDocument.sha256 === document.sha256),
      ),
  );
  const serverStep = stepValue(review.case_file.intake_step);
  const serverReachedStep = review.case_file.status === "ready" ? 5 : (serverStep ?? 1);
  const furthestStep = Math.max(
    draft.currentStep,
    draft.furthestStep,
    serverReachedStep,
  ) as IntakeStep;
  const locallyReachedStep = Math.max(
    draft.currentStep,
    draft.furthestStep,
  ) as IntakeStep;
  const currentStep =
    locallyReachedStep < serverReachedStep
      ? serverReachedStep
      : draft.currentStep;

  return {
    ...draft,
    caseFileId: review.case_file.id,
    caseStatus: review.case_file.status,
    caseVersion: review.case_file.version,
    completeness: normalizedCompleteness(review.case_file.completeness),
    conflicts: review.conflicts.filter(
      (conflict) =>
        conflict.status === "unresolved" && (conflict.options?.length ?? 0) > 1,
    ),
    currentStep,
    documentReviewFields,
    documents: [...serverDocuments, ...localOnly],
    furthestStep,
    reviewFields,
    updatedAt: nowIso(),
  };
}

export function mergeConflictResolutionIntoDraft(
  draft: IntakeDraft,
  review: CaseReviewResponse,
  resolvedFieldKey: string,
): IntakeDraft {
  const merged = mergeReviewIntoDraft(draft, review);
  const gapFields = { ...merged.gapFields };
  for (const field of GAP_CHUNKS.flatMap((chunk) => chunk.fields)) {
    if (
      field.fieldKey === resolvedFieldKey ||
      field.sourceFieldKey === resolvedFieldKey ||
      field.fallbackFieldKey === resolvedFieldKey
    ) {
      delete gapFields[field.fieldKey];
    }
  }
  return { ...merged, gapFields };
}

export function navigateIntakeDraft(
  draft: IntakeDraft,
  targetStep: IntakeStep,
): { draft: IntakeDraft; stepToPersist: IntakeStep | null } {
  const availableThrough = Math.max(
    draft.currentStep,
    draft.furthestStep,
  ) as IntakeStep;
  const stepToPersist = targetStep > availableThrough ? targetStep : null;
  return {
    draft: {
      ...draft,
      currentStep: targetStep,
      furthestStep: Math.max(availableThrough, targetStep) as IntakeStep,
    },
    stepToPersist,
  };
}

export function valueForField(draft: IntakeDraft, fieldKey: string): string {
  const field = GAP_FIELDS_BY_KEY.get(fieldKey);
  return (
    draft.gapFields[fieldKey] ??
    draft.reviewFields[fieldKey]?.value ??
    (field?.sourceFieldKey
      ? draft.reviewFields[field.sourceFieldKey]?.value
      : undefined) ??
    (field?.fallbackFieldKey
      ? draft.reviewFields[field.fallbackFieldKey]?.value
      : undefined) ??
    ""
  );
}

export function reviewFieldForGapField(
  draft: IntakeDraft,
  fieldKey: string,
): ReviewFieldDraft | undefined {
  const field = GAP_FIELDS_BY_KEY.get(fieldKey);
  return (
    draft.reviewFields[fieldKey] ??
    (field?.sourceFieldKey
      ? draft.reviewFields[field.sourceFieldKey]
      : undefined) ??
    (field?.fallbackFieldKey
      ? draft.reviewFields[field.fallbackFieldKey]
      : undefined)
  );
}

export function gapSectionCompletion(
  values: Readonly<Record<string, string>>,
  chunkIndex: number,
): GapSectionCompletion {
  const fields = (GAP_CHUNKS[chunkIndex]?.fields ?? []).filter(
    (field) => !field.optional,
  );
  const completed = fields.filter(
    (field) => (values[field.fieldKey] ?? "").trim().length > 0,
  ).length;
  return {
    complete: fields.length === 0 || completed === fields.length,
    completed,
    total: fields.length,
  };
}

export function createReviewSaveBatch(
  fields: Record<string, ReviewFieldDraft>,
): ReviewSaveBatch {
  const dirtyFields = Object.values(fields).filter((field) => field.dirty);
  return {
    submittedValues: Object.fromEntries(
      dirtyFields.map((field) => [field.fieldKey, field.value]),
    ),
    updates: dirtyFields.map((field) => {
      const value = field.value.trim();
      return {
        field_key: field.fieldKey,
        currency: field.currency,
        entity_key: field.entityKey,
        operation: value ? "set" : "clear",
        resolves_claim_ids: field.claimIds,
        source_document_id: field.sourceDocumentId,
        source_context: "review",
        ...(value ? { value } : {}),
      };
    }),
  };
}

export function createGapFieldUpdate(
  fieldKey: string,
  fieldValue: string,
  existingField?: ReviewFieldDraft,
): CaseFieldUpdate {
  const value = fieldValue.trim();
  return {
    field_key: fieldKey,
    ...(existingField
      ? {
          currency: existingField.currency,
          entity_key: existingField.entityKey,
          resolves_claim_ids: existingField.claimIds,
        }
      : {}),
    operation: value ? "set" : "clear",
    source_context: "gap_fill",
    ...(value ? { value } : {}),
  };
}

function joinedValue(
  values: Readonly<Record<string, string>>,
  fieldKeys: readonly string[],
  separator = " — ",
): string {
  return fieldKeys
    .map((fieldKey) => (values[fieldKey] ?? "").trim())
    .filter(Boolean)
    .join(separator);
}

export function createGapFieldUpdates(
  fieldKey: string,
  fieldValue: string,
  values: Readonly<Record<string, string>>,
  reviewFields: Readonly<Record<string, ReviewFieldDraft>>,
): CaseFieldUpdate[] {
  const currentValues = { ...values, [fieldKey]: fieldValue };
  const updates = [
    createGapFieldUpdate(fieldKey, fieldValue, reviewFields[fieldKey]),
  ];
  if (
    [
      "finances.education_loan_sanctioned_amount",
      "finances.education_loan_disbursed_amount",
    ].includes(fieldKey)
  ) {
    const currency = (
      currentValues["finances.education_loan_currency"] ?? ""
    ).trim();
    updates[0].currency = currency || null;
  }
  const addCompanion = (
    targetFieldKey: string,
    value: string,
    options: { currency?: string | null } = {},
  ) => {
    const update = createGapFieldUpdate(
      targetFieldKey,
      value,
      reviewFields[targetFieldKey],
    );
    if (options.currency !== undefined) {
      update.currency = options.currency;
    }
    updates.push(update);
  };

  if (["identity.given_names", "identity.surname"].includes(fieldKey)) {
    const passportName = joinedValue(currentValues, [
      "identity.given_names",
      "identity.surname",
    ], " ");
    addCompanion("identity.name", passportName);
    addCompanion("identity.full_name", passportName);
  }

  if (
    [
      "admission.other_application_institutions",
      "admission.other_application_outcomes",
    ].includes(fieldKey)
  ) {
    addCompanion(
      "admission.other_application",
      joinedValue(currentValues, [
        "admission.other_application_institutions",
        "admission.other_application_outcomes",
      ], "; "),
    );
  }

  if (
    ["academics.english_test_name", "academics.english_test_score"].includes(
      fieldKey,
    )
  ) {
    addCompanion(
      "academics.english_test",
      joinedValue(currentValues, [
        "academics.english_test_name",
        "academics.english_test_score",
      ]),
    );
  }

  if (
    [
      "academics.standardized_test_name",
      "academics.standardized_test_score",
    ].includes(fieldKey)
  ) {
    addCompanion(
      "academics.gre_gmat",
      joinedValue(currentValues, [
        "academics.standardized_test_name",
        "academics.standardized_test_score",
      ]),
    );
  }

  if (["finances.savings_owner", "finances.savings_amount"].includes(fieldKey)) {
    addCompanion(
      "finances.savings",
      joinedValue(currentValues, [
        "finances.savings_owner",
        "finances.savings_amount",
      ]),
    );
  }

  if (
    [
      "finances.education_loan_currency",
      "finances.education_loan_sanctioned_amount",
    ].includes(fieldKey)
  ) {
    const loanCurrency = (
      currentValues["finances.education_loan_currency"] ?? ""
    ).trim();
    addCompanion(
      "finances.education_loan",
      currentValues["finances.education_loan_sanctioned_amount"] ?? "",
      { currency: loanCurrency || reviewFields["finances.education_loan"]?.currency || null },
    );
  }

  if (
    [
      "finances.loan_cosigner_name",
      "finances.loan_cosigner_relationship",
    ].includes(fieldKey)
  ) {
    addCompanion(
      "finances.loan_cosigner",
      joinedValue(currentValues, [
        "finances.loan_cosigner_name",
        "finances.loan_cosigner_relationship",
      ]),
    );
  }

  if (
    [
      "finances.sponsor_name",
      "finances.sponsor_relationship",
      "finances.sponsor_financials",
    ].includes(fieldKey)
  ) {
    addCompanion(
      "finances.sponsor",
      joinedValue(currentValues, [
        "finances.sponsor_name",
        "finances.sponsor_relationship",
        "finances.sponsor_financials",
      ]),
    );
  }

  if (
    [
      "vetting.social_media_platforms",
      "vetting.social_media_identifiers",
    ].includes(fieldKey)
  ) {
    addCompanion(
      "vetting.social_media_handles",
      joinedValue(currentValues, [
        "vetting.social_media_platforms",
        "vetting.social_media_identifiers",
      ], "; "),
    );
  }

  return updates;
}

export function reconcileSavedReviewFields(
  fields: Record<string, ReviewFieldDraft>,
  submittedValues: Record<string, string>,
): Record<string, ReviewFieldDraft> {
  return Object.fromEntries(
    Object.entries(fields).map(([fieldKey, field]) => [
      fieldKey,
      submittedValues[fieldKey] === field.value
        ? { ...field, dirty: false, provenance: "user_entered" }
        : field,
    ]),
  );
}

export function calculateLocalCompleteness(draft: IntakeDraft): number {
  const completed = CASE_FILE_INPUT_FIELDS.filter(
    (fieldKey) => valueForField(draft, fieldKey).trim().length > 0,
  ).length;
  return Math.round((completed / CASE_FILE_INPUT_FIELDS.length) * 100);
}
