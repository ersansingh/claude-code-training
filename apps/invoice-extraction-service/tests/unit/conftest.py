import io
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage
from pypdf import PdfWriter

from invoice_extraction_service.config import Settings

FIXED_NOW = datetime(2026, 12, 17, 10, 15, 30, tzinfo=UTC)

VALID_INPUT = {
    "document_type": "invoice",
    "supplier_name": "Acme Supplies Ltd",
    "supplier_tax_id": "GB123456789",
    "supplier_address": "1 Example Street, London",
    "invoice_number": "INV-1001",
    "invoice_date": "2026-12-01",
    "due_date": "2026-12-31",
    "po_number": "PO-88213",
    "currency": "EUR",
    "line_items": [
        {"description": "Office chairs", "quantity": "4", "unit_price": "150.00", "amount": "600.00", "tax_rate": None},
        {"description": "Desk lamps", "quantity": "8", "unit_price": "50.00", "amount": "400.00", "tax_rate": None},
    ],
    "subtotal": "1000.00",
    "tax_amount": "205.00",
    "discount_amount": None,
    "shipping_amount": None,
    "total": "1205.00",
    "payment_terms": "Net 30",
    "bank_iban": "GB82WEST12345698765432",
    "field_confidence": None,
}


class FixedClock:
    def now(self):
        return FIXED_NOW


def make_message(content, stop_reason="tool_use", model="claude-opus-5-5", usage=(4000, 500), stop_details=None):
    return BetaMessage.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "stop_details": stop_details,
            "usage": {
                "input_tokens": usage[0],
                "output_tokens": usage[1],
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        }
    )


def tool_message(tool_input, **kw):
    return make_message([{"type": "tool_use", "id": "toolu_1", "name": "record_invoice", "input": tool_input}], **kw)


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **params):
        self.calls.append(params)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, *responses):
        self.messages = FakeMessages(responses)
        self.beta = SimpleNamespace(messages=self.messages)


@pytest.fixture
def settings():
    return Settings(anthropic_api_key="sk-ant-test-0000000000")  # pragma: allowlist secret


@pytest.fixture
def clock():
    return FixedClock()


def pdf_bytes(pages=1):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
def valid_input():
    return {**VALID_INPUT, "line_items": [dict(i) for i in VALID_INPUT["line_items"]]}


@pytest.fixture
def make_pdf():
    return pdf_bytes


@pytest.fixture
def png():
    return PNG_BYTES


@pytest.fixture
def jpeg():
    return JPEG_BYTES


@pytest.fixture
def messages():
    """Factories for SDK responses: messages.tool(input), messages.make(content, ...)."""
    return SimpleNamespace(tool=tool_message, make=make_message)


@pytest.fixture
def fake_client():
    return FakeClient
