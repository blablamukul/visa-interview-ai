from __future__ import annotations

import hashlib
import json
import re
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from backend.app.case_intake.claims import (
    CaseConflict,
    conflict_exposure_claim_ids,
    conflict_exposure_fingerprint,
)
from backend.app.planner.context import (
    build_case_context,
    case_context_value,
    derive_archetypes,
    distinct_trap_claim_values,
    eligible_questions,
    trap_claim_values,
)
from backend.app.planner.diversity import questions_are_near_duplicates
from backend.app.planner.grounding import match_corpus_heuristics
from backend.app.planner.persistence import (
    PlannerInvocationOutcome,
    PlanRepository,
    build_persistence_record,
    stable_sha256,
)
from backend.app.planner.persona import persona_strategy_for
from backend.app.planner.schemas import (
    ConsistencyTrap,
    FollowUpBranch,
    InterruptionPolicy,
    InterviewPlan,
    PersonaStrategy,
    PlannerProvider,
    PlannerProviderInvocationError,
    PlannerProviderRequest,
    PlannerProviderResult,
    PlannerRequest,
    PlannerResult,
    ProbeArea,
    TrapArmingEvidence,
    TrapClaimValue,
)
from backend.app.planner.security_stub import (
    REQUIRED_SECURITY_KINDS,
    is_security_entry,
    security_kind,
    security_kind_from_text,
    security_question_kind,
    with_security_screening_stub,
)

_CATEGORY_ORDER = (
    "finances",
    "sponsor",
    "university_choice",
    "academics",
    "study_plans",
    "post_study_intent",
    "ties",
    "prior_refusal",
    "work",
)
_CATEGORY_WANTS = {
    "study_plans": ("specific study purpose", "program content"),
    "university_choice": ("university-specific reason", "comparison with alternatives"),
    "academics": ("exact academic facts", "credible explanation of weaknesses"),
    "finances": ("exact first-year cost", "exact loan and available funds"),
    "sponsor": ("sponsor relationship", "occupation and annual income"),
    "post_study_intent": ("specific India return plan", "target role or employer"),
    "ties": ("concrete ties in India", "family and career obligations"),
    "prior_refusal": ("what materially changed", "consistent refusal history"),
    "work": ("exact role and dates", "connection to proposed study"),
}
_RISK_RATIONALES = {
    "study_plans": "Study purpose must be specific and coherent with the admitted program.",
    "university_choice": (
        "The university choice needs case-specific reasons rather than ranking claims."
    ),
    "academics": "The academic record contains facts the applicant must explain precisely.",
    "finances": "Funding numbers and their documentary sources must remain exact and consistent.",
    "sponsor": "The sponsor relationship and capacity need a concise, credible explanation.",
    "post_study_intent": "The return plan must name a concrete role and India-based path.",
    "ties": "The officer needs concrete evidence of continuing ties outside the United States.",
    "prior_refusal": "A previous refusal requires a clear account of what materially changed.",
    "work": "Work dates and duties must connect cleanly to the proposed program.",
}
_SECURITY_FOLLOW_UP_DEFAULTS = {
    "past_harm_or_persecution": (
        "Please answer yes or no: have you experienced harm, mistreatment, persecution, "
        "or threats in your home country?"
    ),
    "return_harm_or_persecution": (
        "Please answer yes or no: do you fear harm, mistreatment, or persecution if you "
        "return to your home country?"
    ),
}

