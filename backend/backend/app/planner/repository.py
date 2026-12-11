from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseConflict,
    CaseFileAggregate,
    ClaimMerger,
    ClaimOperation,
    ClaimSource,
    SourceKind,
    conflict_exposure_claim_ids,
    conflict_exposure_fingerprint,
)
from backend.app.models import (
    AIInvocation,
    CaseConflictExposure,
    CaseFieldClaim,
    CaseFile,
    CaseFileVersion,
    InterviewSession,
    ModelRegistryEntry,
    Persona,
    PromptRegistryEntry,
    QuestionBankEntry,
    SessionTurn,
    User,
)
from backend.app.models import (
    InterviewPlan as InterviewPlanRow,
)
from backend.app.models.base import utcnow
from backend.app.models.corpus import CorpusHeuristic, CorpusQuestionArchetype
from backend.app.planner.integration import (
    InterviewPreference,
    LoadedPlanContext,
    PersonaRecord,
    PlannerCaseNotReadyError,
    PlannerModelSelection,
    PlannerPromptSelection,
    PlanReservation,
    UnknownPersonaError,
)
from backend.app.planner.persistence import PlannerPersistenceRecord
from backend.app.planner.schemas import (
    MatchedCorpusHeuristic,
    PlannerRequest,
    SessionHistorySummary,
)
from backend.app.planner.security_stub import security_kind_from_text

_REALISM_LEVELS = frozenset({"clean", "standard", "full_consulate"})


