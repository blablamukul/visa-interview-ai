from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSET_ROOT = REPO_ROOT / "assets" / "mock-profiles"
ROOT_MANIFEST = ASSET_ROOT / "manifest.json"

EXPECTED_PROFILES = {"arjun-mehta", "priya-nair", "rohit-sharma"}
EXPECTED_DOCUMENT_KINDS = {
    "i20_style",
    "admission_letter",
    "bank_statement",
    "funding_evidence",
    "academic_transcript",
}
WATERMARK = b"SPECIMEN - FICTIONAL TRAINING DOCUMENT"
DISCLAIMER = (
    b"Generated for VisaVoice QA. Not valid for admission, banking, immigration, identity, "
    b"or credit verification."
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_json(value: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield key, child
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def test_mock_profile_manifest_and_pdf_contract() -> None:
    root = json.loads(ROOT_MANIFEST.read_text())

    assert root["manifest_version"] == "m2-specimens-v1"
    assert root["totals"] == {
        "accounts": 5,
        "documents": 15,
        "material_discrepancies": 1,
        "profiles": 3,
    }
    assert {profile["slug"] for profile in root["profiles"]} == EXPECTED_PROFILES

    document_ids: set[str] = set()
    pdf_paths: set[Path] = set()
    discrepancies: list[dict[str, Any]] = []

    for profile_ref in root["profiles"]:
        manifest_path = ASSET_ROOT / profile_ref["manifest_path"]
        assert _sha256(manifest_path) == profile_ref["manifest_sha256"]
        profile = json.loads(manifest_path.read_text())
        assert profile["profile_slug"] == profile_ref["slug"]
        assert profile["manifest_version"] == root["manifest_version"]
        assert len(profile["documents"]) == 5
        assert {document["kind"] for document in profile["documents"]} == (EXPECTED_DOCUMENT_KINDS)
        discrepancies.extend(profile["consistency"]["material_discrepancies"])

        for document in profile["documents"]:
            assert document["is_fictional"] is True
            assert document["page_count"] == 1
            assert len(document["document_id"]) == 32
            assert document["document_id"] not in document_ids
            document_ids.add(document["document_id"])

            pdf_path = ASSET_ROOT / document["path"]
            assert pdf_path not in pdf_paths
            pdf_paths.add(pdf_path)
            assert _sha256(pdf_path) == document["pdf_sha256"]

            raw = pdf_path.read_bytes()
            assert raw.startswith(b"%PDF-1.4")
            assert raw.rstrip().endswith(b"%%EOF")
            assert len(re.findall(rb"/Type\s*/Page(?!s)\b", raw)) == 1
            assert WATERMARK in raw
            assert DISCLAIMER in raw
            assert b"/Subtype /Image" not in raw
            assert re.search(rb"\bN\d{10}\b", raw) is None
            for forbidden in (
                b"Department of Homeland Security",
                b"United States Government",
                b"Official Seal",
                b"Purdue University",
            ):
                assert forbidden not in raw

    assert len(document_ids) == 15
    assert len(pdf_paths) == 15
    assert discrepancies == [
        {
            "documented_amount_inr": 3_800_000,
            "field": "finances.education_loan.sanctioned_amount_inr",
            "key": "education_loan_amount",
            "self_reported_amount_inr": 4_000_000,
            "severity": "material",
        }
    ]


def test_ds160_confirmation_browser_fixture_is_fictional_and_receiptable() -> None:
    root = json.loads(ROOT_MANIFEST.read_text())
    fixture = root["browser_fixtures"]["ds160_confirmation"]
    fixture_path = ASSET_ROOT / fixture["path"]

    assert fixture["kind"] == "ds160_confirmation"
    assert fixture["is_fictional"] is True
    assert fixture["page_count"] == 1
    assert len(fixture["document_id"]) == 32
    assert (
        fixture["expected_claims_sha256"]
        == hashlib.sha256(
            json.dumps(
                fixture["expected_claims"],
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
        ).hexdigest()
    )
    assert _sha256(fixture_path) == fixture["pdf_sha256"]

    raw = fixture_path.read_bytes()
    assert raw.startswith(b"%PDF-1.4")
    assert raw.rstrip().endswith(b"%%EOF")
    assert len(re.findall(rb"/Type\s*/Page(?!s)\b", raw)) == 1
    assert WATERMARK in raw
    assert DISCLAIMER in raw
    assert b"DS-160 INTERVIEW PRACTICE CONFIRMATION" in raw
    assert b"not a U.S. government form" in raw
    assert b"/Subtype /Image" not in raw
    for claim in fixture["expected_claims"]:
        assert claim["page"] == 1
        assert claim["verbatim"].encode() in raw


def test_mock_profile_values_are_internally_consistent_except_arjun_loan() -> None:
    profiles = {
        slug: json.loads((ASSET_ROOT / slug / "manifest.json").read_text())
        for slug in EXPECTED_PROFILES
    }

    arjun = profiles["arjun-mehta"]
    arjun_funding = next(
        document for document in arjun["documents"] if document["kind"] == "funding_evidence"
    )
    assert arjun_funding["expected_claims"]["sanctioned_amount_inr"] == 3_800_000
    assert arjun["gap_fill"]["education_loan"]["self_reported_amount_inr"] == 4_000_000

    priya = profiles["priya-nair"]
    assert priya["case_file"]["finances"]["scholarship_usd"] == 39_600
    assert priya["case_file"]["finances"]["first_year_total_usd"] == 49_500
    assert priya["case_file"]["finances"]["scholarship_percent"] == 80

    rohit = profiles["rohit-sharma"]
    assert rohit["case_file"]["finances"]["sponsor_commitment_inr"] == 3_800_000
    assert rohit["case_file"]["finances"]["sponsor_bank_balance_inr"] == 4_250_000
    assert rohit["case_file"]["academics"]["historical_backlogs"] == 2
    assert rohit["case_file"]["academics"]["outstanding_backlogs"] == 0

    for profile in profiles.values():
        case = profile["case_file"]
        for document in profile["documents"]:
            claims = document["expected_claims"]
            assert claims["applicant_name"] == case["identity"]["full_name"]
            if document["kind"] in {"i20_style", "admission_letter"}:
                assert claims["institution"] == case["admission"]["institution"]
                assert claims["program"] == case["admission"]["program"]
                assert claims["program_start"] == case["admission"]["program_start"]
                assert claims["program_end"] == case["admission"]["program_end"]
            if document["kind"] == "i20_style":
                assert claims["first_year_cost_usd"] == case["finances"]["first_year_total_usd"]
            if document["kind"] == "bank_statement":
                assert (
                    claims["opening_balance_inr"]
                    + claims["total_credits_inr"]
                    - claims["total_debits_inr"]
                    == claims["closing_balance_inr"]
                )

    arjun_transcript = next(
        document for document in arjun["documents"] if document["kind"] == "academic_transcript"
    )
    assert round(sum(arjun_transcript["expected_claims"]["semester_gpas"]) / 8, 2) == 8.12

    priya_funding = next(
        document for document in priya["documents"] if document["kind"] == "funding_evidence"
    )
    assert priya_funding["expected_claims"]["annual_award_usd"] == 39_600
    assert (
        priya_funding["expected_claims"]["annual_award_usd"]
        / priya_funding["expected_claims"]["first_year_cost_usd"]
        * 100
        == 80
    )

    rohit_funding = next(
        document for document in rohit["documents"] if document["kind"] == "funding_evidence"
    )
    assert rohit_funding["expected_claims"]["commitment_inr"] == 3_800_000
    assert rohit_funding["expected_claims"]["available_balance_inr"] == 4_250_000
    rohit_transcript = next(
        document for document in rohit["documents"] if document["kind"] == "academic_transcript"
    )
    assert round(sum(rohit_transcript["expected_claims"]["semester_gpas"]) / 6, 2) == 6.82


def test_authentication_fixtures_reference_secrets_without_plaintext_passwords() -> None:
    root = json.loads(ROOT_MANIFEST.read_text())
    accounts = root["authentication_fixtures"]["accounts"]

    assert len(accounts) == 5
    assert {account["kind"] for account in accounts} == {
        "profile",
        "fresh",
        "superadmin",
    }
    assert all(account["password_secret_ref"].endswith("/versions/latest") for account in accounts)
    assert sum("phone_test_fixture" in account for account in accounts) == 4

    for key, _value in _walk_json(root):
        assert key not in {"password", "plaintext_password"}

    superadmin = next(account for account in accounts if account["kind"] == "superadmin")
    assert "phone_test_fixture" not in superadmin
    assert superadmin["email"] == "superadmin.test@visavoice.test"
