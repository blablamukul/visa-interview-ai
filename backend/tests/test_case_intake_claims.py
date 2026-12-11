from __future__ import annotations

from backend.app.case_intake.claims import (
    CaseClaim,
    CaseFileAggregate,
    ClaimMerger,
    ClaimSource,
    SourceKind,
)


def test_arjun_loan_claims_remain_append_only_and_unresolved_across_versions() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-arjun",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    merger = ClaimMerger()

    with_document = merger.append(
        aggregate,
        [
            CaseClaim.new(
                field_key="finances.education_loan",
                value="3800000",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source=ClaimSource(
                    kind=SourceKind.EXTRACTED,
                    document_id="doc-arjun-loan",
                    extraction_run_id="extract-arjun-loan-v1",
                ),
                confidence=0.98,
                page=1,
                verbatim="Education loan sanctioned: INR 38,00,000",
            )
        ],
        cause="document_extracted",
    )
    with_gap_fill = merger.append(
        with_document,
        [
            CaseClaim.new(
                field_key="finances.education_loan",
                value="4000000",
                currency="INR",
                entity_key="bank-of-ashwapur",
                source=ClaimSource(
                    kind=SourceKind.USER_ENTERED,
                    context="gap_fill",
                ),
                confidence=1,
            )
        ],
        cause="gap_fill_saved",
    )

    assert with_document.version == 1
    assert with_document.current_version.conflicts == ()
    assert with_document.current_version.resolved_data["finances.education_loan"]["value"] == (
        "3800000"
    )

    assert with_gap_fill.version == 2
    assert len(with_gap_fill.claims) == 2
    conflict = with_gap_fill.current_version.conflicts[0]
    assert conflict.field_key == "finances.education_loan"
    assert conflict.status == "unresolved"
    assert {claim.value for claim in conflict.claims} == {"3800000", "4000000"}
    assert "finances.education_loan" not in with_gap_fill.current_version.resolved_data
    assert with_gap_fill.claims[0].provenance == "extracted:doc-arjun-loan"
    assert with_gap_fill.claims[1].provenance == "user_entered"

    # The first immutable snapshot remains usable by a session that selected it.
    assert with_gap_fill.versions[0] == with_document.current_version
    assert len(with_gap_fill.versions[0].claims) == 1


def test_claim_merger_deduplicates_identical_claims_within_one_append() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-arjun",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    first = CaseClaim.new(
        field_key="identity.name",
        value="Arjun Mehta",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-arjun-i20",
            extraction_run_id="extract-arjun-i20-v1",
        ),
        confidence=0.99,
        page=1,
    )
    duplicate = CaseClaim.new(
        field_key="identity.name",
        value="Arjun Mehta",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-arjun-i20",
            extraction_run_id="extract-arjun-i20-v1",
        ),
        confidence=0.99,
        page=1,
    )

    updated = ClaimMerger().append(
        aggregate,
        [first, duplicate],
        cause="document_extracted",
    )

    assert updated.version == 1
    assert updated.claims == (first,)


def test_program_major_ignores_equivalent_degree_wording() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-program-major",
        org_id="org-demo",
        user_id="user-program-major",
        visa_type="F1",
    )
    claims = (
        CaseClaim.new(
            field_key="admission.program_major",
            value="Master of Science in Computer Science",
            source=ClaimSource(
                kind=SourceKind.EXTRACTED,
                document_id="doc-i20",
                extraction_run_id="run-i20",
            ),
            confidence=0.99,
        ),
        CaseClaim.new(
            field_key="admission.program_major",
            value="Computer Science",
            source=ClaimSource(
                kind=SourceKind.EXTRACTED,
                document_id="doc-admit",
                extraction_run_id="run-admit",
            ),
            confidence=0.99,
        ),
    )

    updated = ClaimMerger().append(aggregate, claims, cause="documents_extracted")

    assert updated.current_version.conflicts == ()
    assert updated.current_version.resolved_data["admission.program_major"]["value"] in {
        "Master of Science in Computer Science",
        "Computer Science",
    }


