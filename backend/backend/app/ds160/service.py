from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Literal

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    CaseFileAggregate,
    ClaimMerger,
    ClaimSource,
    SourceKind,
    active_claims,
)
from backend.app.case_intake.service import (
    CaseActor,
    CaseIntakeRepository,
    CaseVersionConflictError,
    DS160FormRecord,
)
from backend.app.ds160.registry import (
    DS160ValueKind,
    ds160_field_by_id,
    ds160_fields,
    ds160_reconciliation_field_keys,
    ds160_reconciliation_keys,
)

_DS160_SOURCE_KINDS = frozenset(
    {
        SourceKind.DS160_MANUAL,
        SourceKind.DS160_EXTRACTED,
    }
)
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_PASSPORT_NUMBER_RE = re.compile(r"^[A-Z0-9]{6,20}$")
_SEVIS_ID_RE = re.compile(r"^N[0-9]{10}$")


@dataclass(frozen=True, slots=True)
class DS160Update:
    field_id: str
    operation: Literal["set", "clear"] = "set"
    value: Any | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class DS160ValueRecord:
    field_id: str
    value: Any
    currency: str | None
    claim: CaseClaim
    receipts: tuple[CaseClaim, ...]


@dataclass(frozen=True, slots=True)
class DS160Snapshot:
    form: DS160FormRecord
    case_file: CaseFileAggregate
    status: Literal["not_started", "in_progress", "complete"]
    completion: int
    values: Mapping[str, DS160ValueRecord]
    conflicts: tuple[CaseConflict, ...]


