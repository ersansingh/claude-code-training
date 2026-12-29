"""Rule (b) of T-210: what the restore login may do, and nothing else.

Implements: T-234
"""

from __future__ import annotations

import pytest
from ds_itest.jobs import (
    API,
    APPROVED_ONCE,
    RESTORE,
    SETTLED,
    STATES,
    WORKER,
    Jobs,
    NewJob,
    new_job,
    not_permitted,
    refused,
)

pytestmark = [pytest.mark.covers("T-234", "SC-30"), pytest.mark.docker]

MAY_LEAVE = {"queued", "drafting", "draft ready", "approved", "filing", "filing failed", "failed"}
MAY_REACH = set(STATES) - {"queued", "drafting", "draft ready", "approved", "filing"}


@pytest.fixture(autouse=True)
def restore_enabled(database):
    database.enable(RESTORE)
    yield
    database.disable(RESTORE)


def _restore(jobs: Jobs, job: NewJob, frm: str, to: str, **times: str) -> None:
    """What the restore tool does in one commit: approval and filing row, settlement, move."""
    rows = [jobs.approval(job), jobs.filing(job)] if to in APPROVED_ONCE and frm not in APPROVED_ONCE else []
    if to in SETTLED:
        rows.append(jobs.settlement(job, to, times.get("finished", "5 days")))
    jobs.run(RESTORE, *rows, jobs.restore_move(job, to, **times))


@pytest.mark.parametrize("to", STATES)
@pytest.mark.parametrize("frm", STATES)
def test_only_the_closed_list_passes(database, jobs, frm, to):
    job = jobs.reach(frm)
    loses_approval = frm in APPROVED_ONCE and to not in APPROVED_ONCE
    if frm not in MAY_LEAVE or to not in MAY_REACH or frm == to or loses_approval:
        with refused(database, "move_not_allowed"):
            jobs.run(RESTORE, jobs.restore_move(job, to))
    else:
        _restore(jobs, job, frm, to)
        assert jobs.value(job, "state") == to


@pytest.mark.parametrize("state", STATES)
def test_a_lost_job_is_created_only_in_a_later_state(database, jobs, state):
    job = new_job()
    rows = [jobs.restored(job, state)]
    if state in APPROVED_ONCE:
        rows += [jobs.approval(job), jobs.filing(job)]
    if state in SETTLED:
        rows.append(jobs.settlement(job, state, "5 days"))
    if state not in MAY_REACH:
        with refused(database, "start_state"):
            jobs.run(RESTORE, rows[0])
        return
    jobs.run(RESTORE, *rows)
    assert (jobs.value(job, "state"), jobs.value(job, "content_status")) == (state, "lost")


@pytest.mark.parametrize("to", sorted(SETTLED))
def test_a_settled_state_needs_the_settlement_with_its_original_time(database, jobs, to):
    job = jobs.reach("filing failed")
    with refused(database, "settlement_missing"):
        jobs.run(RESTORE, jobs.restore_move(job, to))
    with refused(database, "settlement_missing"):
        jobs.run(RESTORE, jobs.settlement(job, to, "6 days"), jobs.restore_move(job, to))
    with refused(database, "original_time"):
        jobs.run(RESTORE, jobs.settlement(job, to), jobs.restore_move(job, to))
    with refused(database, "original_time"):
        jobs.run(RESTORE, jobs.settlement(job, to, "5 days"), jobs.restore_move(job, to, finished="-2 days"))
    _restore(jobs, job, "filing failed", to)


@pytest.mark.parametrize("ago", [0, 400])
def test_a_close_needs_30_days_between_the_archived_times_whatever_today_is(database, jobs, ago):
    job = jobs.reach("filing failed")
    finished = f"{ago} days"
    with refused(database, "too_early"):
        _restore(jobs, job, "filing failed", "closed", first_failed=f"{ago + 29} days", finished=finished)
    _restore(jobs, job, "filing failed", "closed", first_failed=f"{ago + 30} days", finished=finished)


