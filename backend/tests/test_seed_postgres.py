from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_seed_m2 import DeterministicDocumentExtractor, RecordingInvocationLog

from backend.app.database import Base
from backend.app.models import (
    AIInvocation,
    CaseDocument,
    CaseFieldClaim,
    CaseFile,
    CaseFileVersion,
    DocumentExtractionRun,
    DS160Form,
    InterviewPlan,
    InterviewSession,
    SessionEvent,
    SessionTurn,
)
from backend.scripts.seed import (
    CaseIntakeSeedExtractionProcessor,
    load_m2_seed_bundle,
    seed_m2_content,
)

_DATABASE_URL = os.getenv("PLANNER_TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set PLANNER_TEST_DATABASE_URL to run isolated PostgreSQL seed tests",
)


@pytest.fixture
async def seed_session() -> AsyncIterator[AsyncSession]:
    schema = f"seed_test_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(_DATABASE_URL)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _DATABASE_URL,
        connect_args={"server_settings": {"search_path": schema}},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with sessions() as session:
            yield session
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def _fresh_count(session: AsyncSession, model: type[object], org_id: str) -> int:
    count = await session.scalar(
        select(func.count()).select_from(model).where(model.org_id == org_id)  # type: ignore[attr-defined]
    )
    return int(count or 0)


async def test_ds160_seed_is_strictly_idempotent_and_document_backed(
    seed_session: AsyncSession,
) -> None:
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )

    first = await seed_m2_content(
        seed_session,
        environment="local",
        extraction_processor=processor,
    )
    second = await seed_m2_content(
        seed_session,
        environment="local",
        extraction_processor=processor,
    )
    third = await seed_m2_content(
        seed_session,
        environment="local",
        extraction_processor=processor,
    )

    assert first.post_state.clean_priya_ds160_conflicts == 0
    assert first.post_state.mismatched_rohit_ds160_conflicts == 1
    assert first.post_state.converged is True
    assert second.created == {}
    assert third.created == {}

    profiles = {profile.slug: profile for profile in load_m2_seed_bundle().profiles}
    rohit_case_id = profiles["rohit-sharma"].manifest["stable_ids"]["case_file_id"]
    rohit_version = (
        await seed_session.execute(
            select(CaseFileVersion).where(
                CaseFileVersion.case_file_id == rohit_case_id,
                CaseFileVersion.version == 2,
            )
        )
    ).scalar_one()
    [conflict] = [item for item in rohit_version.conflicts if item.get("status") == "unresolved"]
    assert conflict["field_key"] == "admission.university"
    claims = {
        claim.id: claim
        for claim in (
            (
                await seed_session.execute(
                    select(CaseFieldClaim).where(
                        CaseFieldClaim.case_file_id == rohit_case_id,
                        CaseFieldClaim.id.in_(conflict["claim_ids"]),
                    )
                )
            )
            .scalars()
            .all()
        )
    }
    [ds160_claim] = [claim for claim in claims.values() if claim.source_kind == "ds160_manual"]
    document_claims = [claim for claim in claims.values() if claim.source_kind == "extracted"]
    assert ds160_claim.display_value == "Cedar Valley University"
    assert len(document_claims) == 2
    assert {claim.display_value for claim in document_claims} == {"Cedar Vale University"}
    assert len({claim.document_id for claim in document_claims}) == 2
    assert all(
        claim.extraction_run_id and claim.page == 1 and claim.verbatim for claim in document_claims
    )


