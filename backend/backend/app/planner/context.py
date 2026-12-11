from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from backend.app.case_intake.claims import CaseConflict, SourceKind
from backend.app.planner.amounts import format_amount, normalize_amount
from backend.app.planner.schemas import TrapClaimValue

_PLACEHOLDER = re.compile(r"\{\{([a-z][a-z0-9_.]*)\}\}")
_CORPUS_PATH = Path(__file__).resolve().parents[2] / "data" / "question_bank_f1_v1.json"
_TRAP_MONETARY_FIELDS = frozenset(
    {
        "finances.education_loan",
        "finances.first_year_cost",
        "finances.liquid_funds_evidence",
        "finances.savings",
        "finances.scholarship",
        "finances.sponsor_annual_income",
        "ds160.funding.education_loan",
        "ds160.funding.liquid_funds",
        "ds160.funding.sponsor_annual_income",
    }
)


def load_f1_question_bank() -> tuple[dict[str, Any], ...]:
    document = json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))
    if not isinstance(document, list):
        raise ValueError("F1 question bank must be a JSON array")
    return tuple(document)


def build_case_context(
    case_data: Mapping[str, Any],
    conflicts: Sequence[Any],
) -> dict[str, Any]:
    context = _expand_dotted_keys(case_data)
    explicit_archetypes = context.get("archetypes")
    if isinstance(explicit_archetypes, Sequence) and not isinstance(
        explicit_archetypes, (str, bytes)
    ):
        context["archetype_list"] = [str(value) for value in explicit_archetypes]
        context["archetypes"] = {str(value): True for value in explicit_archetypes}
    _normalize_admission(context)
    _normalize_academics(context)
    _normalize_finances(context)
    _normalize_ties(context)
    _normalize_history(context)
    conflict_context = _conflict_context(case_data, conflicts)
    if conflict_context:
        context["conflicts"] = conflict_context
    return context


def _expand_dotted_keys(case_data: Mapping[str, Any]) -> dict[str, Any]:
    context = copy.deepcopy(dict(case_data))
    for field_key, value in case_data.items():
        if "." not in field_key:
            continue
        current = context
        parts = field_key.split(".")
        for part in parts[:-1]:
            existing = current.get(part)
            if not isinstance(existing, Mapping):
                current[part] = {}
            elif not isinstance(existing, dict):
                current[part] = dict(existing)
            current = current[part]
        current.setdefault(parts[-1], copy.deepcopy(value))
    return context


def derive_archetypes(
    case_data: Mapping[str, Any],
    conflicts: Sequence[Any] = (),
) -> tuple[str, ...]:
    context = build_case_context(case_data, conflicts)
    archetypes = {"all_applicants"}
    explicit = case_data.get("archetypes", ())
    if isinstance(explicit, Sequence) and not isinstance(explicit, (str, bytes)):
        archetypes.update(str(value) for value in explicit)
    aliases = {
        "regional_university": "low_ranked_university",
        "teaching_focused_university": "low_ranked_university",
        "document_gapfill_conflict": "planted_financial_conflict",
        "field_switch": "career_field_switch",
    }
    archetypes.update(aliases[value] for value in tuple(archetypes) if value in aliases)

    if _truthy_path(context, "finances.education_loan") or _truthy_path(
        context, "conflicts.finances.education_loan.amount"
    ):
        archetypes.add("loan_funded")
    if _number_at(context, "academics.gap_years") > 0:
        archetypes.add("gap_years")
    if _number_at(context, "academics.backlogs_count") > 0:
        archetypes.add("backlogs")
    ranking = str(_get_path(context, "admission.ranking_tier") or "").casefold()
    if any(marker in ranking for marker in ("low", "regional", "mid", "teaching")):
        archetypes.add("low_ranked_university")
    degree_level = str(_get_path(context, "admission.degree_level") or "").casefold()
    if "phd" in degree_level or "doctor" in degree_level:
        archetypes.add("phd_applicant")
    elif "master" in degree_level:
        archetypes.add("masters_applicant")
    if _number_at(context, "finances.scholarship.amount") > 0:
        archetypes.add("scholarship_funded")
    if _truthy_path(context, "finances.savings"):
        archetypes.update(("savings_funded", "self_funded"))
    if _truthy_path(context, "finances.primary_sponsor"):
        archetypes.add("sponsor_funded")
    if _number_at(context, "finances.funding_source_count") > 1:
        archetypes.add("multiple_funding_sources")
    if _truthy_path(context, "ties.family_in_us"):
        archetypes.update(("family_in_us", "family_abroad"))
    if _number_at(context, "history.prior_us_refusals_count") > 0:
        archetypes.add("prior_refusal")
        if _number_at(context, "history.prior_us_refusals_count") > 1:
            archetypes.add("multiple_refusals")
    relation = str(_get_path(context, "finances.primary_sponsor.relationship") or "").casefold()
    if any(value in relation for value in ("uncle", "aunt", "cousin", "relative")):
        archetypes.update(("relative_sponsor", "sponsor_funded"))
    if _has_low_english_score(context):
        archetypes.add("low_english_score")
    if _number_at(context, "work.total_experience_months") > 0 or _truthy_path(
        context, "history.work_experience"
    ):
        archetypes.add("work_experience")
    if _truthy_path(context, "conflicts.finances.education_loan.amount"):
        archetypes.add("planted_financial_conflict")
    if _number_at(context, "admission.application_count") > 1:
        archetypes.add("multiple_applications")
    if _number_at(context, "admission.other_admits_count") > 0:
        archetypes.add("multiple_admits")
    if _number_at(context, "finances.first_year_cost") >= 50_000:
        archetypes.add("high_first_year_cost")

    return tuple(sorted(archetypes))


