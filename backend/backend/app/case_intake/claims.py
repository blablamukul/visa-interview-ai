from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Literal

_MONETARY_FIELD_KEYS = frozenset(
    {
        "finances.education_loan",
        "finances.education_loan_sanctioned_amount",
        "finances.first_year_cost",
        "finances.liquid_funds_evidence",
        "finances.primary_sponsor.annual_income",
        "finances.savings",
        "finances.scholarship",
        "finances.sponsor_annual_income",
        "ds160.funding.education_loan_sanctioned",
        "ds160.funding.liquid_funds",
        "ds160.funding.payer_annual_income",
        "ds160.funding.scholarship",
    }
)
_CURRENCY_MARKERS = (
    (re.compile(r"₹|\b(?:inr|rs\.?|rupees?)\b", re.IGNORECASE), "INR"),
    (re.compile(r"\$|\b(?:usd|dollars?)\b", re.IGNORECASE), "USD"),
    (re.compile(r"£|\b(?:gbp|pounds?)\b", re.IGNORECASE), "GBP"),
    (re.compile(r"€|\b(?:eur|euros?)\b", re.IGNORECASE), "EUR"),
)
_MONEY_UNITS = {
    "l": Decimal("100000"),
    "lac": Decimal("100000"),
    "lacs": Decimal("100000"),
    "lakh": Decimal("100000"),
    "lakhs": Decimal("100000"),
    "cr": Decimal("10000000"),
    "crore": Decimal("10000000"),
    "crores": Decimal("10000000"),
    "k": Decimal("1000"),
    "thousand": Decimal("1000"),
    "thousands": Decimal("1000"),
    "m": Decimal("1000000"),
    "million": Decimal("1000000"),
    "millions": Decimal("1000000"),
}

_PROGRAM_MAJOR_FIELD_KEYS = frozenset({"admission.program_major"})
_PROGRAM_MAJOR_DEGREE_PREFIXES = (
    re.compile(
        r"^(?:master|bachelor|doctor)\s+of\s+"
        r"(?:science|arts|engineering|technology)\s+(?:in\s+)?"
    ),
    re.compile(r"^(?:masters|bachelors|doctorate)\s+(?:degree\s+)?(?:in\s+)?"),
    re.compile(
        r"^(?:m\s*s|ms|m\s*sc|msc|m\s*a|ma|m\s*eng|meng|m\s*tech|mtech|"
        r"b\s*s|bs|b\s*sc|bsc|b\s*a|ba|b\s*eng|beng|b\s*tech|btech|"
        r"ph\s*d|phd)\s+(?:degree\s+)?(?:in\s+)?"
    ),
)


class SourceKind(StrEnum):
    EXTRACTED = "extracted"
    DS160_EXTRACTED = "ds160_extracted"
    DS160_MANUAL = "ds160_manual"
    USER_ENTERED = "user_entered"
    SYSTEM_DERIVED = "system_derived"
    UNKNOWN = "unknown"


class ClaimOperation(StrEnum):
    SET = "set"
    CLEAR = "clear"


@dataclass(frozen=True, slots=True)
class ClaimSource:
    kind: SourceKind
    document_id: str | None = None
    extraction_run_id: str | None = None
    context: str | None = None

    def __post_init__(self) -> None:
        if self.kind in {SourceKind.EXTRACTED, SourceKind.DS160_EXTRACTED} and (
            not self.document_id or not self.extraction_run_id
        ):
            raise ValueError("document-extracted claims require document and extraction run IDs")


