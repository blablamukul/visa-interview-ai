from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from backend.app.case_intake.extraction import (
    EXTRACTION_PROMPT_VERSION,
    DocumentPayload,
    DocumentType,
    ExtractedClaim,
    ExtractionResult,
    InvocationRecord,
    canonical_json_sha256,
    render_extraction_prompt,
)
from backend.app.case_intake.storage import StoredDocument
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
    ModelRegistryEntry,
    Organization,
    Persona,
    PromptRegistryEntry,
    QuestionBankEntry,
    RubricRegistryEntry,
    User,
)
from backend.scripts.seed import (
    CaseIntakeSeedExtractionProcessor,
    M2SeedPostState,
    _seed_extraction_idempotency_key,
    load_m2_seed_bundle,
    seed_m2_content,
)


class InMemoryM2SeedSession:
    def __init__(self) -> None:
        self.rows: dict[type[object], dict[object, object]] = defaultdict(dict)
        self.flushes = 0
        self.commits = 0

    @staticmethod
    def _key(instance: object) -> object:
        if isinstance(instance, QuestionBankEntry):
            return (instance.id, instance.version)
        if isinstance(instance, Persona):
            return (instance.id, instance.version)
        if isinstance(instance, ModelRegistryEntry):
            return (instance.role, instance.version)
        if isinstance(instance, PromptRegistryEntry):
            return (instance.prompt_key, instance.version)
        if isinstance(instance, RubricRegistryEntry):
            return (instance.rubric_key, instance.version)
        return instance.id  # type: ignore[attr-defined]

    async def get(self, entity: type[object], ident: object) -> object | None:
        return self.rows[entity].get(ident)

    def add(self, instance: object) -> None:
        self.rows[type(instance)][self._key(instance)] = instance

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        self.commits += 1

    async def scalars(self, statement: object) -> object:
        entity = statement.column_descriptions[0]["entity"]  # type: ignore[attr-defined]

        class Result:
            def __init__(self, rows: list[object]) -> None:
                self._rows = rows

            def all(self) -> list[object]:
                return self._rows

        return Result(list(self.rows[entity].values()))

    async def delete(self, instance: object) -> None:
        self.rows[type(instance)].pop(self._key(instance), None)


class PostCommitMutatingM2SeedSession(InMemoryM2SeedSession):
    def __init__(self, mutator: Callable[[InMemoryM2SeedSession], None]) -> None:
        super().__init__()
        self._mutator = mutator

    async def commit(self) -> None:
        await super().commit()
        self._mutator(self)


class RecordingInvocationLog:
    def __init__(self) -> None:
        self.rows: list[InvocationRecord] = []

    async def record(self, invocation: InvocationRecord) -> None:
        self.rows.append(invocation)


