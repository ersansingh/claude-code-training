"""Exact and general reasons, source changes, and the types that leave the service (T-207)."""

import dataclasses
import typing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from discharge_summary_service.domain import api_names
from discharge_summary_service.domain.models import (
    ApprovalView,
    AuditEvent,
    AuditResult,
    ChangeKind,
    Job,
    JobView,
    RemovalReason,
    Section,
    SectionKey,
    SourceChange,
    SummaryText,
    in_utc,
)
from discharge_summary_service.domain.reasons import FailureReason, GeneralReason, RefusalReason, general, valid_in
from discharge_summary_service.domain.states import JobState

pytestmark = pytest.mark.covers("T-207")

SPEC = Path(__file__).parents[4] / "docs/use-cases/discharge-summary-service/api/discharge-summary-service-openapi.yaml"
NOW = datetime(2027, 1, 5, 12, tzinfo=UTC)


@pytest.fixture(scope="module")
def schemas():
    return yaml.safe_load(SPEC.read_text(encoding="utf-8"))["components"]["schemas"]


def test_reasons_fit_the_states_they_are_for():
    states = {r: {s.value for s in JobState if valid_in(r, s)} for r in FailureReason}
    assert states[FailureReason.TEXT_LOST] == states[FailureReason.INTERNAL_ERROR] == {"failed", "filing failed"}
    assert states[FailureReason.USED_RECORD_PROTECTED] == states[FailureReason.USED_RECORD_MISSING] == {"filing failed"}
    assert all(found and found <= {"failed", "filing failed"} for found in states.values())


def test_every_exact_reason_has_one_general_reason():
    assert all(isinstance(general(reason), GeneralReason) for reason in FailureReason)
    assert {general(reason) for reason in RefusalReason} == {GeneralReason.RULE_NOT_MET}


def test_a_protected_or_missing_record_looks_like_any_other_failed_check():
    checks = {r for r in FailureReason if general(r) is GeneralReason.FILING_CHECK_FAILED}
    assert checks > {FailureReason.USED_RECORD_PROTECTED, FailureReason.USED_RECORD_MISSING}
    assert FailureReason.EHR_DETAILS_MISMATCH in checks
    assert general(RefusalReason.USED_RECORD_PROTECTED) is general(RefusalReason.SOURCE_CHANGED)


def _job(**changes):
    values = {
        "job_id": "job_1",
        "encounter_id": "SYN-E1",
        "requester_id": "u1",
        "filing_key": "fil_1",
        "state": JobState.FILING_FAILED,
        "created_at": NOW,
        "updated_at": NOW,
        "exact_reason": FailureReason.USED_RECORD_PROTECTED,
        "used_record_protected_at": NOW,
    }
    return Job(**{**values, **changes})


def test_the_type_for_replies_logs_and_alerts_holds_the_general_reason_only():
    hints = typing.get_type_hints(JobView)
    assert set(hints) == {"job_id", "state", "created_at", "updated_at", "reason"}
    assert hints["reason"] == GeneralReason | None
    protected, mismatch = _job(), _job(exact_reason=FailureReason.EHR_DETAILS_MISMATCH, used_record_protected_at=None)
    assert protected.view() == mismatch.view()
    assert _job(state=JobState.QUEUED, exact_reason=None).view().reason is None
    assert "protected" not in repr(protected) + repr(protected.view()) and "SYN-E1" not in repr(protected)


def test_an_approval_reply_type_has_no_random_value_token_or_filing_key():
    names = {f.name for f in dataclasses.fields(ApprovalView)}
    assert not names & {"random_value", "token_id", "filing_key", "encounter_id", "job_id"}


def test_only_changes_that_leave_the_text_valid_can_be_acknowledged():
    assert {kind.value: kind.can_be_acknowledged for kind in ChangeKind} == {
        "added": True,
        "changed": True,
        "removed": True,
        "protected added": True,
        "unused record missing": True,
        "used record protected": False,
        "used record missing": False,
    }


