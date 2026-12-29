"""The opt-in rules for services that handle health data (T-205)."""

import io
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import httpx2
import pytest

from common_logging import QUIET_LIBRARIES, JsonFormatter, configure_logging, log_event, logging_problems

pytestmark = pytest.mark.covers("T-205", "SC-27")

PATIENT = "MARKER-PATIENT-000"
EXACT_REASON = "used record protected"
FIELDS = frozenset({"event", "job_id", "error_type"})


@pytest.fixture(autouse=True)
def restore_logging():
    root = logging.getLogger()
    names = [*QUIET_LIBRARIES, "httpcore2.connection", "some.library"]
    before = (root.handlers[:], root.level, {name: logging.getLogger(name).level for name in names})
    yield
    root.handlers[:] = before[0]
    root.setLevel(before[1])
    for name, level in before[2].items():
        logging.getLogger(name).setLevel(level)
        logging.getLogger(name).handlers.clear()


@pytest.fixture
def local_server():
    class Reply(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Reply)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


def _strict(level="INFO", fields=FIELDS):
    stream = io.StringIO()
    configure_logging(level, stream, fields, library_levels=QUIET_LIBRARIES, message_text=False)
    return stream


def _get(client, base):
    with client.Client(trust_env=False) as http:
        assert http.get(f"{base}/patients/{PATIENT}").status_code == 200


def test_library_loggers_are_at_warning_or_above_even_when_the_root_is_at_debug():
    _strict("DEBUG")
    expected = {"httpx", "httpx2", "httpcore", "httpcore2", "anthropic", "psycopg", "psycopg.pool"}
    assert set(QUIET_LIBRARIES) == expected
    assert all(logging.getLogger(name).getEffectiveLevel() >= logging.WARNING for name in expected)


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
@pytest.mark.parametrize("client", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_a_patient_id_in_a_url_is_in_no_output(client, level, local_server, capfd):
    stream = _strict(level)
    _get(client, local_server)
    captured = capfd.readouterr()
    assert PATIENT not in stream.getvalue() + captured.out + captured.err


@pytest.mark.parametrize("client", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_without_the_options_the_same_call_does_write_the_url(client, local_server):
    """Shows that the test above can fail."""
    stream = io.StringIO()
    configure_logging("INFO", stream)
    _get(client, local_server)
    assert PATIENT in stream.getvalue()


def test_message_exception_text_and_unlisted_fields_are_not_written(capfd):
    stream = _strict("DEBUG")
    log = logging.getLogger("service")
    log.warning("refused: %s", EXACT_REASON, extra={"exact_reason": EXACT_REASON, "job_id": "job_1"})
    log.warning("refused", extra={EXACT_REASON: True})
    try:
        raise ValueError(EXACT_REASON)
    except ValueError:
        log.exception(EXACT_REASON, stack_info=True)
    log_event(log, "approval_refused", job_id="job_2")
    captured = capfd.readouterr()
    assert EXACT_REASON not in stream.getvalue() + captured.out + captured.err
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert all("message" not in line and "dropped_fields" not in line for line in lines)
    assert (lines[0]["job_id"], lines[0]["dropped_count"]) == ("job_1", 1)
    assert lines[2]["error_type"] == "ValueError"
    assert lines[3]["event"] == "approval_refused"
    assert lines[3]["source"].startswith("__init__:")


def test_a_failed_write_does_not_print_the_record(capfd):
    class Broken:
        def __str__(self):
            raise RuntimeError(EXACT_REASON)

    stream = _strict()
    logging.getLogger("service").warning(EXACT_REASON, extra={"job_id": Broken()})
    captured = capfd.readouterr()
    assert stream.getvalue() == "" and captured.out == ""
    assert json.loads(captured.err)["event"] == "log_write_failed"


def test_an_intact_set_up_has_no_problems():
    _strict("DEBUG")
    assert logging_problems(QUIET_LIBRARIES) == []


def test_a_handler_added_by_basic_config_is_reported():
    _strict()
    logging.basicConfig()  # does nothing while a handler exists, so nothing is wrong yet
    assert logging_problems(QUIET_LIBRARIES) == []
    logging.basicConfig(force=True)
    assert logging_problems(QUIET_LIBRARIES) == ["logger root has a StreamHandler without the content filter"]


def test_an_empty_root_is_reported_and_the_set_up_replaces_an_earlier_basic_config():
    logging.getLogger().handlers.clear()
    assert "root logger has no handler" in logging_problems({})[0]
    logging.basicConfig()
    assert len(logging_problems({})) == 1
    _strict()
    assert logging_problems(QUIET_LIBRARIES) == []


@pytest.mark.parametrize("name", ["httpx2", "httpcore2.connection"])
def test_a_library_lowered_after_the_set_up_is_reported(name):
    _strict()
    logging.getLogger(name).setLevel(logging.DEBUG)
    assert logging_problems(QUIET_LIBRARIES) == [f"logger {name} is below WARNING"]


def test_a_handler_on_another_logger_and_one_that_writes_messages_are_reported():
    _strict()
    logging.getLogger("some.library").addHandler(logging.StreamHandler())
    logging.getLogger("some.library").addHandler(logging.NullHandler())
    writes_messages = logging.StreamHandler()
    writes_messages.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(writes_messages)
    problems = logging_problems(QUIET_LIBRARIES)
    assert len(problems) == 2
    assert "logger some.library has a StreamHandler without the content filter" in problems


def test_with_the_options_off_the_output_is_what_it_was():
    stream = io.StringIO()
    configure_logging("INFO", stream)
    logging.getLogger("t").info("hello", extra={"run_id": "r1", "other": 1})
    line = json.loads(stream.getvalue())
    del line["ts"]
    assert line == {
        "level": "INFO",
        "logger": "t",
        "message": "hello",
        "run_id": "r1",
        "dropped_fields": ["other"],
    }
