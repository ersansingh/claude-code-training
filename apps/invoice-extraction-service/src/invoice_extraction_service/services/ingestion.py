"""Ingestion guard: type by content, size and page limits, SHA-256 identity.

Unsupported or oversized files are rejected before any model call, so they cost nothing.
The type comes from the file's magic bytes, never its name, so a ZIP renamed to ``.pdf``
is caught.

Implements: T-009, FR-ING-01, FR-ING-02, FR-ING-03, SC-01, SC-02
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from common_storage import sha256_hex
from invoice_extraction_service.domain.models import ReasonCode, SourceFile

INPUT_SUFFIXES = frozenset({".pdf", ".png", ".jpg", ".jpeg"})
MimeType = Literal["application/pdf", "image/png", "image/jpeg"]
_MAGIC: tuple[tuple[bytes, MimeType], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)


@dataclass(frozen=True)
class Limits:
    max_bytes: int
    max_pages: int


@dataclass(frozen=True)
class Rejection:
    file_name: str
    sha256: str
    size_bytes: int
    code: ReasonCode
    message: str


@dataclass(frozen=True)
class Inspected:
    source: SourceFile
    data: bytes


def detect_mime(data: bytes) -> MimeType | None:
    """Detect a supported type from the leading bytes."""
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    return None


def list_inputs(folder: Path) -> tuple[list[Path], list[Path]]:
    """Split a folder's files into candidate invoices and skipped files (by extension, FR-ING-01)."""
    files = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
    accepted = [p for p in files if p.suffix.lower() in INPUT_SUFFIXES]
    return accepted, [p for p in files if p not in accepted]


def _pdf_pages(data: bytes) -> int:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise PdfReadError("encrypted PDF")
    return len(reader.pages)


def inspect_bytes(file_name: str, data: bytes, limits: Limits) -> Inspected | Rejection:
    """Check one file and return its SourceFile, or why it was rejected."""
    digest = sha256_hex(data)

    def reject(code: ReasonCode, message: str) -> Rejection:
        return Rejection(file_name, digest, len(data), code, message)

    if not data:
        return reject(ReasonCode.UNSUPPORTED_FILE, "The file is empty.")
    if len(data) > limits.max_bytes:
        return reject(
            ReasonCode.FILE_TOO_LARGE,
            f"The file is {len(data) / 1048576:.1f} MB; the limit is {limits.max_bytes // 1048576} MB.",
        )
    mime = detect_mime(data)
    if mime is None:
        return reject(ReasonCode.UNSUPPORTED_FILE, "The file is not a PDF, PNG or JPEG by content.")
    pages: int | None = None
    if mime == "application/pdf":
        try:
            pages = _pdf_pages(data)
        except (PdfReadError, ValueError, OSError):
            return reject(ReasonCode.UNSUPPORTED_FILE, "The PDF is corrupt or encrypted.")
        if pages > limits.max_pages:
            return reject(ReasonCode.FILE_TOO_LARGE, f"The PDF has {pages} pages; the limit is {limits.max_pages}.")
    source = SourceFile(file_name=file_name, sha256=digest, mime_type=mime, size_bytes=len(data), page_count=pages)
    return Inspected(source, data)