class DeterministicDocumentExtractor:
    def __init__(
        self,
        *,
        invocation_log: RecordingInvocationLog | None = None,
        drop_field_keys: frozenset[str] = frozenset(),
        empty_document_type: DocumentType | None = None,
        reverse_claim_order: bool = False,
    ) -> None:
        self.calls: list[DocumentType] = []
        self._invocation_log = invocation_log
        self._drop_field_keys = drop_field_keys
        self._empty_document_type = empty_document_type
        self._reverse_claim_order = reverse_claim_order

    async def extract(
        self,
        document: DocumentPayload,
        *,
        document_type: DocumentType | None = None,
    ) -> ExtractionResult:
        assert document_type is not None
        self.calls.append(document_type)
        document_sha256 = hashlib.sha256(document.data).hexdigest()
        profile, document_manifest = next(
            (profile, document_manifest)
            for profile in load_m2_seed_bundle().profiles
            for document_manifest in profile.manifest["documents"]
            if document_manifest["pdf_sha256"] == document_sha256
        )
        expected = document_manifest["expected_claims"]
        case_data = profile.manifest["case_file"]
        name = expected["applicant_name"]
        university = case_data["admission"]["institution"]
        program = case_data["admission"]["program"]
        if document_type is DocumentType.I20:
            claim_specs = (
                ("identity.name", name, None),
                ("identity.passport_country", expected["citizenship"], None),
                ("admission.university", university, None),
                ("admission.program_major", program, None),
                ("admission.degree_level", case_data["admission"]["degree_level"], None),
                ("admission.program_start", case_data["admission"]["program_start"], None),
                ("finances.first_year_cost", str(expected["first_year_cost_usd"]), "USD"),
            )
        elif document_type is DocumentType.ADMISSION_LETTER:
            claim_specs = (
                ("identity.name", name, None),
                ("admission.university", university, None),
                ("admission.program_major", program, None),
                ("admission.degree_level", case_data["admission"]["degree_level"], None),
                ("admission.program_start", case_data["admission"]["program_start"], None),
            )
        elif document_type is DocumentType.BANK_STATEMENT:
            claim_specs = (
                ("identity.name", name, None),
                (
                    "finances.liquid_funds_evidence",
                    str(expected["closing_balance_inr"]),
                    "INR",
                ),
            )
        elif document_type is DocumentType.LOAN_SANCTION_LETTER:
            claim_specs = (
                ("identity.name", name, None),
                ("admission.university", university, None),
                ("finances.education_loan", str(expected["sanctioned_amount_inr"]), "INR"),
                ("finances.loan_bank", document_manifest["issuer"], None),
                ("finances.loan_cosigner", expected["co_borrower"], None),
            )
        elif document_type is DocumentType.SCHOLARSHIP_LETTER:
            claim_specs = (
                ("identity.name", name, None),
                ("admission.university", university, None),
                ("finances.scholarship", str(expected["annual_award_usd"]), "USD"),
            )
        elif document_type is DocumentType.SPONSOR_FINANCIAL_EVIDENCE:
            claim_specs = (
                ("identity.name", name, None),
                ("finances.sponsor", expected["sponsor"], None),
                (
                    "finances.liquid_funds_evidence",
                    str(expected["available_balance_inr"]),
                    "INR",
                ),
            )
        elif document_type is DocumentType.ACADEMIC_TRANSCRIPT:
            claim_specs = (
                ("identity.name", name, None),
                ("academics.degree", str(expected["program"]), None),
                (
                    "academics.score",
                    str(expected.get("cgpa") or expected["degrees"][-1]["cgpa"]),
                    None,
                ),
                ("academics.backlogs_count", str(expected["historical_backlogs"]), None),
            )
        else:
            raise AssertionError(f"Unsupported fixture document type: {document_type}")
        if document_type is self._empty_document_type:
            claim_specs = ()
        elif self._reverse_claim_order:
            claim_specs = tuple(reversed(claim_specs))
        claims = tuple(
            ExtractedClaim(
                field_key=field_key,
                value=value,
                currency=currency,
                confidence=0.99,
                page=1,
                verbatim=value,
            )
            for field_key, value, currency in claim_specs
            if field_key not in self._drop_field_keys
        )
        result = ExtractionResult(
            document_type=document_type,
            classification_confidence=0.99,
            schema_version=f"{document_type.value}.test.v1",
            claims=claims,
            warnings=(),
        )
        if self._invocation_log is not None:
            prompt = render_extraction_prompt(document_type, result.schema_version)
            await self._invocation_log.record(
                InvocationRecord(
                    role="extractor",
                    operation="extract",
                    document_id=document.document_id,
                    provider="test",
                    model="deterministic-extractor",
                    prompt_version=(
                        f"case-document-{document_type.value}.v{EXTRACTION_PROMPT_VERSION}"
                    ),
                    schema_version=result.schema_version,
                    prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    output_sha256=canonical_json_sha256(
                        {
                            "document_type": result.document_type.value,
                            "schema_version": result.schema_version,
                            "claims": [claim.model_dump(mode="json") for claim in result.claims],
                            "warnings": list(result.warnings),
                        }
                    ),
                    input_tokens=128,
                    output_tokens=32,
                    cost_microusd=17,
                    latency_ms=4,
                    status="succeeded",
                )
            )
        return result