class DS160ModuleService:
    def __init__(
        self,
        *,
        repository: CaseIntakeRepository,
        claim_merger: ClaimMerger | None = None,
    ) -> None:
        self._repository = repository
        self._claims = claim_merger or ClaimMerger()

    async def current(self, actor: CaseActor) -> DS160Snapshot:
        aggregate = await self._repository.get_or_create_case_file(actor)
        form = await self._repository.get_or_create_ds160_form(
            actor,
            aggregate.case_file_id,
        )
        return self._snapshot(form, aggregate)

    async def apply_updates(
        self,
        actor: CaseActor,
        updates: Sequence[DS160Update],
        *,
        base_version: int,
    ) -> DS160Snapshot:
        aggregate = await self._repository.get_or_create_case_file(actor)
        if aggregate.version != base_version:
            raise CaseVersionConflictError(expected=base_version, actual=aggregate.version)
        form = await self._repository.get_or_create_ds160_form(
            actor,
            aggregate.case_file_id,
        )
        if not updates:
            raise ValueError("at least one DS-160 field update is required")

        field_ids = [update.field_id.strip() for update in updates]
        if len(set(field_ids)) != len(field_ids):
            raise ValueError("each DS-160 field may be updated only once per request")

        replacement_fields: set[str] = set()
        claims: list[CaseClaim] = []
        current_claims = aggregate.current_version.claims if aggregate.versions else ()
        for update in updates:
            field = ds160_field_by_id(update.field_id.strip())
            if not field.editable:
                raise ValueError(f"DS-160 field is read-only: {field.id}")
            replacement_fields.add(field.field_key)
            reconciliation_field_keys = ds160_reconciliation_field_keys(field)
            replacement_fields.update(reconciliation_field_keys)
            if update.operation == "clear":
                if update.value is not None or update.currency is not None:
                    raise ValueError("clear updates must not include value or currency")
                continue
            if update.operation != "set":
                raise ValueError(f"unsupported DS-160 update operation: {update.operation}")

            value, currency = _normalize_update_value(
                field_id=field.id,
                value_kind=field.value_kind,
                value=update.value,
                currency=update.currency,
            )
            field_receipts = _matching_ds160_receipts(
                current_claims=current_claims,
                all_claims=aggregate.claims,
                field_key=field.field_key,
                value=value,
                currency=currency,
            )
            claims.append(
                _manual_ds160_claim(
                    field_key=field.field_key,
                    value=value,
                    currency=currency,
                    receipts=field_receipts,
                )
            )
            for reconciliation_field_key in reconciliation_field_keys:
                reconciliation_receipts = _matching_ds160_receipts(
                    current_claims=current_claims,
                    all_claims=aggregate.claims,
                    field_key=reconciliation_field_key,
                    value=value,
                    currency=currency,
                )
                claims.append(
                    _manual_ds160_claim(
                        field_key=reconciliation_field_key,
                        value=value,
                        currency=currency,
                        receipts=reconciliation_receipts,
                    )
                )

        updated = self._claims.replace_source_claims(
            aggregate,
            claims,
            field_keys=replacement_fields,
            source_kinds=_DS160_SOURCE_KINDS,
            cause="ds160_manual_update",
        )
        if updated.version == aggregate.version:
            return self._snapshot(form, aggregate)
        saved = await self._repository.save_case_file(
            replace(updated, status="draft"),
            expected_base_version=aggregate.version,
        )
        return self._snapshot(form, saved)

    def _snapshot(
        self,
        form: DS160FormRecord,
        aggregate: CaseFileAggregate,
    ) -> DS160Snapshot:
        current_claims = aggregate.current_version.claims if aggregate.versions else ()
        values: dict[str, DS160ValueRecord] = {}
        claims_by_id = {claim.id: claim for claim in aggregate.claims}
        for field in ds160_fields():
            candidates = active_claims(
                claim
                for claim in current_claims
                if claim.field_key == field.field_key and claim.source.kind in _DS160_SOURCE_KINDS
            )
            if not candidates:
                continue
            selected = max(candidates, key=_ds160_claim_precedence)
            receipts = tuple(
                claim
                for claim in (
                    selected,
                    *(claims_by_id[claim_id] for claim_id in selected.resolves_claim_ids),
                )
                if claim.source.kind is SourceKind.DS160_EXTRACTED
            )
            values[field.id] = DS160ValueRecord(
                field_id=field.id,
                value=_decode_stored_value(field.value_kind, selected.value),
                currency=selected.currency,
                claim=selected,
                receipts=tuple(dict.fromkeys(receipts)),
            )

        required = tuple(field for field in ds160_fields() if field.required)
        completed = sum(field.id in values for field in required)
        completion = round((completed / len(required)) * 100) if required else 100
        status: Literal["not_started", "in_progress", "complete"]
        if not values:
            status = "not_started"
        elif completed == len(required):
            status = "complete"
        else:
            status = "in_progress"

        reconciliation_keys = ds160_reconciliation_keys()
        conflicts = tuple(
            conflict
            for conflict in (aggregate.current_version.conflicts if aggregate.versions else ())
            if conflict.status == "unresolved"
            and (
                conflict.field_key.startswith("ds160.") or conflict.field_key in reconciliation_keys
            )
            and any(claim.source.kind in _DS160_SOURCE_KINDS for claim in conflict.claims)
        )
        return DS160Snapshot(
            form=form,
            case_file=aggregate,
            status=status,
            completion=completion,
            values=values,
            conflicts=conflicts,
        )


