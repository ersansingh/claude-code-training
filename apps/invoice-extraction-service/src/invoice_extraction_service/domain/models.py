"""Domain models for invoice extraction, matching requirements section 7.1 and the API spec.

Money is ``Decimal`` with at most two places, serialised as a string, so reconciliation is
exact and "1,250.00 EUR" is rejected instead of silently parsed. The tool schema sent to
Claude is generated from ``InvoiceExtraction``, so the model and the validator can't drift.

Implements: T-006, FR-VAL-01, BR-01, BR-07, FR-EXT-06, FR-EXT-07, FR-EXT-08, FR-OUT-01
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, WithJsonSchema

MONEY_PATTERN = r"^\d+(\.\d{1,2})?$"
DECIMAL_PATTERN = r"^\d+(\.\d+)?$"


def _money_str(value: Decimal) -> str:
    return f"{value:.2f}"


Money = Annotated[
    Decimal,
    Field(ge=0, max_digits=14, decimal_places=2),
    PlainSerializer(_money_str, return_type=str),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": MONEY_PATTERN,
            "description": "Amount as printed, as a decimal string with at most 2 places, no symbols",
        }
    ),
]
Quantity = Annotated[
    Decimal,
    Field(ge=0),
    PlainSerializer(str, return_type=str),
    WithJsonSchema({"type": "string", "pattern": DECIMAL_PATTERN}),
]
Iban = Annotated[str, Field(pattern=r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")]


class DocumentType(StrEnum):
    INVOICE = "invoice"
    CREDIT_NOTE = "credit_note"
    RECEIPT = "receipt"
    STATEMENT = "statement"
    OTHER = "other"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ReasonCode(StrEnum):
    """Review reason codes (BR-07)."""

    SCHEMA_INVALID = "SCHEMA_INVALID"
    NO_TOOL_CALL = "NO_TOOL_CALL"
    TRUNCATED = "TRUNCATED"
    REFUSAL = "REFUSAL"
    TOTAL_MISMATCH = "TOTAL_MISMATCH"
    LINE_MISMATCH = "LINE_MISMATCH"
    MISSING_PO = "MISSING_PO"
    INVALID_PO = "INVALID_PO"
    MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
    FUTURE_DATE = "FUTURE_DATE"
    STALE_DATE = "STALE_DATE"
    DUE_BEFORE_INVOICE = "DUE_BEFORE_INVOICE"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
    NOT_AN_INVOICE = "NOT_AN_INVOICE"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    UNSUPPORTED_FILE = "UNSUPPORTED_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    API_ERROR = "API_ERROR"


class Outcome(StrEnum):
    VALID = "valid"
    NEEDS_REVIEW = "needs_review"
    ERROR = "error"


_STRICT = ConfigDict(extra="forbid")


class LineItem(BaseModel):
    model_config = _STRICT

    description: str = Field(min_length=1)
    quantity: Quantity
    unit_price: Money
    amount: Money
    tax_rate: Quantity | None = None


class FieldConfidence(BaseModel):
    """Model-reported confidence for the header fields that drive routing."""

    model_config = _STRICT

    supplier_name: Confidence | None = None
    invoice_number: Confidence | None = None
    invoice_date: Confidence | None = None
    po_number: Confidence | None = None
    currency: Confidence | None = None
    total: Confidence | None = None


class InvoiceExtraction(BaseModel):
    """Invoice fields copied exactly as printed; absent optional fields are null."""

    model_config = _STRICT

    document_type: DocumentType
    supplier_name: str = Field(min_length=1)
    supplier_tax_id: str | None = None
    supplier_address: str | None = None
    invoice_number: str = Field(min_length=1)
    invoice_date: date
    due_date: date | None = None
    po_number: str | None = None
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    line_items: list[LineItem]
    subtotal: Money
    tax_amount: Money
    discount_amount: Money | None = None
    shipping_amount: Money | None = None
    total: Money
    payment_terms: str | None = None
    bank_iban: Iban | None = None
    field_confidence: FieldConfidence | None = None


class SourceFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_name: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mime_type: Literal["application/pdf", "image/png", "image/jpeg"]
    size_bytes: int = Field(ge=1)
    page_count: int | None = None


class Reason(BaseModel):
    code: ReasonCode
    message: str
    field: str | None = None
    expected: str | None = None
    actual: str | None = None
    attempt: int = Field(default=1, ge=0)


class Usage(BaseModel):
    """Token usage of one or more model calls."""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_creation_input_tokens=self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
        )


class UsageSummary(Usage):
    calls: int = 0
    cost_usd: Annotated[Decimal, PlainSerializer(str, return_type=str)] = Decimal(0)


class ProcessingMetadata(BaseModel):
    model: str
    prompt_version: str
    processed_at: datetime
    config_hash: str


class InvoiceOutcome(BaseModel):
    """Result of processing one invoice; serialises to the API spec's ExtractionResult shape."""

    outcome: Outcome
    source: SourceFile | None
    file_name: str
    extraction: dict[str, Any] | None = None
    reasons: list[Reason] = Field(default_factory=list)
    attempts: int = Field(default=0, ge=0)
    metadata: ProcessingMetadata
    usage: UsageSummary = Field(default_factory=UsageSummary)

    @property
    def reason_codes(self) -> list[str]:
        return [r.code.value for r in self.reasons]
