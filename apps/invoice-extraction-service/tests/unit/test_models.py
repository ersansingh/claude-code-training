import pytest
from pydantic import ValidationError

from invoice_extraction_service.domain.models import InvoiceExtraction, ReasonCode, Usage, UsageSummary

pytestmark = pytest.mark.covers("T-006", "FR-VAL-01", "BR-01", "BR-07")


def test_valid_input_round_trips_with_money_as_strings(valid_input):
    inv = InvoiceExtraction.model_validate(valid_input)
    dumped = inv.model_dump(mode="json")
    assert dumped["total"] == "1205.00"
    assert dumped["line_items"][0]["quantity"] == "4"
    assert InvoiceExtraction.model_validate(dumped) == inv


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total", "1,250.00 EUR"),
        ("total", "-5.00"),
        ("total", "1.005"),
        ("currency", "EURO"),
        ("invoice_date", "01/12/2026"),
        ("bank_iban", "not an iban"),
        ("supplier_name", ""),
    ],
)
def test_invalid_values_are_rejected_with_the_field_named(valid_input, field, value):
    with pytest.raises(ValidationError) as err:
        InvoiceExtraction.model_validate({**valid_input, field: value})
    assert field in str(err.value)


def test_unknown_fields_are_rejected(valid_input):
    with pytest.raises(ValidationError):
        InvoiceExtraction.model_validate({**valid_input, "approved": True})


def test_all_eighteen_reason_codes_exist():
    assert len(ReasonCode) == 18


def test_usage_adds_up():
    total = Usage(input_tokens=1, output_tokens=2) + Usage(input_tokens=3, cache_read_input_tokens=4)
    assert total == Usage(input_tokens=4, output_tokens=2, cache_read_input_tokens=4)
    assert UsageSummary(cost_usd="0.026").model_dump(mode="json")["cost_usd"] == "0.026"