def test_a_close_passes_under_hold_conflict_and_note_but_the_text_stays(database, jobs):
    job = jobs.reach("filing failed")
    for column in ("copy_conflict_at", "used_record_protected_at"):
        jobs.run(WORKER, jobs.set_time(job, column))
    jobs.run(API, jobs.lift(jobs.place_hold(job)))
    hold = jobs.place_hold(job)
    _restore(jobs, job, "filing failed", "closed", first_failed="90 days", finished="45 days")
    for login in (WORKER, RESTORE):
        with refused(database, "hold"):
            jobs.run(login, jobs.delete_content(job))
    jobs.run(API, jobs.lift(hold))
    for login in (WORKER, RESTORE):
        with refused(database, "recent_lift"):
            jobs.run(login, jobs.delete_content(job))
    jobs.age(job, "12 hours")
    jobs.run(RESTORE, jobs.delete_content(job))
    assert jobs.value(job, "content_status") == "deleted"


@pytest.mark.parametrize("to", ["rejected", "expired", "cancelled", "failed"])
def test_a_job_with_an_approval_is_refused_a_state_without_one(database, jobs, to):
    ready, new = jobs.reach("draft ready"), new_job()
    with refused(database, "approval_without_move"):
        jobs.run(RESTORE, jobs.approval(ready), jobs.filing(ready), jobs.restore_move(ready, to))
    with refused(database, "approval_without_move"):
        jobs.run(RESTORE, jobs.restored(new, to), jobs.approval(new), jobs.filing(new))
    jobs.run(RESTORE, jobs.restored(new, to))
    _restore(jobs, ready, "draft ready", "filing failed")


def test_an_approval_is_restored_in_spite_of_the_note(database, jobs):
    job = jobs.reach("draft ready")
    jobs.run(WORKER, jobs.set_time(job, "used_record_protected_at"))
    _restore(jobs, job, "draft ready", "filing failed")
    with refused(database, "note_set"):
        jobs.run(API, jobs.move(job, "filing"))


def test_restore_adds_no_attempt_version_or_note_and_clears_none(database, jobs):
    job = jobs.reach("filing")
    for statement in (
        jobs.attempt(job),
        jobs.version(job, 2),
        jobs.set_time(job, "used_record_protected_at"),
        jobs.clear(job, "used_record_protected_at"),
        jobs.clear(job, "copy_conflict_at"),
    ):
        with not_permitted(database):
            jobs.run(RESTORE, statement)


def test_open_job_and_filing_rules_still_apply(database, jobs):
    open_job = jobs.reach("drafting")
    second = new_job(open_job.encounter_id)
    with pytest.raises(database.psycopg.errors.UniqueViolation) as caught:
        jobs.run(RESTORE, jobs.restored(second, "filing failed"), jobs.approval(second), jobs.filing(second))
    assert caught.value.diag.constraint_name == "open_job"
    with refused(database, "approval_missing"):
        jobs.run(RESTORE, jobs.restored(new_job(), "filed"))
    with refused(database, "approval_missing"):
        jobs.run(RESTORE, jobs.filing(open_job))
    filed = jobs.reach("filed")
    with refused(database, "filing_exists"):
        jobs.run(RESTORE, jobs.filing(filed))


def test_lost_text_is_marked_and_an_older_version_goes_unless_a_hold_keeps_it(database, jobs):
    job, held = jobs.reach("filing failed"), jobs.reach("filing failed")
    lost = "UPDATE ds.jobs SET content_status = 'lost' WHERE job_id = %s"
    jobs.place_hold(held)
    with refused(database, "hold"):
        jobs.run(RESTORE, (lost, (held.job_id,)))
    jobs.run(RESTORE, (lost, (job.job_id,)))
    left = database.admin("SELECT count(*) FROM ds.summary_versions WHERE job_id = %s", (job.job_id,))
    assert (jobs.value(job, "content_status"), left) == ("lost", [(0,)])


def test_a_hold_is_restored_with_its_original_time(database, jobs):
    job, hold_id = jobs.reach("queued"), "hold_" + new_job().job_id.removeprefix("job_")
    insert = (
        "INSERT INTO ds.legal_holds (hold_id, job_id, reason, placed_by, placed_at, lift_reason, lifted_by, lifted_at) "
        "VALUES (%s, %s, 'audit', 'reviewer-1', now() - interval '9 days', 'other', 'reviewer-1', "
        "now() - interval '8 days')"
    )
    with not_permitted(database):
        jobs.run(API, (insert, (hold_id, job.job_id)))
    jobs.run(RESTORE, (insert, (hold_id, job.job_id)))
    kept = "last_lift_at BETWEEN now() - interval '9 days' AND now() - interval '7 days'"
    assert jobs.value(job, kept) is True
