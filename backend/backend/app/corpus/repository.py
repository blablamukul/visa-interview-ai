from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from typing import Protocol

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import (
    CorpusCurationEvent,
    CorpusHeuristic,
    CorpusHeuristicEvidence,
    CorpusOutcome,
    CorpusPipelineRun,
    CorpusPost,
    CorpusQuestion,
    CorpusQuestionArchetype,
    CorpusTip,
    QuestionBankEntry,
)
from backend.app.models.base import utcnow

from .schemas import (
    ConfidenceTier,
    CorpusHeuristicPage,
    CorpusHeuristicResponse,
    CorpusOutcomePage,
    CorpusOutcomeResponse,
    CorpusPostPage,
    CorpusPostResponse,
    CorpusQuestionPage,
    CorpusQuestionResponse,
    CorpusSummaryResponse,
    CorpusTipPage,
    CorpusTipResponse,
    ExtractionStatus,
    HeuristicDirection,
    HeuristicEvidenceResponse,
    PipelineRunSummary,
    PostType,
    QuestionEvidenceResponse,
)
from .schemas import (
    CorpusOutcome as OutcomeValue,
)


class CorpusEntityNotFoundError(LookupError):
    def __init__(self, entity_type: str, entity_id: str) -> None:
        super().__init__(f"{entity_type} not found")
        self.entity_type = entity_type
        self.entity_id = entity_id


class CorpusCurationConflictError(RuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message)


class CorpusAdminService(Protocol):
    async def get_summary(self) -> CorpusSummaryResponse: ...

    async def list_posts(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        post_type: PostType | None,
        subreddit: str | None,
        extraction_status: ExtractionStatus | None,
        source_platform: str | None,
        created_from: date | None,
        created_to: date | None,
    ) -> CorpusPostPage: ...

    async def list_questions(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        topic: str | None,
        active: bool | None,
        evidence_limit: int,
    ) -> CorpusQuestionPage: ...

    async def set_question_active(
        self,
        question_id: str,
        *,
        active: bool,
        actor_user_id: str,
    ) -> CorpusQuestionResponse: ...

    async def list_heuristics(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        topic: str | None,
        confidence_tier: ConfidenceTier | None,
        direction: HeuristicDirection | None,
        killed: bool | None,
        evidence_limit: int,
    ) -> CorpusHeuristicPage: ...

    async def set_heuristic_tier(
        self,
        heuristic_id: str,
        *,
        confidence_tier: ConfidenceTier,
        actor_user_id: str,
    ) -> CorpusHeuristicResponse: ...

    async def set_heuristic_killed(
        self,
        heuristic_id: str,
        *,
        killed: bool,
        reason: str,
        actor_user_id: str,
    ) -> CorpusHeuristicResponse: ...

    async def list_tips(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        topic: str | None,
        post_from: date | None,
        post_to: date | None,
    ) -> CorpusTipPage: ...

    async def list_outcomes(
        self,
        *,
        page: int,
        page_size: int,
        outcome: OutcomeValue | None,
        consulate: str | None,
        security_questions_present: bool | None,
        interview_from: date | None,
        interview_to: date | None,
    ) -> CorpusOutcomePage: ...


ServiceDependency = Callable[[], CorpusAdminService | Awaitable[CorpusAdminService]]