def eligible_questions(
    question_bank: Sequence[Mapping[str, Any]],
    *,
    case_context: Mapping[str, Any],
    archetypes: Sequence[str],
    visa_type: str,
) -> tuple[dict[str, Any], ...]:
    active_archetypes = set(archetypes)
    matched: list[dict[str, Any]] = []
    for raw in question_bank:
        entry = dict(raw)
        if entry.get("visa_type") != visa_type or entry.get("active") is not True:
            continue
        entry_archetypes = set(entry.get("archetypes", ()))
        if "all_applicants" not in entry_archetypes and not active_archetypes.intersection(
            entry_archetypes
        ):
            continue
        if not _triggers_match(entry.get("trigger_conditions", {}), case_context):
            continue
        rendered_question = render_template(str(entry.get("question_text", "")), case_context)
        if rendered_question is None:
            continue
        rendered_follow_ups: list[dict[str, str]] = []
        for branch in entry.get("follow_up_chains", ()):
            rendered = render_template(str(branch.get("question", "")), case_context)
            if rendered is not None:
                rendered_follow_ups.append({"when": str(branch["when"]), "question": rendered})
        if not rendered_follow_ups:
            continue
        entry["rendered_question"] = rendered_question
        entry["rendered_follow_ups"] = rendered_follow_ups
        matched.append(entry)
    return tuple(matched)


def conflict_claim_values(
    case_data: Mapping[str, Any],
    conflicts: Sequence[Any],
) -> tuple[TrapClaimValue, ...]:
    for conflict in conflicts:
        if not isinstance(conflict, CaseConflict):
            continue
        if conflict.field_key != "finances.education_loan" or conflict.status != "unresolved":
            continue
        values = trap_claim_values(conflict)
        if values:
            return distinct_trap_claim_values(values)

    values: list[TrapClaimValue] = []

    discrepancies = _get_path(case_data, "consistency.material_discrepancies")
    if isinstance(discrepancies, Sequence) and not isinstance(discrepancies, (str, bytes)):
        for item in discrepancies:
            if not isinstance(item, Mapping) or item.get("key") != "education_loan_amount":
                continue
            for provenance, field in (
                ("extracted:funding_document", "documented_amount_inr"),
                ("user_entered", "self_reported_amount_inr"),
            ):
                amount = normalize_amount(item.get(field), "INR")
                if amount:
                    values.append(
                        TrapClaimValue(
                            provenance=provenance,
                            display_value=amount.display_value,
                            normalized_amount=amount.amount,
                            currency=amount.currency,
                        )
                    )
    return distinct_trap_claim_values(values)


def trap_claim_values(conflict: CaseConflict) -> tuple[TrapClaimValue, ...]:
    """Preserve every active conflict receipt for runtime and judge evidence."""

    if conflict.status != "unresolved":
        return ()
    values: list[TrapClaimValue] = []
    for claim in conflict.claims:
        normalized = (
            normalize_amount(claim.value, claim.currency)
            if claim.currency is not None or claim.field_key in _TRAP_MONETARY_FIELDS
            else None
        )
        display_value = normalized.display_value if normalized is not None else claim.value.strip()
        if not display_value:
            continue
        values.append(
            TrapClaimValue(
                claim_id=claim.id,
                field_key=claim.field_key,
                entity_key=claim.entity_key,
                provenance=claim.provenance,
                source_kind=claim.source.kind.value,
                source_context=claim.source.context,
                receipt_label=claim_receipt_label(claim),
                display_value=display_value,
                normalized_value=claim.normalized_value,
                normalized_amount=(normalized.amount if normalized is not None else None),
                currency=(normalized.currency if normalized is not None else claim.currency),
                confidence=claim.confidence,
                document_id=claim.source.document_id,
                page=claim.page,
                verbatim=claim.verbatim,
            )
        )
    return tuple(values)


