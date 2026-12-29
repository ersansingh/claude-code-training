"""What the EHR port guarantees, identifiers, and the content of the audit archive (T-209)."""

import dataclasses
import re

import pytest

from discharge_summary_service.adapters.system import RandomIds, SystemClock
from discharge_summary_service.domain.models import ApprovalRecord, RemovalReason
from discharge_summary_service.ports import (
    ArchivedApproval,
    ArchivedJob,
    EhrError,
    EhrForApi,
    EhrForWorker,
    IncompleteListError,
    MissingMark,
    NotReturned,
    Permanent,
    RecordVersion,
    SourceVersions,
    Temporary,
)

pytestmark = pytest.mark.covers("T-209", "SC-20")


def test_versions_is_on_the_port_that_api_and_worker_share():
    assert "versions" in vars(EhrForApi) and "versions" not in vars(EhrForWorker)
    assert EhrForApi in EhrForWorker.__mro__


@pytest.mark.parametrize("mark", [None, "", "false", 0, 1])
def test_a_missing_or_unreadable_mark_is_an_error_and_never_false(mark):
    with pytest.raises(MissingMark):
        RecordVersion("1", mark)
    assert RecordVersion("1", False).protected is False


@pytest.mark.parametrize("complete", [False, None, "yes"])
def test_an_incomplete_list_is_an_error_and_not_a_shorter_list(complete):
    with pytest.raises(IncompleteListError):
        SourceVersions({}, complete=complete)
    assert issubclass(IncompleteListError, EhrError) and issubclass(MissingMark, EhrError)


def test_a_record_that_is_not_returned_carries_what_the_ehr_says_about_it():
    versions = SourceVersions(
        {"r1": RecordVersion("2", False)},
        {"r2": NotReturned(RemovalReason.ENTERED_IN_ERROR), "r3": NotReturned(replaced_by="r1")},
        complete=True,
    )
    assert versions.of("r1") == RecordVersion("2", False)
    assert versions.of("r2").reason is RemovalReason.ENTERED_IN_ERROR
    assert versions.of("r3").replaced_by == "r1"
    assert versions.of("r4") == NotReturned(None, None)
    assert "r1" not in repr(versions)


def test_the_archive_holds_what_a_restore_needs():
    job = {f.name for f in dataclasses.fields(ArchivedJob)}
    assert job >= {"encounter_id", "requester_id", "filing_key", "last_state", "first_failed_at", "finished_at"}
    assert ArchivedApproval.__annotations__["record"] == ApprovalRecord.__name__
    assert "random_value" in {f.name for f in dataclasses.fields(ApprovalRecord)}


def test_identifiers_are_random_and_have_the_form_of_the_api():
    ids = RandomIds()
    for make, prefix in ((ids.job_id, "job"), (ids.filing_key, "fil"), (ids.hold_id, "hold"), (ids.event_id, "evt")):
        assert re.fullmatch(f"{prefix}_[0-9a-f]{{32}}", make()) and make() != make()
    assert len(ids.random_value()) == 32 and ids.random_value() != ids.random_value()
    assert SystemClock().now().tzinfo is not None


def test_model_errors_carry_a_code_or_a_wait_and_no_message_of_the_api():
    assert Temporary(3.5).retry_after == 3.5
    assert Permanent("invalid_request_error").code == "invalid_request_error"