@dataclass(frozen=True, slots=True)
class CaseClaim:
    id: str
    field_key: str
    value: str
    currency: str | None
    entity_key: str | None
    source: ClaimSource
    confidence: float
    operation: ClaimOperation = ClaimOperation.SET
    page: int | None = None
    verbatim: str | None = None
    resolves_claim_ids: tuple[str, ...] = ()
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        operation = ClaimOperation(self.operation)
        object.__setattr__(self, "operation", operation)
        if not self.id or not self.field_key.strip():
            raise ValueError("claim identity and field key are required")
        if operation is ClaimOperation.SET and not self.value.strip():
            raise ValueError("set claims require a value")
        if operation is ClaimOperation.CLEAR:
            if self.value:
                raise ValueError("clear claims must not carry a value")
            if self.source.kind is not SourceKind.USER_ENTERED:
                raise ValueError("only user-entered claims can clear a field")
        if not 0 <= self.confidence <= 1:
            raise ValueError("claim confidence must be between zero and one")
        if self.page is not None and self.page <= 0:
            raise ValueError("claim page must be positive")

    @classmethod
    def new(
        cls,
        *,
        field_key: str,
        source: ClaimSource,
        confidence: float,
        value: str | None = None,
        operation: ClaimOperation | str = ClaimOperation.SET,
        currency: str | None = None,
        entity_key: str | None = None,
        page: int | None = None,
        verbatim: str | None = None,
        resolves_claim_ids: Iterable[str] = (),
    ) -> CaseClaim:
        normalized_operation = ClaimOperation(operation)
        return cls(
            id=uuid.uuid4().hex,
            field_key=field_key.strip(),
            value=value.strip() if value else "",
            currency=currency.upper() if currency else None,
            entity_key=entity_key.strip().casefold() if entity_key else None,
            source=source,
            confidence=confidence,
            operation=normalized_operation,
            page=page,
            verbatim=verbatim.strip() if verbatim else None,
            resolves_claim_ids=tuple(dict.fromkeys(resolves_claim_ids)),
        )

    @property
    def provenance(self) -> str:
        if self.source.kind in {SourceKind.EXTRACTED, SourceKind.DS160_EXTRACTED}:
            return f"{self.source.kind.value}:{self.source.document_id}"
        return self.source.kind.value

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        normalized_value = _normalized_value(
            self.value,
            field_key=self.field_key,
            currency=self.currency,
        )
        resolution_targets = tuple(sorted(self.resolves_claim_ids))
        if self.operation is ClaimOperation.CLEAR:
            target_ids = ",".join(resolution_targets)
            normalized_value = f"operation:clear:{target_ids}"
        return (
            self.field_key,
            self.entity_key,
            normalized_value,
            self.currency,
            self.source.kind,
            self.source.document_id,
            self.source.extraction_run_id,
            self.source.context,
            self.page,
            resolution_targets,
        )

    @property
    def normalized_value(self) -> str:
        if self.operation is ClaimOperation.CLEAR:
            target_ids = ",".join(sorted(self.resolves_claim_ids))
            return f"operation:clear:{target_ids}"
        return _normalized_value(
            self.value,
            field_key=self.field_key,
            currency=self.currency,
        )

    @property
    def value_json(self) -> dict[str, str | None]:
        if self.operation is ClaimOperation.CLEAR:
            return {"operation": ClaimOperation.CLEAR.value, "value": None, "currency": None}
        return {"value": self.value, "currency": self.currency}

    @property
    def fingerprint_sha256(self) -> str:
        encoded = json.dumps(self.fingerprint, default=str, separators=(",", ":"))
        return hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class CaseConflict:
    field_key: str
    entity_key: str | None
    status: Literal["unresolved", "resolved"]
    claims: tuple[CaseClaim, ...]
    selected_claim_id: str | None = None


@dataclass(frozen=True, slots=True)
class CaseConflictOption:
    value: str
    currency: str | None
    selected_claim_id: str
    claims: tuple[CaseClaim, ...]


@dataclass(frozen=True, slots=True)
class CaseFileVersion:
    id: str
    version: int
    claims: tuple[CaseClaim, ...]
    resolved_data: Mapping[str, Any]
    conflicts: tuple[CaseConflict, ...]
    archetypes: tuple[str, ...]
    completeness: int
    cause: str
    content_sha256: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class CaseFileAggregate:
    case_file_id: str
    org_id: str
    user_id: str
    visa_type: str
    status: str = "draft"
    intake_step: int = 1
    version: int = 0
    claims: tuple[CaseClaim, ...] = ()
    versions: tuple[CaseFileVersion, ...] = ()

    @classmethod
    def new(
        cls,
        *,
        case_file_id: str,
        org_id: str,
        user_id: str,
        visa_type: str,
    ) -> CaseFileAggregate:
        if not all(value.strip() for value in (case_file_id, org_id, user_id, visa_type)):
            raise ValueError("case-file identity fields must not be empty")
        return cls(
            case_file_id=case_file_id,
            org_id=org_id,
            user_id=user_id,
            visa_type=visa_type,
        )

    @property
    def current_version(self) -> CaseFileVersion:
        if not self.versions:
            raise LookupError("case file has no materialized version")
        return self.versions[-1]


