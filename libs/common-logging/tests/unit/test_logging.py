import io
import json
import logging

import pytest

from common_logging import JsonFormatter, configure_logging, log_event, redact

pytestmark = pytest.mark.covers("T-005", "NFR-08", "NFR-15", "SC-09")


def _capture(allowed=None):
    stream = io.StringIO()
    if allowed is None:
        configure_logging("DEBUG", stream)
    else:
        configure_logging("DEBUG", stream, allowed)
    return stream


def _lines(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_allow_listed_fields_are_emitted_and_others_dropped():
    stream = _capture()
    log_event(logging.getLogger("t"), "invoice_done", run_id="r1", line_items=[{"amount": "10.00"}], cost_usd="0.026")
    (line,) = _lines(stream)
    assert line["event"] == "invoice_done"
    assert line["run_id"] == "r1"
    assert line["cost_usd"] == "0.026"
    assert "line_items" not in line
    assert line["dropped_fields"] == ["line_items"]


@pytest.mark.parametrize(
    ("raw", "hidden"),
    [
        ("key sk-ant-api03-abcdefghijkl", "sk-ant-api03"),  # pragma: allowlist secret
        ("iban GB82WEST12345698765432 printed", "GB82WEST12345698765432"),
        ("iban GB82 WEST 1234 5698 7654 32 printed", "WEST 1234"),
        ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
    ],
)
def test_secrets_and_ibans_are_redacted_in_messages_and_fields(raw, hidden):
    stream = _capture()
    logging.getLogger("t").warning(raw, extra={"model": raw})
    (line,) = _lines(stream)
    assert hidden not in line["message"]
    assert hidden not in line["model"]
    assert redact(raw) != raw


def test_lists_are_cleaned_and_numbers_kept():
    stream = _capture()
    fake_key = "sk-ant-api03-zzzzzzzzzz"  # pragma: allowlist secret
    log_event(logging.getLogger("t"), "e", reason_codes=["TOTAL_MISMATCH", fake_key], attempt=2)
    (line,) = _lines(stream)
    assert line["reason_codes"] == ["TOTAL_MISMATCH", "[REDACTED_KEY]"]
    assert line["attempt"] == 2


def test_exception_type_is_logged_without_traceback_payload():
    stream = _capture()
    try:
        raise ValueError("bad GB82WEST12345698765432")
    except ValueError:
        logging.getLogger("t").exception("failed")
    (line,) = _lines(stream)
    assert line["error_type"] == "ValueError"
    assert "GB82WEST" not in json.dumps(line)


def test_custom_allow_list_and_object_values():
    stream = _capture(allowed={"custom"})
    logging.getLogger("t").info("x", extra={"custom": object(), "run_id": "dropped"})
    (line,) = _lines(stream)
    assert line["custom"].startswith("<object")
    assert line["dropped_fields"] == ["run_id"]


def test_formatter_is_one_json_object_per_line():
    record = logging.makeLogRecord({"msg": "hello", "levelname": "INFO", "name": "n"})
    assert json.loads(JsonFormatter().format(record))["message"] == "hello"