def test_only_an_explicit_mark_sets_the_note():
    assert [kind for kind in ChangeKind if kind.sets_the_note] == [ChangeKind.USED_RECORD_PROTECTED]


def test_a_removed_change_and_no_other_carries_the_stated_reason():
    assert SourceChange(ChangeKind.REMOVED, "r1", "result", RemovalReason.ENTERED_IN_ERROR)
    for kind in ChangeKind:
        with pytest.raises(ValueError, match="the reason the EHR stated"):
            SourceChange(kind, "r1", "result", None if kind == "removed" else RemovalReason.ENTERED_IN_ERROR)


def test_the_job_type_has_no_way_to_write_back_and_audit_events_no_login():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _job().used_record_protected_at = None
    assert "login" not in {f.name for f in dataclasses.fields(AuditEvent)}


def test_an_audit_event_shows_the_general_reason():
    base = {"event_id": "e", "job_id": "j", "actor_id": "u", "actor_role": "sign", "action": "approval"}
    refusal = AuditEvent(**base, result=AuditResult.REFUSED, exact_reason=RefusalReason.USED_RECORD_PROTECTED)
    assert refusal.general_reason is GeneralReason.RULE_NOT_MET and "protected" not in repr(refusal)
    failure = AuditEvent(**base, result=AuditResult.FAILED, exact_reason=FailureReason.USED_RECORD_MISSING)
    assert failure.general_reason is GeneralReason.FILING_CHECK_FAILED
    assert AuditEvent(**base, result=AuditResult.SUCCEEDED).general_reason is None
    with pytest.raises(ValueError, match="exact reason"):
        AuditEvent(**base, result=AuditResult.REFUSED)


def test_a_section_appears_once_and_times_need_a_zone():
    section = Section(SectionKey.ALLERGIES, "Allergies", ())
    with pytest.raises(ValueError, match="twice"):
        SummaryText((section, section))
    with pytest.raises(ValueError, match="time zone"):
        in_utc(datetime(2027, 1, 5))
    assert in_utc(NOW.astimezone(timezone(timedelta(hours=-5)))) == NOW


# --- Names of the API specification


def test_states_sections_and_content_status_are_those_of_the_api(schemas):
    from discharge_summary_service.domain.states import ContentStatus

    assert set(schemas["JobState"]["enum"]) == set(JobState)
    assert schemas["SectionKey"]["enum"] == list(SectionKey)
    assert set(schemas["ContentStatus"]["enum"]) == set(ContentStatus)


def test_failure_reasons_match_the_api_one_to_one(schemas):
    names = api_names.FAILURE_REASON
    assert sorted(names.values()) == sorted(schemas["FailureReason"]["enum"])
    assert set(names) == set(GeneralReason) - {GeneralReason.RULE_NOT_MET}
    assert {names[general(reason)] for reason in FailureReason} == set(names.values())


def test_refusals_have_a_problem_code_of_the_api_and_one_audit_reason(schemas):
    assert set(api_names.PROBLEM_CODE) == set(RefusalReason)
    assert set(api_names.PROBLEM_CODE.values()) <= set(schemas["ProblemCode"]["enum"])
    for reason in (RefusalReason.USED_RECORD_PROTECTED, RefusalReason.USED_RECORD_MISSING):
        assert api_names.PROBLEM_CODE[reason] == "NEW_DRAFT_REQUIRED"
    rule = schemas["AuditEvent"]["allOf"][0]
    assert rule["if"]["properties"]["result"]["const"] == "refused"
    assert rule["then"]["properties"]["reason"]["const"] == api_names.AUDIT_REFUSAL


def test_listed_changes_use_the_names_of_the_api(schemas):
    assert list(api_names.SOURCE_CHANGE.values()) == schemas["SourceChange"]["properties"]["change"]["enum"]
    assert {kind for kind in ChangeKind if kind.is_listed} == set(api_names.SOURCE_CHANGE)
    assert not ChangeKind.PROTECTED_ADDED.is_listed and not ChangeKind.UNUSED_RECORD_MISSING.is_listed