DEFAULT_COMPLETENESS_FIELDS = frozenset(
    {
        "identity.name",
        "identity.city_state",
        "identity.passport_country",
        "admission.university",
        "admission.program_major",
        "admission.degree_level",
        "admission.program_start",
        "academics.degree",
        "finances.first_year_cost",
        "finances.liquid_funds_evidence",
        "ties.post_study_plan",
        "ties.family_in_india",
        "history.prior_us_refusal",
    }
)

_DERIVED_FIELD_DEPENDENCIES: Mapping[str, frozenset[str]] = {
    "admission.university": frozenset({"admission.ranking_tier"}),
}


class ClaimMerger:
    """Append claims and materialize one immutable, conflict-aware snapshot."""

    def __init__(
        self,
        *,
        completeness_fields: frozenset[str] = DEFAULT_COMPLETENESS_FIELDS,
    ) -> None:
        self._completeness_fields = completeness_fields

    def append(
        self,
        aggregate: CaseFileAggregate,
        claims: Iterable[CaseClaim],
        *,
        cause: str,
    ) -> CaseFileAggregate:
        if not cause.strip():
            raise ValueError("version cause is required")
        active_claims = aggregate.current_version.claims if aggregate.versions else aggregate.claims
        seen_fingerprints = {claim.fingerprint for claim in active_claims}
        additions: list[CaseClaim] = []
        for claim in claims:
            if claim.fingerprint in seen_fingerprints:
                continue
            seen_fingerprints.add(claim.fingerprint)
            additions.append(claim)
        if not additions:
            return aggregate

        current_claims = active_claims + tuple(additions)
        historical_claims = aggregate.claims + tuple(additions)
        resolved_data, conflicts = _resolve_claims(current_claims)
        archetypes = _derive_archetypes(current_claims)
        next_version = aggregate.version + 1
        completeness = _completeness(resolved_data, self._completeness_fields)
        content_sha256 = _version_content_sha256(
            claims=current_claims,
            resolved_data=resolved_data,
            conflicts=conflicts,
            archetypes=archetypes,
            completeness=completeness,
        )
        materialized = CaseFileVersion(
            id=uuid.uuid4().hex,
            version=next_version,
            claims=current_claims,
            resolved_data=resolved_data,
            conflicts=conflicts,
            archetypes=archetypes,
            completeness=completeness,
            cause=cause.strip(),
            content_sha256=content_sha256,
        )
        return CaseFileAggregate(
            case_file_id=aggregate.case_file_id,
            org_id=aggregate.org_id,
            user_id=aggregate.user_id,
            visa_type=aggregate.visa_type,
            status=aggregate.status,
            intake_step=aggregate.intake_step,
            version=next_version,
            claims=historical_claims,
            versions=(*aggregate.versions, materialized),
        )

    def remove_document(
        self,
        aggregate: CaseFileAggregate,
        document_id: str,
        *,
        cause: str,
    ) -> CaseFileAggregate:
        if not document_id.strip() or not cause.strip():
            raise ValueError("document identity and version cause are required")
        current_claims = (
            aggregate.current_version.claims if aggregate.versions else aggregate.claims
        )
        retained = _claims_without_documents(current_claims, frozenset({document_id}))
        if retained == current_claims:
            return aggregate
        resolved_data, conflicts = _resolve_claims(retained)
        archetypes = _derive_archetypes(retained)
        next_version = aggregate.version + 1
        completeness = _completeness(resolved_data, self._completeness_fields)
        materialized = CaseFileVersion(
            id=uuid.uuid4().hex,
            version=next_version,
            claims=retained,
            resolved_data=resolved_data,
            conflicts=conflicts,
            archetypes=archetypes,
            completeness=completeness,
            cause=cause.strip(),
            content_sha256=_version_content_sha256(
                claims=retained,
                resolved_data=resolved_data,
                conflicts=conflicts,
                archetypes=archetypes,
                completeness=completeness,
            ),
        )
        return CaseFileAggregate(
            case_file_id=aggregate.case_file_id,
            org_id=aggregate.org_id,
            user_id=aggregate.user_id,
            visa_type=aggregate.visa_type,
            status=aggregate.status,
            intake_step=aggregate.intake_step,
            version=next_version,
            claims=aggregate.claims,
            versions=(*aggregate.versions, materialized),
        )

    def replace_document_extraction(
        self,
        aggregate: CaseFileAggregate,
        document_id: str,
        claims: Iterable[CaseClaim],
        *,
        cause: str,
    ) -> CaseFileAggregate:
        """Replace one document's active extraction while retaining its claim history."""

        projected = self.project_without_documents(aggregate, (document_id,))
        return self.append(projected, claims, cause=cause)

    def replace_source_claims(
        self,
        aggregate: CaseFileAggregate,
        claims: Iterable[CaseClaim],
        *,
        field_keys: Iterable[str],
        source_kinds: frozenset[SourceKind],
        cause: str,
    ) -> CaseFileAggregate:
        """Replace active claims for selected fields/sources while retaining history.

        This is intentionally narrower than a clear claim: it lets a DS-160 edit
        replace prior DS-160 manual/import evidence without erasing ordinary
        document or stated-profile evidence for the same canonical field.
        """

        normalized_fields = frozenset(key.strip() for key in field_keys if key.strip())
        if not normalized_fields or not source_kinds or not cause.strip():
            raise ValueError("replacement fields, source kinds, and cause are required")
        active_claims = aggregate.current_version.claims if aggregate.versions else aggregate.claims
        retained = tuple(
            claim
            for claim in active_claims
            if not (claim.field_key in normalized_fields and claim.source.kind in source_kinds)
        )
        historical_by_fingerprint = {claim.fingerprint: claim for claim in aggregate.claims}
        historical_ids = {claim.id for claim in aggregate.claims}
        replacement: list[CaseClaim] = []
        history_additions: list[CaseClaim] = []
        seen_ids = {claim.id for claim in retained}
        for candidate in claims:
            if candidate.field_key not in normalized_fields:
                raise ValueError("replacement claim field is outside the selected field scope")
            selected = historical_by_fingerprint.get(candidate.fingerprint, candidate)
            if selected.id in seen_ids:
                continue
            seen_ids.add(selected.id)
            replacement.append(selected)
            if selected.id not in historical_ids:
                historical_ids.add(selected.id)
                history_additions.append(selected)

        current_claims = (*retained, *replacement)
        if len(current_claims) == len(active_claims) and {claim.id for claim in current_claims} == {
            claim.id for claim in active_claims
        }:
            return aggregate

        resolved_data, conflicts = _resolve_claims(current_claims)
        archetypes = _derive_archetypes(current_claims)
        next_version = aggregate.version + 1
        completeness = _completeness(resolved_data, self._completeness_fields)
        materialized = CaseFileVersion(
            id=uuid.uuid4().hex,
            version=next_version,
            claims=current_claims,
            resolved_data=resolved_data,
            conflicts=conflicts,
            archetypes=archetypes,
            completeness=completeness,
            cause=cause.strip(),
            content_sha256=_version_content_sha256(
                claims=current_claims,
                resolved_data=resolved_data,
                conflicts=conflicts,
                archetypes=archetypes,
                completeness=completeness,
            ),
        )
        return CaseFileAggregate(
            case_file_id=aggregate.case_file_id,
            org_id=aggregate.org_id,
            user_id=aggregate.user_id,
            visa_type=aggregate.visa_type,
            status=aggregate.status,
            intake_step=aggregate.intake_step,
            version=next_version,
            claims=(*aggregate.claims, *history_additions),
            versions=(*aggregate.versions, materialized),
        )

    def project_without_documents(
        self,
        aggregate: CaseFileAggregate,
        document_ids: Iterable[str],
    ) -> CaseFileAggregate:
        """Project the current snapshot without hidden evidence, preserving history/version."""

        hidden_ids = frozenset(document_id for document_id in document_ids if document_id)
        if not hidden_ids or not aggregate.versions:
            return aggregate
        current = aggregate.current_version
        retained = _claims_without_documents(current.claims, hidden_ids)
        if retained == current.claims:
            return aggregate
        resolved_data, conflicts = _resolve_claims(retained)
        archetypes = _derive_archetypes(retained)
        completeness = _completeness(resolved_data, self._completeness_fields)
        projected = replace(
            current,
            claims=retained,
            resolved_data=resolved_data,
            conflicts=conflicts,
            archetypes=archetypes,
            completeness=completeness,
            content_sha256=_version_content_sha256(
                claims=retained,
                resolved_data=resolved_data,
                conflicts=conflicts,
                archetypes=archetypes,
                completeness=completeness,
            ),
        )
        return replace(
            aggregate,
            versions=(*aggregate.versions[:-1], projected),
        )


