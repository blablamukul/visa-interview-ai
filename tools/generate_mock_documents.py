#!/usr/bin/env python3
"""Generate deterministic fictional M2 applicant documents and manifests."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

try:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas
except ModuleNotFoundError as exc:  # pragma: no cover - operator guidance
    raise SystemExit(
        "reportlab is required. Run with the Codex PDF runtime or install reportlab."
    ) from exc


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_ROOT = REPO_ROOT / "assets" / "mock-profiles"
MANIFEST_VERSION = "m2-specimens-v1"
GENERATOR_TIMESTAMP = "2026-07-18T00:00:00Z"
WATERMARK = "SPECIMEN - FICTIONAL TRAINING DOCUMENT"
DISCLAIMER = (
    "Generated for VisaVoice QA. Not valid for admission, banking, immigration, identity, "
    "or credit verification."
)

PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN_X = 48
FOOTER_TOP = 47

PAPER = HexColor("#FAFAF7")
SURFACE = HexColor("#FFFFFF")
SURFACE_SUNK = HexColor("#F4F4EF")
INK = HexColor("#16150F")
INK_2 = HexColor("#5C5A50")
INK_3 = HexColor("#77756A")
LINE = HexColor("#E7E5DC")
LINE_STRONG = HexColor("#D6D4C8")
ACCENT = HexColor("#1A3C34")
ACCENT_SOFT = HexColor("#E4EEE7")
BAD = HexColor("#A3271F")
BAD_SOFT = HexColor("#F8E5E1")
WATERMARK_COLOR = HexColor("#E4D4D0")


def stable_id(seed_key: str) -> str:
    return hashlib.sha256(seed_key.encode("utf-8")).hexdigest()[:32]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    path.write_text(serialized, encoding="utf-8")


def format_inr(value: int) -> str:
    digits = str(value)
    if len(digits) <= 3:
        grouped = digits
    else:
        tail = digits[-3:]
        head = digits[:-3]
        parts: list[str] = []
        while head:
            parts.append(head[-2:])
            head = head[:-2]
        grouped = ",".join(reversed(parts)) + "," + tail
    return f"INR {grouped}"


def format_usd(value: int) -> str:
    return f"USD {value:,.0f}"


def wrap_text(text: str, font_name: str, font_size: float, width: float) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if stringWidth(candidate, font_name, font_size) <= width:
            current = candidate
            continue
        lines.append(current)
        current = word
    lines.append(current)
    return lines


class SpecimenPage:
    def __init__(
        self,
        path: Path,
        *,
        issuer: str,
        issuer_location: str,
        document_label: str,
        document_id: str,
        issue_date: str,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.canvas = canvas.Canvas(
            str(path),
            pagesize=A4,
            invariant=1,
            pageCompression=0,
            pdfVersion=(1, 4),
        )
        self.canvas.setAuthor("VisaVoice QA")
        self.canvas.setCreator("tools/generate_mock_documents.py")
        self.canvas.setTitle(f"{document_label} - fictional specimen")
        self.canvas.setSubject(WATERMARK)
        self.canvas.setKeywords("fictional specimen training document visavoice")
        self.y = PAGE_HEIGHT - 48
        self._draw_background()
        self._draw_watermark()
        self._draw_header(
            issuer=issuer,
            issuer_location=issuer_location,
            document_label=document_label,
            document_id=document_id,
            issue_date=issue_date,
        )

    def _draw_background(self) -> None:
        self.canvas.setFillColor(PAPER)
        self.canvas.rect(0, 0, PAGE_WIDTH, PAGE_HEIGHT, stroke=0, fill=1)

    def _draw_watermark(self) -> None:
        self.canvas.saveState()
        self.canvas.translate(PAGE_WIDTH / 2, PAGE_HEIGHT / 2)
        self.canvas.rotate(33)
        self.canvas.setFillColor(WATERMARK_COLOR)
        self.canvas.setFont("Helvetica-Bold", 19)
        self.canvas.drawCentredString(0, 0, WATERMARK)
        self.canvas.restoreState()

    def _draw_header(
        self,
        *,
        issuer: str,
        issuer_location: str,
        document_label: str,
        document_id: str,
        issue_date: str,
    ) -> None:
        self.canvas.setFillColor(ACCENT)
        self.canvas.setFont("Courier-Bold", 7.5)
        self.canvas.drawString(MARGIN_X, self.y, "FICTIONAL TRAINING RECORD")

        self.canvas.setFillColor(INK)
        self.canvas.setFont("Helvetica-Bold", 18)
        self.canvas.drawString(MARGIN_X, self.y - 24, issuer)
        self.canvas.setFillColor(INK_2)
        self.canvas.setFont("Helvetica", 8)
        self.canvas.drawString(MARGIN_X, self.y - 38, issuer_location)

        chip_width = 77
        chip_x = PAGE_WIDTH - MARGIN_X - chip_width
        self.canvas.setFillColor(BAD_SOFT)
        self.canvas.roundRect(chip_x, self.y - 17, chip_width, 19, 9.5, stroke=0, fill=1)
        self.canvas.setFillColor(BAD)
        self.canvas.setFont("Courier-Bold", 8)
        self.canvas.drawCentredString(chip_x + chip_width / 2, self.y - 10.5, "SPECIMEN")

        self.canvas.setFillColor(INK_2)
        self.canvas.setFont("Helvetica-Bold", 10.5)
        self.canvas.drawRightString(PAGE_WIDTH - MARGIN_X, self.y - 34, document_label)
        self.canvas.setFont("Courier", 6.8)
        self.canvas.drawRightString(
            PAGE_WIDTH - MARGIN_X,
            self.y - 47,
            f"ISSUED {issue_date}  /  ID {document_id}",
        )

        self.canvas.setStrokeColor(LINE_STRONG)
        self.canvas.setLineWidth(0.7)
        self.canvas.line(MARGIN_X, self.y - 57, PAGE_WIDTH - MARGIN_X, self.y - 57)
        self.y -= 78

    def section(self, title: str) -> None:
        self._require_space(27)
        self.canvas.setFillColor(ACCENT)
        self.canvas.rect(MARGIN_X, self.y - 10, 3, 13, stroke=0, fill=1)
        self.canvas.setFillColor(INK)
        self.canvas.setFont("Helvetica-Bold", 10)
        self.canvas.drawString(MARGIN_X + 10, self.y - 7, title)
        self.y -= 24

    def key_values(self, items: Sequence[tuple[str, str]], *, columns: int = 2) -> None:
        gap = 8
        content_width = PAGE_WIDTH - (2 * MARGIN_X)
        cell_width = (content_width - (gap * (columns - 1))) / columns
        for index in range(0, len(items), columns):
            row = items[index : index + columns]
            wrapped = [wrap_text(value, "Helvetica-Bold", 8.6, cell_width - 18) for _, value in row]
            row_height = max(38, 27 + (max(len(lines) for lines in wrapped) - 1) * 10)
            self._require_space(row_height + 7)
            for column, ((label, _value), lines) in enumerate(zip(row, wrapped, strict=True)):
                x = MARGIN_X + column * (cell_width + gap)
                self.canvas.setFillColor(SURFACE)
                self.canvas.setStrokeColor(LINE)
                self.canvas.roundRect(
                    x,
                    self.y - row_height,
                    cell_width,
                    row_height,
                    6,
                    stroke=1,
                    fill=1,
                )
                self.canvas.setFillColor(INK_3)
                self.canvas.setFont("Courier-Bold", 6.5)
                self.canvas.drawString(x + 9, self.y - 13, label.upper())
                self.canvas.setFillColor(INK)
                self.canvas.setFont("Helvetica-Bold", 8.6)
                text_y = self.y - 27
                for line in lines:
                    self.canvas.drawString(x + 9, text_y, line)
                    text_y -= 10
            self.y -= row_height + 7

    def paragraph(self, text: str, *, size: float = 8.7, leading: float = 12) -> None:
        width = PAGE_WIDTH - (2 * MARGIN_X)
        lines = wrap_text(text, "Helvetica", size, width)
        height = len(lines) * leading + 4
        self._require_space(height)
        self.canvas.setFillColor(INK_2)
        self.canvas.setFont("Helvetica", size)
        for line in lines:
            self.canvas.drawString(MARGIN_X, self.y, line)
            self.y -= leading
        self.y -= 4

    def callout(self, label: str, text: str, *, tone: str = "accent") -> None:
        fill = ACCENT_SOFT if tone == "accent" else SURFACE_SUNK
        edge = ACCENT if tone == "accent" else LINE_STRONG
        width = PAGE_WIDTH - (2 * MARGIN_X)
        lines = wrap_text(text, "Helvetica", 8.4, width - 25)
        height = 29 + len(lines) * 11
        self._require_space(height + 7)
        self.canvas.setFillColor(fill)
        self.canvas.setStrokeColor(edge)
        self.canvas.roundRect(MARGIN_X, self.y - height, width, height, 7, stroke=1, fill=1)
        self.canvas.setFillColor(edge)
        self.canvas.setFont("Courier-Bold", 6.7)
        self.canvas.drawString(MARGIN_X + 12, self.y - 15, label.upper())
        self.canvas.setFillColor(INK)
        self.canvas.setFont("Helvetica", 8.4)
        text_y = self.y - 29
        for line in lines:
            self.canvas.drawString(MARGIN_X + 12, text_y, line)
            text_y -= 11
        self.y -= height + 7

    def table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        widths: Sequence[float],
        *,
        font_size: float = 7.4,
    ) -> None:
        if len(headers) != len(widths):
            raise ValueError("headers and widths must have equal length")
        available = PAGE_WIDTH - (2 * MARGIN_X)
        scale = available / sum(widths)
        scaled = [width * scale for width in widths]
        header_height = 22
        computed_rows: list[tuple[float, list[list[str]]]] = []
        for row in rows:
            cell_lines = [
                wrap_text(str(value), "Helvetica", font_size, width - 12)
                for value, width in zip(row, scaled, strict=True)
            ]
            height = max(22, 11 + max(len(lines) for lines in cell_lines) * 9)
            computed_rows.append((height, cell_lines))
        total_height = header_height + sum(height for height, _ in computed_rows)
        self._require_space(total_height + 8)

        x = MARGIN_X
        self.canvas.setFillColor(ACCENT)
        self.canvas.roundRect(
            x,
            self.y - header_height,
            available,
            header_height,
            5,
            stroke=0,
            fill=1,
        )
        cursor_x = x
        self.canvas.setFillColor(HexColor("#F2F7F2"))
        self.canvas.setFont("Helvetica-Bold", 7)
        for header, width in zip(headers, scaled, strict=True):
            self.canvas.drawString(cursor_x + 6, self.y - 14, header.upper())
            cursor_x += width

        row_top = self.y - header_height
        for row_index, (height, cell_lines) in enumerate(computed_rows):
            fill = SURFACE if row_index % 2 == 0 else SURFACE_SUNK
            self.canvas.setFillColor(fill)
            self.canvas.setStrokeColor(LINE)
            self.canvas.rect(x, row_top - height, available, height, stroke=1, fill=1)
            cursor_x = x
            for column, (lines, width) in enumerate(zip(cell_lines, scaled, strict=True)):
                if column:
                    self.canvas.line(cursor_x, row_top, cursor_x, row_top - height)
                self.canvas.setFillColor(INK if column else INK_2)
                self.canvas.setFont("Helvetica-Bold" if column == 0 else "Helvetica", font_size)
                text_y = row_top - 13
                for line in lines:
                    self.canvas.drawString(cursor_x + 6, text_y, line)
                    text_y -= 9
                cursor_x += width
            row_top -= height
        self.y -= total_height + 8

    def bullets(self, values: Iterable[str]) -> None:
        width = PAGE_WIDTH - (2 * MARGIN_X) - 16
        for value in values:
            lines = wrap_text(value, "Helvetica", 8.3, width)
            height = max(13, len(lines) * 10)
            self._require_space(height + 2)
            self.canvas.setFillColor(ACCENT)
            self.canvas.circle(MARGIN_X + 3, self.y - 3, 1.6, stroke=0, fill=1)
            self.canvas.setFillColor(INK_2)
            self.canvas.setFont("Helvetica", 8.3)
            text_y = self.y
            for line in lines:
                self.canvas.drawString(MARGIN_X + 12, text_y, line)
                text_y -= 10
            self.y -= height + 2

    def _require_space(self, height: float) -> None:
        if self.y - height < FOOTER_TOP + 12:
            raise ValueError(f"document content overflow: y={self.y:.1f}, requested={height:.1f}")

    def finish(self) -> None:
        self.canvas.setStrokeColor(LINE_STRONG)
        self.canvas.line(MARGIN_X, FOOTER_TOP, PAGE_WIDTH - MARGIN_X, FOOTER_TOP)
        self.canvas.setFillColor(INK_3)
        self.canvas.setFont("Helvetica", 6.3)
        self.canvas.drawString(MARGIN_X, 31, DISCLAIMER)
        self.canvas.setFont("Courier", 6.2)
        self.canvas.drawRightString(PAGE_WIDTH - MARGIN_X, 18, "PAGE 1 OF 1  /  FICTIONAL")
        self.canvas.save()


def build_arjun_profile() -> dict[str, Any]:
    applicant = "Arjun Mehta"
    institution = "Middlebrook State University"
    program = "Master of Science in Computer Science"
    return {
        "profile_slug": "arjun-mehta",
        "display_name": applicant,
        "stable_ids": {
            "organization_id": stable_id("m2:v1:org:arjun"),
            "organization_slug": "seed-arjun-mehta",
            "user_id": stable_id("m2:v1:user:arjun"),
            "firebase_uid": "vv_seed_m2_arjun_v1",
            "case_file_id": stable_id("m2:v1:case:arjun:1"),
            "case_file_version": 1,
        },
        "case_file": {
            "visa_type": "F1",
            "identity": {
                "full_name": applicant,
                "date_of_birth": "2003-11-14",
                "age": 22,
                "city": "Indore",
                "state": "Madhya Pradesh",
                "passport_country": "India",
            },
            "admission": {
                "institution": institution,
                "program": program,
                "degree_level": "masters",
                "program_start": "2026-08-24",
                "program_end": "2028-05-19",
                "ranking_tier": "regional_mid",
                "other_applications": [
                    {"institution": "Lakeshore Polytechnic University", "outcome": "admitted"},
                    {"institution": "Purdue University", "outcome": "rejected"},
                ],
            },
            "academics": {
                "degree": "Bachelor of Technology in Computer Science",
                "institution": "Malwa Institute of Digital Engineering",
                "start_date": "2021-08-02",
                "completion_date": "2025-05-30",
                "cgpa": "8.12/10",
                "historical_backlogs": 0,
                "outstanding_backlogs": 0,
                "gap_years": 1,
                "ielts": {"overall": 7.0},
                "gre": {"total": 318},
            },
            "finances": {
                "first_year_total_usd": 46_000,
                "tuition_usd": 28_400,
                "living_usd": 14_600,
                "insurance_and_books_usd": 3_000,
                "education_loan_documented_inr": 3_800_000,
                "family_savings_inr": 850_000,
                "sponsor_annual_income_inr": 1_420_000,
                "planning_exchange_rate_inr_per_usd": 84,
            },
            "ties_and_intent": {
                "family_in_india": "Parents and grandmother in Indore",
                "family_abroad": [],
                "property_or_business": "Family pharmacy and jointly owned family apartment",
                "post_study_plan": (
                    "Return to India for backend and product engineering in health-tech and "
                    "pharmacy logistics."
                ),
            },
            "history": {"prior_us_refusals": [], "work_experience": []},
            "completeness_score": 98,
            "interview_date": "2026-08-05",
            "archetypes": [
                "loan_funded",
                "gap_years",
                "regional_university",
                "stem_masters_default",
                "document_gapfill_conflict",
            ],
        },
        "gap_fill": {
            "why_this_university": (
                "Middlebrook combines applied distributed systems with a health-informatics "
                "capstone that matches the pharmacy operations work I have already done."
            ),
            "gap_explanation": (
                "After graduation I helped digitize inventory and supplier tracking for my "
                "family's pharmacy while preparing my applications."
            ),
            "post_study_plan": (
                "I will return to India for backend or product engineering roles in health-tech "
                "and pharmacy logistics."
            ),
            "education_loan": {
                "answer_text": (
                    "Bank of Ashwapur sanctioned INR 40 lakh, with my father as co-signer."
                ),
                "self_reported_amount_inr": 4_000_000,
            },
            "family_ties": (
                "My parents and grandmother live in Indore, and my father runs our family "
                "pharmacy there."
            ),
            "family_abroad": [],
            "prior_refusals": [],
            "social_media": [
                "linkedin.com/in/arjun-mehta-specimen",
                "@arjunm_specimen",
            ],
        },
        "consistency": {
            "material_discrepancies": [
                {
                    "key": "education_loan_amount",
                    "field": "finances.education_loan.sanctioned_amount_inr",
                    "severity": "material",
                    "documented_amount_inr": 3_800_000,
                    "self_reported_amount_inr": 4_000_000,
                }
            ]
        },
        "documents": [
            {
                "kind": "i20_style",
                "document_id": stable_id("m2:v1:doc:arjun:i20"),
                "filename": "01-i20-style-specimen.pdf",
                "document_label": "STUDENT ELIGIBILITY AND FUNDING SUMMARY",
                "issuer": institution,
                "issuer_location": "Middlebrook, Ohio  /  middlebrook-state.example",
                "issue_date": "2026-05-15",
                "expected_claims": {
                    "applicant_name": applicant,
                    "date_of_birth": "2003-11-14",
                    "citizenship": "India",
                    "institution": institution,
                    "program": program,
                    "degree_level": "masters",
                    "program_start": "2026-08-24",
                    "program_end": "2028-05-19",
                    "student_id": "MSU-SPEC-260184",
                    "specimen_student_reference": "SPEC-N-MSU-260184",
                    "first_year_cost_usd": 46_000,
                    "education_loan_inr": 3_800_000,
                    "education_loan_usd": 45_238,
                    "family_funds_inr": 850_000,
                    "family_funds_usd": 10_119,
                    "total_available_usd": 55_357,
                    "planning_exchange_rate_inr_per_usd": 84,
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "admission_letter",
                "document_id": stable_id("m2:v1:doc:arjun:admit"),
                "filename": "02-admission-letter-specimen.pdf",
                "document_label": "GRADUATE ADMISSION LETTER",
                "issuer": institution,
                "issuer_location": "Graduate Admissions  /  middlebrook-state.example",
                "issue_date": "2026-02-12",
                "expected_claims": {
                    "applicant_name": applicant,
                    "application_id": "MSU-ADM-26-0184-SPEC",
                    "institution": institution,
                    "program": program,
                    "degree_level": "masters",
                    "admission_term": "Fall 2026",
                    "program_start": "2026-08-24",
                    "program_end": "2028-05-19",
                    "admission_status": "unconditional",
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "bank_statement",
                "document_id": stable_id("m2:v1:doc:arjun:bank"),
                "filename": "03-bank-statement-specimen.pdf",
                "document_label": "SIX-MONTH SAVINGS STATEMENT",
                "issuer": "Bank of Ashwapur",
                "issuer_location": "Indore Education Banking Desk  /  ashwapur-bank.example",
                "issue_date": "2026-06-03",
                "expected_claims": {
                    "applicant_name": applicant,
                    "account_holders": ["Dinesh Mehta", applicant],
                    "account_last_four": "4821",
                    "statement_start": "2025-12-01",
                    "statement_end": "2026-05-31",
                    "opening_balance_inr": 802_000,
                    "total_credits_inr": 236_000,
                    "total_debits_inr": 188_000,
                    "closing_balance_inr": 850_000,
                    "average_balance_inr": 824_500,
                    "document_is_specimen": True,
                },
                "month_end_balances_inr": [802_000, 811_500, 819_000, 827_000, 837_500, 850_000],
            },
            {
                "kind": "funding_evidence",
                "funding_type": "education_loan",
                "document_id": stable_id("m2:v1:doc:arjun:funding"),
                "filename": "04-education-loan-sanction-specimen.pdf",
                "document_label": "EDUCATION LOAN SANCTION",
                "issuer": "Bank of Ashwapur",
                "issuer_location": "Education Finance Division  /  ashwapur-bank.example",
                "issue_date": "2026-04-17",
                "expected_claims": {
                    "applicant_name": applicant,
                    "borrower": applicant,
                    "co_borrower": "Dinesh Mehta",
                    "reference": "BA-EDU-2026-0417-SPEC",
                    "institution": institution,
                    "program": program,
                    "sanctioned_amount_inr": 3_800_000,
                    "interest_rate_percent": 10.25,
                    "valid_until": "2026-09-30",
                    "disbursement_method": "direct_to_institution",
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "academic_transcript",
                "document_id": stable_id("m2:v1:doc:arjun:transcript"),
                "filename": "05-academic-transcript-specimen.pdf",
                "document_label": "CONSOLIDATED ACADEMIC TRANSCRIPT",
                "issuer": "Malwa Institute of Digital Engineering",
                "issuer_location": "Indore, Madhya Pradesh  /  mide.example",
                "issue_date": "2025-07-10",
                "expected_claims": {
                    "applicant_name": applicant,
                    "institution": "Malwa Institute of Digital Engineering",
                    "program": "Bachelor of Technology in Computer Science",
                    "program_start": "2021-08-02",
                    "program_end": "2025-05-30",
                    "cgpa": 8.12,
                    "scale": 10,
                    "semester_gpas": [7.60, 7.85, 7.95, 8.05, 8.20, 8.25, 8.45, 8.61],
                    "historical_backlogs": 0,
                    "outstanding_backlogs": 0,
                    "degree_awarded": True,
                    "document_is_specimen": True,
                },
            },
        ],
    }


def build_priya_profile() -> dict[str, Any]:
    applicant = "Priya Nair"
    institution = "Northbridge Institute of Biosciences"
    program = "PhD in Biological Sciences - Molecular Ecology and Genomics"
    return {
        "profile_slug": "priya-nair",
        "display_name": applicant,
        "stable_ids": {
            "organization_id": stable_id("m2:v1:org:priya"),
            "organization_slug": "seed-priya-nair",
            "user_id": stable_id("m2:v1:user:priya"),
            "firebase_uid": "vv_seed_m2_priya_v1",
            "case_file_id": stable_id("m2:v1:case:priya:1"),
            "case_file_version": 1,
        },
        "case_file": {
            "visa_type": "F1",
            "identity": {
                "full_name": applicant,
                "date_of_birth": "2001-09-02",
                "age": 24,
                "city": "Kochi",
                "state": "Kerala",
                "passport_country": "India",
            },
            "admission": {
                "institution": institution,
                "program": program,
                "degree_level": "phd",
                "program_start": "2026-08-31",
                "program_end": "2031-05-23",
                "ranking_tier": "research_specialist",
                "other_applications": [
                    {"institution": "East Pine University", "outcome": "admitted_60_percent"},
                    {"institution": "Stonebridge Research University", "outcome": "rejected"},
                ],
            },
            "academics": {
                "degrees": [
                    {"degree": "BSc Biological Sciences", "cgpa": "9.15/10"},
                    {"degree": "MSc Biotechnology", "cgpa": "9.32/10"},
                ],
                "institution": "Malabar Coast University of Life Sciences",
                "completion_date": "2024-05-31",
                "historical_backlogs": 0,
                "outstanding_backlogs": 0,
                "gap_years": 0,
                "ielts": {"overall": 8.0},
                "gre": {"total": 326},
            },
            "finances": {
                "first_year_total_usd": 49_500,
                "tuition_and_fees_usd": 32_000,
                "living_usd": 14_500,
                "insurance_and_books_usd": 3_000,
                "scholarship_usd": 39_600,
                "scholarship_percent": 80,
                "declared_personal_savings_inr": 1_008_000,
                "sponsor_bank_balance_inr": 1_176_000,
                "planning_exchange_rate_inr_per_usd": 84,
            },
            "ties_and_intent": {
                "family_in_india": "Parents in Kochi",
                "family_abroad": [
                    {
                        "name": "Anjali Nair",
                        "relation": "sister",
                        "country": "United States",
                        "status": "H1B",
                        "city": "Seattle",
                    }
                ],
                "post_study_plan": (
                    "Return to India to lead coastal genomics and biodiversity research."
                ),
            },
            "history": {
                "prior_us_refusals": [],
                "work_experience": [
                    {
                        "employer": "Malabar Estuary Research Collective",
                        "role": "Research Associate",
                        "start_date": "2024-07-01",
                    }
                ],
                "travel": ["Singapore 2024 workshop", "Germany 2025 conference"],
            },
            "completeness_score": 100,
            "interview_date": "2026-08-07",
            "archetypes": [
                "scholarship_funded",
                "family_in_us",
                "strong_academics",
                "phd_research",
            ],
        },
        "gap_fill": {
            "why_this_university": (
                "Northbridge has a coastal genomics group, an estuary field station, and the "
                "population-genomics methods I need for my current research direction."
            ),
            "post_study_plan": (
                "I will return to Kerala and build a long-term coastal biodiversity and "
                "genomics research program."
            ),
            "family_ties": (
                "My parents live in Kochi. My father is a retired port engineer and my mother "
                "is a school principal."
            ),
            "family_abroad": [
                {
                    "name": "Anjali Nair",
                    "relation": "sister",
                    "status": "H1B",
                    "city": "Seattle",
                    "since": "2023-10-01",
                }
            ],
            "funding_explanation": (
                "The institutional fellowship covers USD 39,600 and I am using long-term family "
                "education savings for the remaining cost."
            ),
            "prior_refusals": [],
            "social_media": [
                "linkedin.com/in/priya-nair-specimen",
                "@priyanair_bio_specimen",
            ],
        },
        "consistency": {"material_discrepancies": []},
        "documents": [
            {
                "kind": "i20_style",
                "document_id": stable_id("m2:v1:doc:priya:i20"),
                "filename": "01-i20-style-specimen.pdf",
                "document_label": "STUDENT ELIGIBILITY AND FUNDING SUMMARY",
                "issuer": institution,
                "issuer_location": "Alder Harbor, Massachusetts  /  northbridge-bio.example",
                "issue_date": "2026-05-08",
                "expected_claims": {
                    "applicant_name": applicant,
                    "date_of_birth": "2001-09-02",
                    "citizenship": "India",
                    "institution": institution,
                    "program": program,
                    "degree_level": "phd",
                    "program_start": "2026-08-31",
                    "program_end": "2031-05-23",
                    "student_id": "NIB-SPEC-260077",
                    "specimen_student_reference": "SPEC-N-NIB-260077",
                    "first_year_cost_usd": 49_500,
                    "institutional_funding_usd": 39_600,
                    "personal_funds_inr": 1_008_000,
                    "personal_funds_usd": 12_000,
                    "total_available_usd": 51_600,
                    "planning_exchange_rate_inr_per_usd": 84,
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "admission_letter",
                "document_id": stable_id("m2:v1:doc:priya:admit"),
                "filename": "02-admission-letter-specimen.pdf",
                "document_label": "DOCTORAL ADMISSION LETTER",
                "issuer": institution,
                "issuer_location": "Doctoral Admissions  /  northbridge-bio.example",
                "issue_date": "2026-02-20",
                "expected_claims": {
                    "applicant_name": applicant,
                    "application_id": "NIB-PHD-26-0077-SPEC",
                    "institution": institution,
                    "program": program,
                    "degree_level": "phd",
                    "admission_term": "Fall 2026",
                    "program_start": "2026-08-31",
                    "program_end": "2031-05-23",
                    "admission_status": "unconditional",
                    "funding_reference": "NIB-FEL-26-0077-SPEC",
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "bank_statement",
                "document_id": stable_id("m2:v1:doc:priya:bank"),
                "filename": "03-bank-statement-specimen.pdf",
                "document_label": "SIX-MONTH SAVINGS STATEMENT",
                "issuer": "Coastal Banyan Bank",
                "issuer_location": "Kochi Learning Branch  /  coastal-banyan.example",
                "issue_date": "2026-06-02",
                "expected_claims": {
                    "applicant_name": applicant,
                    "account_holders": [applicant],
                    "account_last_four": "7734",
                    "statement_start": "2025-12-01",
                    "statement_end": "2026-05-31",
                    "opening_balance_inr": 1_094_000,
                    "total_credits_inr": 186_000,
                    "total_debits_inr": 104_000,
                    "closing_balance_inr": 1_176_000,
                    "average_balance_inr": 1_138_400,
                    "document_is_specimen": True,
                },
                "month_end_balances_inr": [
                    1_094_000,
                    1_108_000,
                    1_126_000,
                    1_142_000,
                    1_164_000,
                    1_176_000,
                ],
            },
            {
                "kind": "funding_evidence",
                "funding_type": "graduate_fellowship",
                "document_id": stable_id("m2:v1:doc:priya:funding"),
                "filename": "04-graduate-fellowship-award-specimen.pdf",
                "document_label": "GRADUATE FELLOWSHIP AWARD",
                "issuer": institution,
                "issuer_location": "Graduate Funding Office  /  northbridge-bio.example",
                "issue_date": "2026-03-04",
                "expected_claims": {
                    "applicant_name": applicant,
                    "recipient": applicant,
                    "reference": "NIB-FEL-26-0077-SPEC",
                    "institution": institution,
                    "program": program,
                    "annual_award_usd": 39_600,
                    "first_year_cost_usd": 49_500,
                    "coverage_percent": 80,
                    "maximum_years": 5,
                    "renewal_condition": "satisfactory_academic_progress",
                    "repayment_required": False,
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "academic_transcript",
                "document_id": stable_id("m2:v1:doc:priya:transcript"),
                "filename": "05-consolidated-transcript-specimen.pdf",
                "document_label": "CONSOLIDATED ACADEMIC TRANSCRIPT",
                "issuer": "Malabar Coast University of Life Sciences",
                "issuer_location": "Kochi, Kerala  /  mculs.example",
                "issue_date": "2024-07-15",
                "expected_claims": {
                    "applicant_name": applicant,
                    "institution": "Malabar Coast University of Life Sciences",
                    "program": "BSc Biological Sciences and MSc Biotechnology",
                    "program_start": "2019-08-01",
                    "program_end": "2024-05-31",
                    "degrees": [
                        {
                            "degree": "BSc Biological Sciences",
                            "cgpa": 9.15,
                            "semester_gpas": [9.00, 9.10, 9.20, 9.20, 9.10, 9.30],
                        },
                        {
                            "degree": "MSc Biotechnology",
                            "cgpa": 9.32,
                            "semester_gpas": [9.20, 9.30, 9.40, 9.38],
                        },
                    ],
                    "scale": 10,
                    "historical_backlogs": 0,
                    "outstanding_backlogs": 0,
                    "degrees_awarded": True,
                    "document_is_specimen": True,
                },
            },
        ],
    }


def build_rohit_profile() -> dict[str, Any]:
    applicant = "Rohit Sharma"
    institution = "Cedar Vale University"
    program = "Master of Science in Supply Chain Analytics"
    return {
        "profile_slug": "rohit-sharma",
        "display_name": applicant,
        "stable_ids": {
            "organization_id": stable_id("m2:v1:org:rohit"),
            "organization_slug": "seed-rohit-sharma",
            "user_id": stable_id("m2:v1:user:rohit"),
            "firebase_uid": "vv_seed_m2_rohit_v1",
            "case_file_id": stable_id("m2:v1:case:rohit:1"),
            "case_file_version": 1,
        },
        "case_file": {
            "visa_type": "F1",
            "identity": {
                "full_name": applicant,
                "date_of_birth": "2002-12-08",
                "age": 23,
                "city": "Jaipur",
                "state": "Rajasthan",
                "passport_country": "India",
            },
            "admission": {
                "institution": institution,
                "program": program,
                "degree_level": "masters",
                "program_start": "2026-08-17",
                "program_end": "2028-05-12",
                "ranking_tier": "teaching_focused",
                "other_applications": [
                    {"institution": "Greenfield College of Management", "outcome": "admitted"},
                    {"institution": "North Coast University", "outcome": "rejected"},
                ],
            },
            "academics": {
                "degree": "Bachelor of Business Administration in Logistics and Operations",
                "institution": "Aravali College of Commerce and Management",
                "start_date": "2021-08-02",
                "completion_date": "2024-05-31",
                "cgpa": "6.82/10",
                "historical_backlogs": 2,
                "outstanding_backlogs": 0,
                "gap_years": 0,
                "ielts": {
                    "overall": 6.0,
                    "listening": 6.0,
                    "reading": 6.5,
                    "writing": 5.5,
                    "speaking": 6.0,
                },
                "gre": None,
            },
            "finances": {
                "first_year_total_usd": 39_800,
                "tuition_usd": 24_000,
                "living_usd": 13_300,
                "insurance_and_books_usd": 2_500,
                "sponsor_commitment_inr": 3_800_000,
                "sponsor_bank_balance_inr": 4_250_000,
                "sponsor_annual_income_inr": 2_400_000,
                "planning_exchange_rate_inr_per_usd": 84,
            },
            "ties_and_intent": {
                "family_in_india": "Parents and younger sister in Jaipur",
                "family_abroad": [],
                "post_study_plan": (
                    "Return to India for supply-chain analytics roles in mid-sized manufacturing."
                ),
            },
            "history": {
                "prior_us_refusals": [
                    {
                        "visa_type": "F1",
                        "date": "2026-02-19",
                        "location": "New Delhi",
                        "section": "214(b)",
                        "prior_institution": "Lakeborough Technical University",
                        "prior_program": "MS in Operations Analytics",
                    }
                ],
                "work_experience": [
                    {
                        "employer": "Pinkstone Components Private Limited",
                        "role": "Logistics Coordinator",
                        "start_date": "2024-07-01",
                    }
                ],
            },
            "completeness_score": 100,
            "interview_date": "2026-08-03",
            "archetypes": [
                "prior_refusal",
                "relative_sponsor",
                "low_english_score",
                "backlogs",
                "teaching_focused_university",
            ],
        },
        "gap_fill": {
            "why_this_university": (
                "Cedar Vale teaches applied inventory forecasting and supplier-risk analysis, "
                "which connects directly to my logistics work."
            ),
            "post_study_plan": (
                "I will return to India for a supply-chain analytics role with a mid-sized "
                "manufacturer. My uncle's company is a possible employer, not a guaranteed job."
            ),
            "sponsor_relationship": (
                "Rajiv Sharma is my mother's elder brother. He owns Pinkstone Components and is "
                "sponsoring my first year without expecting repayment."
            ),
            "prior_refusals": [
                {
                    "visa_type": "F1",
                    "date": "2026-02-19",
                    "location": "New Delhi",
                    "section": "214(b)",
                    "reflection": (
                        "My sponsor explanation and program rationale were vague in that interview."
                    ),
                }
            ],
            "family_ties": "My parents and younger sister live in Jaipur.",
            "family_abroad": [],
            "social_media": [
                "linkedin.com/in/rohit-sharma-specimen",
                "@rohit_supply_specimen",
            ],
        },
        "consistency": {"material_discrepancies": []},
        "documents": [
            {
                "kind": "i20_style",
                "document_id": stable_id("m2:v1:doc:rohit:i20"),
                "filename": "01-i20-style-specimen.pdf",
                "document_label": "STUDENT ELIGIBILITY AND FUNDING SUMMARY",
                "issuer": institution,
                "issuer_location": "Cedar Vale, Missouri  /  cedar-vale.example",
                "issue_date": "2026-05-20",
                "expected_claims": {
                    "applicant_name": applicant,
                    "date_of_birth": "2002-12-08",
                    "citizenship": "India",
                    "institution": institution,
                    "program": program,
                    "degree_level": "masters",
                    "program_start": "2026-08-17",
                    "program_end": "2028-05-12",
                    "student_id": "CVU-SPEC-260312",
                    "specimen_student_reference": "SPEC-N-CVU-260312",
                    "first_year_cost_usd": 39_800,
                    "sponsor_funds_inr": 3_800_000,
                    "sponsor_funds_usd": 45_238,
                    "total_available_usd": 45_238,
                    "planning_exchange_rate_inr_per_usd": 84,
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "admission_letter",
                "document_id": stable_id("m2:v1:doc:rohit:admit"),
                "filename": "02-admission-letter-specimen.pdf",
                "document_label": "GRADUATE ADMISSION LETTER",
                "issuer": institution,
                "issuer_location": "Graduate Admissions  /  cedar-vale.example",
                "issue_date": "2026-03-18",
                "expected_claims": {
                    "applicant_name": applicant,
                    "application_id": "CVU-GRAD-26-0312-SPEC",
                    "institution": institution,
                    "program": program,
                    "degree_level": "masters",
                    "admission_term": "Fall 2026",
                    "program_start": "2026-08-17",
                    "program_end": "2028-05-12",
                    "admission_status": "unconditional",
                    "communication_workshop": "recommended_not_required",
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "bank_statement",
                "document_id": stable_id("m2:v1:doc:rohit:bank"),
                "filename": "03-sponsor-bank-statement-specimen.pdf",
                "document_label": "SIX-MONTH SPONSOR STATEMENT",
                "issuer": "Bank of Marugadh",
                "issuer_location": "Jaipur Enterprise Branch  /  bank-marugadh.example",
                "issue_date": "2026-06-01",
                "expected_claims": {
                    "applicant_name": applicant,
                    "account_holders": ["Rajiv Sharma"],
                    "account_last_four": "6108",
                    "statement_start": "2025-12-01",
                    "statement_end": "2026-05-31",
                    "opening_balance_inr": 3_960_000,
                    "total_credits_inr": 1_240_000,
                    "total_debits_inr": 950_000,
                    "closing_balance_inr": 4_250_000,
                    "average_balance_inr": 4_080_000,
                    "document_is_specimen": True,
                },
                "month_end_balances_inr": [
                    3_960_000,
                    4_010_000,
                    4_055_000,
                    4_105_000,
                    4_150_000,
                    4_250_000,
                ],
            },
            {
                "kind": "funding_evidence",
                "funding_type": "sponsor_support",
                "document_id": stable_id("m2:v1:doc:rohit:funding"),
                "filename": "04-sponsor-support-undertaking-specimen.pdf",
                "document_label": "SPONSOR SUPPORT UNDERTAKING",
                "issuer": "Pinkstone Components Private Limited",
                "issuer_location": "Jaipur, Rajasthan  /  pinkstone-components.example",
                "issue_date": "2026-05-12",
                "expected_claims": {
                    "applicant_name": applicant,
                    "sponsor": "Rajiv Sharma",
                    "relationship": "maternal_uncle",
                    "reference": "PCS-SPONSOR-2026-0312-SPEC",
                    "institution": institution,
                    "program": program,
                    "commitment_inr": 3_800_000,
                    "available_balance_inr": 4_250_000,
                    "annual_income_inr": 2_400_000,
                    "repayment_required": False,
                    "document_is_specimen": True,
                },
            },
            {
                "kind": "academic_transcript",
                "document_id": stable_id("m2:v1:doc:rohit:transcript"),
                "filename": "05-academic-transcript-specimen.pdf",
                "document_label": "CONSOLIDATED ACADEMIC TRANSCRIPT",
                "issuer": "Aravali College of Commerce and Management",
                "issuer_location": "Jaipur, Rajasthan  /  accm.example",
                "issue_date": "2024-06-30",
                "expected_claims": {
                    "applicant_name": applicant,
                    "institution": "Aravali College of Commerce and Management",
                    "program": "Bachelor of Business Administration in Logistics and Operations",
                    "program_start": "2021-08-02",
                    "program_end": "2024-05-31",
                    "cgpa": 6.82,
                    "scale": 10,
                    "semester_gpas": [6.40, 6.10, 6.60, 6.90, 7.20, 7.72],
                    "historical_backlogs": 2,
                    "outstanding_backlogs": 0,
                    "backlogs": [
                        {
                            "course": "Business Statistics",
                            "cleared_date": "2022-08-19",
                            "status": "cleared",
                        },
                        {
                            "course": "Managerial Accounting",
                            "cleared_date": "2023-01-20",
                            "status": "cleared",
                        },
                    ],
                    "degree_awarded": True,
                    "document_is_specimen": True,
                },
            },
        ],
    }


def build_ds160_confirmation_fixture() -> dict[str, Any]:
    return {
        "kind": "ds160_confirmation",
        "document_id": stable_id("m35:v1:fixture:ds160-confirmation"),
        "filename": "ds160-confirmation-specimen.pdf",
        "document_label": "DS-160 INTERVIEW PRACTICE CONFIRMATION",
        "issuer": "VisaVoice QA Artifact Lab",
        "issuer_location": "Fictional test records  /  visavoice.test",
        "issue_date": "2026-07-22",
        "expected_claims": [
            {
                "field_key": "ds160.confirmation.application_id",
                "value": "AA00SPEC123",
                "page": 1,
                "verbatim": "Application ID: AA00SPEC123",
            },
            {
                "field_key": "ds160.confirmation.confirmation_number",
                "value": "AA00SPEC123",
                "page": 1,
                "verbatim": "Confirmation Number: AA00SPEC123",
            },
            {
                "field_key": "ds160.personal.given_names",
                "value": "PRIYA IMPORTED",
                "page": 1,
                "verbatim": "Given Names: PRIYA IMPORTED",
            },
            {
                "field_key": "ds160.personal.surname",
                "value": "NAIR",
                "page": 1,
                "verbatim": "Surname: NAIR",
            },
            {
                "field_key": "ds160.personal.date_of_birth",
                "value": "2001-09-02",
                "page": 1,
                "verbatim": "Date of Birth: 02 SEP 2001",
            },
            {
                "field_key": "ds160.personal.passport_country",
                "value": "India",
                "page": 1,
                "verbatim": "Passport Country: INDIA",
            },
            {
                "field_key": "ds160.personal.passport_number",
                "value": "NOTVALIDP01",
                "page": 1,
                "verbatim": "Passport Number: NOTVALIDP01",
            },
            {
                "field_key": "ds160.travel.purpose",
                "value": "F-1 student",
                "page": 1,
                "verbatim": "Travel Purpose: F-1 STUDENT",
            },
        ],
    }


def render_i20_style(profile: dict[str, Any], document: dict[str, Any], path: Path) -> None:
    claims = document["expected_claims"]
    finances = profile["case_file"]["finances"]
    page = SpecimenPage(
        path,
        issuer=document["issuer"],
        issuer_location=document["issuer_location"],
        document_label=document["document_label"],
        document_id=document["document_id"],
        issue_date=document["issue_date"],
    )
    page.section("Student and program")
    page.key_values(
        [
            ("Student", claims["applicant_name"]),
            ("Country", claims["citizenship"]),
            ("Program", claims["program"]),
            ("Degree level", claims["degree_level"].title()),
            ("Program dates", f"{claims['program_start']} to {claims['program_end']}"),
            ("Specimen reference", claims["specimen_student_reference"]),
        ]
    )
    page.section("First-year estimated cost")
    if profile["profile_slug"] == "priya-nair":
        cost_rows = [
            ("Tuition and academic fees", format_usd(finances["tuition_and_fees_usd"])),
            ("Living expenses", format_usd(finances["living_usd"])),
            ("Insurance and books", format_usd(finances["insurance_and_books_usd"])),
            ("Total estimated cost", format_usd(finances["first_year_total_usd"])),
        ]
    else:
        cost_rows = [
            ("Tuition and academic fees", format_usd(finances["tuition_usd"])),
            ("Living expenses", format_usd(finances["living_usd"])),
            ("Insurance and books", format_usd(finances["insurance_and_books_usd"])),
            ("Total estimated cost", format_usd(finances["first_year_total_usd"])),
        ]
    page.table(("Cost category", "Amount"), cost_rows, (3.2, 1.3))

    page.section("Funding evidence declared")
    if "education_loan_inr" in claims:
        funding_rows = [
            (
                "Education loan",
                f"{format_inr(claims['education_loan_inr'])} / "
                f"{format_usd(claims['education_loan_usd'])}",
            ),
            (
                "Family funds",
                f"{format_inr(claims['family_funds_inr'])} / "
                f"{format_usd(claims['family_funds_usd'])}",
            ),
            ("Total available", format_usd(claims["total_available_usd"])),
        ]
    elif "institutional_funding_usd" in claims:
        funding_rows = [
            ("Institutional fellowship", format_usd(claims["institutional_funding_usd"])),
            (
                "Personal savings",
                f"{format_inr(claims['personal_funds_inr'])} / "
                f"{format_usd(claims['personal_funds_usd'])}",
            ),
            ("Total available", format_usd(claims["total_available_usd"])),
        ]
    else:
        funding_rows = [
            (
                "Sponsor commitment",
                f"{format_inr(claims['sponsor_funds_inr'])} / "
                f"{format_usd(claims['sponsor_funds_usd'])}",
            ),
            ("Total available", format_usd(claims["total_available_usd"])),
        ]
    page.table(("Funding source", "Declared amount"), funding_rows, (3.2, 1.3))
    page.callout(
        "Simulation notice",
        (
            "This is a student eligibility and funding summary designed to exercise document "
            "extraction. It is not Form I-20 and carries no immigration or enrollment authority."
        ),
        tone="neutral",
    )
    page.finish()


def render_admission_letter(profile: dict[str, Any], document: dict[str, Any], path: Path) -> None:
    claims = document["expected_claims"]
    page = SpecimenPage(
        path,
        issuer=document["issuer"],
        issuer_location=document["issuer_location"],
        document_label=document["document_label"],
        document_id=document["document_id"],
        issue_date=document["issue_date"],
    )
    page.callout(
        "Admission decision",
        (
            f"{claims['applicant_name']} is admitted to {claims['program']} for "
            f"{claims['admission_term']}."
        ),
    )
    page.paragraph(
        f"Dear {claims['applicant_name']}, the fictional admissions committee has completed "
        f"its review of application {claims['application_id']}. We are offering you "
        f"{claims['admission_status']} admission to the program listed below."
    )
    page.section("Program record")
    items = [
        ("Institution", claims["institution"]),
        ("Program", claims["program"]),
        ("Degree level", claims["degree_level"].title()),
        ("Entry term", claims["admission_term"]),
        ("Start date", claims["program_start"]),
        ("Expected completion", claims["program_end"]),
    ]
    page.key_values(items)
    page.section("Enrollment notes")
    bullets = [
        "Confirm the offer through the fictional applicant portal before 2026-06-30.",
        "Submit final academic records before course registration.",
        "Funding and student-eligibility records are issued separately when applicable.",
    ]
    if "communication_workshop" in claims:
        bullets.append(
            "An academic communication workshop is recommended before classes; it is not an "
            "admission condition."
        )
    if "funding_reference" in claims:
        bullets.append(f"See separate fictional funding reference {claims['funding_reference']}.")
    page.bullets(bullets)
    page.callout(
        "No legal effect",
        "This fictional admission record exists only for product testing and cannot be accepted.",
        tone="neutral",
    )
    page.finish()


def render_bank_statement(profile: dict[str, Any], document: dict[str, Any], path: Path) -> None:
    claims = document["expected_claims"]
    page = SpecimenPage(
        path,
        issuer=document["issuer"],
        issuer_location=document["issuer_location"],
        document_label=document["document_label"],
        document_id=document["document_id"],
        issue_date=document["issue_date"],
    )
    page.section("Account summary")
    page.key_values(
        [
            ("Account holder", " / ".join(claims["account_holders"])),
            ("Related applicant", claims["applicant_name"]),
            ("Account", f"Savings account ending {claims['account_last_four']}"),
            ("Statement period", f"{claims['statement_start']} to {claims['statement_end']}"),
            ("Closing balance", format_inr(claims["closing_balance_inr"])),
            ("Average balance", format_inr(claims["average_balance_inr"])),
        ]
    )
    page.section("Period activity")
    page.table(
        ("Measure", "Amount"),
        [
            ("Opening balance", format_inr(claims["opening_balance_inr"])),
            ("Total credits", format_inr(claims["total_credits_inr"])),
            ("Total debits", format_inr(claims["total_debits_inr"])),
            ("Closing balance", format_inr(claims["closing_balance_inr"])),
        ],
        (3.1, 1.4),
    )
    page.section("Month-end balances")
    months = ("Dec 2025", "Jan 2026", "Feb 2026", "Mar 2026", "Apr 2026", "May 2026")
    page.table(
        ("Month", "Closing balance", "Currency"),
        [
            (month, format_inr(balance), "INR")
            for month, balance in zip(months, document["month_end_balances_inr"], strict=True)
        ],
        (1.4, 2.1, 0.8),
        font_size=7.1,
    )
    page.callout(
        "Statement status",
        "Fictional balances created for extraction testing. No account or funds exist.",
        tone="neutral",
    )
    page.finish()


def render_funding_evidence(profile: dict[str, Any], document: dict[str, Any], path: Path) -> None:
    claims = document["expected_claims"]
    funding_type = document["funding_type"]
    page = SpecimenPage(
        path,
        issuer=document["issuer"],
        issuer_location=document["issuer_location"],
        document_label=document["document_label"],
        document_id=document["document_id"],
        issue_date=document["issue_date"],
    )
    if funding_type == "education_loan":
        page.callout(
            "Sanctioned amount",
            f"{format_inr(claims['sanctioned_amount_inr'])} for {claims['applicant_name']}.",
        )
        page.section("Borrower and study record")
        page.key_values(
            [
                ("Borrower", claims["borrower"]),
                ("Co-borrower", claims["co_borrower"]),
                ("Institution", claims["institution"]),
                ("Program", claims["program"]),
                ("Reference", claims["reference"]),
                ("Validity", f"Through {claims['valid_until']}"),
            ]
        )
        page.section("Sanction terms")
        page.table(
            ("Term", "Value"),
            [
                ("Principal ceiling", format_inr(claims["sanctioned_amount_inr"])),
                ("Floating annual rate", f"{claims['interest_rate_percent']:.2f}%"),
                ("Disbursement", "Direct to the fictional institution"),
                ("Security", "Co-borrower undertaking; no fictional collateral record"),
            ],
            (2.0, 2.5),
        )
        page.paragraph(
            "The principal ceiling is exactly INR 38,00,000. No higher amount is documented in "
            "this sanction record."
        )
    elif funding_type == "graduate_fellowship":
        page.callout(
            "Annual fellowship",
            f"{format_usd(claims['annual_award_usd'])} awarded to {claims['recipient']}.",
        )
        page.section("Award record")
        page.key_values(
            [
                ("Recipient", claims["recipient"]),
                ("Reference", claims["reference"]),
                ("Institution", claims["institution"]),
                ("Program", claims["program"]),
                ("First-year cost", format_usd(claims["first_year_cost_usd"])),
                ("Coverage", f"{claims['coverage_percent']}% of first-year estimated cost"),
            ]
        )
        page.section("Renewal terms")
        page.table(
            ("Term", "Value"),
            [
                ("Maximum duration", f"{claims['maximum_years']} academic years"),
                ("Condition", "Satisfactory academic progress"),
                ("Repayment", "Not required"),
                ("Separate savings", "Student funds the remaining estimated cost"),
            ],
            (2.0, 2.5),
        )
    else:
        page.callout(
            "Sponsor commitment",
            f"{format_inr(claims['commitment_inr'])} committed for {claims['applicant_name']}.",
        )
        page.section("Sponsor and student")
        page.key_values(
            [
                ("Student", claims["applicant_name"]),
                ("Sponsor", claims["sponsor"]),
                ("Relationship", "Maternal uncle"),
                ("Reference", claims["reference"]),
                ("Institution", claims["institution"]),
                ("Program", claims["program"]),
            ]
        )
        page.section("Financial undertaking")
        page.table(
            ("Measure", "Amount or term"),
            [
                ("First-year commitment", format_inr(claims["commitment_inr"])),
                ("Available bank balance", format_inr(claims["available_balance_inr"])),
                ("Annual sponsor income", format_inr(claims["annual_income_inr"])),
                ("Repayment", "Not expected"),
            ],
            (2.0, 2.5),
        )
    page.callout(
        "Fictional evidence",
        "This funding record is a specimen and does not represent money, credit, or an obligation.",
        tone="neutral",
    )
    page.finish()


def render_transcript(profile: dict[str, Any], document: dict[str, Any], path: Path) -> None:
    claims = document["expected_claims"]
    page = SpecimenPage(
        path,
        issuer=document["issuer"],
        issuer_location=document["issuer_location"],
        document_label=document["document_label"],
        document_id=document["document_id"],
        issue_date=document["issue_date"],
    )
    page.section("Student record")
    if "degrees" in claims:
        summary = " / ".join(
            f"{degree['degree']} - {degree['cgpa']:.2f}/10" for degree in claims["degrees"]
        )
        cgpa_label = summary
    else:
        cgpa_label = f"{claims['cgpa']:.2f}/{claims['scale']}"
    page.key_values(
        [
            ("Student", claims["applicant_name"]),
            ("Program", claims["program"]),
            ("Study period", f"{claims['program_start']} to {claims['program_end']}"),
            ("Final result", cgpa_label),
            ("Historical backlogs", str(claims["historical_backlogs"])),
            ("Outstanding backlogs", str(claims["outstanding_backlogs"])),
        ]
    )
    page.section("Semester performance")
    semester_rows: list[tuple[str, str, str]] = []
    if "degrees" in claims:
        counter = 1
        for degree in claims["degrees"]:
            short_degree = degree["degree"].replace("Biological Sciences", "Biological Sci.")
            for value in degree["semester_gpas"]:
                semester_rows.append((f"Semester {counter}", f"{value:.2f}", short_degree))
                counter += 1
    else:
        semester_rows = [
            (f"Semester {index}", f"{value:.2f}", "Completed")
            for index, value in enumerate(claims["semester_gpas"], start=1)
        ]
    page.table(("Term", "GPA / 10", "Record"), semester_rows, (1.3, 1.0, 2.0), font_size=6.9)

    page.section("Backlog record")
    if claims.get("backlogs"):
        page.table(
            ("Course", "Cleared date", "Status"),
            [
                (backlog["course"], backlog["cleared_date"], backlog["status"].title())
                for backlog in claims["backlogs"]
            ],
            (2.2, 1.2, 0.9),
        )
    else:
        page.callout(
            "No backlogs",
            "This academic record contains no historical or outstanding backlogs.",
            tone="neutral",
        )
    page.callout(
        "Transcript status",
        "Fictional grades created for extraction testing. This is not an academic credential.",
        tone="neutral",
    )
    page.finish()


def render_ds160_confirmation(document: dict[str, Any], path: Path) -> None:
    claims = {claim["field_key"]: claim for claim in document["expected_claims"]}
    page = SpecimenPage(
        path,
        issuer=document["issuer"],
        issuer_location=document["issuer_location"],
        document_label=document["document_label"],
        document_id=document["document_id"],
        issue_date=document["issue_date"],
    )
    page.callout(
        "Interview practice only",
        (
            "This fictional artifact is not a U.S. government form, filing receipt, or "
            "confirmation of any submitted application. It exists only to test import and "
            "source-provenance behavior."
        ),
        tone="neutral",
    )
    page.section("Practice application record")
    page.key_values(
        [
            (
                "Application ID",
                claims["ds160.confirmation.application_id"]["value"],
            ),
            (
                "Confirmation number",
                claims["ds160.confirmation.confirmation_number"]["value"],
            ),
            ("Given names", claims["ds160.personal.given_names"]["value"]),
            ("Surname", claims["ds160.personal.surname"]["value"]),
            ("Date of birth", "02 SEP 2001"),
            (
                "Passport country",
                claims["ds160.personal.passport_country"]["value"].upper(),
            ),
            (
                "Passport number",
                claims["ds160.personal.passport_number"]["value"],
            ),
            ("Travel purpose", "F-1 STUDENT"),
        ]
    )
    page.section("Verbatim extraction lines")
    page.bullets(claim["verbatim"] for claim in document["expected_claims"])
    page.section("Artifact handling")
    page.bullets(
        [
            "All names and identifiers on this page are fictional training data.",
            "Each extracted answer must retain page 1 and a verbatim source snippet.",
            "Import accelerates interview preparation only; manual entry remains available.",
        ]
    )
    page.callout(
        "No filing or legal advice",
        (
            "VisaVoice does not file, amend, or advise on DS-160 applications. Use the "
            "application you actually submitted for any real interview preparation."
        ),
        tone="neutral",
    )
    page.finish()


def render_document(profile: dict[str, Any], document: dict[str, Any], path: Path) -> None:
    renderers = {
        "i20_style": render_i20_style,
        "admission_letter": render_admission_letter,
        "bank_statement": render_bank_statement,
        "funding_evidence": render_funding_evidence,
        "academic_transcript": render_transcript,
    }
    renderers[document["kind"]](profile, document, path)


def canonical_checksum(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_authentication_fixtures(profiles: Sequence[dict[str, Any]]) -> dict[str, Any]:
    profile_accounts = {profile["profile_slug"]: profile["stable_ids"] for profile in profiles}
    accounts = [
        {
            "kind": "profile",
            "profile_slug": "arjun-mehta",
            "organization_id": profile_accounts["arjun-mehta"]["organization_id"],
            "user_id": profile_accounts["arjun-mehta"]["user_id"],
            "firebase_uid": "vv_seed_m2_arjun_v1",
            "email": "arjun.test@visavoice.test",
            "password_secret_ref": (
                "projects/visavoice-gcp-project/secrets/"
                "visavoice-test-arjun-password/versions/latest"
            ),
            "phone_test_fixture": {"number": "+919999990101", "otp": "101101"},
            "role": "member",
        },
        {
            "kind": "profile",
            "profile_slug": "priya-nair",
            "organization_id": profile_accounts["priya-nair"]["organization_id"],
            "user_id": profile_accounts["priya-nair"]["user_id"],
            "firebase_uid": "vv_seed_m2_priya_v1",
            "email": "priya.test@visavoice.test",
            "password_secret_ref": (
                "projects/visavoice-gcp-project/secrets/"
                "visavoice-test-priya-password/versions/latest"
            ),
            "phone_test_fixture": {"number": "+919999990102", "otp": "102102"},
            "role": "member",
        },
        {
            "kind": "profile",
            "profile_slug": "rohit-sharma",
            "organization_id": profile_accounts["rohit-sharma"]["organization_id"],
            "user_id": profile_accounts["rohit-sharma"]["user_id"],
            "firebase_uid": "vv_seed_m2_rohit_v1",
            "email": "rohit.test@visavoice.test",
            "password_secret_ref": (
                "projects/visavoice-gcp-project/secrets/"
                "visavoice-test-rohit-password/versions/latest"
            ),
            "phone_test_fixture": {"number": "+919999990103", "otp": "103103"},
            "role": "member",
        },
        {
            "kind": "fresh",
            "organization_id": stable_id("m2:v1:org:fresh"),
            "organization_slug": "seed-fresh-account",
            "user_id": stable_id("m2:v1:user:fresh"),
            "firebase_uid": "vv_seed_m2_fresh_v1",
            "email": "fresh.test@visavoice.test",
            "password_secret_ref": (
                "projects/visavoice-gcp-project/secrets/"
                "visavoice-test-fresh-password/versions/latest"
            ),
            "phone_test_fixture": {"number": "+919999990104", "otp": "104104"},
            "role": "member",
            "state_contract": "no_case_file_no_documents_no_sessions",
        },
        {
            "kind": "superadmin",
            "organization_id": stable_id("m2:v1:org:admin"),
            "organization_slug": "seed-superadmin",
            "user_id": stable_id("m2:v1:user:admin"),
            "firebase_uid": "vv_seed_m2_admin_v1",
            "email": "superadmin.test@visavoice.test",
            "password_secret_ref": (
                "projects/visavoice-gcp-project/secrets/"
                "visavoice-test-superadmin-password/versions/latest"
            ),
            "admin_allowlist_secret_ref": (
                "projects/visavoice-gcp-project/secrets/admin-emails/versions/latest"
            ),
            "role": "superadmin",
        },
    ]
    return {
        "provider_contract": {
            "email_password": "enabled",
            "google": "enabled_separately",
            "phone": "firebase_test_numbers",
        },
        "password_contract": {
            "plaintext_committed": False,
            "source": "google_secret_manager",
        },
        "accounts": accounts,
    }


def manifest_document(
    profile_slug: str,
    document: dict[str, Any],
    pdf_path: Path,
) -> dict[str, Any]:
    payload = {
        key: value for key, value in document.items() if key not in {"month_end_balances_inr"}
    }
    payload.update(
        {
            "path": f"{profile_slug}/{document['filename']}",
            "page_count": 1,
            "is_fictional": True,
            "pdf_sha256": sha256_file(pdf_path),
            "expected_claims_sha256": canonical_checksum(document["expected_claims"]),
        }
    )
    return payload


def manifest_browser_fixture(document: dict[str, Any], pdf_path: Path) -> dict[str, Any]:
    payload = dict(document)
    payload.update(
        {
            "path": document["filename"],
            "page_count": 1,
            "is_fictional": True,
            "pdf_sha256": sha256_file(pdf_path),
            "expected_claims_sha256": canonical_checksum(document["expected_claims"]),
        }
    )
    return payload


def generate_assets(output_root: Path) -> list[Path]:
    profiles = [build_arjun_profile(), build_priya_profile(), build_rohit_profile()]
    generated: list[Path] = []
    profile_refs: list[dict[str, Any]] = []

    for profile in profiles:
        profile_slug = profile["profile_slug"]
        profile_dir = output_root / profile_slug
        profile_dir.mkdir(parents=True, exist_ok=True)
        documents: list[dict[str, Any]] = []
        for document in profile["documents"]:
            pdf_path = profile_dir / document["filename"]
            render_document(profile, document, pdf_path)
            generated.append(pdf_path)
            documents.append(manifest_document(profile_slug, document, pdf_path))

        profile_manifest = {
            "manifest_version": MANIFEST_VERSION,
            "generated_at": GENERATOR_TIMESTAMP,
            "profile_slug": profile_slug,
            "display_name": profile["display_name"],
            "stable_ids": profile["stable_ids"],
            "case_file": profile["case_file"],
            "gap_fill": profile["gap_fill"],
            "consistency": profile["consistency"],
            "documents": documents,
        }
        profile_manifest_path = profile_dir / "manifest.json"
        write_json(profile_manifest_path, profile_manifest)
        generated.append(profile_manifest_path)
        profile_refs.append(
            {
                "slug": profile_slug,
                "display_name": profile["display_name"],
                "manifest_path": f"{profile_slug}/manifest.json",
                "manifest_sha256": sha256_file(profile_manifest_path),
                "document_count": len(documents),
            }
        )

    ds160_confirmation = build_ds160_confirmation_fixture()
    ds160_confirmation_path = output_root / ds160_confirmation["filename"]
    render_ds160_confirmation(ds160_confirmation, ds160_confirmation_path)
    generated.append(ds160_confirmation_path)

    root_manifest = {
        "manifest_version": MANIFEST_VERSION,
        "generated_at": GENERATOR_TIMESTAMP,
        "generator": "tools/generate_mock_documents.py",
        "document_contract": {
            "page_size": "A4",
            "pages_per_document": 1,
            "watermark": WATERMARK,
            "disclaimer": DISCLAIMER,
            "logos_or_seals": False,
            "valid_government_identifiers": False,
            "pdf_byte_determinism": "reportlab_invariant_mode_uncompressed_streams",
            "checksum_algorithm": "sha256",
        },
        "authentication_fixtures": build_authentication_fixtures(profiles),
        "browser_fixtures": {
            "ds160_confirmation": manifest_browser_fixture(
                ds160_confirmation,
                ds160_confirmation_path,
            ),
        },
        "profiles": profile_refs,
        "totals": {
            "accounts": 5,
            "documents": 15,
            "material_discrepancies": 1,
            "profiles": 3,
        },
        "material_discrepancy_contract": {
            "profile_slug": "arjun-mehta",
            "key": "education_loan_amount",
            "documented_amount_inr": 3_800_000,
            "self_reported_amount_inr": 4_000_000,
            "all_other_material_discrepancies_forbidden": True,
        },
    }
    root_manifest_path = output_root / "manifest.json"
    write_json(root_manifest_path, root_manifest)
    generated.append(root_manifest_path)
    return generated


def compare_generated(target_root: Path, generated_root: Path) -> list[str]:
    generated_files = {
        path.relative_to(generated_root): path
        for path in generated_root.rglob("*")
        if path.is_file()
    }
    target_files = {
        path.relative_to(target_root): path
        for path in target_root.rglob("*")
        if path.is_file() and (path.suffix == ".pdf" or path.name == "manifest.json")
    }
    failures: list[str] = []
    for relative, generated in sorted(generated_files.items()):
        target = target_root / relative
        if not target.exists():
            failures.append(f"missing {relative}")
        elif generated.read_bytes() != target.read_bytes():
            failures.append(f"changed {relative}")
    for extra in sorted(target_files.keys() - generated_files.keys()):
        failures.append(f"unexpected {extra}")
    return failures


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="Destination for generated profile manifests and PDFs.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Regenerate in a temporary directory and compare with committed assets.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    target_root = args.output_root.resolve()
    if args.check:
        with tempfile.TemporaryDirectory(prefix="visavoice-mock-docs-") as temp_dir:
            generated_root = Path(temp_dir) / "mock-profiles"
            generate_assets(generated_root)
            failures = compare_generated(target_root, generated_root)
        if failures:
            for failure in failures:
                print(f"mock-document check failed: {failure}")
            return 1
        print("Mock profile assets are deterministic and current.")
        return 0

    generated = generate_assets(target_root)
    root_hash = sha256_file(target_root / "manifest.json")
    print(f"Generated {len(generated) - 4} PDFs and 4 manifests; root sha256={root_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
