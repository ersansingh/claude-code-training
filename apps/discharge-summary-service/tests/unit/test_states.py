"""States, content status and who may change them (T-207). The table is copied by hand from requirements 7.1."""

import itertools

import pytest

from discharge_summary_service.domain.states import (
    BLOCKS_ENCOUNTER,
    FINISHED,
    NEEDS_SETTLEMENT,
    TRANSITIONS,
    UNFINISHED,
    ContentStatus,
    JobState,
    Login,
    may_create,
    may_move,
    may_set_content,
    text_allows,
)

pytestmark = pytest.mark.covers("T-207", "SC-21", "SC-30")

REQUIREMENTS_7_1 = {
    "queued": {"drafting", "cancelled", "failed"},
    "drafting": {"draft ready", "cancelled", "failed"},
    "draft ready": {"approved", "rejected", "expired", "cancelled"},
    "approved": {"filing", "filing failed", "filed"},
    "filing": {"filed", "filing failed"},
    "filing failed": {"filing", "filed", "filed by hand", "not needed", "closed"},
    "failed": {"queued"},
}
ALL = [
    "queued", "drafting", "draft ready", "approved", "filing", "filing failed", "failed", "filed by hand",
    "not needed", "closed", "filed", "rejected", "expired", "cancelled",
]  # fmt: skip
LATER = {
    "filing failed",
    "failed",
    "filed",
    "filed by hand",
    "not needed",
    "closed",
    "rejected",
    "expired",
    "cancelled",
}
RESTORE_MAY_LEAVE = {"queued", "drafting", "draft ready", "approved", "filing", "filing failed", "failed"}
WITHOUT_A_WRITE = {("approved", "filing failed"), ("approved", "filed")}
PAIRS = list(itertools.product(ALL, ALL))
ONLY_API = {"approved", "rejected", "cancelled", "filed by hand", "not needed", "queued"}


def test_there_are_the_14_states_of_the_requirements():
    assert sorted(JobState) == sorted(ALL) and len(ALL) == 14
    assert {s for s in JobState if not TRANSITIONS[s]} == {
        "filed", "filed by hand", "not needed", "closed", "rejected", "expired", "cancelled",
    }  # fmt: skip


@pytest.mark.parametrize(("frm", "to"), PAIRS)
def test_only_the_moves_of_the_requirements_are_allowed(frm, to):
    allowed = to in REQUIREMENTS_7_1.get(frm, set())
    assert (JobState(to) in TRANSITIONS[JobState(frm)]) is allowed
    by_api = may_move(Login.API, JobState(frm), JobState(to))
    by_worker = may_move(Login.WORKER, JobState(frm), JobState(to))
    assert (by_api or by_worker) is allowed
    assert by_api is (allowed and to != "closed" and (frm, to) not in WITHOUT_A_WRITE)
    assert by_worker is (allowed and to not in ONLY_API and (frm, to) != ("filing failed", "filing"))


@pytest.mark.parametrize(("frm", "to"), PAIRS)
def test_restore_has_its_own_closed_list(frm, to):
    never_approved = {"rejected", "expired", "cancelled", "failed"}
    was_approved = frm in {"approved", "filing", "filing failed"}
    allowed = frm in RESTORE_MAY_LEAVE and to in LATER and frm != to and not (was_approved and to in never_approved)
    assert may_move(Login.RESTORE, JobState(frm), JobState(to)) is allowed


@pytest.mark.parametrize("state", ALL)
def test_a_job_starts_queued_except_in_a_restore(state):
    assert may_create(Login.API, JobState(state)) is may_create(Login.WORKER, JobState(state)) is (state == "queued")
    assert may_create(Login.RESTORE, JobState(state)) is (state in LATER)


def test_the_groups_of_states_are_those_of_the_requirements():
    assert {"queued", "drafting", "draft ready", "approved", "filing", "filing failed"} == UNFINISHED
    assert set(ALL) - UNFINISHED == FINISHED
    assert UNFINISHED | {"filed", "filed by hand"} == BLOCKS_ENCOUNTER
    assert {"filed by hand", "not needed", "closed"} == NEEDS_SETTLEMENT


@pytest.mark.parametrize(("login", "frm", "to"), list(itertools.product(Login, ContentStatus, ContentStatus)))
def test_content_status(login, frm, to):
    allowed = {
        ("worker", "none", "stored"),
        ("worker", "deleted", "stored"),
        ("worker", "lost", "stored"),
        ("worker", "stored", "deleted"),
        ("restore", "stored", "deleted"),
        ("restore", "none", "lost"),
        ("restore", "stored", "lost"),
    }
    assert may_set_content(login, frm, to) is ((login, frm, to) in allowed)


@pytest.mark.parametrize(("content", "to"), list(itertools.product(ContentStatus, JobState)))
def test_a_text_that_is_not_stored_refuses_approval_and_file_again_only(content, to):
    assert text_allows(content, to) is (content == "stored" or to not in {"approved", "filing"})