def _claims_without_documents(
    claims: tuple[CaseClaim, ...],
    document_ids: frozenset[str],
) -> tuple[CaseClaim, ...]:
    removed_field_keys = {
        claim.field_key
        for claim in claims
        if claim.source.kind in {SourceKind.EXTRACTED, SourceKind.DS160_EXTRACTED}
        and claim.source.document_id in document_ids
    }
    retained = tuple(
        claim
        for claim in claims
        if not (
            claim.source.kind in {SourceKind.EXTRACTED, SourceKind.DS160_EXTRACTED}
            and claim.source.document_id in document_ids
        )
    )
    dependent_field_keys = frozenset().union(
        *(
            _DERIVED_FIELD_DEPENDENCIES.get(field_key, frozenset())
            for field_key in removed_field_keys
            if not active_claims(claim for claim in retained if claim.field_key == field_key)
        )
    )
    return tuple(
        claim
        for claim in retained
        if not (
            claim.source.kind is SourceKind.SYSTEM_DERIVED
            and claim.field_key in dependent_field_keys
        )
    )


def _resolve_claims(
    claims: tuple[CaseClaim, ...],
) -> tuple[dict[str, Any], tuple[CaseConflict, ...]]:
    groups: dict[tuple[str, str | None], list[CaseClaim]] = defaultdict(list)
    for claim in claims:
        groups[(claim.field_key, claim.entity_key)].append(claim)

    resolved_by_field: dict[str, list[dict[str, Any]]] = defaultdict(list)
    conflicts: list[CaseConflict] = []
    for (field_key, entity_key), group in groups.items():
        group = list(active_claims(group))
        if not group:
            continue
        semantic_values = _semantic_claim_keys(group)
        values: dict[tuple[str, str, str | None], list[CaseClaim]] = defaultdict(list)
        for claim, semantic_value in zip(group, semantic_values, strict=True):
            values[semantic_value].append(claim)

        selected = _explicit_resolution(group, semantic_values)
        if len(values) > 1 and selected is None:
            conflicts.append(
                CaseConflict(
                    field_key=field_key,
                    entity_key=entity_key,
                    status="unresolved",
                    claims=tuple(group),
                )
            )
            continue
        winner = selected or max(group, key=_claim_precedence)
        if len(values) > 1:
            conflicts.append(
                CaseConflict(
                    field_key=field_key,
                    entity_key=entity_key,
                    status="resolved",
                    claims=tuple(group),
                    selected_claim_id=winner.id,
                )
            )
        resolved_by_field[field_key].append(
            {
                "value": winner.value,
                "currency": winner.currency,
                "entity_key": winner.entity_key,
                "claim_id": winner.id,
                "provenance": winner.provenance,
            }
        )

    resolved: dict[str, Any] = {}
    for field_key, entries in resolved_by_field.items():
        resolved[field_key] = entries[0] if len(entries) == 1 else entries
    ordered_conflicts = sorted(
        conflicts,
        key=lambda item: (item.field_key, item.entity_key or ""),
    )
    return resolved, tuple(ordered_conflicts)