class SqlAlchemyPlanRepository:
    """Tenant-scoped SQLAlchemy repository for planner inputs and outputs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_active_personas(self) -> tuple[PersonaRecord, ...]:
        order = case(
            (Persona.id == "strict", 0),
            (Persona.id == "neutral", 1),
            (Persona.id == "warm_probing", 2),
            else_=3,
        )
        rows = (
            await self._session.scalars(
                select(Persona)
                .where(Persona.active.is_(True))
                .order_by(order, Persona.id, Persona.version.desc())
            )
        ).all()
        latest: dict[str, PersonaRecord] = {}
        for row in rows:
            if row.id in latest:
                continue
            latest[row.id] = _persona_record(row)
        return tuple(latest.values())

    async def get_preferences(
        self,
        *,
        org_id: str,
        user_id: str,
    ) -> InterviewPreference:
        user = await self._session.scalar(
            select(User).where(User.id == user_id, User.org_id == org_id)
        )
        if user is None:
            raise LookupError("authenticated user is outside the requested tenant")
        personas = await self.list_active_personas()
        active_ids = {persona.id for persona in personas}
        if not active_ids:
            raise LookupError("no active interview personas are configured")
        raw = user.preferences if isinstance(user.preferences, dict) else {}
        persona_id = str(raw.get("persona_id") or "neutral")
        if persona_id not in active_ids:
            persona_id = "neutral" if "neutral" in active_ids else personas[0].id
        realism = str(raw.get("realism_level") or "standard")
        if realism not in _REALISM_LEVELS:
            realism = "standard"
        return InterviewPreference(persona_id=persona_id, realism_level=realism)  # type: ignore[arg-type]

    async def update_preferences(
        self,
        *,
        org_id: str,
        user_id: str,
        preference: InterviewPreference,
    ) -> InterviewPreference:
        persona_id = await self._session.scalar(
            select(Persona.id)
            .where(Persona.id == preference.persona_id, Persona.active.is_(True))
            .order_by(Persona.version.desc())
            .limit(1)
        )
        if persona_id is None:
            raise UnknownPersonaError("The selected interview persona is not active.")
        user = await self._session.scalar(
            select(User).where(User.id == user_id, User.org_id == org_id)
        )
        if user is None:
            raise LookupError("authenticated user is outside the requested tenant")
        current = dict(user.preferences) if isinstance(user.preferences, dict) else {}
        current.update(
            persona_id=preference.persona_id,
            realism_level=preference.realism_level,
        )
        user.preferences = current
        await self._session.commit()
        return preference

    async def load_plan_context(
        self,
        *,
        org_id: str,
        user_id: str,
        persona_id: str,
        reserved_session_id: str,
        session_kind: str,
    ) -> LoadedPlanContext:
        persona = await self._session.scalar(
            select(Persona)
            .where(Persona.id == persona_id, Persona.active.is_(True))
            .order_by(Persona.version.desc())
            .limit(1)
        )
        if persona is None:
            raise UnknownPersonaError("The selected interview persona is not active.")
        case_file = await self._session.scalar(
            select(CaseFile)
            .where(
                CaseFile.org_id == org_id,
                CaseFile.user_id == user_id,
                CaseFile.visa_type == "F1",
                CaseFile.status == "ready",
                CaseFile.current_version > 0,
            )
            .order_by(CaseFile.updated_at.desc())
            .limit(1)
        )
        if case_file is None:
            raise PlannerCaseNotReadyError("A ready F1 case file is required.")
        case_version = await self._session.scalar(
            select(CaseFileVersion).where(
                CaseFileVersion.org_id == org_id,
                CaseFileVersion.case_file_id == case_file.id,
                CaseFileVersion.version == case_file.current_version,
            )
        )
        if case_version is None:
            raise PlannerCaseNotReadyError("The current case-file version is unavailable.")

        claims = await self._load_claims(case_file, case_version)
        conflicts = _derive_conflicts(case_file, claims)
        question_bank = await self._load_question_bank(case_file.visa_type)
        corpus_heuristics = await self._load_corpus_heuristics(case_file.visa_type)
        model = await self._load_model_selection()
        prompt = await self._load_prompt_selection()
        history = await self._load_session_history(
            org_id=org_id,
            user_id=user_id,
            case_file_id=case_file.id,
            visa_type=case_file.visa_type,
            session_kind=session_kind,
        )
        case_data = dict(case_version.resolved_data or {})
        case_data["archetypes"] = list(case_version.archetypes or [])
        model_snapshot = dict(model.snapshot) if model is not None else {}
        prompt_snapshot = dict(prompt.snapshot) if prompt is not None else {}
        exposed_conflict_fingerprints = await self._exposed_conflict_fingerprints(
            org_id=org_id,
            user_id=user_id,
            case_file_id=case_file.id,
            case_file_version=case_version.version,
            conflicts=conflicts,
        )
        request = PlannerRequest(
            case_file_id=case_file.id,
            case_file_version=case_version.version,
            visa_type=case_file.visa_type,
            persona_id=persona.id,
            persona_prompt_fragment=persona.prompt_fragment,
            patience_sec=max(5, min(30, round(persona.patience_ms / 1000))),
            interruption_style=persona.interruption_style,
            case_data=case_data,
            question_bank=question_bank,
            corpus_heuristics=corpus_heuristics,
            org_id=org_id,
            user_id=user_id,
            reserved_session_id=reserved_session_id,
            persona_version=persona.version,
            conflicts=conflicts,
            exposed_conflict_fingerprints=exposed_conflict_fingerprints,
            session_history=history,
            time_budget_sec=240,
            session_kind=session_kind,
            claim_ids=tuple(case_version.claim_ids or ()),
            planner_model_role=model.role if model is not None else None,
            planner_model_version=model.version if model is not None else None,
            planner_model_snapshot=model_snapshot,
            planner_prompt_key=prompt.prompt_key if prompt is not None else None,
            planner_prompt_version=prompt.version if prompt is not None else None,
            planner_prompt_snapshot=prompt_snapshot,
        )
        return LoadedPlanContext(request=request, model=model, prompt=prompt)

    async def _exposed_conflict_fingerprints(
        self,
        *,
        org_id: str,
        user_id: str,
        case_file_id: str,
        case_file_version: int,
        conflicts: Sequence[CaseConflict],
    ) -> tuple[str, ...]:
        fingerprints: list[str] = []
        for conflict in conflicts:
            if conflict.status != "unresolved":
                continue
            claim_ids = conflict_exposure_claim_ids(conflict)
            if len(claim_ids) < 2:
                continue
            fingerprints.append(
                conflict_exposure_fingerprint(
                    field_key=conflict.field_key,
                    entity_key=conflict.entity_key,
                    claim_ids=claim_ids,
                )
            )
        if not fingerprints:
            return ()
        exposed = (
            await self._session.scalars(
                select(CaseConflictExposure.conflict_fingerprint).where(
                    CaseConflictExposure.org_id == org_id,
                    CaseConflictExposure.user_id == user_id,
                    CaseConflictExposure.case_file_id == case_file_id,
                    CaseConflictExposure.case_file_version == case_file_version,
                    CaseConflictExposure.conflict_fingerprint.in_(fingerprints),
                )
            )
        ).all()
        return tuple(sorted(set(exposed)))

    async def save_plan(self, record: PlannerPersistenceRecord) -> None:
        if not record.reserved_session_id:
            raise ValueError("a reserved session ID is required before persisting a plan")
        row = InterviewPlanRow(
            id=record.plan_id,
            org_id=record.org_id,
            user_id=record.user_id,
            reserved_session_id=record.reserved_session_id,
            case_file_id=record.case_file_id,
            case_file_version=record.case_file_version,
            persona_id=record.persona_id,
            persona_version=record.persona_version,
            session_kind=record.session_kind,
            status="ready",
            plan_schema_version=record.schema_version,
            time_budget_sec=record.time_budget_sec,
            plan_json=record.plan_json,
            selected_question_refs=list(record.selected_question_refs),
            selected_claim_refs=list(record.selected_claim_refs),
            planner_model_role=record.planner_model_role,
            planner_model_version=record.planner_model_version,
            planner_model_snapshot=record.planner_model_snapshot,
            planner_prompt_key=record.planner_prompt_key,
            planner_prompt_version=record.planner_prompt_version,
            planner_prompt_snapshot=record.planner_prompt_snapshot,
            input_sha256=record.input_sha256,
            output_sha256=record.plan_sha256,
            ready_at=utcnow(),
        )
        try:
            self._session.add(row)
            await self._session.flush()
            if record.invocation is not None:
                invocation = record.invocation
                self._session.add(
                    AIInvocation(
                        org_id=record.org_id,
                        user_id=record.user_id,
                        plan_id=record.plan_id,
                        case_file_id=record.case_file_id,
                        case_file_version=record.case_file_version,
                        role=invocation.role,
                        operation=invocation.operation,
                        provider=invocation.provider,
                        model_id=invocation.model_id,
                        model_registry_version=invocation.model_registry_version,
                        params_json=invocation.params_json,
                        prompt_key=invocation.prompt_key,
                        prompt_version=invocation.prompt_version,
                        prompt_snapshot_sha256=invocation.prompt_snapshot_sha256,
                        input_sha256=invocation.input_sha256,
                        output_sha256=invocation.output_sha256,
                        input_tokens=invocation.input_tokens,
                        output_tokens=invocation.output_tokens,
                        cost_microusd=invocation.cost_microusd,
                        latency_ms=invocation.latency_ms,
                        status=invocation.status,
                        error_code=invocation.error_code,
                        error_detail=invocation.error_detail,
                        completed_at=utcnow(),
                    )
                )
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

    async def get_plan_reservation(
        self,
        *,
        org_id: str,
        user_id: str,
        plan_id: str,
    ) -> PlanReservation | None:
        row = await self._session.scalar(
            select(InterviewPlanRow).where(
                InterviewPlanRow.id == plan_id,
                InterviewPlanRow.org_id == org_id,
                InterviewPlanRow.user_id == user_id,
            )
        )
        if row is None:
            return None
        status = "ready" if row.status == "ready" else "pending"
        return PlanReservation(
            plan_id=row.id,
            session_id=row.reserved_session_id,
            status=status,
        )

    async def _load_claims(
        self,
        case_file: CaseFile,
        case_version: CaseFileVersion,
    ) -> tuple[CaseClaim, ...]:
        claim_ids = tuple(str(value) for value in (case_version.claim_ids or ()))
        if not claim_ids:
            return ()
        rows = (
            await self._session.scalars(
                select(CaseFieldClaim).where(
                    CaseFieldClaim.org_id == case_file.org_id,
                    CaseFieldClaim.case_file_id == case_file.id,
                    CaseFieldClaim.id.in_(claim_ids),
                )
            )
        ).all()
        by_id = {row.id: row for row in rows}
        if set(by_id) != set(claim_ids):
            raise PlannerCaseNotReadyError("The current case version has missing evidence claims.")
        return tuple(_claim_from_row(by_id[claim_id]) for claim_id in claim_ids)

    async def _load_question_bank(self, visa_type: str) -> tuple[dict[str, Any], ...]:
        rows = (
            await self._session.scalars(
                select(QuestionBankEntry)
                .where(
                    QuestionBankEntry.visa_type == visa_type,
                    QuestionBankEntry.active.is_(True),
                )
                .order_by(QuestionBankEntry.id, QuestionBankEntry.version.desc())
            )
        ).all()
        linked_archetypes = (
            await self._session.scalars(
                select(CorpusQuestionArchetype).where(
                    CorpusQuestionArchetype.visa_type == visa_type,
                    CorpusQuestionArchetype.active.is_(True),
                    CorpusQuestionArchetype.question_bank_entry_id.is_not(None),
                    CorpusQuestionArchetype.question_bank_version.is_not(None),
                )
            )
        ).all()
        corpus_by_bank_ref = {
            (row.question_bank_entry_id, row.question_bank_version): row
            for row in linked_archetypes
        }
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row.id in latest:
                continue
            trigger_conditions = dict(row.trigger_conditions or {})
            archetypes = trigger_conditions.pop("archetypes", ())
            aggregate = corpus_by_bank_ref.get((row.id, row.version))
            corpus_metadata = _question_corpus_metadata(
                row.source_notes,
                aggregate=aggregate,
                question_text=row.question_text,
            )
            latest[row.id] = {
                "id": row.id,
                "version": row.version,
                "visa_type": row.visa_type,
                "category": _planner_category(row.category),
                "corpus_topic": row.category,
                "question_text": row.question_text,
                "intent": row.intent,
                "follow_up_chains": _sequence_of_mappings(row.follow_up_chains),
                "trigger_conditions": trigger_conditions,
                "red_flag_mappings": dict(row.red_flag_mappings or {}),
                "difficulty": row.difficulty,
                "active": row.active,
                "archetypes": [str(value) for value in archetypes],
                "source_notes": row.source_notes,
                "corpus_metadata": corpus_metadata,
            }
        return tuple(latest.values())

    async def _load_corpus_heuristics(
        self,
        visa_type: str,
    ) -> tuple[MatchedCorpusHeuristic, ...]:
        if visa_type != "F1":
            return ()
        rows = (
            await self._session.scalars(
                select(CorpusHeuristic)
                .where(
                    CorpusHeuristic.killed.is_(False),
                    CorpusHeuristic.confidence_tier.in_(("high", "medium")),
                )
                .order_by(
                    case((CorpusHeuristic.confidence_tier == "high", 0), else_=1),
                    CorpusHeuristic.corroboration_count.desc(),
                    CorpusHeuristic.id,
                )
            )
        ).all()
        heuristics: list[MatchedCorpusHeuristic] = []
        for row in rows:
            trigger = row.trigger_pattern if isinstance(row.trigger_pattern, Mapping) else {}
            summary = str(trigger.get("summary") or "").strip()
            signals = _string_tuple(trigger.get("answer_signals"))
            if not summary or not signals:
                continue
            heuristics.append(
                MatchedCorpusHeuristic(
                    id=row.id,
                    confidence_tier=row.confidence_tier,  # type: ignore[arg-type]
                    claim=row.claim,
                    direction=row.direction,  # type: ignore[arg-type]
                    topic=row.topic,
                    profile_conditions=(
                        dict(row.profile_conditions)
                        if isinstance(row.profile_conditions, Mapping)
                        else {}
                    ),
                    trigger_summary=summary,
                    answer_signals=signals,
                    exclusions=_string_tuple(trigger.get("exclusions")),
                    corroboration_count=row.corroboration_count,
                )
            )
        return tuple(heuristics)

    async def _load_model_selection(self) -> PlannerModelSelection | None:
        row = await self._session.scalar(
            select(ModelRegistryEntry)
            .where(ModelRegistryEntry.role == "planner", ModelRegistryEntry.active.is_(True))
            .order_by(ModelRegistryEntry.version.desc())
            .limit(1)
        )
        if row is None:
            return None
        snapshot = {
            "role": row.role,
            "version": row.version,
            "provider": row.provider,
            "model_id": row.model_id,
            "params": dict(row.params or {}),
            "fallback_chain": [dict(item) for item in row.fallback_chain or ()],
            "pricing": dict(row.pricing or {}),
            "active": row.active,
            "kill_switched": row.kill_switched,
        }
        return PlannerModelSelection(
            role=row.role,
            version=row.version,
            provider=row.provider,
            model_id=row.model_id,
            params=dict(row.params or {}),
            fallback_chain=tuple(dict(item) for item in row.fallback_chain or ()),
            snapshot=snapshot,
            kill_switched=row.kill_switched,
        )

    async def _load_prompt_selection(self) -> PlannerPromptSelection | None:
        row = await self._session.scalar(
            select(PromptRegistryEntry)
            .where(
                PromptRegistryEntry.role == "planner",
                PromptRegistryEntry.active.is_(True),
            )
            .order_by(PromptRegistryEntry.version.desc())
            .limit(1)
        )
        if row is None:
            return None
        snapshot = {
            "prompt_key": row.prompt_key,
            "version": row.version,
            "role": row.role,
            "template": row.template,
            "content_sha256": row.content_sha256,
            "metadata": dict(row.metadata_json or {}),
            "active": row.active,
        }
        return PlannerPromptSelection(
            prompt_key=row.prompt_key,
            version=row.version,
            template=row.template,
            snapshot=snapshot,
        )

    async def _load_session_history(
        self,
        *,
        org_id: str,
        user_id: str,
        case_file_id: str,
        visa_type: str,
        session_kind: str,
    ) -> tuple[SessionHistorySummary, ...]:
        rows = (
            await self._session.scalars(
                select(InterviewSession)
                .where(
                    InterviewSession.org_id == org_id,
                    InterviewSession.user_id == user_id,
                    InterviewSession.case_file_id == case_file_id,
                    InterviewSession.visa_type == visa_type,
                    InterviewSession.session_kind == session_kind,
                    InterviewSession.ended_at.is_not(None),
                )
                .order_by(InterviewSession.ended_at.desc())
            )
        ).all()
        session_ids = [row.id for row in rows]
        turns = (
            (
                await self._session.scalars(
                    select(SessionTurn)
                    .where(
                        SessionTurn.org_id == org_id,
                        SessionTurn.session_id.in_(session_ids),
                    )
                    .order_by(SessionTurn.session_id, SessionTurn.sequence)
                )
            ).all()
            if session_ids
            else ()
        )
        questions_by_session: dict[str, list[str]] = {}
        officer_fallbacks: dict[str, list[str]] = {}
        for turn in turns:
            metadata = turn.metadata_json if isinstance(turn.metadata_json, Mapping) else {}
            actual = metadata.get("actual_officer_question")
            if isinstance(actual, str) and actual.strip():
                questions_by_session.setdefault(turn.session_id, []).append(actual.strip())
            elif turn.role == "officer" and turn.transcript.strip():
                officer_fallbacks.setdefault(turn.session_id, []).append(turn.transcript.strip())
        summaries: list[SessionHistorySummary] = []
        for row in rows:
            metadata = row.metadata_json if isinstance(row.metadata_json, Mapping) else {}
            raw = metadata.get("planner_history", metadata)
            if not isinstance(raw, Mapping):
                continue
            questions = _string_tuple(raw.get("questions_asked"))
            if not questions:
                questions = tuple(
                    dict.fromkeys(
                        questions_by_session.get(row.id) or officer_fallbacks.get(row.id) or ()
                    )
                )
            summaries.append(
                SessionHistorySummary(
                    weak_dimensions=_string_tuple(raw.get("weak_dimensions")),
                    questions_asked=questions,
                    surviving_traps=_string_tuple(raw.get("surviving_traps")),
                )
            )
        return tuple(summaries)


def _persona_record(row: Persona) -> PersonaRecord:
    voices = row.provider_voices if isinstance(row.provider_voices, dict) else {}
    return PersonaRecord(
        id=row.id,
        version=row.version,
        display_name=row.display_name,
        temperament=row.temperament,
        prompt_fragment=row.prompt_fragment,
        patience_ms=row.patience_ms,
        interruption_style=row.interruption_style,
        provider_voices={str(key): str(value) for key, value in voices.items()},
    )


def _claim_from_row(row: CaseFieldClaim) -> CaseClaim:
    try:
        kind = SourceKind(row.source_kind)
    except ValueError:
        kind = SourceKind.UNKNOWN
    source = ClaimSource(
        kind=kind,
        document_id=row.document_id,
        extraction_run_id=row.extraction_run_id,
        context=row.source_context,
    )
    value_json = row.value_json
    value = value_json.get("value") if isinstance(value_json, Mapping) else None
    operation = (
        ClaimOperation.CLEAR
        if isinstance(value_json, Mapping)
        and value_json.get("operation") == ClaimOperation.CLEAR.value
        else ClaimOperation.SET
    )
    return CaseClaim(
        id=row.id,
        field_key=row.field_key,
        value=str(value if value is not None else row.display_value),
        currency=row.currency,
        entity_key=row.entity_key,
        source=source,
        confidence=float(row.confidence),
        operation=operation,
        page=row.page,
        verbatim=row.verbatim,
        resolves_claim_ids=tuple(str(value) for value in row.resolves_claim_ids or ()),
        created_at=row.created_at,
    )


def _derive_conflicts(
    case_file: CaseFile,
    claims: tuple[CaseClaim, ...],
) -> tuple[Any, ...]:
    if not claims:
        return ()
    aggregate = ClaimMerger().append(
        CaseFileAggregate.new(
            case_file_id=case_file.id,
            org_id=case_file.org_id,
            user_id=case_file.user_id,
            visa_type=case_file.visa_type,
        ),
        claims,
        cause="planner_context_load",
    )
    return aggregate.current_version.conflicts


def _sequence_of_mappings(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _question_corpus_metadata(
    source_notes: str | None,
    *,
    aggregate: CorpusQuestionArchetype | None,
    question_text: str,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if source_notes:
        try:
            parsed = json.loads(source_notes)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, Mapping) and parsed.get("source") == "corpus_aggregate":
            metadata.update(dict(parsed))
    if aggregate is not None:
        metadata.update(
            schema_version=aggregate.version,
            source="corpus_aggregate",
            archetype_id=aggregate.id,
            canonical_question=str(aggregate.canonical_question),
            phrasing_variants=[str(value) for value in aggregate.phrasing_variants or ()],
            weighted_frequency=float(aggregate.weighted_frequency),
            position_distribution=dict(aggregate.position_distribution or {}),
            followup_distribution=dict(aggregate.followup_distribution or {}),
            era_distribution=dict(aggregate.era_distribution or {}),
        )
    if metadata:
        classification_evidence = " ".join(
            (
                question_text,
                str(metadata.get("canonical_question") or ""),
                *(str(value) for value in metadata.get("phrasing_variants", ())),
            )
        )
        security_kind = security_kind_from_text(classification_evidence)
        if security_kind:
            metadata["security_kind"] = security_kind
    return metadata


def _planner_category(topic: str) -> str:
    normalized = topic.strip().casefold()
    aliases = (
        (("security", "harm", "weapon", "explosive", "terror"), "security_harm"),
        (("sponsor",), "sponsor"),
        (("finance", "fund", "loan", "cost", "tuition"), "finances"),
        (("university", "school", "program_choice"), "university_choice"),
        (("academic", "grade", "backlog", "test_score"), "academics"),
        (("study", "program", "course"), "study_plans"),
        (
            ("post_graduation", "immigrant_intent", "career_plan", "return_plan"),
            "post_study_intent",
        ),
        (("tie", "home_country", "family"), "ties"),
        (("refusal", "reapplication"), "prior_refusal"),
        (("work", "employment", "experience"), "work"),
    )
    for markers, category in aliases:
        if any(marker in normalized for marker in markers):
            return category
    return normalized or "study_plans"


def _string_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))
