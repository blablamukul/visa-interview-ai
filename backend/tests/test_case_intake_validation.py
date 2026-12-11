from __future__ import annotations

import pytest

from backend.app.case_intake.validation import (
    DocumentUploadValidator,
    DocumentValidationError,
)


def _pdf(*, pages: int = 1, encrypted: bool = False) -> bytes:
    page_objects = b"\n".join(
        f"{index + 1} 0 obj\n<< /Type /Page >>\nendobj".encode() for index in range(pages)
    )
    encryption = b"\n/Encrypt 99 0 R" if encrypted else b""
    return b"%PDF-1.7\n" + page_objects + encryption + b"\n%%EOF\n"


def test_upload_validation_accepts_a_real_pdf_and_normalizes_its_metadata() -> None:
    validated = DocumentUploadValidator().validate(
        filename=" Loan Letter 2026.PDF ",
        declared_content_type="application/pdf",
        data=_pdf(pages=2),
    )

    assert validated.media_type == "application/pdf"
    assert validated.page_count == 2
    assert validated.safe_filename == "Loan-Letter-2026.pdf"
    assert len(validated.sha256) == 64


def test_upload_validation_rejects_an_extension_spoofed_as_pdf() -> None:
    with pytest.raises(DocumentValidationError) as error:
        DocumentUploadValidator().validate(
            filename="loan-letter.pdf",
            declared_content_type="application/pdf",
            data=b"this is not a PDF",
        )

    assert error.value.code == "invalid_document_content"


@pytest.mark.parametrize(
    ("payload", "expected_type"),
    [
        (b"\xff\xd8\xff\xe0jpeg", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\nimage", "image/png"),
        (b"RIFF\x08\x00\x00\x00WEBPimage", "image/webp"),
        (b"\x00\x00\x00\x18ftypheicimage", "image/heic"),
    ],
)
def test_upload_validation_accepts_supported_phone_image_content(
    payload: bytes,
    expected_type: str,
) -> None:
    validated = DocumentUploadValidator().validate(
        filename="phone-photo",
        declared_content_type="application/octet-stream",
        data=payload,
    )

    assert validated.media_type == expected_type
    assert validated.page_count is None


def test_upload_validation_rejects_encrypted_and_overlong_pdfs() -> None:
    validator = DocumentUploadValidator(max_pdf_pages=2)

    with pytest.raises(DocumentValidationError) as encrypted:
        validator.validate(
            filename="locked.pdf",
            declared_content_type="application/pdf",
            data=_pdf(encrypted=True),
        )
    with pytest.raises(DocumentValidationError) as overlong:
        validator.validate(
            filename="long.pdf",
            declared_content_type="application/pdf",
            data=_pdf(pages=3),
        )

    assert encrypted.value.code == "encrypted_pdf"
    assert overlong.value.code == "pdf_page_limit_exceeded"


def test_upload_validation_enforces_the_byte_limit_before_storage() -> None:
    with pytest.raises(DocumentValidationError) as error:
        DocumentUploadValidator(max_bytes=8).validate(
            filename="photo.jpg",
            declared_content_type="image/jpeg",
            data=b"\xff\xd8\xff" + b"x" * 10,
        )

    assert error.value.code == "document_too_large"