def _explicit_resolution(
    claims: list[CaseClaim],
    semantic_values: list[tuple[str, str, str | None]],
) -> CaseClaim | None:
    for index in range(len(claims) - 1, -1, -1):
        claim = claims[index]
        if not claim.resolves_claim_ids:
            continue
        prior_ids = {prior.id for prior in claims[:index]}
        later_values = semantic_values[index + 1 :]
        if set(claim.resolves_claim_ids) == prior_ids and all(
            value == semantic_values[index] for value in later_values
        ):
            return claim
    return None


def active_claims(claims: Iterable[CaseClaim]) -> tuple[CaseClaim, ...]:
    """Return the currently effective claims for one field/entity history."""

    history = tuple(claims)
    latest_clear = next(
        (
            index
            for index in range(len(history) - 1, -1, -1)
            if history[index].operation is ClaimOperation.CLEAR
        ),
        None,
    )
    if latest_clear is None:
        return tuple(claim for claim in history if claim.operation is ClaimOperation.SET)
    restored_at = next(
        (
            index
            for index in range(latest_clear + 1, len(history))
            if history[index].operation is ClaimOperation.SET
        ),
        None,
    )
    if restored_at is None:
        return ()
    return tuple(claim for claim in history[restored_at:] if claim.operation is ClaimOperation.SET)


