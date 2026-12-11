from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Protocol

from backend.app.planner.prompt import assemble_officer_prompt
from backend.app.planner.schemas import PlannerRequest, PlannerResult
from backend.app.planner.security_stub import with_security_screening_stub


@dataclass(frozen=True, slots=True)
class PlannerPersistenceRecord:
    plan_id: str
    org_id: str
    user_id: str
    reserved_session_id: str | None
    case_file_id: str
    case_file_version: int
    persona_id: str
    persona_version: int
    session_kind: str
    schema_version: int
    time_budget_sec: int
    source: str
    provider_failure: str | None
    input_sha256: str
    plan_sha256: str
    plan_json: dict[str, Any]
    selected_question_refs: tuple[dict[str, Any], ...]
    selected_claim_refs: tuple[str, ...]
    planner_model_role: str | None
    planner_model_version: int | None
    planner_model_snapshot: dict[str, Any]
    planner_prompt_key: str | None
    planner_prompt_version: int | None
    planner_prompt_snapshot: dict[str, Any]
    officer_prompt: str
    invocation: PlannerInvocationRecord | None


@dataclass(frozen=True, slots=True)
class PlannerInvocationOutcome:
    status: str
    input_sha256: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    output_sha256: str | None = None
    error_code: str | None = None
    error_detail: str | None = None


@dataclass(frozen=True, slots=True)
class PlannerInvocationRecord:
    role: str
    operation: str
    provider: str
    model_id: str
    model_registry_version: int | None
    params_json: dict[str, Any]
    prompt_key: str | None
    prompt_version: int | None
    prompt_snapshot_sha256: str | None
    input_sha256: str
    output_sha256: str | None
    input_tokens: int
    output_tokens: int
    cost_microusd: int
    latency_ms: int
    status: str
    error_code: str | None
    error_detail: str | None


class PlanRepository(Protocol):
    async def save_plan(self, record: PlannerPersistenceRecord) -> None: ...


def build_persistence_record(
    request: PlannerRequest,
    result: PlannerResult,
    *,
    invocation_outcome: PlannerInvocationOutcome | None = None,
) -> PlannerPersistenceRecord:
    if not request.org_id.strip() or not request.user_id.strip():
        raise ValueError("planner persistence requires org_id and user_id")
    if not request.reserved_session_id or not request.reserved_session_id.strip():
        raise ValueError("planner persistence requires a reserved session ID")
    plan_json = result.plan.model_dump(mode="json")
    versions_by_id = {
        str(entry["id"]): int(entry["version"])
        for entry in with_security_screening_stub(request.question_bank)
        if "id" in entry and "version" in entry
    }
    question_bank_refs = tuple(
        {"id": entry_id, "version": version} for entry_id, version in versions_by_id.items()
    )
    selected_question_refs = tuple(
        {"id": entry_id, "version": versions_by_id[entry_id]}
        for entry_id in result.plan.selected_bank_entry_ids
    )
    input_payload = {
        "case_file_id": request.case_file_id,
        "case_file_version": request.case_file_version,
        "visa_type": request.visa_type,
        "persona_id": request.persona_id,
        "persona_version": request.persona_version,
        "persona_prompt_fragment": request.persona_prompt_fragment,
        "patience_sec": request.patience_sec,
        "interruption_style": request.interruption_style,
        "time_budget_sec": request.time_budget_sec,
        "session_kind": request.session_kind,
        "case_data": request.case_data,
        "conflicts": request.conflicts,
        "exposed_conflict_fingerprints": tuple(sorted(set(request.exposed_conflict_fingerprints))),
        "session_history": request.session_history,
        "question_bank_refs": question_bank_refs,
        "selected_claim_refs": request.claim_ids,
        "planner_model_snapshot": request.planner_model_snapshot,
        "planner_prompt_snapshot": request.planner_prompt_snapshot,
    }
    input_sha256 = _sha256(input_payload)
    invocation = (
        _build_invocation_record(request, invocation_outcome)
        if invocation_outcome is not None
        else None
    )
    return PlannerPersistenceRecord(
        plan_id=result.plan.plan_id,
        org_id=request.org_id,
        user_id=request.user_id,
        reserved_session_id=request.reserved_session_id,
        case_file_id=request.case_file_id,
        case_file_version=request.case_file_version,
        persona_id=request.persona_id,
        persona_version=request.persona_version,
        session_kind=request.session_kind,
        schema_version=result.plan.schema_version,
        time_budget_sec=result.plan.time_budget_sec,
        source=result.source,
        provider_failure=result.provider_failure,
        input_sha256=input_sha256,
        plan_sha256=_sha256(plan_json),
        plan_json=plan_json,
        selected_question_refs=selected_question_refs,
        selected_claim_refs=tuple(str(value) for value in request.claim_ids),
        planner_model_role=request.planner_model_role,
        planner_model_version=request.planner_model_version,
        planner_model_snapshot=dict(request.planner_model_snapshot),
        planner_prompt_key=request.planner_prompt_key,
        planner_prompt_version=request.planner_prompt_version,
        planner_prompt_snapshot=dict(request.planner_prompt_snapshot),
        officer_prompt=assemble_officer_prompt(
            result.plan,
            request.persona_prompt_fragment,
        ),
        invocation=invocation,
    )


