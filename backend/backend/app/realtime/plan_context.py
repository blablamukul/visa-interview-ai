from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import (
    CaseFileVersion as StoredCaseFileVersion,
)
from backend.app.models import (
    InterviewPlan as StoredInterviewPlan,
)
from backend.app.models import (
    Persona as StoredPersona,
)
from backend.app.planner import InterviewPlan, assemble_officer_prompt


class RealtimePlanContextError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class RealtimePlanContext:
    plan: InterviewPlan
    session_kind: str
    case_file_id: str
    case_file_version: int
    case_snapshot: Mapping[str, Any]
    persona_id: str
    persona_version: int
    persona_snapshot: Mapping[str, Any]
    provider_voices: Mapping[str, str]
    system_instruction: str
    prompt_snapshot: Mapping[str, Any]
    prompt_snapshot_sha256: str

    def voice_for(self, model_id: str) -> str:
        voice = self.provider_voices.get(model_id)
        if not isinstance(voice, str) or not voice.strip():
            raise RealtimePlanContextError(
                "persona_voice_unavailable",
                "The selected officer voice is not available for this model.",
            )
        return voice.strip()


class RealtimePlanContextLoader(Protocol):
    async def load(
        self,
        *,
        plan_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> RealtimePlanContext: ...


class SqlAlchemyRealtimePlanContextLoader:
    """Load one immutable plan reservation without crossing user or tenant boundaries."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def load(
        self,
        *,
        plan_id: str,
        session_id: str,
        org_id: str,
        user_id: str,
    ) -> RealtimePlanContext:
        plan_row = await self._db.scalar(
            select(StoredInterviewPlan).where(
                StoredInterviewPlan.id == plan_id,
                StoredInterviewPlan.reserved_session_id == session_id,
                StoredInterviewPlan.org_id == org_id,
                StoredInterviewPlan.user_id == user_id,
            )
        )
        if plan_row is None:
            raise RealtimePlanContextError(
                "plan_not_found",
                "The selected interview plan is unavailable for this session.",
            )
        persona_row = await self._db.scalar(
            select(StoredPersona).where(
                StoredPersona.id == plan_row.persona_id,
                StoredPersona.version == plan_row.persona_version,
            )
        )
        case_version_row = await self._db.scalar(
            select(StoredCaseFileVersion).where(
                StoredCaseFileVersion.case_file_id == plan_row.case_file_id,
                StoredCaseFileVersion.org_id == plan_row.org_id,
                StoredCaseFileVersion.version == plan_row.case_file_version,
            )
        )
        if persona_row is None or case_version_row is None:
            raise RealtimePlanContextError(
                "plan_context_invalid",
                "The selected interview plan references unavailable configuration.",
            )
        return build_realtime_plan_context(
            plan_row=plan_row,
            persona_row=persona_row,
            case_version_row=case_version_row,
            expected_plan_id=plan_id,
            expected_session_id=session_id,
            expected_org_id=org_id,
            expected_user_id=user_id,
        )


def build_realtime_plan_context(
    *,
    plan_row: object,
    persona_row: object,
    case_version_row: object,
    expected_plan_id: str,
    expected_session_id: str,
    expected_org_id: str,
    expected_user_id: str,
) -> RealtimePlanContext:
    ownership = (
        str(getattr(plan_row, "id", "")),
        str(getattr(plan_row, "reserved_session_id", "")),
        str(getattr(plan_row, "org_id", "")),
        str(getattr(plan_row, "user_id", "")),
    )
    expected = (
        expected_plan_id,
        expected_session_id,
        expected_org_id,
        expected_user_id,
    )
    if ownership != expected:
        raise RealtimePlanContextError(
            "plan_not_found",
            "The selected interview plan is unavailable for this session.",
        )
    if getattr(plan_row, "status", None) != "ready":
        raise RealtimePlanContextError(
            "plan_not_ready",
            "The selected interview plan is still being prepared.",
        )

    try:
        plan = InterviewPlan.model_validate(plan_row.plan_json)
    except Exception as exc:
        raise RealtimePlanContextError(
            "plan_context_invalid",
            "The selected interview plan could not be validated.",
        ) from exc

    row_identity = (
        str(getattr(plan_row, "id", "")),
        int(getattr(plan_row, "plan_schema_version", 0)),
        str(getattr(plan_row, "case_file_id", "")),
        int(getattr(plan_row, "case_file_version", 0)),
        str(getattr(plan_row, "persona_id", "")),
    )
    plan_identity = (
        plan.plan_id,
        plan.schema_version,
        plan.case_file_id,
        plan.case_file_version,
        plan.persona_id,
    )
    if row_identity != plan_identity:
        raise RealtimePlanContextError(
            "plan_context_invalid",
            "The selected interview plan identity is inconsistent.",
        )

    persona_identity = (
        str(getattr(persona_row, "id", "")),
        int(getattr(persona_row, "version", 0)),
    )
    expected_persona = (
        str(getattr(plan_row, "persona_id", "")),
        int(getattr(plan_row, "persona_version", 0)),
    )
    if persona_identity != expected_persona or getattr(persona_row, "active", None) is not True:
        raise RealtimePlanContextError(
            "plan_context_invalid",
            "The selected officer persona is unavailable.",
        )

    case_identity = (
        str(getattr(case_version_row, "case_file_id", "")),
        str(getattr(case_version_row, "org_id", "")),
        int(getattr(case_version_row, "version", 0)),
    )
    expected_case = (
        plan.case_file_id,
        expected_org_id,
        plan.case_file_version,
    )
    if case_identity != expected_case:
        raise RealtimePlanContextError(
            "plan_context_invalid",
            "The selected case-file version is unavailable.",
        )

    prompt_fragment = str(getattr(persona_row, "prompt_fragment", "")).strip()
    try:
        system_instruction = assemble_officer_prompt(plan, prompt_fragment)
    except Exception as exc:
        raise RealtimePlanContextError(
            "plan_context_invalid",
            "The selected officer prompt could not be assembled.",
        ) from exc
    prompt_sha256 = hashlib.sha256(system_instruction.encode("utf-8")).hexdigest()
    provider_voices = {
        str(model): str(voice)
        for model, voice in dict(getattr(persona_row, "provider_voices", {}) or {}).items()
        if str(model).strip() and str(voice).strip()
    }
    persona_snapshot = {
        "id": persona_identity[0],
        "version": persona_identity[1],
        "display_name": str(getattr(persona_row, "display_name", "")),
        "temperament": str(getattr(persona_row, "temperament", "")),
        "prompt_fragment": prompt_fragment,
        "patience_ms": int(getattr(persona_row, "patience_ms", 0)),
        "want_grace_ms": int(getattr(persona_row, "want_grace_ms", 0)),
        "interruption_style": str(getattr(persona_row, "interruption_style", "")),
        "pace": str(getattr(persona_row, "pace", "")),
        "provider_voices": provider_voices,
        "default_realism": str(getattr(persona_row, "default_realism", "standard")),
    }
    case_snapshot = {
        "case_file_id": case_identity[0],
        "version": case_identity[2],
        "schema_version": int(getattr(case_version_row, "schema_version", 1)),
        "claim_ids": list(getattr(case_version_row, "claim_ids", []) or []),
        "resolved_data": dict(getattr(case_version_row, "resolved_data", {}) or {}),
        "conflicts": list(getattr(case_version_row, "conflicts", []) or []),
        "archetypes": list(getattr(case_version_row, "archetypes", []) or []),
        "completeness": int(getattr(case_version_row, "completeness", 0)),
        "content_sha256": str(getattr(case_version_row, "content_sha256", "")),
    }
    prompt_snapshot = {
        "schema_version": 1,
        "layers": ["base_officer_rules", "persona", "interview_plan"],
        "system_instruction": system_instruction,
        "sha256": prompt_sha256,
    }
    return RealtimePlanContext(
        plan=plan,
        session_kind=str(getattr(plan_row, "session_kind", "interview")),
        case_file_id=plan.case_file_id,
        case_file_version=plan.case_file_version,
        case_snapshot=case_snapshot,
        persona_id=persona_identity[0],
        persona_version=persona_identity[1],
        persona_snapshot=persona_snapshot,
        provider_voices=provider_voices,
        system_instruction=system_instruction,
        prompt_snapshot=prompt_snapshot,
        prompt_snapshot_sha256=prompt_sha256,
    )