class RecordingSecretReader:
    def __init__(self) -> None:
        self.references: list[str] = []

    async def read(self, secret_version_ref: str) -> str:
        self.references.append(secret_version_ref)
        return f"resolved:{secret_version_ref}"


class RecordingFirebaseProvisioner:
    def __init__(self) -> None:
        self.uids: set[str] = set()
        self.calls = 0

    async def upsert(self, account: object, *, password: str) -> bool:
        uid = account.firebase_uid  # type: ignore[attr-defined]
        assert password.startswith("resolved:projects/")
        self.calls += 1
        created = uid not in self.uids
        self.uids.add(uid)
        return created


class RecordingDocumentStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.put_calls = 0

    async def put(
        self,
        object_name: str,
        data: bytes,
        *,
        content_type: str,
    ) -> StoredDocument:
        self.put_calls += 1
        self.objects[object_name] = bytes(data)
        return StoredDocument(
            uri=f"memory://{object_name}",
            object_name=object_name,
            size_bytes=len(data),
            content_type=content_type,
            generation="1",
        )


def _count(session: InMemoryM2SeedSession, model: type[object]) -> int:
    return len(session.rows[model])


async def test_m2_seed_is_idempotent_and_uses_case_intake_extraction_service() -> None:
    session = InMemoryM2SeedSession()
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )

    first = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    second = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    third = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )

    assert first.extractions_processed == 15
    assert first.extractions_deferred == 0
    assert second.created == {}
    assert second.extractions_processed == 0
    assert second.extractions_deferred == 0
    assert third.created == {}
    assert third.extractions_processed == 0
    assert third.extractions_deferred == 0
    expected_post_state = M2SeedPostState(
        fixture_users=5,
        fixture_superadmins=1,
        ready_profile_cases_v2=3,
        fixture_documents=15,
        succeeded_current_extraction_runs=15,
        verified_current_extraction_attempts=15,
        active_questions=120,
        active_personas=3,
        active_model_registry_entries=6,
        active_prompt_registry_entries=5,
        unresolved_arjun_loan_conflicts=1,
        ds160_fixture_forms=2,
        clean_priya_ds160_conflicts=0,
        mismatched_rohit_ds160_conflicts=1,
        fresh_fixture_cases=0,
        fresh_fixture_documents=0,
        fresh_fixture_plans=0,
        fresh_fixture_sessions=0,
        converged=True,
    )
    assert first.post_state == expected_post_state
    assert second.post_state == expected_post_state
    assert third.post_state == expected_post_state
    assert len(extractor.calls) == 15

    assert _count(session, Organization) == 5
    assert _count(session, User) == 5
    assert _count(session, CaseFile) == 3
    assert _count(session, CaseDocument) == 15
    assert _count(session, DocumentExtractionRun) == 15
    assert _count(session, AIInvocation) == 15
    assert _count(session, CaseFileVersion) == 6
    assert _count(session, CaseFieldClaim) >= 15
    assert _count(session, DS160Form) == 2
    assert _count(session, QuestionBankEntry) == 120
    assert _count(session, Persona) == 3
    assert _count(session, ModelRegistryEntry) == 6
    assert _count(session, PromptRegistryEntry) == 5
    assert _count(session, RubricRegistryEntry) == 1

    bundle = load_m2_seed_bundle()
    profiles = {profile.slug: profile for profile in bundle.profiles}
    claim_rows = session.rows[CaseFieldClaim]
    for profile_slug in ("priya-nair", "rohit-sharma"):
        case_file_id = profiles[profile_slug].manifest["stable_ids"]["case_file_id"]
        form = next(
            form for form in session.rows[DS160Form].values() if form.case_file_id == case_file_id
        )
        assert form.schema_version == 1
        version_two = next(
            version
            for version in session.rows[CaseFileVersion].values()
            if version.case_file_id == case_file_id and version.version == 2
        )
        ds160_claim_ids = {
            claim.id
            for claim in claim_rows.values()
            if claim.case_file_id == case_file_id
            and claim.source_kind in {"ds160_manual", "ds160_extracted"}
        }
        assert ds160_claim_ids
        assert ds160_claim_ids <= set(version_two.claim_ids)
        ds160_field_keys = {claim_rows[claim_id].field_key for claim_id in ds160_claim_ids}
        assert {
            "finances.primary_sponsor.name",
            "finances.sponsor_name",
        } <= ds160_field_keys
        ds160_conflicts = [
            conflict
            for conflict in version_two.conflicts
            if any(claim_id in ds160_claim_ids for claim_id in conflict["claim_ids"])
        ]
        if profile_slug == "priya-nair":
            assert ds160_conflicts == []
        else:
            assert len(ds160_conflicts) == 1
            assert ds160_conflicts[0]["field_key"] == "admission.university"
            conflicting_claims = [
                claim_rows[claim_id] for claim_id in ds160_conflicts[0]["claim_ids"]
            ]
            [ds160_claim] = [
                claim for claim in conflicting_claims if claim.source_kind == "ds160_manual"
            ]
            document_claims = [
                claim for claim in conflicting_claims if claim.source_kind == "extracted"
            ]
            assert ds160_claim.display_value == "Cedar Valley University"
            assert ds160_claim.source_context == "ds160:seed"
            assert ds160_claim.document_id is None
            assert len(document_claims) == 2
            assert {claim.display_value for claim in document_claims} == {"Cedar Vale University"}
            assert len({claim.document_id for claim in document_claims}) == 2
            assert all(
                claim.document_id
                and claim.extraction_run_id
                and claim.page == 1
                and claim.verbatim == "Cedar Vale University"
                for claim in document_claims
            )
    assert all(
        invocation.role == "extractor"
        and invocation.status == "succeeded"
        and invocation.latency_ms >= 0
        and invocation.params_json["seeded_fixture"] is True
        for invocation in session.rows[AIInvocation].values()
    )
    for invocation in session.rows[AIInvocation].values():
        run = session.rows[DocumentExtractionRun][invocation.extraction_run_id]
        document = session.rows[CaseDocument][invocation.case_document_id]
        prompt = render_extraction_prompt(
            DocumentType(document.detected_doc_type),
            run.extraction_schema_version,
        )
        assert (
            invocation.prompt_snapshot_sha256 == hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        )
        assert invocation.output_sha256 == canonical_json_sha256(
            {
                "document_type": run.result_json["document_type"],
                "schema_version": run.result_json["schema_version"],
                "claims": run.result_json["claims"],
                "warnings": run.result_json["warnings"],
            }
        )
        assert invocation.output_sha256 != canonical_json_sha256(run.result_json)

    arjun_versions = sorted(
        (
            version
            for version in session.rows[CaseFileVersion].values()
            if version.case_file_id == "3c572d048f9a7be495eda8dab2d9fa41"
        ),
        key=lambda version: version.version,
    )
    assert [version.version for version in arjun_versions] == [1, 2]
    assert len(arjun_versions[-1].conflicts) == 1
    conflict = arjun_versions[-1].conflicts[0]
    assert conflict["field_key"] == "finances.education_loan"
    assert conflict["status"] == "unresolved"
    assert conflict["documented_amount_inr"] == 3_800_000
    assert conflict["self_reported_amount_inr"] == 4_000_000
    assert "identity.full_name" not in arjun_versions[-1].resolved_data
    assert arjun_versions[-1].resolved_data["identity.name"]["value"] == "Arjun Mehta"
    assert arjun_versions[-1].resolved_data["identity.city_state"]["value"] == (
        "Indore, Madhya Pradesh"
    )