def test_program_major_preserves_real_subject_disagreements() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-program-major-conflict",
        org_id="org-demo",
        user_id="user-program-major-conflict",
        visa_type="F1",
    )
    claims = (
        CaseClaim.new(
            field_key="admission.program_major",
            value="Master of Science in Computer Science",
            source=ClaimSource(
                kind=SourceKind.EXTRACTED,
                document_id="doc-i20",
                extraction_run_id="run-i20",
            ),
            confidence=0.99,
        ),
        CaseClaim.new(
            field_key="admission.program_major",
            value="Data Science",
            source=ClaimSource(
                kind=SourceKind.EXTRACTED,
                document_id="doc-admit",
                extraction_run_id="run-admit",
            ),
            confidence=0.99,
        ),
    )

    updated = ClaimMerger().append(aggregate, claims, cause="documents_extracted")

    assert len(updated.current_version.conflicts) == 1
    assert updated.current_version.conflicts[0].field_key == "admission.program_major"


def test_resolving_set_claim_is_distinct_from_same_valued_ordinary_set() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-resolution-fingerprint",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    extracted = CaseClaim.new(
        field_key="finances.education_loan",
        value="3800000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-loan",
            extraction_run_id="run-loan",
        ),
        confidence=0.99,
    )
    manual = CaseClaim.new(
        field_key="finances.education_loan",
        value="4000000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.USER_ENTERED,
            context="conflict_resolution",
        ),
        confidence=1,
    )
    conflicted = merger.append(
        aggregate,
        [extracted, manual],
        cause="user_updates:conflict_resolution",
    )
    resolver = CaseClaim.new(
        field_key=manual.field_key,
        value=manual.value,
        currency=manual.currency,
        source=manual.source,
        confidence=1,
        resolves_claim_ids=(extracted.id, manual.id),
    )

    resolved = merger.append(
        conflicted,
        [resolver],
        cause="conflict_resolved",
    )

    assert resolved.version == conflicted.version + 1
    assert resolved.claims[-1] == resolver
    assert resolved.current_version.conflicts[0].status == "resolved"


def test_partial_target_set_cannot_resolve_a_three_way_active_conflict() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-partial-resolution",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    competing = tuple(
        CaseClaim.new(
            field_key="finances.education_loan",
            value=value,
            currency="INR",
            source=ClaimSource(
                kind=SourceKind.USER_ENTERED,
                context=f"source_{index}",
            ),
            confidence=1,
        )
        for index, value in enumerate(("3800000", "4000000", "4200000"), start=1)
    )
    conflicted = merger.append(
        aggregate,
        competing,
        cause="competing_claims",
    )
    partial_resolver = CaseClaim.new(
        field_key="finances.education_loan",
        value=competing[1].value,
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.USER_ENTERED,
            context="conflict_resolution",
        ),
        confidence=1,
        resolves_claim_ids=(competing[0].id, competing[1].id),
    )

    unresolved = merger.append(
        conflicted,
        [partial_resolver],
        cause="partial_conflict_resolution",
    )

    assert unresolved.current_version.conflicts[0].status == "unresolved"
    assert "finances.education_loan" not in unresolved.current_version.resolved_data


def test_later_conflicting_evidence_reopens_an_exact_resolution() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-reopened-resolution",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    extracted = CaseClaim.new(
        field_key="finances.education_loan",
        value="3800000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-loan-v1",
            extraction_run_id="run-loan-v1",
        ),
        confidence=0.99,
    )
    manual = CaseClaim.new(
        field_key="finances.education_loan",
        value="4000000",
        currency="INR",
        source=ClaimSource(kind=SourceKind.USER_ENTERED, context="gap_fill"),
        confidence=1,
    )
    conflicted = merger.append(aggregate, [extracted, manual], cause="conflicted")
    resolver = CaseClaim.new(
        field_key=manual.field_key,
        value=manual.value,
        currency=manual.currency,
        source=ClaimSource(
            kind=SourceKind.USER_ENTERED,
            context="conflict_resolution",
        ),
        confidence=1,
        resolves_claim_ids=(extracted.id, manual.id),
    )
    resolved = merger.append(conflicted, [resolver], cause="resolved")
    later_evidence = CaseClaim.new(
        field_key="finances.education_loan",
        value="4200000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-loan-v2",
            extraction_run_id="run-loan-v2",
        ),
        confidence=0.99,
    )

    reopened = merger.append(resolved, [later_evidence], cause="later_evidence")

    assert resolved.current_version.conflicts[0].status == "resolved"
    assert reopened.current_version.conflicts[0].status == "unresolved"
    assert "finances.education_loan" not in reopened.current_version.resolved_data


