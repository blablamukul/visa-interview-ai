import type { CaseClaim, CaseConflict } from "@/lib/case-api";
import type {
  Ds160Claim,
  Ds160Conflict,
  Ds160FieldValue,
} from "@/lib/ds160-api";

export function ds160ClaimForProvenance(claim: Ds160Claim): CaseClaim {
  const sourceKind =
    claim.source.kind === "ds160_manual"
      ? "user_entered"
      : claim.source.kind === "ds160_extracted"
        ? "extracted"
        : claim.source.kind;
  return {
    ...claim,
    provenance:
      claim.source.kind === "ds160_manual"
        ? "user_entered"
        : claim.provenance,
    source: { ...claim.source, kind: sourceKind },
  };
}

export function ds160ConflictForReview(
  conflict: Ds160Conflict,
): CaseConflict {
  return {
    ...conflict,
    claims: conflict.claims.map(ds160ClaimForProvenance),
    options: conflict.options.map((option) => ({
      ...option,
      claims: option.claims.map(ds160ClaimForProvenance),
    })),
  };
}

export function ds160ReceiptsForDisplay(
  saved: Ds160FieldValue,
): Ds160Claim[] {
  const seen = new Set<string>();
  return [saved.claim, ...saved.receipts].filter((claim) => {
    if (seen.has(claim.id)) return false;
    seen.add(claim.id);
    return true;
  });
}