async def test_m2_seed_defers_extraction_without_credentials_instead_of_faking_results() -> None:
    session = InMemoryM2SeedSession()

    result = await seed_m2_content(
        session,
        environment="deployed",
        extraction_processor=None,
    )

    assert result.extractions_processed == 0
    assert result.extractions_deferred == 15
    assert _count(session, CaseDocument) == 15
    assert _count(session, DocumentExtractionRun) == 0
    assert _count(session, CaseFileVersion) == 3
    assert all(document.status == "uploaded" for document in session.rows[CaseDocument].values())


async def test_m2_seed_cannot_converge_empty_or_partial_document_extractions() -> None:
    extractor_options = (
        {"empty_document_type": DocumentType.BANK_STATEMENT},
        {"drop_field_keys": frozenset({"identity.passport_country"})},
    )
    for options in extractor_options:
        session = InMemoryM2SeedSession()
        invocation_log = RecordingInvocationLog()
        extractor = DeterministicDocumentExtractor(
            invocation_log=invocation_log,
            **options,  # type: ignore[arg-type]
        )
        processor = CaseIntakeSeedExtractionProcessor(
            extractor=extractor,
            provider="test",
            model_id="deterministic-extractor",
            invocation_log=invocation_log,  # type: ignore[arg-type]
        )

        first = await seed_m2_content(
            session,
            environment="local",
            extraction_processor=processor,
        )
        second = await seed_m2_content(
            session,
            environment="local",
            extraction_processor=processor,
        )

        assert first.extractions_processed == 15
        assert first.post_state.ready_profile_cases_v2 == 0
        assert first.post_state.converged is False
        assert second.extractions_processed == 3
        assert second.post_state.ready_profile_cases_v2 == 0
        assert second.post_state.converged is False
        assert all(case.status == "draft" for case in session.rows[CaseFile].values())