def test_semantically_equal_indian_money_claims_never_form_a_conflict() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-equal-loan",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    extracted = CaseClaim.new(
        field_key="finances.education_loan",
        value="₹78 lakh",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-loan",
            extraction_run_id="run-loan",
        ),
        confidence=0.99,
    )
    manual = CaseClaim.new(
        field_key="finances.education_loan",
        value="7800000",
        source=ClaimSource(kind=SourceKind.USER_ENTERED, context="gap_fill"),
        confidence=1,
        resolves_claim_ids=(extracted.id,),
    )

    updated = ClaimMerger().append(
        aggregate,
        [extracted, manual],
        cause="user_updates:gap_fill",
    )

    assert updated.current_version.conflicts == ()
    assert updated.current_version.resolved_data["finances.education_loan"]["value"] == ("7800000")


def test_removed_document_claims_stay_out_of_later_case_versions() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-delete",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    document_claim = CaseClaim.new(
        field_key="finances.education_loan",
        value="3800000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-delete",
            extraction_run_id="run-delete",
        ),
        confidence=0.98,
    )
    with_document = merger.append(
        aggregate,
        [document_claim],
        cause="document_extracted:doc-delete",
    )
    without_document = merger.remove_document(
        with_document,
        "doc-delete",
        cause="document_detached:doc-delete",
    )

    updated = merger.append(
        without_document,
        [
            CaseClaim.new(
                field_key="ties.family_in_india",
                value="Parents live in Pune",
                source=ClaimSource(kind=SourceKind.USER_ENTERED, context="gap_fill"),
                confidence=1,
            )
        ],
        cause="user_updates:gap_fill",
    )

    assert document_claim in updated.claims
    assert document_claim not in updated.current_version.claims
    assert "finances.education_loan" not in updated.current_version.resolved_data
    assert updated.current_version.resolved_data["ties.family_in_india"]["value"] == (
        "Parents live in Pune"
    )


def test_removing_a_document_also_removes_dependent_derived_claims() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-derived-delete",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    university = CaseClaim.new(
        field_key="admission.university",
        value="Middlebrook State University",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-admission",
            extraction_run_id="run-admission",
        ),
        confidence=0.99,
    )
    ranking = CaseClaim.new(
        field_key="admission.ranking_tier",
        value="regional_mid",
        source=ClaimSource(
            kind=SourceKind.SYSTEM_DERIVED,
            context="university_ranking_derivation.v1",
        ),
        confidence=1,
    )
    with_document = merger.append(
        aggregate,
        [university, ranking],
        cause="document_extracted:doc-admission",
    )

    removed = merger.remove_document(
        with_document,
        "doc-admission",
        cause="document_detached:doc-admission",
    )

    assert {claim.id for claim in removed.claims} == {university.id, ranking.id}
    assert removed.current_version.claims == ()
    assert "admission.university" not in removed.current_version.resolved_data
    assert "admission.ranking_tier" not in removed.current_version.resolved_data


def test_reattachment_can_restore_an_identical_derived_claim() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-derived-reattach",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    source = ClaimSource(
        kind=SourceKind.EXTRACTED,
        document_id="doc-admission",
        extraction_run_id="run-first",
    )
    first_university = CaseClaim.new(
        field_key="admission.university",
        value="Middlebrook State University",
        source=source,
        confidence=0.99,
    )
    first_ranking = CaseClaim.new(
        field_key="admission.ranking_tier",
        value="regional_mid",
        source=ClaimSource(
            kind=SourceKind.SYSTEM_DERIVED,
            context="university_ranking_derivation.v1",
        ),
        confidence=1,
    )
    extracted = merger.append(
        aggregate,
        [first_university, first_ranking],
        cause="document_extracted:doc-admission",
    )
    removed = merger.remove_document(
        extracted,
        "doc-admission",
        cause="document_detached:doc-admission",
    )
    reattached = merger.append(
        removed,
        [
            CaseClaim.new(
                field_key="admission.university",
                value="Middlebrook State University",
                source=ClaimSource(
                    kind=SourceKind.EXTRACTED,
                    document_id="doc-admission",
                    extraction_run_id="run-second",
                ),
                confidence=0.99,
            ),
            CaseClaim.new(
                field_key="admission.ranking_tier",
                value="regional_mid",
                source=ClaimSource(
                    kind=SourceKind.SYSTEM_DERIVED,
                    context="university_ranking_derivation.v1",
                ),
                confidence=1,
            ),
        ],
        cause="document_extracted:doc-admission",
    )

    assert set(reattached.current_version.resolved_data) == {
        "admission.university",
        "admission.ranking_tier",
    }
    assert len(reattached.claims) == 4


