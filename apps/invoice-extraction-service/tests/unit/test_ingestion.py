import io
import zipfile

import pytest
from pypdf import PdfWriter

from invoice_extraction_service.domain.models import ReasonCode
from invoice_extraction_service.services.ingestion import (
    Inspected,
    Limits,
    Rejection,
    detect_mime,
    inspect_bytes,
    list_inputs,
)

pytestmark = pytest.mark.covers("T-009", "FR-ING-01", "FR-ING-02", "FR-ING-03", "SC-01", "SC-02")
LIMITS = Limits(max_bytes=30 * 1024 * 1024, max_pages=20)


def test_type_is_detected_from_content(make_pdf, png, jpeg):
    assert detect_mime(make_pdf()) == "application/pdf"
    assert detect_mime(png) == "image/png"
    assert detect_mime(jpeg) == "image/jpeg"
    assert detect_mime(b"PK\x03\x04") is None


def test_valid_pdf_gets_page_count_and_hash(make_pdf):
    result = inspect_bytes("acme.pdf", make_pdf(2), LIMITS)
    assert isinstance(result, Inspected)
    assert result.source.page_count == 2
    assert len(result.source.sha256) == 64


def test_image_has_no_page_count(jpeg):
    result = inspect_bytes("scan.jpg", jpeg, LIMITS)
    assert isinstance(result, Inspected)
    assert result.source.page_count is None


def test_zip_renamed_to_pdf_is_unsupported():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.txt", "x")
    result = inspect_bytes("inv.pdf", buf.getvalue(), LIMITS)
    assert isinstance(result, Rejection)
    assert result.code == ReasonCode.UNSUPPORTED_FILE


def test_oversize_file_is_rejected_before_type_check():
    result = inspect_bytes("big.pdf", b"%PDF-" + b"0" * 2048, Limits(max_bytes=1024, max_pages=20))
    assert isinstance(result, Rejection)
    assert result.code == ReasonCode.FILE_TOO_LARGE


def test_too_many_pages_is_file_too_large(make_pdf):
    result = inspect_bytes("long.pdf", make_pdf(3), Limits(max_bytes=10**7, max_pages=2))
    assert isinstance(result, Rejection)
    assert result.code == ReasonCode.FILE_TOO_LARGE
    assert "3 pages" in result.message


@pytest.mark.parametrize("data", [b"%PDF-1.7 garbage", b""])
def test_corrupt_or_empty_files_are_unsupported(data):
    result = inspect_bytes("bad.pdf", data, LIMITS)
    assert isinstance(result, Rejection)
    assert result.code == ReasonCode.UNSUPPORTED_FILE


def test_encrypted_pdf_is_unsupported():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("pw")
    buf = io.BytesIO()
    writer.write(buf)
    result = inspect_bytes("locked.pdf", buf.getvalue(), LIMITS)
    assert isinstance(result, Rejection)
    assert result.code == ReasonCode.UNSUPPORTED_FILE


def test_listing_skips_other_extensions_and_hidden_files(tmp_path):
    for name in ("b.pdf", "a.PNG", "c.jpeg", "notes.docx", ".hidden.pdf"):
        (tmp_path / name).write_bytes(b"x")
    accepted, skipped = list_inputs(tmp_path)
    assert [p.name for p in accepted] == ["a.PNG", "b.pdf", "c.jpeg"]
    assert [p.name for p in skipped] == ["notes.docx"]