async def test_m2_seed_report_requires_complete_prd_resolved_data() -> None:
    def remove_required_field(session: InMemoryM2SeedSession) -> None:
        arjun_version_two = next(
            version
            for version in session.rows[CaseFileVersion].values()
            if version.case_file_id == "3c572d048f9a7be495eda8dab2d9fa41" and version.version == 2
        )
        arjun_version_two.resolved_data = dict(arjun_version_two.resolved_data)
        arjun_version_two.resolved_data.pop("vetting.social_media_handles")

    session = PostCommitMutatingM2SeedSession(remove_required_field)
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )

    result = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )

    assert result.post_state.ready_profile_cases_v2 == 2
    assert result.post_state.converged is False


async def test_m2_seed_report_requires_persisted_current_run_claim_provenance() -> None:
    def remove_current_extracted_claim(session: InMemoryM2SeedSession) -> None:
        claim = next(
            row
            for row in session.rows[CaseFieldClaim].values()
            if row.case_file_id == "3c572d048f9a7be495eda8dab2d9fa41"
            and row.field_key == "identity.passport_country"
            and row.source_kind == "extracted"
        )
        session.rows[CaseFieldClaim].pop(claim.id)

    session = PostCommitMutatingM2SeedSession(remove_current_extracted_claim)
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )

    result = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )

    assert result.post_state.ready_profile_cases_v2 == 2
    assert result.post_state.converged is False


async def test_m2_seed_accepts_a_current_successful_repair_invocation() -> None:
    session = InMemoryM2SeedSession()
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )
    seeded = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    assert seeded.post_state.converged is True

    invocation = next(iter(session.rows[AIInvocation].values()))
    run = session.rows[DocumentExtractionRun][invocation.extraction_run_id]
    invocation.operation = "repair"
    invocation.params_json = {
        **invocation.params_json,
        "prompt_artifact": f"{run.prompt_version}.repair",
    }

    repeated = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=None,
    )

    assert repeated.extractions_processed == 0
    assert repeated.extractions_deferred == 0
    assert repeated.post_state.verified_current_extraction_attempts == 15
    assert repeated.post_state.converged is True