def distinct_trap_claim_values(
    values: Sequence[TrapClaimValue],
) -> tuple[TrapClaimValue, ...]:
    """Return one receipt-backed representative for each semantic value."""

    distinct: dict[tuple[str, object, str | None], TrapClaimValue] = {}
    for value in sorted(values, key=lambda item: _provenance_rank(item.provenance)):
        if value.normalized_amount is not None:
            key = ("money", value.normalized_amount, value.currency)
        else:
            key = (
                "text",
                value.normalized_value or _normalized_receipt_value(value.display_value),
                value.currency,
            )
        distinct.setdefault(key, value)
    return tuple(distinct.values())


def claim_receipt_label(claim: Any) -> str:
    """Build a stable, human-readable receipt label without frontend coupling."""

    source_kind = claim.source.kind.value
    source_context = (claim.source.context or "").strip()
    source_context_folded = source_context.casefold()
    if source_kind.startswith("ds160_") or source_context_folded.startswith("ds160:"):
        if "extract" in source_kind or "confirmation" in source_context_folded:
            label = "DS-160 confirmation document"
        else:
            label = "DS-160 manual entry"
    elif claim.source.kind is SourceKind.EXTRACTED:
        label = _humanize_receipt_context(source_context) or "supporting document"
    elif claim.source.kind is SourceKind.USER_ENTERED:
        label = "your profile entry"
    elif claim.source.kind is SourceKind.SYSTEM_DERIVED:
        label = "derived case-file value"
    else:
        label = _humanize_receipt_context(source_context) or "case-file receipt"
    if claim.source.document_id:
        label = f"{label} [{claim.source.document_id}]"
    if claim.page is not None:
        label = f"{label} · p.{claim.page}"
    return label


def _normalized_receipt_value(value: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", value.casefold()).split())


def _humanize_receipt_context(value: str) -> str:
    if not value:
        return ""
    normalized = value.split(":", 1)[-1].replace("_", " ").replace("-", " ")
    return " ".join(normalized.split())


def render_template(template: str, context: Mapping[str, Any]) -> str | None:
    missing = False

    def replace(match: re.Match[str]) -> str:
        nonlocal missing
        value = _get_path(context, match.group(1))
        if value is None or value == "":
            missing = True
            return ""
        return _display_value(value, field=match.group(1))

    rendered = _PLACEHOLDER.sub(replace, template)
    return None if missing else rendered


def case_context_value(
    context: Mapping[str, Any],
    path: str,
    default: Any = None,
) -> Any:
    value = _get_path(context, path)
    return default if value is None or value == "" else value


def _normalize_admission(context: dict[str, Any]) -> None:
    admission = _ensure_mapping(context, "admission")
    admission.setdefault("university", admission.get("institution"))
    admission.setdefault("program", admission.get("program_major"))
    degree_level = _claim_value(admission.get("degree_level"))
    if isinstance(degree_level, str):
        admission["degree_level_normalized"] = degree_level.strip().casefold()
    other = _claim_value(admission.get("other_applications", admission.get("other_application")))
    if isinstance(other, str):
        other = [] if not _meaningful_value(other) else [{"summary": other}]
    if isinstance(other, Sequence) and not isinstance(other, (str, bytes)):
        applications = [item for item in other if isinstance(item, Mapping)]
        admission.setdefault("other_applications", applications)
        admits = [
            item for item in applications if str(item.get("outcome", "")).casefold() == "admitted"
        ]
        rejections = [
            item for item in applications if str(item.get("outcome", "")).casefold() == "rejected"
        ]
        admission.setdefault("application_count", len(applications) + 1)
        admission.setdefault("other_admits_count", len(admits))
        admission.setdefault("rejections_count", len(rejections))
        if admits:
            admission.setdefault(
                "other_admits_summary",
                ", ".join(str(item.get("institution")) for item in admits),
            )
        if rejections:
            admission.setdefault("primary_rejection", rejections[0].get("institution"))
    if admission.get("program_start") and admission.get("program_end"):
        try:
            start = date.fromisoformat(str(admission["program_start"]))
            end = date.fromisoformat(str(admission["program_end"]))
            months = max(1, round((end - start).days / 30.44))
            admission.setdefault("program_duration", f"{months} months")
        except ValueError:
            pass


def _normalize_academics(context: dict[str, Any]) -> None:
    academics = _ensure_mapping(context, "academics")
    academics.setdefault("backlogs_count", academics.get("historical_backlogs", 0))
    if "ielts" in academics and isinstance(academics["ielts"], Mapping):
        academics.setdefault(
            "english_test",
            {"name": "IELTS", "score": academics["ielts"].get("overall")},
        )
    if academics.get("degree"):
        academics.setdefault(
            "latest_degree",
            {"major": _claim_value(academics["degree"])},
        )
    english_test = _claim_value(academics.get("english_test"))
    if isinstance(english_test, str) and _meaningful_value(english_test):
        score_match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)(?!\d)", english_test)
        if score_match:
            test_name = next(
                (
                    name
                    for name in ("IELTS", "TOEFL", "Duolingo")
                    if name.casefold() in english_test.casefold()
                ),
                "IELTS",
            )
            academics["english_test"] = {
                "name": test_name,
                "score": float(score_match.group(1)),
            }
    elif isinstance(english_test, Mapping):
        academics["english_test"] = dict(english_test)