class SqlAlchemyCorpusAdminService:
    """Read and curate corpus aggregates through one request-scoped session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_summary(self) -> CorpusSummaryResponse:
        counts = (
            (
                await self._session.execute(
                    select(
                        _count(CorpusPost.id).label("post_count"),
                        _count(
                            CorpusPost.id,
                            CorpusPost.extraction_status == "succeeded",
                        ).label("extracted_post_count"),
                        _count(CorpusQuestion.id).label("raw_question_count"),
                        _count(CorpusQuestionArchetype.id).label("question_count"),
                        _count(
                            CorpusQuestionArchetype.id,
                            CorpusQuestionArchetype.active.is_(True),
                        ).label("active_question_count"),
                        _count(CorpusHeuristic.id).label("heuristic_count"),
                        _count(
                            CorpusHeuristic.id,
                            CorpusHeuristic.killed.is_(False),
                        ).label("active_heuristic_count"),
                        _count(
                            CorpusHeuristic.id,
                            CorpusHeuristic.killed.is_(False),
                            CorpusHeuristic.confidence_tier.in_(("high", "medium")),
                        ).label("medium_high_heuristic_count"),
                        _count(
                            CorpusHeuristic.id,
                            CorpusHeuristic.killed.is_(True),
                        ).label("killed_heuristic_count"),
                        _count(CorpusTip.id).label("tip_count"),
                        _count(CorpusOutcome.id).label("outcome_count"),
                    )
                )
            )
            .mappings()
            .one()
        )
        latest_run = await self._session.scalar(
            select(CorpusPipelineRun)
            .order_by(CorpusPipelineRun.started_at.desc(), CorpusPipelineRun.id.desc())
            .limit(1)
        )
        return CorpusSummaryResponse(
            post_count=int(counts["post_count"]),
            extracted_post_count=int(counts["extracted_post_count"]),
            raw_question_count=int(counts["raw_question_count"]),
            question_count=int(counts["question_count"]),
            active_question_count=int(counts["active_question_count"]),
            heuristic_count=int(counts["heuristic_count"]),
            active_heuristic_count=int(counts["active_heuristic_count"]),
            medium_high_heuristic_count=int(counts["medium_high_heuristic_count"]),
            killed_heuristic_count=int(counts["killed_heuristic_count"]),
            tip_count=int(counts["tip_count"]),
            outcome_count=int(counts["outcome_count"]),
            latest_pipeline_run=(
                PipelineRunSummary(
                    id=latest_run.id,
                    run_kind=latest_run.run_kind,
                    status=latest_run.status,
                    counters=_json_object(latest_run.counters),
                    cost_microusd=latest_run.cost_microusd,
                    started_at=latest_run.started_at,
                    completed_at=latest_run.completed_at,
                )
                if latest_run is not None
                else None
            ),
        )

    async def list_posts(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        post_type: PostType | None,
        subreddit: str | None,
        extraction_status: ExtractionStatus | None,
        source_platform: str | None,
        created_from: date | None,
        created_to: date | None,
    ) -> CorpusPostPage:
        filters = []
        if term := _optional_text(q):
            pattern = _contains_pattern(term)
            filters.append(
                or_(
                    CorpusPost.title.ilike(pattern, escape="\\"),
                    CorpusPost.sanitized_text.ilike(pattern, escape="\\"),
                    CorpusPost.source_id.ilike(pattern, escape="\\"),
                )
            )
        if post_type is not None:
            filters.append(CorpusPost.post_type == post_type)
        if value := _optional_text(subreddit):
            filters.append(func.lower(CorpusPost.subreddit) == value.casefold())
        if extraction_status is not None:
            filters.append(CorpusPost.extraction_status == extraction_status)
        if value := _optional_text(source_platform):
            filters.append(func.lower(CorpusPost.source_platform) == value.casefold())
        if created_from is not None:
            filters.append(func.date(CorpusPost.source_created_at) >= created_from)
        if created_to is not None:
            filters.append(func.date(CorpusPost.source_created_at) <= created_to)

        total = await self._total(CorpusPost.id, filters)
        rows = (
            await self._session.scalars(
                select(CorpusPost)
                .where(*filters)
                .order_by(CorpusPost.source_created_at.desc(), CorpusPost.id.desc())
                .offset(_offset(page, page_size))
                .limit(page_size)
            )
        ).all()
        return CorpusPostPage(
            items=[_post_response(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def list_questions(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        topic: str | None,
        active: bool | None,
        evidence_limit: int,
    ) -> CorpusQuestionPage:
        filters = []
        if term := _optional_text(q):
            pattern = _contains_pattern(term)
            filters.append(
                or_(
                    CorpusQuestionArchetype.canonical_question.ilike(pattern, escape="\\"),
                    CorpusQuestionArchetype.topic.ilike(pattern, escape="\\"),
                )
            )
        if value := _optional_text(topic):
            filters.append(func.lower(CorpusQuestionArchetype.topic) == value.casefold())
        if active is not None:
            filters.append(CorpusQuestionArchetype.active.is_(active))

        total = await self._total(CorpusQuestionArchetype.id, filters)
        evidence_count = (
            select(func.count(CorpusQuestion.id))
            .where(CorpusQuestion.archetype_id == CorpusQuestionArchetype.id)
            .correlate(CorpusQuestionArchetype)
            .scalar_subquery()
        )
        rows = (
            await self._session.execute(
                select(CorpusQuestionArchetype, evidence_count.label("evidence_count"))
                .where(*filters)
                .order_by(
                    CorpusQuestionArchetype.active.desc(),
                    CorpusQuestionArchetype.weighted_frequency.desc(),
                    CorpusQuestionArchetype.canonical_question,
                    CorpusQuestionArchetype.id,
                )
                .offset(_offset(page, page_size))
                .limit(page_size)
            )
        ).all()
        evidence = await self._question_evidence_by_archetype(
            [question.id for question, _ in rows],
            evidence_limit=evidence_limit,
        )
        return CorpusQuestionPage(
            items=[
                _question_response(
                    question,
                    evidence_count=int(item_evidence_count),
                    evidence=evidence.get(question.id, ()),
                )
                for question, item_evidence_count in rows
            ],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def set_question_active(
        self,
        question_id: str,
        *,
        active: bool,
        actor_user_id: str,
    ) -> CorpusQuestionResponse:
        try:
            row = await self._session.scalar(
                select(CorpusQuestionArchetype)
                .where(CorpusQuestionArchetype.id == question_id)
                .with_for_update()
            )
            if row is None:
                raise CorpusEntityNotFoundError("question", question_id)
            bank_entries = await self._linked_question_bank_entries(row)
            bank_matches = all(
                entry.active is (active and entry.version == row.question_bank_version)
                for entry in bank_entries
            )
            if row.active is active and bank_matches:
                state = "active" if active else "inactive"
                raise CorpusCurationConflictError(f"Question is already {state}.")
            before = _question_snapshot(row, bank_entries)
            row.active = active
            row.updated_at = utcnow()
            for entry in bank_entries:
                entry.active = active and entry.version == row.question_bank_version
            self._session.add(
                CorpusCurationEvent(
                    entity_type="question_archetype",
                    entity_id=row.id,
                    action="activated" if active else "deactivated",
                    actor_user_id=actor_user_id,
                    before_json=before,
                    after_json=_question_snapshot(row, bank_entries),
                )
            )
            await self._session.commit()
        except (CorpusEntityNotFoundError, CorpusCurationConflictError):
            await self._session.rollback()
            raise
        except Exception:
            await self._session.rollback()
            raise
        return await self._question_detail(row)

    async def list_heuristics(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        topic: str | None,
        confidence_tier: ConfidenceTier | None,
        direction: HeuristicDirection | None,
        killed: bool | None,
        evidence_limit: int,
    ) -> CorpusHeuristicPage:
        filters = []
        if term := _optional_text(q):
            pattern = _contains_pattern(term)
            filters.append(
                or_(
                    CorpusHeuristic.claim.ilike(pattern, escape="\\"),
                    CorpusHeuristic.topic.ilike(pattern, escape="\\"),
                )
            )
        if value := _optional_text(topic):
            filters.append(func.lower(CorpusHeuristic.topic) == value.casefold())
        if confidence_tier is not None:
            filters.append(CorpusHeuristic.confidence_tier == confidence_tier)
        if direction is not None:
            filters.append(CorpusHeuristic.direction == direction)
        if killed is not None:
            filters.append(CorpusHeuristic.killed.is_(killed))

        total = await self._total(CorpusHeuristic.id, filters)
        evidence_count = (
            select(func.count(CorpusHeuristicEvidence.id))
            .where(CorpusHeuristicEvidence.heuristic_id == CorpusHeuristic.id)
            .correlate(CorpusHeuristic)
            .scalar_subquery()
        )
        tier_order = case(
            (CorpusHeuristic.confidence_tier == "high", 0),
            (CorpusHeuristic.confidence_tier == "medium", 1),
            else_=2,
        )
        rows = (
            await self._session.execute(
                select(CorpusHeuristic, evidence_count.label("evidence_count"))
                .where(*filters)
                .order_by(
                    CorpusHeuristic.killed.asc(),
                    tier_order,
                    CorpusHeuristic.corroboration_count.desc(),
                    CorpusHeuristic.id,
                )
                .offset(_offset(page, page_size))
                .limit(page_size)
            )
        ).all()
        evidence = await self._evidence_by_heuristic(
            [heuristic.id for heuristic, _ in rows],
            evidence_limit=evidence_limit,
        )
        return CorpusHeuristicPage(
            items=[
                _heuristic_response(
                    heuristic,
                    evidence_count=int(item_evidence_count),
                    evidence=evidence.get(heuristic.id, ()),
                )
                for heuristic, item_evidence_count in rows
            ],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def set_heuristic_tier(
        self,
        heuristic_id: str,
        *,
        confidence_tier: ConfidenceTier,
        actor_user_id: str,
    ) -> CorpusHeuristicResponse:
        try:
            row = await self._locked_heuristic(heuristic_id)
            if row.manual_tier_override == confidence_tier:
                raise CorpusCurationConflictError(
                    f"Heuristic already has the {confidence_tier} manual tier."
                )
            before = _heuristic_snapshot(row)
            row.manual_tier_override = confidence_tier
            row.confidence_tier = confidence_tier
            row.curated_by_user_id = actor_user_id
            row.curated_at = utcnow()
            row.updated_at = row.curated_at
            self._session.add(
                CorpusCurationEvent(
                    entity_type="heuristic",
                    entity_id=row.id,
                    action="tier_changed",
                    actor_user_id=actor_user_id,
                    before_json=before,
                    after_json=_heuristic_snapshot(row),
                )
            )
            await self._session.commit()
        except (CorpusEntityNotFoundError, CorpusCurationConflictError):
            await self._session.rollback()
            raise
        except Exception:
            await self._session.rollback()
            raise
        return await self._heuristic_detail(row)

    async def set_heuristic_killed(
        self,
        heuristic_id: str,
        *,
        killed: bool,
        reason: str,
        actor_user_id: str,
    ) -> CorpusHeuristicResponse:
        try:
            row = await self._locked_heuristic(heuristic_id)
            if row.killed is killed:
                state = "killed" if killed else "active"
                raise CorpusCurationConflictError(f"Heuristic is already {state}.")
            before = _heuristic_snapshot(row)
            row.killed = killed
            row.kill_reason = reason if killed else None
            row.curated_by_user_id = actor_user_id
            row.curated_at = utcnow()
            row.updated_at = row.curated_at
            after = _heuristic_snapshot(row)
            after["curation_reason"] = reason
            self._session.add(
                CorpusCurationEvent(
                    entity_type="heuristic",
                    entity_id=row.id,
                    action="killed" if killed else "revived",
                    actor_user_id=actor_user_id,
                    before_json=before,
                    after_json=after,
                )
            )
            await self._session.commit()
        except (CorpusEntityNotFoundError, CorpusCurationConflictError):
            await self._session.rollback()
            raise
        except Exception:
            await self._session.rollback()
            raise
        return await self._heuristic_detail(row)

    async def list_tips(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None,
        topic: str | None,
        post_from: date | None,
        post_to: date | None,
    ) -> CorpusTipPage:
        filters = []
        if term := _optional_text(q):
            pattern = _contains_pattern(term)
            filters.append(
                or_(
                    CorpusTip.advice.ilike(pattern, escape="\\"),
                    CorpusTip.topic.ilike(pattern, escape="\\"),
                )
            )
        if value := _optional_text(topic):
            filters.append(func.lower(CorpusTip.topic) == value.casefold())
        if post_from is not None:
            filters.append(CorpusTip.post_date >= post_from)
        if post_to is not None:
            filters.append(CorpusTip.post_date <= post_to)

        total = await self._total(CorpusTip.id, filters)
        rows = (
            await self._session.scalars(
                select(CorpusTip)
                .where(*filters)
                .order_by(CorpusTip.post_date.desc(), CorpusTip.id.desc())
                .offset(_offset(page, page_size))
                .limit(page_size)
            )
        ).all()
        return CorpusTipPage(
            items=[_tip_response(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def list_outcomes(
        self,
        *,
        page: int,
        page_size: int,
        outcome: OutcomeValue | None,
        consulate: str | None,
        security_questions_present: bool | None,
        interview_from: date | None,
        interview_to: date | None,
    ) -> CorpusOutcomePage:
        filters = []
        if outcome is not None:
            filters.append(CorpusOutcome.outcome == outcome)
        if value := _optional_text(consulate):
            filters.append(func.lower(CorpusOutcome.consulate) == value.casefold())
        if security_questions_present is not None:
            filters.append(CorpusOutcome.security_questions_present.is_(security_questions_present))
        if interview_from is not None:
            filters.append(CorpusOutcome.interview_month >= interview_from)
        if interview_to is not None:
            filters.append(CorpusOutcome.interview_month <= interview_to)

        total = await self._total(CorpusOutcome.id, filters)
        rows = (
            await self._session.scalars(
                select(CorpusOutcome)
                .where(*filters)
                .order_by(
                    CorpusOutcome.interview_month.desc().nullslast(),
                    CorpusOutcome.post_date.desc(),
                    CorpusOutcome.id.desc(),
                )
                .offset(_offset(page, page_size))
                .limit(page_size)
            )
        ).all()
        return CorpusOutcomePage(
            items=[_outcome_response(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def _question_detail(
        self,
        row: CorpusQuestionArchetype,
    ) -> CorpusQuestionResponse:
        evidence_count = int(
            await self._session.scalar(
                select(func.count(CorpusQuestion.id)).where(CorpusQuestion.archetype_id == row.id)
            )
            or 0
        )
        evidence = await self._question_evidence_by_archetype([row.id], evidence_limit=25)
        return _question_response(
            row,
            evidence_count=evidence_count,
            evidence=evidence.get(row.id, ()),
        )

    async def _linked_question_bank_entries(
        self,
        row: CorpusQuestionArchetype,
    ) -> tuple[QuestionBankEntry, ...]:
        has_entry_id = row.question_bank_entry_id is not None
        has_entry_version = row.question_bank_version is not None
        if not has_entry_id and not has_entry_version:
            return ()
        if has_entry_id != has_entry_version:
            raise CorpusCurationConflictError(
                "Question has an incomplete question-bank link and cannot be curated safely."
            )
        entries = (
            await self._session.scalars(
                select(QuestionBankEntry)
                .where(
                    QuestionBankEntry.id == row.question_bank_entry_id,
                )
                .order_by(QuestionBankEntry.version)
                .with_for_update()
            )
        ).all()
        if not any(entry.version == row.question_bank_version for entry in entries):
            raise CorpusCurationConflictError(
                "Linked question-bank entry is unavailable; no curation change was applied."
            )
        return tuple(entries)

    async def _total(self, column, filters: Sequence[object]) -> int:
        statement = select(func.count(column)).where(*filters)
        return int(await self._session.scalar(statement) or 0)

    async def _locked_heuristic(self, heuristic_id: str) -> CorpusHeuristic:
        row = await self._session.scalar(
            select(CorpusHeuristic).where(CorpusHeuristic.id == heuristic_id).with_for_update()
        )
        if row is None:
            raise CorpusEntityNotFoundError("heuristic", heuristic_id)
        return row

    async def _heuristic_detail(self, row: CorpusHeuristic) -> CorpusHeuristicResponse:
        evidence_count = int(
            await self._session.scalar(
                select(func.count(CorpusHeuristicEvidence.id)).where(
                    CorpusHeuristicEvidence.heuristic_id == row.id
                )
            )
            or 0
        )
        evidence = await self._evidence_by_heuristic([row.id], evidence_limit=25)
        return _heuristic_response(
            row,
            evidence_count=evidence_count,
            evidence=evidence.get(row.id, ()),
        )

    async def _question_evidence_by_archetype(
        self,
        archetype_ids: Sequence[str],
        *,
        evidence_limit: int,
    ) -> dict[str, tuple[QuestionEvidenceResponse, ...]]:
        if not archetype_ids or evidence_limit <= 0:
            return {}
        ranked = (
            select(
                CorpusQuestion.id.label("id"),
                CorpusQuestion.archetype_id.label("archetype_id"),
                CorpusQuestion.source_post_id.label("source_post_id"),
                CorpusQuestion.source_url.label("source_url"),
                CorpusQuestion.evidence_quote.label("evidence_quote"),
                CorpusQuestion.post_date.label("post_date"),
                CorpusQuestion.consulate.label("consulate"),
                CorpusQuestion.typical_position.label("typical_position"),
                func.row_number()
                .over(
                    partition_by=CorpusQuestion.archetype_id,
                    order_by=(CorpusQuestion.post_date.desc(), CorpusQuestion.id),
                )
                .label("evidence_rank"),
            )
            .where(CorpusQuestion.archetype_id.in_(archetype_ids))
            .subquery()
        )
        rows = (
            (
                await self._session.execute(
                    select(ranked)
                    .where(ranked.c.evidence_rank <= evidence_limit)
                    .order_by(ranked.c.archetype_id, ranked.c.evidence_rank)
                )
            )
            .mappings()
            .all()
        )
        grouped: defaultdict[str, list[QuestionEvidenceResponse]] = defaultdict(list)
        for evidence in rows:
            archetype_id = evidence["archetype_id"]
            if not isinstance(archetype_id, str):
                continue
            grouped[archetype_id].append(
                QuestionEvidenceResponse(
                    id=evidence["id"],
                    source_post_id=evidence["source_post_id"],
                    source_url=evidence["source_url"],
                    evidence_quote=evidence["evidence_quote"],
                    post_date=evidence["post_date"],
                    consulate=evidence["consulate"],
                    typical_position=evidence["typical_position"],
                )
            )
        return {key: tuple(value) for key, value in grouped.items()}

    async def _evidence_by_heuristic(
        self,
        heuristic_ids: Sequence[str],
        *,
        evidence_limit: int,
    ) -> dict[str, tuple[HeuristicEvidenceResponse, ...]]:
        if not heuristic_ids or evidence_limit <= 0:
            return {}
        credibility = case(
            (CorpusHeuristicEvidence.source_kind == "officer_stated", 0),
            (CorpusHeuristicEvidence.source_kind == "ama_expert", 1),
            (CorpusHeuristicEvidence.source_kind == "commenter_diagnosis", 2),
            else_=3,
        )
        ranked = (
            select(
                CorpusHeuristicEvidence.id.label("id"),
                CorpusHeuristicEvidence.heuristic_id.label("heuristic_id"),
                CorpusHeuristicEvidence.source_post_id.label("source_post_id"),
                CorpusHeuristicEvidence.source_url.label("source_url"),
                CorpusHeuristicEvidence.source_kind.label("source_kind"),
                CorpusHeuristicEvidence.evidence_quotes.label("evidence_quotes"),
                CorpusHeuristicEvidence.post_outcome.label("post_outcome"),
                CorpusHeuristicEvidence.post_date.label("post_date"),
                CorpusHeuristicEvidence.direction.label("direction"),
                CorpusHeuristicEvidence.topic.label("topic"),
                CorpusHeuristicEvidence.profile_conditions.label("profile_conditions"),
                CorpusHeuristicEvidence.trigger_pattern.label("trigger_pattern"),
                func.row_number()
                .over(
                    partition_by=CorpusHeuristicEvidence.heuristic_id,
                    order_by=(
                        credibility,
                        CorpusHeuristicEvidence.post_date.desc(),
                        CorpusHeuristicEvidence.id,
                    ),
                )
                .label("evidence_rank"),
            )
            .where(CorpusHeuristicEvidence.heuristic_id.in_(heuristic_ids))
            .subquery()
        )
        rows = (
            (
                await self._session.execute(
                    select(ranked)
                    .where(ranked.c.evidence_rank <= evidence_limit)
                    .order_by(ranked.c.heuristic_id, ranked.c.evidence_rank)
                )
            )
            .mappings()
            .all()
        )
        grouped: defaultdict[str, list[HeuristicEvidenceResponse]] = defaultdict(list)
        for evidence in rows:
            heuristic_id = evidence["heuristic_id"]
            if not isinstance(heuristic_id, str):
                continue
            grouped[heuristic_id].append(
                HeuristicEvidenceResponse(
                    id=evidence["id"],
                    source_post_id=evidence["source_post_id"],
                    source_url=evidence["source_url"],
                    source_kind=evidence["source_kind"],
                    evidence_quotes=_string_list(evidence["evidence_quotes"]),
                    post_outcome=evidence["post_outcome"],
                    post_date=evidence["post_date"],
                    direction=evidence["direction"],
                    topic=evidence["topic"],
                    profile_conditions=_json_object(evidence["profile_conditions"]),
                    trigger_pattern=_json_object(evidence["trigger_pattern"]),
                )
            )
        return {key: tuple(value) for key, value in grouped.items()}


def _count(column, *criteria):
    statement = select(func.count(column))
    if criteria:
        statement = statement.where(*criteria)
    return statement.scalar_subquery()


def _offset(page: int, page_size: int) -> int:
    return (page - 1) * page_size


def _optional_text(value: str | None) -> str | None:
    normalized = value.strip() if value else ""
    return normalized or None


def _contains_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _json_object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _object_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [_json_object(item) for item in value if isinstance(item, dict)]


def _post_response(row: CorpusPost) -> CorpusPostResponse:
    return CorpusPostResponse(
        id=row.id,
        source_platform=row.source_platform,
        source_id=row.source_id,
        source_url=row.source_url,
        subreddit=row.subreddit,
        title=row.title,
        sanitized_text=row.sanitized_text,
        top_comments=_object_list(row.top_comments),
        post_type=row.post_type,
        relevance_score=float(row.relevance_score),
        score=row.score,
        comment_count=row.comment_count,
        source_created_at=row.source_created_at,
        harvest_date=row.harvest_date,
        last_harvested_at=row.last_harvested_at,
        pii_scrub_version=row.pii_scrub_version,
        source_metadata=_json_object(row.source_metadata),
        extraction_status=row.extraction_status,
        extraction_attempts=row.extraction_attempts,
        extracted_at=row.extracted_at,
    )


def _question_response(
    row: CorpusQuestionArchetype,
    *,
    evidence_count: int,
    evidence: Sequence[QuestionEvidenceResponse],
) -> CorpusQuestionResponse:
    return CorpusQuestionResponse(
        id=row.id,
        visa_type=row.visa_type,
        version=row.version,
        canonical_question=row.canonical_question,
        topic=row.topic,
        phrasing_variants=_string_list(row.phrasing_variants),
        frequency_count=row.frequency_count,
        source_post_count=row.source_post_count,
        weighted_frequency=float(row.weighted_frequency),
        position_distribution=_json_object(row.position_distribution),
        followup_distribution=_json_object(row.followup_distribution),
        era_distribution=_json_object(row.era_distribution),
        active=row.active,
        question_bank_entry_id=row.question_bank_entry_id,
        question_bank_version=row.question_bank_version,
        created_at=row.created_at,
        updated_at=row.updated_at,
        evidence_count=evidence_count,
        evidence=list(evidence),
    )


def _heuristic_response(
    row: CorpusHeuristic,
    *,
    evidence_count: int,
    evidence: Sequence[HeuristicEvidenceResponse],
) -> CorpusHeuristicResponse:
    return CorpusHeuristicResponse(
        id=row.id,
        claim=row.claim,
        direction=row.direction,
        topic=row.topic,
        profile_conditions=_json_object(row.profile_conditions),
        trigger_pattern=_json_object(row.trigger_pattern),
        corroboration_count=row.corroboration_count,
        source_post_count=row.source_post_count,
        direction_consistency=float(row.direction_consistency),
        source_kind_counts=_json_object(row.source_kind_counts),
        era_distribution=_json_object(row.era_distribution),
        automated_confidence_tier=row.automated_confidence_tier,
        manual_tier_override=row.manual_tier_override,
        confidence_tier=row.confidence_tier,
        killed=row.killed,
        kill_reason=row.kill_reason,
        curated_by_user_id=row.curated_by_user_id,
        curated_at=row.curated_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        evidence_count=evidence_count,
        evidence=list(evidence),
    )


def _tip_response(row: CorpusTip) -> CorpusTipResponse:
    return CorpusTipResponse(
        id=row.id,
        source_post_id=row.source_post_id,
        source_url=row.source_url,
        advice=row.advice,
        topic=row.topic,
        applies_to_profile=_json_object(row.applies_to_profile),
        quality_signals=_json_object(row.quality_signals),
        evidence_quotes=_string_list(row.evidence_quotes),
        post_date=row.post_date,
        created_at=row.created_at,
    )


def _outcome_response(row: CorpusOutcome) -> CorpusOutcomeResponse:
    return CorpusOutcomeResponse(
        id=row.id,
        source_post_id=row.source_post_id,
        source_url=row.source_url,
        evidence_quote=row.evidence_quote,
        profile_sketch=_json_object(row.profile_sketch),
        consulate=row.consulate,
        interview_month=row.interview_month,
        outcome=row.outcome,
        refusal_reason_stated=row.refusal_reason_stated,
        security_questions_present=row.security_questions_present,
        duration_hint=row.duration_hint,
        post_date=row.post_date,
        created_at=row.created_at,
    )


def _question_snapshot(
    row: CorpusQuestionArchetype,
    bank_entries: Sequence[QuestionBankEntry],
) -> dict[str, object]:
    linked_entry = next(
        (entry for entry in bank_entries if entry.version == row.question_bank_version),
        None,
    )
    return {
        "active": row.active,
        "question_bank_entry_id": row.question_bank_entry_id,
        "question_bank_version": row.question_bank_version,
        "question_bank_active": linked_entry.active if linked_entry is not None else None,
        "question_bank_versions": {str(entry.version): entry.active for entry in bank_entries},
        "updated_at": row.updated_at.isoformat(),
    }


def _heuristic_snapshot(row: CorpusHeuristic) -> dict[str, object]:
    return {
        "automated_confidence_tier": row.automated_confidence_tier,
        "manual_tier_override": row.manual_tier_override,
        "confidence_tier": row.confidence_tier,
        "killed": row.killed,
        "kill_reason": row.kill_reason,
        "curated_by_user_id": row.curated_by_user_id,
        "curated_at": row.curated_at.isoformat() if row.curated_at else None,
        "updated_at": row.updated_at.isoformat(),
    }


__all__ = [
    "CorpusAdminService",
    "CorpusCurationConflictError",
    "CorpusEntityNotFoundError",
    "ServiceDependency",
    "SqlAlchemyCorpusAdminService",
]
