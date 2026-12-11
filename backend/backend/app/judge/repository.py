from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from math import ceil
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.judge.evaluator import JudgeAttempt
from backend.app.models import (
    AIInvocation,
    InterviewSession,
    ModelRegistryEntry,
    PromptRegistryEntry,
    Report,
    RubricRegistryEntry,
    SessionEvent,
    SessionTurn,
)
from backend.app.models.base import new_id, utcnow
from backend.app.transcript import (
    CANONICAL_TRANSCRIPT_SCHEMA_VERSION,
    TRANSCRIPT_MODEL,
    TRANSCRIPT_OPERATION,
)

_RUNNING_STATUSES = frozenset({"deriving", "judging", "validating"})
_TERMINAL_DELIVERY_STATUSES = frozenset({"ready", "delayed", "failed"})
JUDGE_CLAIM_LEASE_SECONDS = 600


class JudgeRunInProgressError(RuntimeError):
    def __init__(self, message: str, *, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, retry_after_seconds)


@dataclass(frozen=True, slots=True)
class ReportQueueResult:
    report: Report
    should_enqueue: bool


@dataclass(frozen=True, slots=True)
class JudgeWorkBundle:
    report: Report
    session: InterviewSession
    turns: tuple[SessionTurn, ...]
    events: tuple[SessionEvent, ...]
    model: ModelRegistryEntry
    prompt: PromptRegistryEntry
    rubric: RubricRegistryEntry


class SqlAlchemyJudgeRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def queue_report(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> ReportQueueResult:
        session = await self._eligible_session(
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        existing = await self._report_for_session(
            session_id,
            org_id=org_id,
            user_id=user_id,
        )
        if existing is not None:
            return ReportQueueResult(
                report=existing,
                should_enqueue=(existing.status == "queued" and existing.task_enqueued_at is None),
            )
        report = Report(
            org_id=org_id,
            user_id=user_id,
            session_id=session_id,
            status="queued" if session.recording_manifest else "delayed",
            error_code=None if session.recording_manifest else "recording_unavailable",
            error_detail=(
                None
                if session.recording_manifest
                else "The interview recording is not ready for referenced judgment."
            ),
        )
        self._db.add(report)
        await self._commit()
        return ReportQueueResult(
            report=report,
            should_enqueue=bool(session.recording_manifest),
        )

    async def retry_report(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> ReportQueueResult:
        session = await self._eligible_session(
            session_id=session_id,
            org_id=org_id,
            user_id=user_id,
        )
        report = await self._report_for_session(
            session_id,
            org_id=org_id,
            user_id=user_id,
            for_update=True,
        )
        if report is None:
            return await self.queue_report(
                session_id=session_id,
                org_id=org_id,
                user_id=user_id,
            )
        if report.status == "queued" and report.task_enqueued_at is None:
            await self._db.commit()
            return ReportQueueResult(report=report, should_enqueue=True)
        if report.status != "delayed" or not session.recording_manifest:
            await self._db.commit()
            return ReportQueueResult(report=report, should_enqueue=False)
        report.status = "queued"
        report.error_code = None
        report.error_detail = None
        report.task_enqueued_at = None
        report.updated_at = utcnow()
        await self._commit()
        return ReportQueueResult(report=report, should_enqueue=True)

    async def mark_task_enqueued(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
    ) -> None:
        report = await self._get_report(
            report_id,
            org_id=org_id,
            user_id=user_id,
            for_update=True,
        )
        if report.status != "queued":
            await self._db.rollback()
            return
        report.task_enqueued_at = utcnow()
        report.updated_at = utcnow()
        await self._commit()

    async def mark_dispatch_delayed(
        self,
        report_id: str,
        exc: BaseException,
        *,
        org_id: str,
        user_id: str,
    ) -> None:
        report = await self._get_report(
            report_id,
            org_id=org_id,
            user_id=user_id,
            for_update=True,
        )
        if report.status != "queued":
            await self._db.rollback()
            return
        report.status = "delayed"
        report.error_code = "judge_dispatch_failed"
        report.error_detail = _safe_error(exc)
        report.updated_at = utcnow()
        await self._commit()

    async def claim(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
        lease_seconds: int = JUDGE_CLAIM_LEASE_SECONDS,
    ) -> Report | None:
        report = (
            await self._db.execute(
                select(Report)
                .where(
                    Report.id == report_id,
                    Report.session_id == session_id,
                    Report.org_id == org_id,
                    Report.user_id == user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if report is None:
            raise LookupError("queued report not found")
        if report.status in _TERMINAL_DELIVERY_STATUSES:
            await self._db.rollback()
            return None
        now = utcnow()
        if (
            report.status in _RUNNING_STATUSES
            and report.started_at is not None
            and report.started_at > now - timedelta(seconds=lease_seconds)
        ):
            retry_after_seconds = max(
                1,
                ceil((report.started_at + timedelta(seconds=lease_seconds) - now).total_seconds()),
            )
            await self._db.rollback()
            raise JudgeRunInProgressError(
                "report judgment is already in progress",
                retry_after_seconds=retry_after_seconds,
            )
        report.status = "deriving"
        report.task_attempts += 1
        report.started_at = now
        report.error_code = None
        report.error_detail = None
        report.updated_at = now
        await self._commit()
        return report

    async def load_work_bundle(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> JudgeWorkBundle:
        report = (
            await self._db.execute(
                select(Report).where(
                    Report.id == report_id,
                    Report.session_id == session_id,
                    Report.org_id == org_id,
                    Report.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if report is None:
            raise LookupError("report not found")
        session = (
            await self._db.execute(
                select(InterviewSession).where(
                    InterviewSession.id == session_id,
                    InterviewSession.org_id == org_id,
                    InterviewSession.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if session is None:
            raise LookupError("interview session not found")
        turns = (
            await self._db.execute(
                select(SessionTurn)
                .where(
                    SessionTurn.session_id == session_id,
                    SessionTurn.org_id == org_id,
                )
                .order_by(SessionTurn.sequence, SessionTurn.start_ms, SessionTurn.id)
            )
        ).scalars()
        events = (
            await self._db.execute(
                select(SessionEvent)
                .where(
                    SessionEvent.session_id == session_id,
                    SessionEvent.org_id == org_id,
                )
                .order_by(SessionEvent.occurred_ms, SessionEvent.sequence, SessionEvent.id)
            )
        ).scalars()
        model = (
            (
                await self._db.execute(
                    select(ModelRegistryEntry)
                    .where(
                        ModelRegistryEntry.role == "judge",
                        ModelRegistryEntry.active.is_(True),
                        ModelRegistryEntry.kill_switched.is_(False),
                    )
                    .order_by(ModelRegistryEntry.version.desc())
                )
            )
            .scalars()
            .first()
        )
        prompt = (
            (
                await self._db.execute(
                    select(PromptRegistryEntry)
                    .where(
                        PromptRegistryEntry.prompt_key == "judge.f1",
                        PromptRegistryEntry.active.is_(True),
                    )
                    .order_by(PromptRegistryEntry.version.desc())
                )
            )
            .scalars()
            .first()
        )
        rubric = (
            (
                await self._db.execute(
                    select(RubricRegistryEntry)
                    .where(
                        RubricRegistryEntry.rubric_key == "f1",
                        RubricRegistryEntry.active.is_(True),
                    )
                    .order_by(RubricRegistryEntry.version.desc())
                )
            )
            .scalars()
            .first()
        )
        if model is None or prompt is None or rubric is None:
            raise RuntimeError("active judge model, prompt, and rubric are required")
        return JudgeWorkBundle(
            report=report,
            session=session,
            turns=tuple(turns.all()),
            events=tuple(events.all()),
            model=model,
            prompt=prompt,
            rubric=rubric,
        )

    async def mark_transcript_processing(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> None:
        session = await self._get_session(
            session_id,
            org_id=org_id,
            user_id=user_id,
        )
        session.transcript_status = "processing"
        session.transcript_model = TRANSCRIPT_MODEL
        session.updated_at = utcnow()
        await self._commit()

    async def save_canonical_transcript(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
        transcript: dict[str, Any],
    ) -> None:
        session = await self._get_session(
            session_id,
            org_id=org_id,
            user_id=user_id,
        )
        announced_outcome = _validate_canonical_transcript(
            transcript,
            session_id=session.id,
            require_announced_verdict=(
                session.status == "completed" or session.end_reason == "officer_completed"
            ),
        )
        session.canonical_transcript = transcript
        session.transcript_status = "ready"
        session.transcript_model = TRANSCRIPT_MODEL
        session.announced_verdict = announced_outcome
        session.updated_at = utcnow()
        await self._commit()

    async def mark_transcript_failed(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> None:
        session = await self._get_session(
            session_id,
            org_id=org_id,
            user_id=user_id,
        )
        session.transcript_status = "failed"
        session.transcript_model = TRANSCRIPT_MODEL
        session.updated_at = utcnow()
        await self._commit()

    async def save_metrics(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
        metrics: dict[str, Any],
        input_payload: dict[str, Any],
        model: ModelRegistryEntry,
        prompt: PromptRegistryEntry,
        rubric: RubricRegistryEntry,
    ) -> None:
        report = await self._get_report(report_id, org_id=org_id, user_id=user_id)
        report.status = "judging"
        report.derived_metrics = metrics
        report.input_sha256 = _canonical_sha256(input_payload)
        report.model_role = model.role
        report.model_registry_version = model.version
        report.model_snapshot = {
            "provider": model.provider,
            "model_id": model.model_id,
            "params": model.params,
            "fallback_chain": model.fallback_chain,
            "pricing": model.pricing,
        }
        report.prompt_key = prompt.prompt_key
        report.prompt_version = prompt.version
        report.prompt_snapshot_sha256 = prompt.content_sha256
        report.rubric_key = rubric.rubric_key
        report.rubric_version = rubric.version
        report.rubric_snapshot = rubric.definition_json
        report.rubric_snapshot_sha256 = rubric.content_sha256
        report.updated_at = utcnow()
        await self._commit()

    async def mark_validating(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
    ) -> None:
        report = await self._get_report(report_id, org_id=org_id, user_id=user_id)
        report.status = "validating"
        report.updated_at = utcnow()
        await self._commit()

    async def record_attempt(
        self,
        *,
        report: Report,
        bundle: JudgeWorkBundle,
        attempt: JudgeAttempt,
    ) -> None:
        selection = attempt.selection
        invocation = AIInvocation(
            id=new_id(),
            org_id=report.org_id,
            user_id=report.user_id,
            session_id=report.session_id,
            plan_id=bundle.session.plan_id,
            case_file_id=bundle.session.case_file_id,
            case_file_version=bundle.session.case_file_version,
            role="judge",
            operation=f"judge_attempt_{attempt.attempt_number}",
            provider=selection.provider,
            model_id=selection.model_id,
            model_registry_version=(
                selection.registry_version
                if selection.provider == bundle.model.provider
                and selection.model_id == bundle.model.model_id
                else None
            ),
            params_json=dict(selection.params),
            prompt_key=bundle.prompt.prompt_key,
            prompt_version=bundle.prompt.version,
            prompt_snapshot_sha256=bundle.prompt.content_sha256,
            input_sha256=attempt.input_sha256,
            output_sha256=attempt.output_sha256,
            input_tokens=attempt.input_tokens,
            output_tokens=attempt.output_tokens,
            cost_microusd=attempt.cost_microusd,
            latency_ms=attempt.latency_ms,
            status=attempt.status,
            error_code=attempt.error_code,
            error_detail=attempt.error_detail,
            completed_at=utcnow(),
        )
        self._db.add(invocation)
        report.provider_attempts += 1
        report.cost_microusd += attempt.cost_microusd
        report.updated_at = utcnow()
        await self._commit()

    async def complete(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
        report_json: dict[str, Any],
    ) -> Report:
        report = await self._get_report(report_id, org_id=org_id, user_id=user_id)
        report.status = "ready"
        report.report_json = report_json
        report.output_sha256 = _canonical_sha256(report_json)
        report.ready_at = utcnow()
        report.error_code = None
        report.error_detail = None
        report.updated_at = report.ready_at
        await self._commit()
        return report

    async def delay(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
        code: str,
        detail: str,
    ) -> None:
        report = await self._get_report(report_id, org_id=org_id, user_id=user_id)
        report.status = "delayed"
        report.error_code = code[:128]
        report.error_detail = " ".join(detail.split())[:1_000]
        report.updated_at = utcnow()
        await self._commit()

    async def get_for_owner(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> Report | None:
        return (
            await self._db.execute(
                select(Report).where(
                    Report.session_id == session_id,
                    Report.org_id == org_id,
                    Report.user_id == user_id,
                )
            )
        ).scalar_one_or_none()

    async def get_report(
        self,
        *,
        report_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> Report:
        report = (
            await self._db.execute(
                select(Report).where(
                    Report.id == report_id,
                    Report.session_id == session_id,
                    Report.org_id == org_id,
                    Report.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if report is None:
            raise LookupError("report not found")
        return report

    async def _eligible_session(
        self,
        *,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> InterviewSession:
        session = (
            await self._db.execute(
                select(InterviewSession).where(
                    InterviewSession.id == session_id,
                    InterviewSession.org_id == org_id,
                    InterviewSession.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if session is None:
            raise LookupError("interview session not found")
        if session.status not in {"completed", "partial"}:
            raise ValueError("only completed or partial interviews can be judged")
        return session

    async def _get_session(
        self,
        session_id: str,
        *,
        org_id: str,
        user_id: str,
    ) -> InterviewSession:
        session = (
            await self._db.execute(
                select(InterviewSession).where(
                    InterviewSession.id == session_id,
                    InterviewSession.org_id == org_id,
                    InterviewSession.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if session is None:
            raise LookupError("interview session not found")
        return session

    async def _report_for_session(
        self,
        session_id: str,
        *,
        org_id: str,
        user_id: str,
        for_update: bool = False,
    ) -> Report | None:
        statement = select(Report).where(
            Report.session_id == session_id,
            Report.org_id == org_id,
            Report.user_id == user_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self._db.execute(statement)).scalar_one_or_none()

    async def _get_report(
        self,
        report_id: str,
        *,
        org_id: str,
        user_id: str,
        for_update: bool = False,
    ) -> Report:
        statement = select(Report).where(
            Report.id == report_id,
            Report.org_id == org_id,
            Report.user_id == user_id,
        )
        if for_update:
            statement = statement.with_for_update()
        report = (await self._db.execute(statement)).scalar_one_or_none()
        if report is None:
            raise LookupError("report not found")
        return report

    async def _commit(self) -> None:
        try:
            await self._db.flush()
            await self._db.commit()
        except BaseException:
            await self._db.rollback()
            raise


def _canonical_sha256(value: Any) -> str:
    rendered = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(rendered).hexdigest()


def _validate_canonical_transcript(
    transcript: Mapping[str, Any],
    *,
    session_id: str,
    require_announced_verdict: bool,
) -> str | None:
    if transcript.get("schema_version") != CANONICAL_TRANSCRIPT_SCHEMA_VERSION:
        raise ValueError("canonical transcript schema_version is invalid")
    if transcript.get("session_id") != session_id:
        raise ValueError("canonical transcript session_id does not match the session")
    turns = transcript.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ValueError("canonical transcript has no spoken turns")
    engine = transcript.get("engine")
    if not isinstance(engine, Mapping):
        raise ValueError("canonical transcript engine metadata is missing")
    if engine.get("model") != TRANSCRIPT_MODEL or engine.get("operation") != TRANSCRIPT_OPERATION:
        raise ValueError("canonical transcript engine metadata is invalid")

    announced = transcript.get("announced_verdict")
    if announced is None:
        if require_announced_verdict:
            raise ValueError("completed interview canonical transcript has no spoken verdict")
        return None
    if not isinstance(announced, Mapping):
        raise ValueError("canonical transcript announced_verdict is invalid")
    outcome = announced.get("outcome")
    if outcome not in {"approved", "refused_214b"}:
        raise ValueError("canonical transcript announced verdict outcome is invalid")
    return str(outcome)


def _safe_error(exc: BaseException) -> str:
    return f"Judge task dispatch failed ({type(exc).__name__})."