async def test_m2_seed_resets_the_dedicated_fresh_fixture_runtime_state() -> None:
    session = InMemoryM2SeedSession()
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )
    seeded = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    assert seeded.post_state.converged is True

    fresh = next(account for account in load_m2_seed_bundle().accounts if account.kind == "fresh")
    case_id = "fresh-case".ljust(32, "0")
    version_id = "fresh-version".ljust(32, "0")
    document_id = "fresh-document".ljust(32, "0")
    plan_id = "fresh-plan".ljust(32, "0")
    session_id = "fresh-session".ljust(32, "0")
    session.add(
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
    session.add(
        CaseFileVersion(
            id=version_id,
            org_id=fresh.organization_id,
            case_file_id=case_id,
            version=1,
            schema_version=1,
            claim_ids=[],
            resolved_data={},
            conflicts=[],
            archetypes=[],
            completeness=100,
            cause="fresh-fixture-test",
            content_sha256="a" * 64,
        )
    )
    session.add(
        DS160Form(
            id="fresh-ds160".ljust(32, "0"),
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            case_file_id=case_id,
            schema_version=1,
        )
    )
    session.add(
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
            status="uploaded",
            metadata_json={},
        )
    )
    session.add(
        InterviewPlan(
            id=plan_id,
            org_id=fresh.organization_id,
            user_id=fresh.user_id,
            reserved_session_id=session_id,
            case_file_id=case_id,
            case_file_version=1,
            persona_id="neutral",
            persona_version=1,
            input_sha256="c" * 64,
        )
    )
    session.add(
        InterviewSession(
            id=session_id,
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

    reset = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    repeated = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )

    assert reset.created == {}
    assert reset.extractions_processed == 0
    assert reset.post_state.fresh_fixture_cases == 0
    assert reset.post_state.fresh_fixture_documents == 0
    assert reset.post_state.fresh_fixture_plans == 0
    assert reset.post_state.fresh_fixture_sessions == 0
    assert not any(
        form.org_id == fresh.organization_id for form in session.rows[DS160Form].values()
    )
    assert reset.post_state.converged is True
    assert repeated.created == {}
    assert repeated.extractions_processed == 0
    assert repeated.post_state == reset.post_state


async def test_m2_seed_reprocesses_a_stale_extraction_contract() -> None:
    session = InMemoryM2SeedSession()
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )

    first = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    assert first.extractions_processed == 15
    assert first.post_state.converged is True
    assert first.post_state.verified_current_extraction_attempts == 15
    assert _count(session, AIInvocation) == 15
    stale_run = next(iter(session.rows[DocumentExtractionRun].values()))
    historical_invocation_ids = set(session.rows[AIInvocation])
    current_idempotency_key = stale_run.idempotency_key
    stale_document = session.rows[CaseDocument][stale_run.case_document_id]
    stale_run.prompt_version = f"{stale_run.prompt_version}.stale"
    stale_run.idempotency_key = _seed_extraction_idempotency_key(
        document_sha256=stale_document.sha256,
        model_id=stale_run.model_id,
        prompt_version=stale_run.prompt_version,
        schema_version=stale_run.extraction_schema_version,
    )
    assert stale_run.idempotency_key != current_idempotency_key

    deferred = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=None,
    )

    assert deferred.extractions_processed == 0
    assert deferred.extractions_deferred == 1
    assert deferred.post_state.ready_profile_cases_v2 == 2
    assert deferred.post_state.verified_current_extraction_attempts == 14
    assert deferred.post_state.converged is False

    second = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )

    assert second.extractions_processed == 1
    assert len(extractor.calls) == 16
    assert stale_run.idempotency_key == current_idempotency_key
    assert _count(session, AIInvocation) == 16
    assert historical_invocation_ids < set(session.rows[AIInvocation])
    assert stale_run.attempt == 2
    assert second.post_state.converged is True
    assert second.post_state.verified_current_extraction_attempts == 15