def test_removing_document_preserves_user_corrections_linked_to_its_evidence() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-correction-retained",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    extracted = CaseClaim.new(
        field_key="finances.education_loan",
        value="3800000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.EXTRACTED,
            document_id="doc-loan",
            extraction_run_id="run-loan",
        ),
        confidence=0.98,
    )
    correction = CaseClaim.new(
        field_key="finances.education_loan",
        value="4000000",
        currency="INR",
        source=ClaimSource(
            kind=SourceKind.USER_ENTERED,
            document_id="doc-loan",
            context="review",
        ),
        confidence=1,
        resolves_claim_ids=(extracted.id,),
    )
    with_correction = merger.append(
        aggregate,
        [extracted, correction],
        cause="user_updates:review",
    )

    removed = merger.remove_document(
        with_correction,
        "doc-loan",
        cause="document_detached:doc-loan",
    )

    assert removed.current_version.claims == (correction,)
    assert removed.current_version.resolved_data["finances.education_loan"]["value"] == "4000000"


def test_removing_one_university_source_preserves_ranking_for_another_source() -> None:
    merger = ClaimMerger()
    aggregate = CaseFileAggregate.new(
        case_file_id="case-multiple-university-sources",
        org_id="org-demo",
        user_id="user-arjun",
        visa_type="F1",
    )
    university_claims = [
        CaseClaim.new(
            field_key="admission.university",
            value="Middlebrook State University",
            source=ClaimSource(
                kind=SourceKind.EXTRACTED,
                document_id=document_id,
                extraction_run_id=run_id,
            ),
            confidence=0.99,
        )
        for document_id, run_id in (
            ("doc-admission", "run-admission"),
            ("doc-i20", "run-i20"),
        )
    ]
    ranking = CaseClaim.new(
        field_key="admission.ranking_tier",
        value="regional_mid",
        source=ClaimSource(
            kind=SourceKind.SYSTEM_DERIVED,
            context="university_ranking_derivation.v1",
        ),
        confidence=1,
    )
    extracted = merger.append(
        aggregate,
        [*university_claims, ranking],
        cause="document_extracted:doc-i20",
    )

    removed = merger.remove_document(
        extracted,
        "doc-admission",
        cause="document_detached:doc-admission",
    )

    assert university_claims[0] not in removed.current_version.claims
    assert university_claims[1] in removed.current_version.claims
    assert ranking in removed.current_version.claims
    assert removed.current_version.resolved_data["admission.ranking_tier"]["value"] == (
        "regional_mid"
    )


def test_archetypes_ignore_zero_none_and_empty_answers() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-clean",
        org_id="org-demo",
        user_id="user-clean",
        visa_type="F1",
    )
    source = ClaimSource(kind=SourceKind.USER_ENTERED, context="gap_fill")

    updated = ClaimMerger().append(
        aggregate,
        [
            CaseClaim.new(
                field_key="finances.education_loan",
                value="none",
                source=source,
                confidence=1,
            ),
            CaseClaim.new(
                field_key="history.prior_us_refusal",
                value="[]",
                source=source,
                confidence=1,
            ),
            CaseClaim.new(
                field_key="ties.family_abroad",
                value="[]",
                source=source,
                confidence=1,
            ),
            CaseClaim.new(
                field_key="academics.gap_years",
                value="0",
                source=source,
                confidence=1,
            ),
        ],
        cause="clean_gap_fill",
    )

    assert updated.current_version.archetypes == ()


def test_archetypes_use_normalized_positive_answers() -> None:
    aggregate = CaseFileAggregate.new(
        case_file_id="case-risk",
        org_id="org-demo",
        user_id="user-risk",
        visa_type="F1",
    )
    source = ClaimSource(kind=SourceKind.USER_ENTERED, context="gap_fill")

    updated = ClaimMerger().append(
        aggregate,
        [
            CaseClaim.new(
                field_key="finances.education_loan",
                value="3800000",
                currency="INR",
                source=source,
                confidence=1,
            ),
            CaseClaim.new(
                field_key="history.prior_us_refusal",
                value='[{"section":"214(b)"}]',
                source=source,
                confidence=1,
            ),
            CaseClaim.new(
                field_key="ties.family_abroad",
                value='[{"country":"United States","status":"H1B"}]',
                source=source,
                confidence=1,
            ),
            CaseClaim.new(
                field_key="academics.gap_years",
                value="1",
                source=source,
                confidence=1,
            ),
        ],
        cause="risk_gap_fill",
    )

    assert updated.current_version.archetypes == (
        "family_abroad",
        "family_in_us",
        "gap_years",
        "loan_funded",
        "prior_refusal",
    )