def _claim_precedence(claim: CaseClaim) -> tuple[int, float, datetime]:
    source_rank = {
        SourceKind.USER_ENTERED: 3,
        SourceKind.DS160_MANUAL: 3,
        SourceKind.EXTRACTED: 2,
        SourceKind.DS160_EXTRACTED: 2,
        SourceKind.SYSTEM_DERIVED: 1,
        SourceKind.UNKNOWN: 0,
    }[claim.source.kind]
    return source_rank, claim.confidence, claim.created_at


def conflict_options(conflict: CaseConflict) -> tuple[CaseConflictOption, ...]:
    semantic_values = _semantic_claim_keys(conflict.claims)
    grouped: dict[tuple[str, str, str | None], list[CaseClaim]] = {}
    for claim, semantic_value in zip(conflict.claims, semantic_values, strict=True):
        grouped.setdefault(semantic_value, []).append(claim)
    options: list[CaseConflictOption] = []
    for (_, _, currency), claims in grouped.items():
        selected = max(claims, key=_claim_precedence)
        options.append(
            CaseConflictOption(
                value=selected.value,
                currency=currency,
                selected_claim_id=selected.id,
                claims=tuple(claims),
            )
        )
    return tuple(options)


def conflict_exposure_claim_ids(conflict: CaseConflict) -> tuple[str, ...]:
    """Return every active receipt behind the conflict's distinct value options."""

    options = conflict_options(conflict)
    if conflict.status != "unresolved" or len(options) < 2:
        return ()
    return tuple(sorted({claim.id for option in options for claim in option.claims}))