def _build_invocation_record(
    request: PlannerRequest,
    outcome: PlannerInvocationOutcome,
) -> PlannerInvocationRecord:
    model_snapshot = dict(request.planner_model_snapshot)
    prompt_snapshot = dict(request.planner_prompt_snapshot)
    pricing = model_snapshot.get("pricing")
    pricing_map = dict(pricing) if isinstance(pricing, dict) else {}
    model_params = model_snapshot.get("params")
    params_json = {
        "model_params": dict(model_params) if isinstance(model_params, dict) else {},
        "pricing": pricing_map,
        "reserved_session_id": request.reserved_session_id,
        "server_canonical_fields": [
            "traps",
            "closing_behavior",
            "exclusions",
            "persona_strategy",
            "matched_corpus_heuristics",
        ],
        "session_kind": request.session_kind,
    }
    invalid_pricing_keys = _invalid_pricing_keys(pricing_map)
    if invalid_pricing_keys:
        params_json["pricing_diagnostics"] = {
            "cost_defaulted": True,
            "invalid_keys": invalid_pricing_keys,
        }
    prompt_sha256 = prompt_snapshot.get("content_sha256")
    if not isinstance(prompt_sha256, str) or len(prompt_sha256) != 64:
        prompt_sha256 = _sha256(prompt_snapshot) if prompt_snapshot else None
    return PlannerInvocationRecord(
        role=request.planner_model_role or "planner",
        operation="generate_plan",
        provider=str(model_snapshot.get("provider") or "unknown"),
        model_id=str(model_snapshot.get("model_id") or "unknown"),
        model_registry_version=request.planner_model_version,
        params_json=params_json,
        prompt_key=request.planner_prompt_key,
        prompt_version=request.planner_prompt_version,
        prompt_snapshot_sha256=prompt_sha256,
        input_sha256=outcome.input_sha256,
        output_sha256=outcome.output_sha256,
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        cost_microusd=compute_token_cost_microusd(
            pricing_map,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
        ),
        latency_ms=outcome.latency_ms,
        status=outcome.status,
        error_code=outcome.error_code,
        error_detail=outcome.error_detail,
    )


def compute_token_cost_microusd(
    pricing: dict[str, Any],
    *,
    input_tokens: int,
    output_tokens: int,
) -> int:
    """Compute micro-USD from registry rates expressed in USD per million tokens."""

    input_rate = _rate(pricing, "input")
    output_rate = _rate(pricing, "output")
    total = Decimal(input_tokens) * input_rate + Decimal(output_tokens) * output_rate
    return max(0, int(total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _rate(pricing: dict[str, Any], direction: str) -> Decimal:
    for key in (
        f"{direction}_usd_per_million_tokens",
        f"{direction}_usd_per_1m_tokens",
        f"{direction}_per_million_usd",
    ):
        value = pricing.get(key)
        if value is not None:
            try:
                rate = Decimal(str(value))
            except (InvalidOperation, TypeError, ValueError):
                return Decimal("0")
            if not rate.is_finite():
                return Decimal("0")
            return max(Decimal("0"), rate)
    return Decimal("0")


def _invalid_pricing_keys(pricing: dict[str, Any]) -> list[str]:
    invalid: list[str] = []
    for key, value in pricing.items():
        if "per_million" not in key and "per_1m" not in key:
            continue
        try:
            rate = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            invalid.append(key)
            continue
        if not rate.is_finite():
            invalid.append(key)
    return sorted(invalid)


def stable_sha256(value: Any) -> str:
    rendered = json.dumps(
        value,
        default=_json_default,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(rendered).hexdigest()


_sha256 = stable_sha256


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(value)
    return str(value)