def _normalize_update_value(
    *,
    field_id: str,
    value_kind: DS160ValueKind,
    value: Any,
    currency: str | None,
) -> tuple[str, str | None]:
    normalized_currency = currency.strip().upper() if currency else None
    if normalized_currency is not None and _CURRENCY_RE.fullmatch(normalized_currency) is None:
        raise ValueError("currency must be a three-letter ISO code")
    if normalized_currency is not None and value_kind is not DS160ValueKind.MONEY:
        raise ValueError("currency is allowed only for money fields")
    if value_kind is DS160ValueKind.TEXT:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("text fields require a non-empty string")
        normalized = value.strip()
        if (
            field_id == "personal.passport_number"
            and _PASSPORT_NUMBER_RE.fullmatch(normalized) is None
        ):
            raise ValueError("passport number requires 6 to 20 uppercase letters or digits")
        if field_id == "student_exchange.sevis_id" and _SEVIS_ID_RE.fullmatch(normalized) is None:
            raise ValueError("SEVIS ID requires N followed by 10 digits")
        return normalized, None
    if value_kind is DS160ValueKind.DATE:
        if not isinstance(value, str):
            raise ValueError("date fields require YYYY-MM-DD")
        try:
            normalized = date.fromisoformat(value.strip()).isoformat()
        except ValueError as exc:
            raise ValueError("date fields require a valid YYYY-MM-DD date") from exc
        return normalized, None
    if value_kind is DS160ValueKind.BOOLEAN:
        if not isinstance(value, bool):
            raise ValueError("boolean fields require true or false")
        return "true" if value else "false", None
    if value_kind is DS160ValueKind.JSON:
        decoded = value
        if isinstance(value, str):
            try:
                decoded = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("JSON fields require a valid object or list") from exc
        if not isinstance(decoded, (dict, list)):
            raise ValueError("JSON fields require an object or list")
        return (
            json.dumps(decoded, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            None,
        )
    if value_kind is DS160ValueKind.MONEY:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError("money fields require an amount")
        normalized = str(value).strip()
        if not normalized:
            raise ValueError("money fields require an amount")
        return normalized, normalized_currency
    raise AssertionError(f"unsupported DS-160 value kind: {value_kind}")


def _decode_stored_value(value_kind: DS160ValueKind, value: str) -> Any:
    if value_kind is DS160ValueKind.BOOLEAN:
        return value.casefold() == "true"
    if value_kind is DS160ValueKind.JSON:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _ds160_claim_precedence(claim: CaseClaim) -> tuple[int, float, object]:
    source_rank = 1 if claim.source.kind is SourceKind.DS160_MANUAL else 0
    return source_rank, claim.confidence, claim.created_at


def _manual_ds160_claim(
    *,
    field_key: str,
    value: str,
    currency: str | None,
    receipts: tuple[CaseClaim, ...],
) -> CaseClaim:
    receipt = max(receipts, key=_ds160_claim_precedence) if receipts else None
    return CaseClaim.new(
        field_key=field_key,
        value=value,
        currency=currency,
        source=ClaimSource(
            kind=SourceKind.DS160_MANUAL,
            document_id=receipt.source.document_id if receipt else None,
            extraction_run_id=receipt.source.extraction_run_id if receipt else None,
            context="ds160:manual",
        ),
        confidence=1,
        page=receipt.page if receipt else None,
        verbatim=receipt.verbatim if receipt else None,
        resolves_claim_ids=(claim.id for claim in receipts),
    )


def _matching_ds160_receipts(
    *,
    current_claims: tuple[CaseClaim, ...],
    all_claims: tuple[CaseClaim, ...],
    field_key: str,
    value: str,
    currency: str | None,
) -> tuple[CaseClaim, ...]:
    candidate = CaseClaim.new(
        field_key=field_key,
        value=value,
        currency=currency,
        source=ClaimSource(kind=SourceKind.DS160_MANUAL, context="ds160:manual"),
        confidence=1,
    )
    claims_by_id = {claim.id: claim for claim in all_claims}
    receipts: list[CaseClaim] = []
    for claim in active_claims(
        claim
        for claim in current_claims
        if claim.field_key == field_key and claim.source.kind in _DS160_SOURCE_KINDS
    ):
        linked = (
            claim,
            *(
                claims_by_id[claim_id]
                for claim_id in claim.resolves_claim_ids
                if claim_id in claims_by_id
            ),
        )
        receipts.extend(
            receipt
            for receipt in linked
            if receipt.source.kind is SourceKind.DS160_EXTRACTED
            and receipt.field_key == field_key
            and receipt.normalized_value == candidate.normalized_value
        )
    return tuple(dict.fromkeys(receipts))