def _normalize_finances(context: dict[str, Any]) -> None:
    finances = _ensure_mapping(context, "finances")
    sponsor = finances.get("primary_sponsor")
    if isinstance(sponsor, Mapping):
        sponsor = {key: _claim_value(value) for key, value in sponsor.items()}
        relation = str(sponsor.get("relationship") or "").casefold()
        for canonical in ("uncle", "aunt", "cousin", "parent", "father", "mother"):
            if canonical in relation:
                sponsor["relationship"] = canonical
                break
        finances["primary_sponsor"] = sponsor
    sponsor_summary = _claim_value(finances.get("sponsor"))
    if not isinstance(finances.get("primary_sponsor"), Mapping) and _meaningful_value(
        sponsor_summary
    ):
        summary = str(sponsor_summary)
        relation = next(
            (
                candidate
                for candidate in ("uncle", "aunt", "cousin", "father", "mother", "parent")
                if candidate in summary.casefold()
            ),
            "other",
        )
        finances["primary_sponsor"] = {
            "relationship": relation,
            "summary": summary,
        }
    first_year_cost = _amount_mapping(
        _claim_value(finances.get("first_year_cost"), keep_currency=True),
        default_currency="USD",
    )
    if first_year_cost is not None:
        finances["first_year_cost"] = first_year_cost
    elif "first_year_cost" not in finances and finances.get("first_year_total_usd") is not None:
        finances["first_year_cost"] = {
            "amount": finances["first_year_total_usd"],
            "currency": "USD",
        }
    scholarship = _claim_value(finances.get("scholarship"), keep_currency=True)
    scholarship_amount = _amount_mapping(scholarship, default_currency="INR")
    if scholarship_amount is not None:
        finances["scholarship"] = scholarship_amount
        scholarship = finances["scholarship"]
    if scholarship is None and finances.get("scholarship_amount_usd") is not None:
        finances["scholarship"] = {
            "amount": finances["scholarship_amount_usd"],
            "currency": "USD",
        }
    savings = _amount_mapping(
        _claim_value(finances.get("savings"), keep_currency=True),
        default_currency="INR",
    )
    if savings is not None:
        finances["savings"] = savings
    education_loan = _amount_mapping(
        _claim_value(finances.get("education_loan"), keep_currency=True),
        default_currency="INR",
    )
    if education_loan is not None:
        finances["education_loan"] = education_loan
    loan_cosigner = _claim_value(finances.get("loan_cosigner"))
    if _meaningful_value(loan_cosigner):
        loan = finances.get("education_loan")
        if not isinstance(loan, dict):
            loan = {"amount": loan} if _meaningful_value(loan) else {}
        loan["cosigner"] = loan_cosigner
        finances["education_loan"] = loan

    funding_sources: list[str] = []
    if _meaningful_value(finances.get("education_loan")):
        funding_sources.append("education_loan")
    if _meaningful_value(finances.get("savings")):
        funding_sources.append("savings")
    if _meaningful_value(finances.get("scholarship")):
        funding_sources.append("scholarship")
    if _meaningful_value(finances.get("primary_sponsor")):
        funding_sources.append("sponsor")
    if funding_sources:
        finances["funding_sources"] = funding_sources
    finances["funding_source_count"] = len(funding_sources)
    finances["sponsor_funded"] = "sponsor" in funding_sources
    finances["family_or_self_funded"] = "savings" in funding_sources