def conflict_exposure_fingerprint(
    *,
    field_key: str,
    entity_key: str | None,
    claim_ids: Iterable[str],
) -> str:
    """Fingerprint one exact, currently actionable conflict evidence set."""

    payload = {
        "field_key": field_key.strip(),
        "entity_key": entity_key.strip().casefold() if entity_key else None,
        "claim_ids": sorted(set(claim_ids)),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _normalized_value(
    value: str,
    *,
    field_key: str | None = None,
    currency: str | None = None,
) -> str:
    kind, normalized, normalized_currency = _semantic_value(
        value,
        field_key=field_key,
        currency=currency,
    )
    suffix = f" {normalized_currency}" if normalized_currency else ""
    return f"{kind}:{normalized}{suffix}"


def _semantic_value(
    value: str,
    *,
    field_key: str | None,
    currency: str | None,
) -> tuple[str, str, str | None]:
    if field_key in _MONETARY_FIELD_KEYS:
        amount = _parse_money_amount(value)
        if amount is not None:
            return "money", _decimal_text(amount), _normalize_currency(value, currency)
    folded = re.sub(r"[^\w]+", " ", value.casefold(), flags=re.UNICODE).strip()
    if field_key in _PROGRAM_MAJOR_FIELD_KEYS:
        for prefix in _PROGRAM_MAJOR_DEGREE_PREFIXES:
            folded = prefix.sub("", folded, count=1).strip()
    return "text", " ".join(folded.split()), currency.upper() if currency else None


def _semantic_claim_keys(
    claims: Iterable[CaseClaim],
) -> list[tuple[str, str, str | None]]:
    semantic_values = [
        _semantic_value(
            claim.value,
            field_key=claim.field_key,
            currency=claim.currency,
        )
        for claim in claims
    ]
    known_currencies = {
        currency
        for kind, _, currency in semantic_values
        if kind == "money" and currency is not None
    }
    inferred_currency = next(iter(known_currencies)) if len(known_currencies) == 1 else None
    return [
        (kind, normalized, currency or inferred_currency if kind == "money" else currency)
        for kind, normalized, currency in semantic_values
    ]


def _parse_money_amount(value: str) -> Decimal | None:
    normalized = value.casefold().replace(",", "")
    match = re.search(
        r"(?<![\w.])(?P<number>\d+(?:\.\d+)?)\s*"
        r"(?P<unit>crores?|cr|lakhs?|lacs?|lac|l|millions?|m|thousands?|k)?\b",
        normalized,
    )
    if match is None:
        return None
    try:
        amount = Decimal(match.group("number"))
    except InvalidOperation:
        return None
    unit = match.group("unit")
    if unit:
        amount *= _MONEY_UNITS[unit]
    return amount


def _normalize_currency(value: str, currency: str | None) -> str | None:
    if currency and currency.strip():
        return currency.strip().upper()
    for pattern, code in _CURRENCY_MARKERS:
        if pattern.search(value):
            return code
    return None


def _decimal_text(value: Decimal) -> str:
    rendered = format(value, "f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def _completeness(resolved_data: Mapping[str, Any], required: frozenset[str]) -> int:
    if not required:
        return 100
    present = len(required.intersection(resolved_data))
    return round(present * 100 / len(required))


def _derive_archetypes(claims: tuple[CaseClaim, ...]) -> tuple[str, ...]:
    groups: dict[tuple[str, str | None], list[CaseClaim]] = defaultdict(list)
    for claim in claims:
        groups[(claim.field_key, claim.entity_key)].append(claim)
    archetypes = set()
    if _field_has_meaningful_value(groups, "finances.education_loan"):
        archetypes.add("loan_funded")
    if _field_has_meaningful_value(groups, "history.prior_us_refusal"):
        archetypes.add("prior_refusal")
    family_abroad = _active_field_values(groups, "ties.family_abroad")
    if any(_meaningful_claim_value(value) for value in family_abroad):
        archetypes.add("family_abroad")
    if any(_mentions_united_states(value) for value in family_abroad):
        archetypes.add("family_in_us")
    gap_year_values = _active_field_values(groups, "academics.gap_years")
    if any(_positive_claim_number(value) for value in gap_year_values):
        archetypes.add("gap_years")
    return tuple(sorted(archetypes))


def _active_field_values(
    groups: Mapping[tuple[str, str | None], list[CaseClaim]],
    field_key: str,
) -> tuple[str, ...]:
    values: list[str] = []
    for (candidate, _), history in groups.items():
        if candidate == field_key:
            values.extend(claim.value for claim in active_claims(history))
    return tuple(values)


def _field_has_meaningful_value(
    groups: Mapping[tuple[str, str | None], list[CaseClaim]],
    field_key: str,
) -> bool:
    return any(_meaningful_claim_value(value) for value in _active_field_values(groups, field_key))


def _decoded_claim_value(value: str) -> Any:
    stripped = value.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except (TypeError, ValueError):
        return stripped


def _meaningful_claim_value(value: str) -> bool:
    decoded = _decoded_claim_value(value)
    if decoded is None or decoded is False:
        return False
    if isinstance(decoded, (int, float, Decimal)):
        return decoded != 0
    if isinstance(decoded, (list, dict)):
        return bool(decoded)
    normalized = " ".join(str(decoded).casefold().split())
    return normalized not in {
        "0",
        "0.0",
        "false",
        "n/a",
        "na",
        "nil",
        "no",
        "none",
        "not applicable",
    }


def _positive_claim_number(value: str) -> bool:
    decoded = _decoded_claim_value(value)
    try:
        return Decimal(str(decoded).replace(",", "")) > 0
    except (InvalidOperation, AttributeError):
        return False


def _mentions_united_states(value: str) -> bool:
    if not _meaningful_claim_value(value):
        return False
    normalized = json.dumps(_decoded_claim_value(value), sort_keys=True).casefold()
    return bool(re.search(r"\b(?:us|usa)\b|u\.s\.", normalized)) or any(
        marker in normalized
        for marker in (
            "united states",
            "h1b",
            "h-1b",
        )
    )


def _version_content_sha256(
    *,
    claims: tuple[CaseClaim, ...],
    resolved_data: Mapping[str, Any],
    conflicts: tuple[CaseConflict, ...],
    archetypes: tuple[str, ...],
    completeness: int,
) -> str:
    payload = {
        "claim_ids": [claim.id for claim in claims],
        "resolved_data": resolved_data,
        "conflicts": [
            {
                "field_key": conflict.field_key,
                "entity_key": conflict.entity_key,
                "status": conflict.status,
                "claim_ids": [claim.id for claim in conflict.claims],
                "selected_claim_id": conflict.selected_claim_id,
            }
            for conflict in conflicts
        ],
        "archetypes": archetypes,
        "completeness": completeness,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()