async def test_m2_seed_reuses_claim_fingerprints_when_provider_order_changes() -> None:
    session = InMemoryM2SeedSession()
    initial_log = RecordingInvocationLog()
    initial_extractor = DeterministicDocumentExtractor(invocation_log=initial_log)
    initial_processor = CaseIntakeSeedExtractionProcessor(
        extractor=initial_extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=initial_log,  # type: ignore[arg-type]
    )
    first = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=initial_processor,
    )
    assert first.post_state.converged is True
    claim_count = _count(session, CaseFieldClaim)

    stale_run = next(
        run
        for run in session.rows[DocumentExtractionRun].values()
        if run.extraction_schema_version == "i20.test.v1"
    )
    stale_document = session.rows[CaseDocument][stale_run.case_document_id]
    stale_run.prompt_version = f"{stale_run.prompt_version}.stale"
    stale_run.idempotency_key = _seed_extraction_idempotency_key(
        document_sha256=stale_document.sha256,
        model_id=stale_run.model_id,
        prompt_version=stale_run.prompt_version,
        schema_version=stale_run.extraction_schema_version,
    )

    reordered_log = RecordingInvocationLog()
    reordered_extractor = DeterministicDocumentExtractor(
        invocation_log=reordered_log,
        reverse_claim_order=True,
    )
    reordered_processor = CaseIntakeSeedExtractionProcessor(
        extractor=reordered_extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=reordered_log,  # type: ignore[arg-type]
    )
    repaired = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=reordered_processor,
    )

    assert repaired.extractions_processed == 1
    assert repaired.post_state.converged is True
    assert _count(session, CaseFieldClaim) == claim_count
    fingerprints = [
        (claim.case_file_id, claim.fingerprint_sha256)
        for claim in session.rows[CaseFieldClaim].values()
    ]
    assert len(fingerprints) == len(set(fingerprints))


async def test_m2_seed_reprocesses_legacy_zero_telemetry_before_converging() -> None:
    session = InMemoryM2SeedSession()
    legacy_extractor = DeterministicDocumentExtractor()
    legacy_processor = CaseIntakeSeedExtractionProcessor(
        extractor=legacy_extractor,
        provider="test",
        model_id="deterministic-extractor",
    )

    legacy = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=legacy_processor,
    )

    assert legacy.extractions_processed == 15
    assert legacy.post_state.verified_current_extraction_attempts == 0
    assert legacy.post_state.converged is False

    invocation_log = RecordingInvocationLog()
    current_extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    current_processor = CaseIntakeSeedExtractionProcessor(
        extractor=current_extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )
    repaired = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=current_processor,
    )
    converged = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=current_processor,
    )

    assert repaired.extractions_processed == 15
    assert repaired.created == {"ai_invocations": 15}
    assert repaired.post_state.verified_current_extraction_attempts == 15
    assert repaired.post_state.converged is True
    assert _count(session, AIInvocation) == 30
    assert all(run.attempt == 2 for run in session.rows[DocumentExtractionRun].values())
    assert converged.created == {}
    assert converged.extractions_processed == 0
    assert converged.post_state == repaired.post_state


async def test_m2_seed_rejects_missing_or_malformed_current_output_hashes() -> None:
    session = InMemoryM2SeedSession()
    invocation_log = RecordingInvocationLog()
    extractor = DeterministicDocumentExtractor(invocation_log=invocation_log)
    processor = CaseIntakeSeedExtractionProcessor(
        extractor=extractor,
        provider="test",
        model_id="deterministic-extractor",
        invocation_log=invocation_log,  # type: ignore[arg-type]
    )
    seeded = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=processor,
    )
    assert seeded.post_state.converged is True

    current_invocations = list(session.rows[AIInvocation].values())
    current_invocations[0].output_sha256 = None
    current_invocations[1].output_sha256 = "f" * 63

    invalid = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=None,
    )

    assert invalid.extractions_processed == 0
    assert invalid.extractions_deferred == 2
    assert invalid.post_state.succeeded_current_extraction_runs == 15
    assert invalid.post_state.verified_current_extraction_attempts == 13
    assert invalid.post_state.converged is False