def _normalize_ties(context: dict[str, Any]) -> None:
    if "ties" not in context and isinstance(context.get("ties_and_intent"), Mapping):
        context["ties"] = copy.deepcopy(context["ties_and_intent"])
    ties = _ensure_mapping(context, "ties")
    family_abroad = _claim_value(ties.get("family_abroad"))
    if isinstance(family_abroad, Sequence) and not isinstance(family_abroad, (str, bytes)):
        ties["family_abroad_normalized"] = list(family_abroad)
        us_relatives = [
            item
            for item in family_abroad
            if "united states" in str(item).casefold() or "h1b" in str(item).casefold()
        ]
        if us_relatives:
            ties["family_in_us"] = True
            ties["family_in_us_details"] = us_relatives
    elif isinstance(family_abroad, str) and _meaningful_value(family_abroad):
        if re.search(r"\b(?:us|usa)\b|u\.s\.", family_abroad.casefold()) or any(
            marker in family_abroad.casefold() for marker in ("united states", "h1b", "h-1b")
        ):
            ties["family_in_us"] = True
            ties["family_in_us_details"] = family_abroad
    property_value = _claim_value(ties.get("property"))
    if _meaningful_value(property_value):
        ties["property_detail"] = property_value
        ties["property"] = True
        if any(
            marker in str(property_value).casefold()
            for marker in ("business", "company", "pharmacy", "shop", "firm")
        ):
            ties["family_business"] = True


def _normalize_history(context: dict[str, Any]) -> None:
    history = _ensure_mapping(context, "history")
    refusals = _claim_value(history.get("prior_us_refusals", history.get("prior_us_refusal", ())))
    if isinstance(refusals, str):
        refusals = [] if not _meaningful_value(refusals) else [{"summary": refusals}]
    if isinstance(refusals, Sequence) and not isinstance(refusals, (str, bytes)):
        history.setdefault("prior_us_refusals", list(refusals))
        history.setdefault("prior_us_refusals_count", len(refusals))
        history.setdefault("total_refusal_count", len(refusals))
        if refusals and isinstance(refusals[-1], Mapping):
            history.setdefault("latest_refusal", dict(refusals[-1]))
    travel = _claim_value(history.get("travel", history.get("prior_travel", ())))
    if isinstance(travel, str):
        travel = [] if not _meaningful_value(travel) else [travel]
    if isinstance(travel, Sequence) and not isinstance(travel, (str, bytes)):
        history["prior_international_travel_count"] = len(travel)
    work_experience = _claim_value(history.get("work_experience"))
    if _meaningful_value(work_experience):
        roles = (
            list(work_experience)
            if isinstance(work_experience, Sequence)
            and not isinstance(work_experience, (str, bytes))
            else [work_experience]
        )
        context["work"] = {
            "experience_present": True,
            "role_count": len(roles),
            "total_experience_months": 1,
        }
        if any(
            "present" in str(role).casefold() or "current" in str(role).casefold() for role in roles
        ):
            context["work"]["currently_employed"] = True


def _conflict_context(case_data: Mapping[str, Any], conflicts: Sequence[Any]) -> dict[str, Any]:
    values = conflict_claim_values(case_data, conflicts)
    if len(values) < 2:
        return {}
    documented = next(
        (value for value in values if value.provenance.startswith("extracted:")),
        values[0],
    )
    user = next((value for value in values if value.provenance == "user_entered"), values[-1])
    return {
        "finances": {
            "education_loan": {
                "amount": True,
                "document_claim": documented.display_value,
                "user_claim": user.display_value,
            }
        }
    }


def _triggers_match(raw: Any, context: Mapping[str, Any]) -> bool:
    if not isinstance(raw, Mapping):
        return False
    all_predicates = raw.get("all", ())
    any_predicates = raw.get("any", ())
    if not all(_predicate_matches(predicate, context) for predicate in all_predicates):
        return False
    return not any_predicates or any(
        _predicate_matches(predicate, context) for predicate in any_predicates
    )