async def test_seed_resets_fresh_fixture_with_real_postgres_foreign_keys(
    seed_session: AsyncSession,
) -> None:
    first = await seed_m2_content(
        seed_session,
        environment="local",
        extraction_processor=None,
    )
    assert first.post_state.fresh_fixture_cases == 0

    fresh = next(account for account in load_m2_seed_bundle().accounts if account.kind == "fresh")
    case_id = "fresh-case".ljust(32, "0")
    version_id = "fresh-version".ljust(32, "0")
    document_id = "fresh-document".ljust(32, "0")
    run_id = "fresh-run".ljust(32, "0")
    claim_id = "fresh-claim".ljust(32, "0")
    plan_id = "fresh-plan".ljust(32, "0")
    interview_session_id = "fresh-session".ljust(32, "0")
    seed_session.add(
        CaseFile(
            id=case_id,
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            visa_type="F1",
            status="ready",
            current_version=1,
            completeness=100,
            onboarding_step=5,
        )
    )
    await seed_session.flush()
    seed_session.add(
        DS160Form(
            id="fresh-ds160".ljust(32, "0"),
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            case_file_id=case_id,
            schema_version=1,
        )
    )
    seed_session.add(
        CaseFileVersion(
            id=version_id,
            org_id=fresh.organization_id,
            case_file_id=case_id,
            version=1,
            schema_version=1,
            claim_ids=[claim_id],
            resolved_data={},
            conflicts=[],
            archetypes=[],
            completeness=100,
            cause="fresh-fixture-postgres-test",
            content_sha256="a" * 64,
        )
    )
    seed_session.add(
        CaseDocument(
            id=document_id,
            org_id=fresh.organization_id,
            case_file_id=case_id,
            original_filename="fresh.pdf",
            safe_filename="fresh.pdf",
            media_type="application/pdf",
            size_bytes=1,
            sha256="b" * 64,
            gcs_uri="memory://fresh.pdf",
            declared_doc_type="i20",
            status="done",
            metadata_json={},
        )
    )
    await seed_session.flush()
    seed_session.add(
        DocumentExtractionRun(
            id=run_id,
            org_id=fresh.organization_id,
            case_document_id=document_id,
            idempotency_key="c" * 64,
            status="succeeded",
            attempt=1,
            provider="test",
            model_id="test-extractor",
            prompt_version="case-document-i20.v1",
            extraction_schema_version="i20.v1",
            result_json={"claims": []},
            input_sha256="b" * 64,
            output_sha256="d" * 64,
            input_tokens=1,
            output_tokens=1,
            cost_microusd=0,
            latency_ms=1,
        )
    )
    await seed_session.flush()
    seed_session.add(
        CaseFieldClaim(
            id=claim_id,
            org_id=fresh.organization_id,
            case_file_id=case_id,
            introduced_in_version=1,
            field_key="identity.name",
            value_json={"value": "Fresh Tester", "currency": None},
            normalized_value="fresh tester",
            display_value="Fresh Tester",
            source_kind="extracted",
            document_id=document_id,
            extraction_run_id=run_id,
            source_context="fresh-fixture-postgres-test",
            confidence=Decimal("1.0"),
            page=1,
            verbatim="Fresh Tester",
            user_confirmed=False,
            resolves_claim_ids=[],
            fingerprint_sha256="e" * 64,
        )
    )
    seed_session.add(
        InterviewPlan(
            id=plan_id,
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            reserved_session_id=interview_session_id,
            case_file_id=case_id,
            case_file_version=1,
            persona_id="neutral",
            persona_version=1,
            input_sha256="f" * 64,
        )
    )
    await seed_session.flush()
    seed_session.add(
        InterviewSession(
            id=interview_session_id,
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            provider="gemini",
            case_file_id=case_id,
            case_file_version=1,
            persona_id="neutral",
            persona_version=1,
            plan_id=plan_id,
            plan_schema_version=1,
        )
    )
    await seed_session.flush()
    seed_session.add(
        SessionTurn(
            id="fresh-turn".ljust(32, "0"),
            org_id=fresh.organization_id,
            session_id=interview_session_id,
            sequence=1,
            role="user",
            transcript="test",
            start_ms=0,
            end_ms=1,
        )
    )
    seed_session.add(
        SessionEvent(
            id="fresh-event".ljust(32, "0"),
            org_id=fresh.organization_id,
            session_id=interview_session_id,
            sequence=1,
            event_type="test",
            source="test",
            occurred_ms=0,
            payload_json={},
        )
    )
    seed_session.add(
        AIInvocation(
            id="fresh-invocation".ljust(32, "0"),
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            session_id=interview_session_id,
            plan_id=plan_id,
            case_file_id=case_id,
            case_file_version=1,
            case_document_id=document_id,
            extraction_run_id=run_id,
            role="extractor",
            operation="extract",
            provider="test",
            model_id="test-extractor",
            params_json={},
            input_sha256="b" * 64,
            output_sha256="d" * 64,
            input_tokens=1,
            output_tokens=1,
            cost_microusd=0,
            latency_ms=1,
            status="succeeded",
        )
    )
    await seed_session.commit()

    reset = await seed_m2_content(
        seed_session,
        environment="local",
        extraction_processor=None,
    )
    repeated = await seed_m2_content(
        seed_session,
        environment="local",
        extraction_processor=None,
    )

    for model in (
        AIInvocation,
        SessionTurn,
        SessionEvent,
        InterviewSession,
        InterviewPlan,
        CaseFieldClaim,
        DS160Form,
        DocumentExtractionRun,
        CaseDocument,
        CaseFileVersion,
        CaseFile,
    ):
        assert await _fresh_count(seed_session, model, fresh.organization_id) == 0
    assert reset.post_state.fresh_fixture_cases == 0
    assert reset.post_state.fresh_fixture_documents == 0
    assert reset.post_state.fresh_fixture_plans == 0
    assert reset.post_state.fresh_fixture_sessions == 0
    assert repeated.created == {}
    assert repeated.post_state == reset.post_state
