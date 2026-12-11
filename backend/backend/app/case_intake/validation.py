from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

_PDF = "application/pdf"
_JPEG = "image/jpeg"
_PNG = "image/png"
_WEBP = "image/webp"
_HEIC = "image/heic"
_HEIF = "image/heif"

SUPPORTED_MEDIA_TYPES = frozenset({_PDF, _JPEG, _PNG, _WEBP, _HEIC, _HEIF})


class DocumentValidationError(ValueError):
    """Stable upload error safe to translate into an API response."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ValidatedDocument:
    original_filename: str
    safe_filename: str
    media_type: str
    size_bytes: int
    sha256: str
    page_count: int | None = None


class DocumentUploadValidator:
    def __init__(
        self,
        *,
        max_bytes: int = 20 * 1024 * 1024,
        max_pdf_pages: int = 50,
    ) -> None:
        if max_bytes <= 0 or max_pdf_pages <= 0:
            raise ValueError("document limits must be positive")
        self.max_bytes = max_bytes
        self.max_pdf_pages = max_pdf_pages

    def validate(
        self,
        *,
        filename: str,
        declared_content_type: str | None,
        data: bytes,
    ) -> ValidatedDocument:
        original_filename = filename.strip()
        if not original_filename:
            raise DocumentValidationError("filename_required", "Choose a file to upload.")
        if not data:
            raise DocumentValidationError("empty_document", "The selected file is empty.")
        if len(data) > self.max_bytes:
            raise DocumentValidationError(
                "document_too_large",
                f"The selected file exceeds the {self.max_bytes // (1024 * 1024)} MiB limit.",
            )

        media_type = _sniff_media_type(data)
        declared = (declared_content_type or "").partition(";")[0].strip().lower()
        if media_type is None:
            raise DocumentValidationError(
                "invalid_document_content",
                "The file content is not a supported PDF or image.",
            )
        if declared and declared not in {media_type, "application/octet-stream"}:
            raise DocumentValidationError(
                "media_type_mismatch",
                "The file content does not match its reported type.",
            )

        page_count = None
        if media_type == _PDF:
            page_count = _validate_pdf(data, max_pages=self.max_pdf_pages)

        return ValidatedDocument(
            original_filename=original_filename,
            safe_filename=_safe_filename(original_filename, media_type),
            media_type=media_type,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            page_count=page_count,
        )


def _sniff_media_type(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return _PDF
    if data.startswith(b"\xff\xd8\xff"):
        return _JPEG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _PNG
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return _WEBP
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in {b"heic", b"heix", b"hevc", b"hevx"}:
            return _HEIC
        if brand in {b"mif1", b"msf1"}:
            return _HEIF
    return None


def _validate_pdf(data: bytes, *, max_pages: int) -> int:
    if b"%%EOF" not in data[-2048:]:
        raise DocumentValidationError("invalid_pdf", "The PDF appears to be incomplete or corrupt.")
    if re.search(rb"/Encrypt\b", data):
        raise DocumentValidationError(
            "encrypted_pdf",
            "Password-protected PDFs cannot be extracted. Upload an unlocked copy.",
        )
    pages = len(re.findall(rb"/Type\s*/Page(?!s)\b", data))
    if pages <= 0:
        raise DocumentValidationError("invalid_pdf", "The PDF contains no readable pages.")
    if pages > max_pages:
        raise DocumentValidationError(
            "pdf_page_limit_exceeded",
            f"The PDF contains {pages} pages; the limit is {max_pages}.",
        )
    return pages


def _safe_filename(filename: str, media_type: str) -> str:
    basename = Path(filename.replace("\\", "/")).name.strip()
    stem = Path(basename).stem
    normalized = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    normalized = re.sub(r"[^A-Za-z0-9]+", "-", normalized).strip("-") or "document"
    extension = {
        _PDF: ".pdf",
        _JPEG: ".jpg",
        _PNG: ".png",
        _WEBP: ".webp",
        _HEIC: ".heic",
        _HEIF: ".heif",
    }[media_type]
    return f"{normalized[:96]}{extension}"