def _predicate_matches(predicate: Mapping[str, Any], context: Mapping[str, Any]) -> bool:
    value = _get_path(context, str(predicate.get("field", "")))
    operator = predicate.get("operator")
    if operator in {"exists", "conflict_exists"}:
        return value is not None and value is not False and value != "" and value != []
    if operator == "is_true":
        return value is True
    if operator == "equals":
        return value == predicate.get("value")
    if operator in {"greater_than", "greater_than_or_equal"}:
        try:
            current = float(_numeric_value(value))
            expected = float(predicate.get("value"))
        except (TypeError, ValueError):
            return False
        return current > expected if operator == "greater_than" else current >= expected
    other = _get_path(context, str(predicate.get("value_field", "")))
    if operator == "equals_field":
        return value == other
    if operator == "not_equals_field":
        return value is not None and other is not None and value != other
    return False


def _get_path(document: Mapping[str, Any], path: str) -> Any:
    current: Any = document
    for part in path.split("."):
        current = _claim_value(current)
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return _claim_value(current)


def _claim_value(value: Any, *, keep_currency: bool = False) -> Any:
    if not (
        isinstance(value, Mapping)
        and "value" in value
        and set(value).intersection({"claim_id", "provenance", "currency", "entity_key"})
    ):
        return value
    decoded = _decode_structured_value(value.get("value"))
    currency = value.get("currency")
    if keep_currency and currency and not isinstance(decoded, Mapping):
        return {"amount": decoded, "currency": currency}
    return decoded


def _decode_structured_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return value
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return value


def _ensure_mapping(context: dict[str, Any], key: str) -> dict[str, Any]:
    value = context.get(key)
    if not isinstance(value, Mapping):
        context[key] = {}
    elif not isinstance(value, dict):
        context[key] = dict(value)
    return context[key]


def _display_value(value: Any, *, field: str) -> str:
    if isinstance(value, Mapping):
        if "amount" in value:
            amount = normalize_amount(value.get("amount"), str(value.get("currency") or "INR"))
            if amount:
                return amount.display_value
        if "value" in value:
            return _display_value(value["value"], field=field)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return ", ".join(_display_value(item, field=field) for item in value)
    if isinstance(value, (int, float)) and any(
        marker in field for marker in ("amount", "cost", "income", "savings", "deposit")
    ):
        currency = "USD" if "usd" in field else "INR"
        return format_amount(int(value), currency)
    return str(value)


def _number_at(context: Mapping[str, Any], path: str) -> float:
    try:
        return float(_numeric_value(_get_path(context, path)))
    except (TypeError, ValueError):
        return 0


def _has_low_english_score(context: Mapping[str, Any]) -> bool:
    score = _number_at(context, "academics.english_test.score")
    if score <= 0:
        return False
    test_name = str(_get_path(context, "academics.english_test.name") or "IELTS").casefold()
    if "toefl" in test_name:
        return score < 80
    if "duolingo" in test_name:
        return score < 105
    return score < 6.5


def _numeric_value(value: Any) -> Any:
    if isinstance(value, Mapping) and "amount" in value:
        return value["amount"]
    return value


def _amount_mapping(
    value: Any,
    *,
    default_currency: str,
) -> dict[str, Any] | None:
    if isinstance(value, Mapping) and "amount" in value:
        normalized = normalize_amount(
            value.get("amount"),
            str(value.get("currency") or default_currency),
        )
    else:
        rendered = str(value).casefold()
        has_explicit_currency = any(
            marker in rendered for marker in ("₹", "$", "inr", "usd", "rupee", "dollar")
        )
        normalized = normalize_amount(
            value,
            None if has_explicit_currency else default_currency,
        )
    if normalized is None or not _meaningful_value(value):
        return None
    return {"amount": normalized.amount, "currency": normalized.currency}


def _truthy_path(context: Mapping[str, Any], path: str) -> bool:
    return _meaningful_value(_get_path(context, path))


def _meaningful_value(value: Any) -> bool:
    value = _claim_value(value)
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, Mapping):
        return any(_meaningful_value(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_meaningful_value(item) for item in value)
    normalized = " ".join(str(value).casefold().split())
    return normalized not in {
        "",
        "0",
        "0.0",
        "false",
        "n/a",
        "na",
        "nil",
        "no",
        "none",
        "not applicable",
        "no prior refusal",
        "no prior refusals",
    }


def _provenance_rank(provenance: str) -> tuple[int, str]:
    if provenance.startswith(SourceKind.EXTRACTED.value):
        return (0, provenance)
    if provenance == SourceKind.USER_ENTERED.value:
        return (1, provenance)
    return (2, provenance)