async def test_m2_seed_reconciles_firebase_accounts_and_document_storage() -> None:
    session = InMemoryM2SeedSession()
    secrets = RecordingSecretReader()
    firebase = RecordingFirebaseProvisioner()
    storage = RecordingDocumentStorage()

    first = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=None,
        firebase_provisioner=firebase,
        secret_reader=secrets,
        document_storage=storage,
    )
    second = await seed_m2_content(
        session,
        environment="local",
        extraction_processor=None,
        firebase_provisioner=firebase,
        secret_reader=secrets,
        document_storage=storage,
    )

    assert first.created["firebase_users"] == 5
    assert second.created == {}
    assert firebase.calls == 10
    assert len(firebase.uids) == 5
    assert len(secrets.references) == 10
    assert storage.put_calls == 30
    assert len(storage.objects) == 15
    assert all(
        document.gcs_uri.startswith("memory://orgs/")
        for document in session.rows[CaseDocument].values()
    )


def test_m2_bundle_has_secret_references_and_exact_registry_contract() -> None:
    bundle = load_m2_seed_bundle()

    assert len(bundle.profiles) == 3
    assert len(bundle.accounts) == 5
    assert len(bundle.questions) == 120
    assert len(bundle.personas) == 3
    assert len(bundle.models) == 6
    assert len(bundle.prompts) == 5
    models_by_role = {model.role: model for model in bundle.models}
    assert all(
        fallback["provider"] == "gemini"
        for model in bundle.models
        for fallback in model.fallback_chain
    )
    assert models_by_role["officer"].version == 2
    assert models_by_role["officer"].fallback_chain == []
    assert models_by_role["planner"].model_id == "gemini-3.6-flash"
    assert models_by_role["planner"].version == 3
    assert models_by_role["planner"].params["temperature"] == 0.7
    assert models_by_role["planner"].fallback_chain == []
    assert models_by_role["judge"].provider == "gemini"
    assert models_by_role["judge"].model_id == "gemini-3.6-flash"
    assert models_by_role["judge"].params["thinking_level"] == "LOW"
    assert models_by_role["judge"].fallback_chain[0]["params"]["thinking_level"] == "LOW"
    assert models_by_role["transcriber"].provider == "gemini"
    assert models_by_role["transcriber"].model_id == "gemini-3.6-flash"
    assert models_by_role["transcriber"].params == {
        "operation": "interactions.create",
        "store": False,
    }
    assert models_by_role["transcriber"].fallback_chain == []
    planner_prompt = next(prompt for prompt in bundle.prompts if prompt.prompt_key == "planner.f1")
    assert planner_prompt.version == 3
    assert "fresh structured F1 interview coverage plan" in planner_prompt.template
    assert "Never repeat or closely paraphrase" in planner_prompt.template
    assert "Do not return consistency traps" in planner_prompt.template
    assert "server composes" in planner_prompt.template
    assert planner_prompt.metadata["server_composed_fields"] == [
        "traps",
        "closing_behavior",
        "exclusions",
        "persona_strategy",
        "matched_corpus_heuristics",
    ]
    judge_prompt = next(prompt for prompt in bundle.prompts if prompt.prompt_key == "judge.f1")
    assert judge_prompt.version == 7
    assert "transcript_of_record is canonical" in judge_prompt.template
    assert "must never reduce applicant scores" in judge_prompt.template
    assert "officer_note as exactly two or three complete sentences" in judge_prompt.template
    assert "every model_answer as exactly two or three complete spoken-style sentences" in (
        judge_prompt.template
    )
    assert "Return all five rubric dimensions exactly once" in judge_prompt.template
    assert "Return exactly the trap IDs supplied" in judge_prompt.template
    assert "outcome to not_observed and refs to an empty array" in judge_prompt.template
    assert "copying the supplied turn_id, start_ms, and end_ms exactly" in judge_prompt.template
    assert "silently verify" in judge_prompt.template
    seeded_model_ids = [model.model_id for model in bundle.models]
    seeded_model_ids.extend(
        fallback["model_id"] for model in bundle.models for fallback in model.fallback_chain
    )
    assert "gemini-3.1-pro" not in seeded_model_ids
    assert all(
        account.password_secret_ref.endswith("/versions/latest") for account in bundle.accounts
    )
    assert all("password" not in account.metadata for account in bundle.accounts)
    assert all(profile.manifest_path.is_file() for profile in bundle.profiles)
    assert all(isinstance(profile.manifest_path, Path) for profile in bundle.profiles)