_ERROR_DETAIL_LIMIT = 2000
_REDACTED = "[REDACTED]"
_SECRET_NAME = r"""
    (?:
        authorization
        | proxy[-_\s]?authorization
        | (?:google|gemini|azure|openai|anthropic)[-_\s]?api[-_\s]?key
        | api[-_\s]?key
        | apikey
        | x[-_]?(?:api[-_]?key|goog[-_]?api[-_]?key)
        | account[-_\s]?key
        | secret[-_\s]?access[-_\s]?key
        | aws[-_\s]?secret[-_\s]?access[-_\s]?key
        | access[-_\s]?token
        | refresh[-_\s]?token
        | id[-_\s]?token
        | auth[-_\s]?token
        | session[-_\s]?token
        | security[-_\s]?token
        | aws[-_\s]?session[-_\s]?token
        | token
        | client[-_\s]?secret
        | private[-_\s]?key(?:[-_\s]?id)?
        | password
        | passwd
        | pwd
        | secret
        | credentials?
        | signatures?
        | sig
        | sas[-_\s]?token
        | shared[-_\s]?access[-_\s]?signature
        | connection[-_\s]?string
        | cookies?
        | set[-_\s]?cookie
    )
"""
_SECRET_ASSIGNMENT_RE = re.compile(
    rf"""
    (?P<prefix>
        (?P<key_quote>["']?)
        (?<![A-Za-z0-9_-])
        {_SECRET_NAME}
        (?![A-Za-z0-9_-])
        (?P=key_quote)
        \s*[:=]\s*
    )
    (?P<value>
        "(?:\\.|[^"\\])*"
        | '(?:\\.|[^'\\])*'
        | (?:bearer|basic)\s+[^\s,;&}}\]]+
        | [^\s,;&}}\]]+
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
_QUERY_KEY_RE = re.compile(r"(?P<prefix>[?&]key=)[^&#\s]+", re.IGNORECASE)
_AUTH_SCHEME_RE = re.compile(
    r"(?P<prefix>\b(?:bearer|basic)\s+)[^\s,;'\"}\]]+",
    re.IGNORECASE,
)
_URL_USERINFO_RE = re.compile(
    r"(?P<scheme>\b[a-z][a-z0-9+.-]*://)[^/\s@]+@",
    re.IGNORECASE,
)
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----.*?"
    r"-----END(?: [A-Z0-9]+)* PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}"
    r"\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?![A-Za-z0-9_-])"
)
_KNOWN_CREDENTIAL_RE = re.compile(
    r"""
    (?<![A-Za-z0-9_-])
    (?:
        AIza[0-9A-Za-z_-]{20,}
        | sk-(?:proj-)?[0-9A-Za-z_-]{16,}
        | ya29\.[0-9A-Za-z._-]{16,}
        | (?:AKIA|ASIA)[0-9A-Z]{16}
        | gh[pousr]_[0-9A-Za-z]{20,}
        | xox[baprs]-[0-9A-Za-z-]{10,}
    )
    (?![A-Za-z0-9_-])
    """,
    re.IGNORECASE | re.VERBOSE,
)


class InterviewPlanner:
    def __init__(
        self,
        provider: PlannerProvider | None = None,
        repository: PlanRepository | None = None,
    ) -> None:
        self._provider = provider
        self._repository = repository

    async def plan(self, request: PlannerRequest) -> PlannerResult:
        context = build_case_context(request.case_data, request.conflicts)
        archetypes = derive_archetypes(request.case_data, request.conflicts)
        context["archetype_list"] = list(archetypes)
        context["archetypes"] = {archetype: True for archetype in archetypes}
        matched_heuristics = match_corpus_heuristics(
            request.corpus_heuristics,
            case_context=context,
        )
        matched = eligible_questions(
            with_security_screening_stub(request.question_bank),
            case_context=context,
            archetypes=archetypes,
            visa_type=request.visa_type,
        )
        prior_questions = _prior_questions(request)
        matched = _exclude_prior_questions(matched, prior_questions=prior_questions)
        fallback = _build_rule_plan(
            request,
            context=context,
            archetypes=archetypes,
            matched=matched,
            matched_heuristics=matched_heuristics,
        )
        if self._provider is None:
            result = PlannerResult(plan=fallback, source="rule_fallback")
            invocation_outcome = None
        else:
            provider_matched = _provider_candidates(
                matched,
                archetypes=archetypes,
                strategy=fallback.persona_strategy,
                request=request,
                required_ids=fallback.selected_bank_entry_ids,
            )
            provider_request = PlannerProviderRequest(
                schema=_provider_plan_schema(),
                plan_id=fallback.plan_id,
                case_file_id=request.case_file_id,
                case_file_version=request.case_file_version,
                visa_type=request.visa_type,
                time_budget_sec=request.time_budget_sec,
                case_context=context,
                archetypes=archetypes,
                matched_questions=provider_matched,
                matched_corpus_heuristics=matched_heuristics,
                persona_id=request.persona_id,
                persona_prompt_fragment=request.persona_prompt_fragment,
                persona_strategy=fallback.persona_strategy,
                patience_sec=request.patience_sec,
                interruption_style=request.interruption_style,
                session_history=tuple(request.session_history),
            )
            provider_input_sha256 = stable_sha256(provider_request)
            started = time.monotonic()
            input_tokens = 0
            output_tokens = 0
            output_sha256: str | None = None
            max_attempts = min(2, max(1, int(getattr(self._provider, "max_attempts", 1))))
            for attempt in range(max_attempts):
                response_received = False
                attempt_input_tokens = 0
                attempt_output_tokens = 0
                try:
                    provider_result = await self._provider.generate_plan(provider_request)
                    response_received = True
                    if isinstance(provider_result, PlannerProviderResult):
                        candidate = provider_result.output
                        attempt_input_tokens = provider_result.input_tokens
                        attempt_output_tokens = provider_result.output_tokens
                    else:
                        candidate = provider_result
                    output_sha256 = stable_sha256(candidate)
                    if isinstance(candidate, str):
                        candidate = json.loads(candidate)
                    if not isinstance(candidate, Mapping):
                        raise TypeError("planner provider must return one JSON object")
                    plan = InterviewPlan.model_validate(
                        _canonicalize_provider_plan(
                            candidate,
                            fallback=fallback,
                            matched=provider_matched,
                        )
                    )
                    _validate_provider_plan(
                        plan,
                        request=request,
                        matched=provider_matched,
                        expected_plan_id=fallback.plan_id,
                        expected_traps=fallback.traps,
                        expected_heuristics=matched_heuristics,
                    )
                except Exception as exc:
                    cause = exc
                    if isinstance(exc, PlannerProviderInvocationError):
                        cause = exc.cause
                        response_received = True
                        attempt_input_tokens = exc.input_tokens
                        attempt_output_tokens = exc.output_tokens
                        output_sha256 = exc.output_sha256
                    input_tokens += attempt_input_tokens
                    output_tokens += attempt_output_tokens
                    if attempt + 1 < max_attempts:
                        continue
                    result = PlannerResult(
                        plan=fallback,
                        source="rule_fallback",
                        provider_failure=type(cause).__name__,
                    )
                    invocation_outcome = PlannerInvocationOutcome(
                        status="validation_failed" if response_received else "failed",
                        input_sha256=provider_input_sha256,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                        output_sha256=output_sha256,
                        error_code=type(cause).__name__,
                        error_detail=_safe_error_detail(cause),
                    )
                    break
                else:
                    input_tokens += attempt_input_tokens
                    output_tokens += attempt_output_tokens
                    result = PlannerResult(plan=plan, source="provider")
                    invocation_outcome = PlannerInvocationOutcome(
                        status="succeeded",
                        input_sha256=provider_input_sha256,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        latency_ms=max(0, int((time.monotonic() - started) * 1000)),
                        output_sha256=output_sha256,
                    )
                    break
        if self._repository is not None:
            await self._repository.save_plan(
                build_persistence_record(
                    request,
                    result,
                    invocation_outcome=invocation_outcome,
                )
            )
        return result


def _safe_error_detail(exc: Exception) -> str:
    try:
        detail = str(exc)
    except Exception:
        return "Error detail unavailable"

    detail = _PEM_PRIVATE_KEY_RE.sub(_REDACTED, detail)
    detail = _URL_USERINFO_RE.sub(
        lambda match: f"{match.group('scheme')}{_REDACTED}@",
        detail,
    )
    detail = _SECRET_ASSIGNMENT_RE.sub(_redact_secret_assignment, detail)
    detail = _QUERY_KEY_RE.sub(
        lambda match: f"{match.group('prefix')}{_REDACTED}",
        detail,
    )
    detail = _AUTH_SCHEME_RE.sub(
        lambda match: f"{match.group('prefix')}{_REDACTED}",
        detail,
    )
    detail = _JWT_RE.sub(_REDACTED, detail)
    detail = _KNOWN_CREDENTIAL_RE.sub(_REDACTED, detail)
    return " ".join(detail.split())[:_ERROR_DETAIL_LIMIT]


def _canonicalize_provider_plan(
    candidate: Mapping[str, Any],
    *,
    fallback: InterviewPlan,
    matched: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compose provider-owned fields with server-owned traps and summaries."""

    normalized = dict(candidate)
    if "traps" in normalized:
        raise ValueError("provider returned the server-owned traps field")
    normalized["traps"] = [trap.model_dump(mode="json") for trap in fallback.traps]
    if "closing_behavior" in normalized:
        raise ValueError("provider returned the server-owned closing behavior")
    normalized["closing_behavior"] = fallback.closing_behavior
    if "exclusions" in normalized:
        raise ValueError("provider returned the server-owned exclusions field")
    normalized["exclusions"] = list(fallback.exclusions)
    if "persona_strategy" in normalized:
        raise ValueError("provider returned the server-owned persona strategy")
    normalized["persona_strategy"] = fallback.persona_strategy.model_dump(mode="json")
    if "matched_corpus_heuristics" in normalized:
        raise ValueError("provider returned the server-owned corpus heuristics")
    normalized["matched_corpus_heuristics"] = [
        item.model_dump(mode="json") for item in fallback.matched_corpus_heuristics
    ]
    raw_areas = normalized.get("probe_areas")
    if not isinstance(raw_areas, Sequence) or isinstance(raw_areas, (str, bytes)):
        return normalized
    matched_by_id = {str(entry.get("id") or ""): entry for entry in matched}
    fallback_by_area = {area.area: area for area in fallback.probe_areas}
    normalized_areas: list[Any] = []
    for raw_area in raw_areas:
        if not isinstance(raw_area, Mapping):
            normalized_areas.append(raw_area)
            continue
        area = dict(raw_area)
        raw_branches = area.get("follow_up_branches")
        if isinstance(raw_branches, Sequence) and not isinstance(
            raw_branches,
            (str, bytes),
        ):
            branches: list[Any] = []
            for index, raw_branch in enumerate(raw_branches):
                if not isinstance(raw_branch, Mapping):
                    branches.append(raw_branch)
                    continue
                branch = dict(raw_branch)
                condition_id = _normalize_provider_condition_id(
                    branch.get("condition_id"),
                    index=index,
                )
                branch["condition_id"] = condition_id
                branch["answer_signals"] = list(
                    _normalize_provider_signals(
                        branch.get("answer_signals"),
                        fallback=_answer_signals(condition_id),
                    )
                )
                branch["exclude_signals"] = list(
                    _normalize_provider_signals(branch.get("exclude_signals"))
                )
                branches.append(branch)
            area["follow_up_branches"] = branches
        if area.get("area") != "security_harm":
            area["follow_up_branches"] = _repair_provider_follow_up_branches(
                area,
                matched_by_id=matched_by_id,
                fallback_area=fallback_by_area.get(str(area.get("area") or "")),
                target=fallback.persona_strategy.follow_up_target,
            )
        normalized_areas.append(area)
    normalized["probe_areas"] = normalized_areas
    raw_areas = normalized_areas
    security_areas = [
        (index, area)
        for index, area in enumerate(raw_areas)
        if isinstance(area, Mapping) and area.get("area") == "security_harm"
    ]
    fallback_security = next(
        (area for area in fallback.probe_areas if area.area == "security_harm"),
        None,
    )
    if len(security_areas) == 1 and fallback_security is not None:
        security_index, _ = security_areas[0]
        normalized_areas = list(raw_areas)
        normalized_areas[security_index] = fallback_security.model_dump(mode="json")
        normalized["probe_areas"] = normalized_areas
        raw_areas = normalized_areas

    selected: list[str] = []
    seen: set[str] = set()
    for area in raw_areas:
        if not isinstance(area, Mapping):
            return normalized
        raw_ids = area.get("bank_entry_ids")
        if not isinstance(raw_ids, Sequence) or isinstance(raw_ids, (str, bytes)):
            return normalized
        for entry_id in raw_ids:
            if not isinstance(entry_id, str):
                return normalized
            if entry_id not in seen:
                seen.add(entry_id)
                selected.append(entry_id)

    if selected:
        normalized["selected_bank_entry_ids"] = selected
    return normalized


def _normalize_provider_condition_id(value: Any, *, index: int) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")
    if not normalized:
        return f"follow_up_{index + 1}"
    if not normalized[0].isalpha():
        return f"follow_up_{normalized}"
    return normalized


def _normalize_provider_signals(
    value: Any,
    *,
    fallback: Sequence[str] = (),
) -> tuple[str, ...]:
    raw_values = (
        value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else ()
    )
    normalized = tuple(
        dict.fromkeys(str(item).strip().casefold() for item in raw_values if str(item).strip())
    )
    return normalized or tuple(fallback)


def _repair_provider_follow_up_branches(
    area: Mapping[str, Any],
    *,
    matched_by_id: Mapping[str, Mapping[str, Any]],
    fallback_area: ProbeArea | None,
    target: int,
) -> list[dict[str, Any]]:
    raw_branches = area.get("follow_up_branches")
    branches = [
        dict(branch)
        for branch in (
            raw_branches
            if isinstance(raw_branches, Sequence) and not isinstance(raw_branches, (str, bytes))
            else ()
        )
        if isinstance(branch, Mapping)
    ]
    questions = {
        " ".join(str(branch.get("question") or "").casefold().split())
        for branch in branches
        if str(branch.get("question") or "").strip()
    }

    raw_ids = area.get("bank_entry_ids")
    entry_ids = (
        tuple(str(value) for value in raw_ids if isinstance(value, str))
        if isinstance(raw_ids, Sequence) and not isinstance(raw_ids, (str, bytes))
        else ()
    )
    for entry_id in entry_ids:
        entry = matched_by_id.get(entry_id)
        if entry is None:
            continue
        raw_follow_ups = entry.get("rendered_follow_ups", ())
        if not isinstance(raw_follow_ups, Sequence) or isinstance(
            raw_follow_ups,
            (str, bytes),
        ):
            continue
        for item in raw_follow_ups:
            if not isinstance(item, Mapping):
                continue
            question = " ".join(str(item.get("question") or "").split())
            normalized_question = question.casefold()
            if not question or normalized_question in questions:
                continue
            condition = str(item.get("when") or "answer_needs_detail")
            branches.append(
                {
                    "condition_id": _normalize_provider_condition_id(
                        condition,
                        index=len(branches),
                    ),
                    "question": question,
                    "answer_signals": list(_answer_signals(condition)),
                    "exclude_signals": [],
                    "source": (
                        "corpus_observed" if _entry_is_corpus_grounded(entry) else "question_bank"
                    ),
                }
            )
            questions.add(normalized_question)
            if len(branches) >= target:
                return branches[:target]

    if fallback_area is not None:
        for branch in fallback_area.follow_up_branches:
            normalized_question = " ".join(branch.question.casefold().split())
            if normalized_question in questions:
                continue
            branches.append(branch.model_dump(mode="json"))
            questions.add(normalized_question)
            if len(branches) >= target:
                return branches[:target]

    wants = area.get("wants")
    want_values = (
        tuple(str(value).strip() for value in wants if str(value).strip())
        if isinstance(wants, Sequence) and not isinstance(wants, (str, bytes))
        else ()
    )
    while len(branches) < target:
        want = want_values[len(branches) % len(want_values)] if want_values else "that answer"
        question = f"What exact detail supports your answer about {want.rstrip('.')}?"
        normalized_question = question.casefold()
        if normalized_question in questions:
            question = f"What specific evidence supports your answer about {want.rstrip('.')}?"
            normalized_question = question.casefold()
        branches.append(
            {
                "condition_id": f"answer_needs_detail_{len(branches) + 1}",
                "question": question,
                "answer_signals": [f"answer lacks {want.casefold()}"],
                "exclude_signals": [],
                "source": "planner",
            }
        )
        questions.add(normalized_question)
    return branches[:target]


def _provider_plan_schema() -> dict[str, Any]:
    """Expose only provider-owned fields at the structured-output boundary."""

    schema = InterviewPlan.model_json_schema()
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise TypeError("interview plan schema is missing object properties")
    for server_owned in (
        "traps",
        "closing_behavior",
        "exclusions",
        "persona_strategy",
        "matched_corpus_heuristics",
    ):
        if properties.pop(server_owned, None) is None:
            raise TypeError(f"interview plan schema is missing the {server_owned} property")
    required = schema.get("required")
    if required is None:
        required = []
        schema["required"] = required
    if not isinstance(required, list):
        raise TypeError("interview plan schema has invalid required fields")
    for server_owned in (
        "traps",
        "closing_behavior",
        "exclusions",
        "persona_strategy",
        "matched_corpus_heuristics",
    ):
        if server_owned in required:
            required.remove(server_owned)
    schema["title"] = "PlannerProviderOutput"
    schema["description"] = (
        "Provider-owned interview coverage fields. The server composes traps, closing behavior, "
        "prior-question exclusions, persona strategy, and matched corpus heuristics."
    )
    return schema


def _redact_secret_assignment(match: re.Match[str]) -> str:
    value = match.group("value")
    if len(value) >= 2 and value[0] in {'"', "'"} and value[-1] == value[0]:
        redacted_value = f"{value[0]}{_REDACTED}{value[-1]}"
    else:
        redacted_value = _REDACTED
    return f"{match.group('prefix')}{redacted_value}"


def _validate_provider_plan(
    plan: InterviewPlan,
    *,
    request: PlannerRequest,
    matched: Sequence[Mapping[str, Any]],
    expected_plan_id: str,
    expected_traps: Sequence[ConsistencyTrap],
    expected_heuristics: Sequence[Any],
) -> None:
    expected_identity = (
        request.case_file_id,
        request.case_file_version,
        request.visa_type,
        request.persona_id,
    )
    observed_identity = (
        plan.case_file_id,
        plan.case_file_version,
        plan.visa_type,
        plan.persona_id,
    )
    if observed_identity != expected_identity:
        raise ValueError("provider plan identity does not match the requested case and persona")
    if plan.plan_id != expected_plan_id:
        raise ValueError("provider plan identity does not match the reserved session")
    if plan.time_budget_sec != request.time_budget_sec:
        raise ValueError("provider plan changed the server-owned time budget")
    expected_policy = (request.patience_sec, request.interruption_style)
    observed_policy = (plan.interruption_policy.patience_sec, plan.interruption_policy.style)
    if observed_policy != expected_policy:
        raise ValueError("provider plan changed the server-owned interruption policy")
    if plan.traps != tuple(expected_traps):
        raise ValueError("provider plan changed the server-canonical consistency traps")
    expected_exclusions = _prior_questions(request)
    if plan.exclusions != expected_exclusions:
        raise ValueError("provider plan changed the server-canonical prior-question exclusions")
    if plan.persona_strategy != persona_strategy_for(request.persona_id):
        raise ValueError("provider plan changed the server-canonical persona strategy")
    if plan.matched_corpus_heuristics != tuple(expected_heuristics):
        raise ValueError("provider plan changed the server-canonical corpus heuristics")
    repeated = [
        question
        for question in _unconditional_plan_questions(plan)
        if any(questions_are_near_duplicates(question, prior) for prior in expected_exclusions)
    ]
    if repeated:
        raise ValueError("provider plan repeated a prior-session question")
    eligible_ids = {str(entry["id"]) for entry in matched}
    if not set(plan.selected_bank_entry_ids) <= eligible_ids:
        raise ValueError("provider plan selected an ineligible question-bank entry")
    security_areas = [area for area in plan.probe_areas if area.area == "security_harm"]
    if len(security_areas) != 1:
        raise ValueError("provider plan must contain exactly one security_harm area")
    security_area = security_areas[0]
    if len(security_area.questions) != 2 or len(security_area.bank_entry_ids) != 2:
        raise ValueError("security_harm must contain exactly two grounded questions")
    matched_by_id = {str(entry["id"]): entry for entry in matched}
    observed_security_kinds: list[str | None] = []
    for question, entry_id in zip(
        security_area.questions,
        security_area.bank_entry_ids,
        strict=True,
    ):
        entry = matched_by_id.get(entry_id)
        entry_kind = security_question_kind(entry) if entry is not None else None
        question_kind = security_kind_from_text(question)
        if entry_kind != question_kind:
            raise ValueError("security_harm question text does not match its grounded kind")
        observed_security_kinds.append(question_kind)
    if set(observed_security_kinds) != set(REQUIRED_SECURITY_KINDS):
        raise ValueError("security_harm must cover both required screening kinds")
    observed_follow_up_kinds = {
        security_kind_from_text(branch.question) for branch in security_area.follow_up_branches
    }
    if observed_follow_up_kinds != set(REQUIRED_SECURITY_KINDS):
        raise ValueError("security_harm follow-ups must cover both required screening kinds")
    for area in plan.probe_areas:
        minimum_follow_ups = (
            2 if area.area == "security_harm" else plan.persona_strategy.follow_up_target
        )
        if len(area.follow_up_branches) < minimum_follow_ups:
            raise ValueError("provider plan did not honor the persona follow-up appetite")


def _unconditional_plan_questions(plan: InterviewPlan) -> tuple[str, ...]:
    """Return questions scheduled regardless of an applicant's answer.

    Follow-up branches and traps are contingent. Some of those fields are repaired or
    replaced with server-owned content after the provider response, so attributing a
    prior-session match in them to the provider makes a valid provider plan impossible
    once the canonical security follow-ups have appeared in history. Runtime acceptance
    still rejects any question that is actually repeated in the spoken interview.
    """

    questions = [plan.opening]
    questions.extend(question for area in plan.probe_areas for question in area.questions)
    return tuple(dict.fromkeys(question.strip() for question in questions if question.strip()))


def _build_rule_plan(
    request: PlannerRequest,
    *,
    context: Mapping[str, Any],
    archetypes: tuple[str, ...],
    matched: Sequence[Mapping[str, Any]],
    matched_heuristics: Sequence[Any],
) -> InterviewPlan:
    strategy = persona_strategy_for(request.persona_id)
    selected = _select_entries(
        matched,
        archetypes=archetypes,
        strategy=strategy,
        request=request,
    )
    security_entries = _security_entries(matched, request=request)
    probe_areas = (
        *tuple(
            _probe_area(
                category,
                entry,
                follow_up_target=strategy.follow_up_target,
            )
            for category, entry in selected
        ),
        _security_probe_area(security_entries),
    )
    selected_ids = (
        *(str(entry["id"]) for _, entry in selected),
        *(str(entry["id"]) for entry in security_entries),
    )
    traps = _build_traps(request, context=context)
    plan_id = _plan_id(request, archetypes=archetypes, selected_ids=selected_ids)
    current_questions = (
        *(question for area in probe_areas for question in area.questions),
        *(branch.question for area in probe_areas for branch in area.follow_up_branches),
        *(trap.setup for trap in traps),
        *(trap.probe for trap in traps),
    )
    return InterviewPlan(
        plan_id=plan_id,
        case_file_id=request.case_file_id,
        case_file_version=request.case_file_version,
        visa_type=request.visa_type,
        persona_id=request.persona_id,
        persona_strategy=strategy,
        time_budget_sec=request.time_budget_sec,
        opening=_opening_question(
            request,
            context=context,
            prior_questions=_prior_questions(request),
            matched=matched,
            selected_ids=selected_ids,
            current_questions=current_questions,
        ),
        probe_areas=probe_areas,
        traps=traps,
        interruption_policy=InterruptionPolicy(
            patience_sec=request.patience_sec,
            style=request.interruption_style,
        ),
        closing_behavior=(
            "End abruptly with exactly one in-character simulated verdict: either approve the "
            "visa or refuse it under section 214(b)."
        ),
        history_notes=_history_notes(request),
        exclusions=_prior_questions(request),
        matched_corpus_heuristics=tuple(matched_heuristics),
        archetypes=archetypes,
        selected_bank_entry_ids=selected_ids,
    )


def _select_entries(
    matched: Sequence[Mapping[str, Any]],
    *,
    archetypes: Sequence[str],
    strategy: PersonaStrategy,
    request: PlannerRequest,
) -> tuple[tuple[str, Mapping[str, Any]], ...]:
    by_category: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for entry in matched:
        by_category[str(entry["category"])].append(entry)
    active = set(archetypes)
    selected: list[tuple[str, Mapping[str, Any]]] = []
    category_order = sorted(
        (category for category in _CATEGORY_ORDER if by_category.get(category)),
        key=lambda category: (
            not any(
                "planted_financial_conflict" in entry.get("archetypes", ())
                for entry in by_category[category]
            ),
            -max(
                len((active - {"all_applicants"}).intersection(entry.get("archetypes", ())))
                for entry in by_category[category]
            ),
            -strategy.probe_weights.get(category, 1.0),
            _CATEGORY_ORDER.index(category),
        ),
    )
    for category in category_order:
        candidates = by_category.get(category, ())
        if not candidates:
            continue
        ranked = sorted(
            candidates,
            key=lambda entry: (
                "planted_financial_conflict" not in entry.get("archetypes", ()),
                -len((active - {"all_applicants"}).intersection(entry.get("archetypes", ()))),
                -int(entry.get("difficulty", 1)),
                str(entry.get("id")),
            ),
        )
        selected.append(
            (
                category,
                _select_persona_variant(ranked, request=request),
            )
        )
        if len(selected) == 5:
            break
    if len(selected) < 3:
        raise ValueError("Question bank did not produce three eligible risk probe areas")
    return tuple(selected)


def _provider_candidates(
    matched: Sequence[Mapping[str, Any]],
    *,
    archetypes: Sequence[str],
    strategy: PersonaStrategy,
    request: PlannerRequest,
    required_ids: Sequence[str],
) -> tuple[Mapping[str, Any], ...]:
    """Bound provider context while preserving each category's strongest options."""

    by_category: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for entry in matched:
        if is_security_entry(entry):
            continue
        by_category[str(entry["category"])].append(entry)
    active = set(archetypes)
    selected: list[Mapping[str, Any]] = []
    category_order = sorted(
        _CATEGORY_ORDER,
        key=lambda category: (
            -strategy.probe_weights.get(category, 1.0),
            _CATEGORY_ORDER.index(category),
        ),
    )
    for category in category_order:
        ranked = sorted(
            by_category.get(category, ()),
            key=lambda entry: (
                "planted_financial_conflict" not in entry.get("archetypes", ()),
                -len((active - {"all_applicants"}).intersection(entry.get("archetypes", ()))),
                not _entry_has_case_seam(entry),
                -int(entry.get("difficulty", 1)),
                str(entry.get("id")),
            ),
        )
        selected.extend(ranked[:3])
    by_id = {str(entry["id"]): entry for entry in matched}
    required = [by_id[entry_id] for entry_id in required_ids if entry_id in by_id]
    combined = [*required, *selected]
    unique: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for entry in combined:
        entry_id = str(entry["id"])
        if entry_id in seen:
            continue
        seen.add(entry_id)
        unique.append(entry)
    return tuple(unique[:18])


def _variation_rank(entry: Mapping[str, Any], *, request: PlannerRequest) -> str:
    material = ":".join(
        (
            request.case_file_id,
            request.persona_id,
            request.reserved_session_id or str(request.case_file_version),
            str(entry.get("id") or ""),
        )
    )
    return hashlib.sha256(material.encode()).hexdigest()


def _select_persona_variant(
    ranked: Sequence[Mapping[str, Any]],
    *,
    request: PlannerRequest,
) -> Mapping[str, Any]:
    if "planted_financial_conflict" in ranked[0].get("archetypes", ()):
        return ranked[0]
    grounded = [entry for entry in ranked if _entry_has_case_seam(entry)]
    selection_pool = (grounded or list(ranked))[:3]
    persona = request.persona_id.casefold()
    persona_offset = 0 if "strict" in persona else 2 if "warm" in persona else 1
    return selection_pool[persona_offset % len(selection_pool)]


def _entry_has_case_seam(entry: Mapping[str, Any]) -> bool:
    if "{{" in str(entry.get("question_text") or ""):
        return True
    return any(
        "{{" in str(branch.get("question") or "")
        for branch in entry.get("follow_up_chains", ())
        if isinstance(branch, Mapping)
    )


def _probe_area(
    category: str,
    entry: Mapping[str, Any],
    *,
    follow_up_target: int,
) -> ProbeArea:
    follow_ups = tuple(entry.get("rendered_follow_ups", ()))
    return ProbeArea(
        area=category,
        risk_rationale=_RISK_RATIONALES[category],
        questions=(str(entry["rendered_question"]),),
        follow_up_branches=tuple(
            FollowUpBranch(
                condition_id=str(item["when"]),
                question=str(item["question"]),
                answer_signals=_answer_signals(str(item["when"])),
                source=("corpus_observed" if _entry_is_corpus_grounded(entry) else "question_bank"),
            )
            for item in follow_ups[:follow_up_target]
        ),
        wants=_CATEGORY_WANTS[category],
        bank_entry_ids=(str(entry["id"]),),
    )


def _security_entries(
    matched: Sequence[Mapping[str, Any]],
    *,
    request: PlannerRequest,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    candidates = [entry for entry in matched if is_security_entry(entry)]
    selected: list[Mapping[str, Any]] = []
    for required_kind in REQUIRED_SECURITY_KINDS:
        ranked = sorted(
            (
                entry
                for entry in candidates
                if security_kind(entry) == required_kind
                and security_question_kind(entry) == required_kind
            ),
            key=lambda entry: (
                -_corpus_weight(entry),
                _security_variant_rank(entry),
                _variation_rank(entry, request=request),
            ),
        )
        if not ranked:
            raise ValueError(
                f"Question bank did not produce the {required_kind} security-screening kind"
            )
        selected.append(ranked[0])
    return selected[0], selected[1]


def _security_probe_area(
    entries: Sequence[Mapping[str, Any]],
) -> ProbeArea:
    if len(entries) != len(REQUIRED_SECURITY_KINDS):
        raise ValueError("security screening requires exactly one entry per required kind")
    branches = tuple(
        _security_follow_up_branch(entry, required_kind=required_kind)
        for required_kind, entry in zip(REQUIRED_SECURITY_KINDS, entries, strict=True)
    )
    return ProbeArea(
        area="security_harm",
        risk_rationale=(
            "Observed Indian-post interviews pair past-or-current harm screening with "
            "fear-of-harm-on-return screening."
        ),
        questions=tuple(str(entry["rendered_question"]) for entry in entries),
        follow_up_branches=branches,
        wants=(
            "a direct account of any past or current harm",
            "a direct account of feared harm if returned",
        ),
        bank_entry_ids=tuple(str(entry["id"]) for entry in entries),
    )


def _security_follow_up_branch(
    entry: Mapping[str, Any],
    *,
    required_kind: str,
) -> FollowUpBranch:
    raw_follow_ups = entry.get("rendered_follow_ups", ())
    if isinstance(raw_follow_ups, Sequence) and not isinstance(raw_follow_ups, (str, bytes)):
        for item in raw_follow_ups:
            if not isinstance(item, Mapping):
                continue
            question = str(item.get("question") or "").strip()
            if security_kind_from_text(question) != required_kind:
                continue
            condition = str(item.get("when") or "answer_is_not_a_clear_no")
            return FollowUpBranch(
                condition_id=f"{required_kind}_follow_up",
                question=question,
                answer_signals=_answer_signals(condition),
                source=("corpus_observed" if _entry_is_corpus_grounded(entry) else "planner"),
            )
    return FollowUpBranch(
        condition_id=f"{required_kind}_follow_up",
        question=_SECURITY_FOLLOW_UP_DEFAULTS[required_kind],
        answer_signals=("yes", "maybe", "not sure"),
        source="planner",
    )


def _corpus_weight(entry: Mapping[str, Any]) -> float:
    metadata = entry.get("corpus_metadata")
    if isinstance(metadata, Mapping):
        try:
            return float(metadata.get("weighted_frequency") or 0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _security_variant_rank(entry: Mapping[str, Any]) -> int:
    metadata = entry.get("corpus_metadata")
    if not isinstance(metadata, Mapping):
        return 0
    try:
        return int(metadata.get("variant_rank") or 0)
    except (TypeError, ValueError):
        return 0


def _prior_questions(request: PlannerRequest) -> tuple[str, ...]:
    values: list[str] = []
    seen: set[str] = set()
    for summary in request.session_history:
        for raw in summary.questions_asked:
            value = " ".join(raw.split()).strip()
            normalized = value.casefold()
            if not value or normalized in seen:
                continue
            seen.add(normalized)
            values.append(value)
    return tuple(values)


def _exclude_prior_questions(
    matched: Sequence[Mapping[str, Any]],
    *,
    prior_questions: Sequence[str],
) -> tuple[Mapping[str, Any], ...]:
    if not prior_questions:
        return tuple(matched)
    eligible: list[Mapping[str, Any]] = []
    for raw_entry in matched:
        entry = dict(raw_entry)
        rendered_question = str(entry.get("rendered_question") or "")
        if any(
            questions_are_near_duplicates(rendered_question, prior) for prior in prior_questions
        ):
            continue
        entry["rendered_follow_ups"] = [
            dict(branch)
            for branch in entry.get("rendered_follow_ups", ())
            if not any(
                questions_are_near_duplicates(str(branch.get("question") or ""), prior)
                for prior in prior_questions
            )
        ]
        eligible.append(entry)
    return tuple(eligible)


def _opening_question(
    request: PlannerRequest,
    *,
    context: Mapping[str, Any],
    prior_questions: Sequence[str],
    matched: Sequence[Mapping[str, Any]],
    selected_ids: Sequence[str],
    current_questions: Sequence[str],
) -> str:
    candidates = _opening_candidates(context)
    available = [
        candidate
        for candidate in candidates
        if not any(questions_are_near_duplicates(candidate, prior) for prior in prior_questions)
        and not any(
            questions_are_near_duplicates(candidate, current) for current in current_questions
        )
    ]
    if available:
        persona = request.persona_id.casefold()
        preferred_index = 0 if "strict" in persona else 2 if "warm" in persona else 1
        preferred = candidates[preferred_index]
        if preferred in available:
            return preferred
        return available[0]

    selected = set(selected_ids)
    for entry in matched:
        if str(entry.get("id") or "") in selected or is_security_entry(entry):
            continue
        question = " ".join(str(entry.get("rendered_question") or "").split())
        if not question:
            continue
        if any(questions_are_near_duplicates(question, prior) for prior in prior_questions):
            continue
        if any(questions_are_near_duplicates(question, current) for current in current_questions):
            continue
        return question
    raise ValueError("Prior-session exclusions exhausted all eligible planner openings")


def _opening_candidates(context: Mapping[str, Any]) -> tuple[str, ...]:
    university = str(
        case_context_value(context, "admission.university", "the university on your I-20")
    )
    program = str(case_context_value(context, "admission.program", "your admitted program"))
    program_start = str(
        case_context_value(context, "admission.program_start", "the start date on your I-20")
    )
    return (
        "Pass your passport. Why are you going to the United States?",
        "Passport, please. What is the purpose of your trip to the United States?",
        "Let me see your passport. Why do you need an F1 visa?",
        (f"Pass your passport and I-20. Confirm that {university} admitted you to {program}."),
        f"What will you study at {university}, and why is {program} the right next step?",
        f"Your program starts on {program_start}. What is your academic plan from that date?",
        (
            f"Give me a one-sentence timeline from your latest qualification to your first day "
            f"in {program} at {university}."
        ),
        (
            f"Before we discuss funding, explain how {program} at {university} fits your prior "
            "education."
        ),
        (
            f"State the school, degree, and India-based career outcome you expect after "
            f"completing {program}."
        ),
        (
            f"Which part of {program} at {university} matters most to the work you plan to do "
            "after graduation?"
        ),
        (
            "Place your passport and I-20 on the counter. Summarize your school, course, and "
            "intake in one answer."
        ),
    )


def _answer_signals(condition_id: str) -> tuple[str, ...]:
    signals_by_condition = {
        "answer_is_vague_or_incomplete": ("maybe", "somehow", "not sure", "things"),
        "vague_answer": ("maybe", "somehow", "not sure", "things"),
        "generic_answer": ("good", "better", "opportunity", "exposure"),
        "answer_warrants_observed_follow_up": ("specific detail from the applicant answer",),
    }
    return signals_by_condition.get(condition_id, (condition_id.replace("_", " "),))


def _entry_is_corpus_grounded(entry: Mapping[str, Any]) -> bool:
    metadata = entry.get("corpus_metadata")
    if isinstance(metadata, Mapping):
        return metadata.get("source") == "corpus_aggregate"
    source_notes = entry.get("source_notes")
    return isinstance(source_notes, str) and '"source":"corpus_aggregate"' in source_notes


def _build_traps(
    request: PlannerRequest,
    *,
    context: Mapping[str, Any],
) -> tuple[ConsistencyTrap, ...]:
    confidence_threshold = 0.9
    exposed_fingerprints = set(request.exposed_conflict_fingerprints)
    candidates: list[tuple[int, str, CaseConflict, str, tuple[TrapClaimValue, ...]]] = []
    for raw_conflict in request.conflicts:
        if not isinstance(raw_conflict, CaseConflict) or raw_conflict.status != "unresolved":
            continue
        claim_ids = conflict_exposure_claim_ids(raw_conflict)
        if len(claim_ids) < 2:
            continue
        fingerprint = conflict_exposure_fingerprint(
            field_key=raw_conflict.field_key,
            entity_key=raw_conflict.entity_key,
            claim_ids=claim_ids,
        )
        if fingerprint not in exposed_fingerprints:
            continue
        claims = trap_claim_values(raw_conflict)
        distinct_claims = distinct_trap_claim_values(claims)
        claim_confidences = tuple(
            claim.confidence for claim in claims if claim.confidence is not None
        )
        if (
            len(claims) != len(claim_ids)
            or len(distinct_claims) < 2
            or len(claim_confidences) != len(claims)
            or min(claim_confidences) < confidence_threshold
        ):
            continue
        priority = 0 if _is_ds160_conflict(raw_conflict, claims) else 1
        candidates.append((priority, raw_conflict.field_key, raw_conflict, fingerprint, claims))

    traps: list[ConsistencyTrap] = []
    for _, _, conflict, fingerprint, claims in sorted(
        candidates,
        key=lambda item: (item[0], item[1], item[2].entity_key or ""),
    )[:2]:
        distinct_claims = distinct_trap_claim_values(claims)
        first_claim, second_claim = distinct_claims[:2]
        field_label = _trap_field_label(conflict.field_key)
        wording = _fresh_trap_wording(
            request,
            field_key=conflict.field_key,
            field_label=field_label,
            first_claim=first_claim,
            second_claim=second_claim,
        )
        if wording is None:
            continue
        setup, probe = wording
        claim_ids = tuple(claim.claim_id for claim in claims if claim.claim_id is not None)
        claim_confidences = tuple(
            float(claim.confidence) for claim in claims if claim.confidence is not None
        )
        values = " and ".join(
            f'"{claim.display_value}" from {claim.receipt_label or claim.provenance}'
            for claim in distinct_claims
        )
        traps.append(
            ConsistencyTrap(
                id=_trap_id(conflict, claims),
                setup=setup,
                probe=probe,
                ground_truth=f"Unresolved case-file conflict: {values}.",
                checks=(
                    f"The answer must state one consistent {field_label} and explicitly "
                    "reconcile every quoted receipt."
                ),
                claim_values=claims,
                armed=True,
                arming_evidence=TrapArmingEvidence(
                    conflict_status="unresolved",
                    user_seen=True,
                    semantic_values_differ=True,
                    conflict_fingerprint=fingerprint,
                    minimum_claim_confidence=min(claim_confidences),
                    confidence_threshold=confidence_threshold,
                    claim_ids=claim_ids,
                ),
            )
        )
    return tuple(traps)


def _fresh_trap_wording(
    request: PlannerRequest,
    *,
    field_key: str,
    field_label: str,
    first_claim: TrapClaimValue,
    second_claim: TrapClaimValue,
) -> tuple[str, str] | None:
    first_receipt = first_claim.receipt_label or first_claim.provenance
    second_receipt = second_claim.receipt_label or second_claim.provenance
    if field_key == "finances.education_loan":
        setups = (
            "What is the exact sanctioned education-loan amount?",
            "State the loan figure your lender formally approved for these studies.",
            "How much financing did the bank sanction for your degree?",
            "Give me the approved bank-finance total for your education.",
        )
    else:
        setups = (
            f"State the exact {field_label} recorded in your application.",
            f"What is the correct {field_label} for this visa application?",
            f"Give me the precise {field_label} the officer should rely on.",
            f"Confirm your {field_label} exactly as filed.",
        )
    probes = (
        (
            f'{first_receipt} records "{first_claim.display_value}", while {second_receipt} '
            f'records "{second_claim.display_value}". Which {field_label} is correct, and why '
            "do these receipts differ?"
        ),
        (
            f'I have "{first_claim.display_value}" from {first_receipt} and '
            f'"{second_claim.display_value}" from {second_receipt}. Reconcile both receipts and '
            f"state the true {field_label}."
        ),
        (
            f'{first_receipt} says "{first_claim.display_value}"; {second_receipt} says '
            f'"{second_claim.display_value}". Explain that {field_label} discrepancy now.'
        ),
        (
            f"Two receipts conflict on {field_label}: {first_receipt} has "
            f'"{first_claim.display_value}", and {second_receipt} has '
            f'"{second_claim.display_value}". Account for the difference.'
        ),
    )
    variants = tuple(zip(setups, probes, strict=True))
    prior_questions = _prior_questions(request)
    for setup, probe in variants:
        if any(
            questions_are_near_duplicates(candidate, prior)
            for candidate in (setup, probe)
            for prior in prior_questions
        ):
            continue
        return setup, probe
    return None


def _is_ds160_conflict(
    conflict: CaseConflict,
    claims: Sequence[TrapClaimValue],
) -> bool:
    if conflict.field_key.startswith("ds160."):
        return True
    return any(
        (claim.source_kind or "").startswith("ds160_")
        or (claim.source_context or "").casefold().startswith("ds160:")
        for claim in claims
    )


def _trap_id(conflict: CaseConflict, claims: Sequence[TrapClaimValue]) -> str:
    if conflict.field_key == "finances.education_loan":
        return "loan_amount_conflict"
    prefix = "ds160" if _is_ds160_conflict(conflict, claims) else "case"
    field_slug = re.sub(r"[^a-z0-9]+", "_", conflict.field_key.casefold()).strip("_")
    digest = hashlib.sha256(
        f"{conflict.field_key}:{conflict.entity_key or ''}".encode()
    ).hexdigest()[:8]
    return f"{prefix}_{field_slug[:38]}_{digest}_conflict"[:64]


def _trap_field_label(field_key: str) -> str:
    labels = {
        "finances.education_loan": "sanctioned education-loan amount",
        "identity.given_names": "given name",
        "identity.surname": "surname",
        "identity.date_of_birth": "date of birth",
        "admission.university": "intended university",
        "history.prior_us_refusals": "prior U.S. refusal history",
    }
    if field_key in labels:
        return labels[field_key]
    leaf = field_key.split(".")[-1].replace("_", " ").replace("-", " ")
    return " ".join(leaf.split()) or "case-file value"


def _context_value(context: Mapping[str, Any], path: str) -> str:
    return str(case_context_value(context, path, "the recorded case fact"))


def _history_notes(request: PlannerRequest) -> str:
    if not request.session_history:
        return "No prior sessions; establish a baseline across the selected risks."
    weak = sorted(
        {dimension for summary in request.session_history for dimension in summary.weak_dimensions}
    )
    traps = sorted(
        {trap for summary in request.session_history for trap in summary.surviving_traps}
    )
    parts = [f"Re-probe weak dimensions: {', '.join(weak)}." if weak else ""]
    if traps:
        parts.append(f"Surviving traps: {', '.join(traps)}.")
    return " ".join(part for part in parts if part) or "Use a new angle on prior questions."


def _plan_id(
    request: PlannerRequest,
    *,
    archetypes: Sequence[str],
    selected_ids: Sequence[str],
) -> str:
    payload = json.dumps(
        {
            "case_file_id": request.case_file_id,
            "case_file_version": request.case_file_version,
            "persona_id": request.persona_id,
            "reserved_session_id": request.reserved_session_id,
            "archetypes": list(archetypes),
            "selected_ids": list(selected_ids),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return f"plan_{hashlib.sha256(payload).hexdigest()[:24]}"
