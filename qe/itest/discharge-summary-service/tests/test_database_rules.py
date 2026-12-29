"""Rules (a) and (c) to (f) of T-210 for the API and the worker: each has a refused and an accepted case.

Implements: T-234
"""

from __future__ import annotations

import pytest
from ds_itest.jobs import API, RESTORE, STATES, WORKER, Jobs, NewJob, Statement, new_job, not_permitted, refused

pytestmark = [pytest.mark.covers("T-234", "SC-21", "SC-46"), pytest.mark.docker]

# Requirements 7.1, split by who may do it.
NORMAL = {
    ("queued", "drafting"), ("queued", "cancelled"), ("queued", "failed"), ("drafting", "draft ready"),
    ("drafting", "cancelled"), ("drafting", "failed"), ("draft ready", "approved"), ("draft ready", "rejected"),
    ("draft ready", "expired"), ("draft ready", "cancelled"), ("approved", "filing"),
    ("approved", "filing failed"), ("approved", "filed"), ("filing", "filed"),
    ("filing", "filing failed"), ("filing failed", "filing"), ("filing failed", "filed"),
    ("filing failed", "filed by hand"), ("filing failed", "not needed"), ("filing failed", "closed"),
    ("failed", "queued"),
}  # fmt: skip
BY_A_PERSON = {"approved", "rejected", "cancelled", "filed by hand", "not needed", "queued"}
ALLOWED = {
    API: {pair for pair in NORMAL if pair[1] != "closed"} - {("approved", "filing failed"), ("approved", "filed")},
    WORKER: {pair for pair in NORMAL if pair[1] not in BY_A_PERSON and pair != ("filing failed", "filing")},
}


@pytest.mark.parametrize("frm", STATES)
@pytest.mark.parametrize("login", [API, WORKER])
def test_only_the_moves_of_this_login_pass(database, jobs, login, frm):
    job = jobs.reach(frm)
    if frm == "filing failed":
        jobs.age(job, "31 days")
    for to in STATES:
        rows = [jobs.move(job, to)]
        if to == "approved":
            rows = [jobs.approval(job), jobs.filing(job), *rows]
        if to in {"filed by hand", "not needed", "closed"}:
            rows = [jobs.settlement(job, to), *rows]
        if (frm, to) not in ALLOWED[login]:
            with refused(database, "move_not_allowed"):
                jobs.run(login, jobs.move(job, to))
            continue
        with pytest.raises(ZeroDivisionError), database.connect(login) as conn, conn.transaction():
            for sql, params in rows:
                assert conn.execute(sql, params).rowcount == 1
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
            raise ZeroDivisionError  # roll back, so that the next state starts from the same job


# --- (a) Close


def _close(jobs: Jobs, job: NewJob) -> None:
    jobs.run(WORKER, jobs.settlement(job, "closed"), jobs.move(job, "closed"))


def test_a_close_waits_30_days(database, jobs):
    job = jobs.reach("filing failed")
    jobs.age(job, "29 days 23 hours")
    with refused(database, "too_early"):
        _close(jobs, job)
    jobs.age(job, "1 hour")
    _close(jobs, job)
    assert jobs.value(job, "state") == "closed"


def test_a_close_waits_for_the_hold_and_12_hours_after_it(database, jobs):
    job = jobs.reach("filing failed")
    jobs.age(job, "31 days")
    hold = jobs.place_hold(job)
    with refused(database, "hold"):
        _close(jobs, job)
    jobs.run(API, jobs.lift(hold))
    jobs.age(job, "11 hours 59 minutes")
    with refused(database, "recent_lift"):
        _close(jobs, job)
    jobs.age(job, "1 minute")
    _close(jobs, job)


@pytest.mark.parametrize("login", [API, WORKER])
def test_a_copy_conflict_stops_the_close_and_cannot_be_cleared(database, jobs, login):
    job = jobs.reach("filing failed")
    jobs.age(job, "31 days")
    jobs.run(login, jobs.set_time(job, "copy_conflict_at"))
    with refused(database, "copy_conflict"):
        _close(jobs, job)
    with refused(database, "immutable"):
        jobs.run(login, jobs.clear(job, "copy_conflict_at"))
    jobs.run(API, jobs.settlement(job, "filed by hand"), jobs.move(job, "filed by hand"))


def test_the_api_cannot_close_a_job(database, jobs):
    job = jobs.reach("filing failed")
    jobs.age(job, "31 days")
    with not_permitted(database):
        jobs.run(API, jobs.settlement(job, "closed"))
    with refused(database, "move_not_allowed"):
        jobs.run(API, jobs.move(job, "closed"))


def test_a_settled_state_needs_its_settlement_in_the_same_commit(database, jobs):
    job = jobs.reach("filing failed")
    with refused(database, "settlement_missing"):
        jobs.run(API, jobs.move(job, "not needed"))
    jobs.run(API, jobs.move(job, "not needed"), jobs.settlement(job, "not needed"))
    assert jobs.value(job, "state") == "not needed"


# --- (c) Identity, one open job, approval and filing


@pytest.mark.parametrize("login", [API, WORKER])
def test_no_login_changes_an_identity(database, jobs, login):
    job = jobs.reach("queued")
    for column in ("filing_key", "encounter_id", "requester_id", "content_status", "last_lift_at", "finished_at"):
        with not_permitted(database):
            jobs.run(login, jobs.clear(job, column))


def test_not_even_the_owner_changes_a_filing_key(database, jobs):
    job = jobs.reach("queued")
    with refused(database, "immutable"):
        jobs.run(
            "ds_migration",
            ("UPDATE ds.jobs SET filing_key = %s WHERE job_id = %s", (new_job().filing_key, job.job_id)),
        )


def test_one_open_job_per_encounter_and_a_filing_key_only_once(database, jobs):
    first = jobs.reach("draft ready")
    second = new_job(first.encounter_id)
    with pytest.raises(database.psycopg.errors.UniqueViolation) as caught:
        jobs.run(API, jobs.insert(second))
    assert caught.value.diag.constraint_name == "open_job"
    jobs.run(API, jobs.move(first, "rejected"))
    jobs.run(API, jobs.insert(second))
    copy = type(first)(new_job().job_id, new_job().encounter_id, first.filing_key)
    with pytest.raises(database.psycopg.errors.UniqueViolation) as caught:
        jobs.run(API, jobs.insert(copy))
    assert caught.value.diag.constraint_name == "filing_key_taken"


def test_api_and_worker_insert_no_job_in_a_later_state(database, jobs):
    for state in STATES:
        if state != "queued":
            with refused(database, "start_state"):
                jobs.run(API, jobs.insert(new_job(), state))
        with not_permitted(database):
            jobs.run(WORKER, jobs.insert(new_job(), state))


def test_no_filing_without_approval_and_no_approval_without_the_move(database, jobs):
    job = jobs.reach("draft ready")
    with refused(database, "approval_missing"):
        jobs.run(API, jobs.filing(job))
    with refused(database, "approval_missing"):
        jobs.run(API, jobs.move(job, "approved"))
    with refused(database, "filing_missing"):
        jobs.run(API, jobs.approval(job), jobs.move(job, "approved"))
    with refused(database, "approval_without_move"):
        jobs.run(API, jobs.approval(job), jobs.filing(job))
    jobs.run(API, jobs.move(job, "approved"), jobs.approval(job), jobs.filing(job))
    for statement, rule in ((jobs.approval(job), "approval_exists"), (jobs.filing(job), "filing_exists")):
        with refused(database, rule):
            jobs.run(API, statement)


def test_an_approval_names_the_current_text_of_this_job(database, jobs):
    job, other = jobs.reach("draft ready"), new_job()
    wrong_key = type(job)(job.job_id, job.encounter_id, other.filing_key)
    for statement in (jobs.approval(wrong_key), jobs.approval(job, 2), jobs.approval(job, 1, "sha256:other")):
        with refused(database, "approval_mismatch"):
            jobs.run(API, statement)


def test_text_that_is_not_stored_cannot_be_filed_again(database, jobs):
    job = jobs.reach("filing failed")
    with database.connect() as conn, conn.transaction():
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE ds.jobs SET content_status = 'lost' WHERE job_id = %s", (job.job_id,))
    with refused(database, "text_not_stored"):
        jobs.run(API, jobs.move(job, "filing"))


def test_versions_are_written_by_the_right_login_in_order(database, jobs):
    drafting, ready = jobs.reach("drafting"), jobs.reach("draft ready")
    with not_permitted(database):
        jobs.run(API, jobs.version(drafting, 1))
    with not_permitted(database):
        jobs.run(WORKER, jobs.version(ready, 2))
    with refused(database, "version_order"):
        jobs.run(API, jobs.version(ready, 3))
    assert jobs.value(drafting, "content_status") == "none"
    jobs.run(WORKER, jobs.version(drafting, 1))
    assert jobs.value(drafting, "content_status") == "stored"
    jobs.run(API, jobs.version(ready, 2, "sha256:v2"))


def test_the_worker_inserts_no_approval_filing_clinician_settlement_or_hold(database, jobs):
    ready, failed = jobs.reach("draft ready"), jobs.reach("filing failed")
    for statement in (
        jobs.approval(ready),
        jobs.filing(ready),
        jobs.settlement(failed, "not needed"),
        jobs.settlement(failed, "file again"),
        jobs.hold(ready, "hold_" + "0" * 32),
    ):
        with not_permitted(database):
            jobs.run(WORKER, statement)


# --- (d) Keyed body hash


def test_a_body_hash_is_stored_only_with_its_key_version(database, jobs):
    insert = (
        "INSERT INTO ds.idempotency_keys (caller_id, operation, key, body_hash, key_version, result_ref) "
        "VALUES ('clinician-1', 'requestSummary', %s, 'aa', %s, 'job')"
    )
    key = new_job().job_id
    with pytest.raises(database.psycopg.errors.NotNullViolation):
        jobs.run(API, (insert, (key, None)))
    jobs.run(API, (insert, (key, 1)))
    with pytest.raises(database.psycopg.errors.UniqueViolation):
        jobs.run(API, (insert, (key, 2)))


# --- (e) Audit


def _audit(job: NewJob, event_id: str, reason: str | None = "used record protected") -> Statement:
    return (
        "INSERT INTO ds.audit_events (event_id, job_id, actor_role, action, result, exact_reason, general_reason, "
        "login, occurred_at) VALUES (%s, %s, 'sign', 'approval', 'refused', %s, 'forged', 'forged', '2001-01-01')",
        (event_id, job.job_id, reason),
    )


@pytest.mark.parametrize("login", [API, WORKER])
def test_a_caller_cannot_choose_login_time_or_general_reason(database, jobs, login):
    job, event = jobs.reach("queued"), new_job().job_id
    jobs.run(login, _audit(job, event))
    stored = database.admin(
        "SELECT login, exact_reason, general_reason, occurred_at > now() - interval '1 hour' "
        "FROM ds.audit_events WHERE event_id = %s",
        (event,),
    )
    assert stored == [(login.removeprefix("ds_"), "used record protected", "rule not met", True)]


def test_a_refusal_without_a_known_reason_is_not_stored(database, jobs):
    job = jobs.reach("queued")
    for reason in (None, "invented reason"):
        with refused(database, "reason"):
            jobs.run(API, _audit(job, new_job().job_id, reason=reason))


def test_a_failed_job_needs_a_reason_and_gets_the_general_one(database, jobs):
    job = jobs.reach("filing")
    with refused(database, "reason"):
        jobs.run(WORKER, jobs.move(job, "filing failed", "draft refused"))
    jobs.run(WORKER, jobs.move(job, "filing failed", "used record protected"))
    assert jobs.value(job, "general_reason") == "filing check failed"


# --- (f) Used record now protected


@pytest.mark.parametrize("login", [API, WORKER])
def test_the_note_stops_approval_filing_and_attempts_and_cannot_be_cleared(database, jobs, login):
    ready, approved, filing, failed = (jobs.reach(s) for s in ("draft ready", "approved", "filing", "filing failed"))
    jobs.run(WORKER, jobs.attempt(filing))
    for job in (ready, approved, filing, failed):
        jobs.run(login, jobs.set_time(job, "used_record_protected_at"))
        with refused(database, "immutable"):
            jobs.run(login, jobs.clear(job, "used_record_protected_at"))
    for role, statement in (
        (API, jobs.approval(ready)),
        (API, jobs.move(ready, "approved")),
        (WORKER, jobs.move(approved, "filing")),
        (WORKER, jobs.attempt(filing)),
        (API, jobs.move(failed, "filing")),
    ):
        with refused(database, "note_set"):
            jobs.run(role, statement)
    jobs.run(API, jobs.settlement(failed, "filed by hand"), jobs.move(failed, "filed by hand"))


@pytest.mark.parametrize("note", [False, True])
@pytest.mark.parametrize("to", ["filing failed", "filed"])
def test_the_worker_alone_ends_an_approved_job_without_a_write(database, jobs, to, note):
    job = jobs.reach("approved")
    if note:
        jobs.run(WORKER, jobs.set_time(job, "used_record_protected_at"))
    with refused(database, "move_not_allowed"):
        jobs.run(API, jobs.move(job, to))
    if to == "filing failed":
        for reason in ("draft refused", "invented reason"):
            with refused(database, "reason"):
                jobs.run(WORKER, jobs.move(job, to, reason))
    jobs.run(WORKER, jobs.move(job, to))
    failed = to == "filing failed"
    assert jobs.value(job, "state") == to
    assert jobs.value(job, "first_failed_at IS NOT NULL") is failed
    assert jobs.value(job, "finished_at IS NOT NULL") is not failed
    assert jobs.value(job, "general_reason") == ("ehr unavailable" if failed else None)
    attempts = database.admin("SELECT count(*) FROM ds.filing_attempts WHERE job_id = %s", (job.job_id,))
    assert attempts == [(0,)]


def test_a_noted_approved_job_stops_blocking_its_encounter_once_it_is_settled(database, jobs):
    job = jobs.reach("approved")
    jobs.run(API, jobs.set_time(job, "used_record_protected_at"))
    jobs.run(WORKER, jobs.move(job, "filing failed", "used record protected"))
    with pytest.raises(database.psycopg.errors.UniqueViolation) as caught:
        jobs.run(API, jobs.insert(new_job(job.encounter_id)))
    assert caught.value.diag.constraint_name == "open_job"
    jobs.run(API, jobs.settlement(job, "not needed"), jobs.move(job, "not needed"))
    assert jobs.run(API, jobs.insert(new_job(job.encounter_id))) == [1]


@pytest.mark.parametrize("state", ["queued", "drafting", "draft ready", "approved", "filing", "filing failed"])
def test_every_unfinished_state_has_a_way_out_with_all_marks_set(database, jobs, state):
    """Text lost, note, copy conflict and a hold in force at once: the job can still end."""
    job = jobs.reach(state)
    database.enable(RESTORE)
    try:
        jobs.run(RESTORE, ("UPDATE ds.jobs SET content_status = 'lost' WHERE job_id = %s", (job.job_id,)))
    finally:
        database.disable(RESTORE)
    for column in ("used_record_protected_at", "copy_conflict_at"):
        jobs.run(WORKER, jobs.set_time(job, column))
    jobs.place_hold(job)
    if state in {"queued", "drafting"}:
        jobs.run(WORKER, jobs.move(job, "failed"))
    elif state == "draft ready":
        jobs.run(API, jobs.move(job, "rejected"))
    else:
        if state != "filing failed":
            jobs.run(WORKER, jobs.move(job, "filing failed"))
        jobs.run(API, jobs.settlement(job, "filed by hand"), jobs.move(job, "filed by hand"))
    assert jobs.value(job, "finished_at IS NOT NULL") is True


def test_the_note_keeps_its_first_time(database, jobs):
    job = jobs.reach("filing")
    jobs.run(API, jobs.set_time(job, "used_record_protected_at"))
    first = jobs.value(job, "used_record_protected_at")
    jobs.run(WORKER, jobs.set_time(job, "used_record_protected_at"))
    assert jobs.value(job, "used_record_protected_at") == first


def test_a_missing_record_leaves_no_note_and_can_be_filed_again(database, jobs):
    job = jobs.reach("filing")
    jobs.run(WORKER, jobs.move(job, "filing failed", "used record missing"))
    assert jobs.value(job, "used_record_protected_at") is None
    jobs.run(API, jobs.move(job, "filing"))
    jobs.run(WORKER, jobs.attempt(job))


# --- Retention


def test_the_retention_routine_deletes_text_only_when_it_is_due(database, jobs):
    job = jobs.reach("rejected")
    with not_permitted(database):
        jobs.run(API, jobs.delete_content(job))
    with refused(database, "too_early"):
        jobs.run(WORKER, jobs.delete_content(job))
    with refused(database, "not_finished"):
        jobs.run(WORKER, jobs.delete_content(jobs.reach("draft ready")))
    jobs.age(job, "30 days")
    jobs.run(WORKER, jobs.delete_content(job))
    assert jobs.value(job, "content_status") == "deleted"
    assert database.admin("SELECT count(*) FROM ds.summary_versions WHERE job_id = %s", (job.job_id,)) == [(0,)]


def test_source_records_of_a_job_without_a_draft_are_deleted_too(database, jobs):
    job = jobs.reach("drafting")
    snapshot = (
        "INSERT INTO ds.source_snapshots (job_id, record_id, version, category, content) "
        "VALUES (%s, 'SYN-REC-0001', '1', 'diagnosis', '{}')"
    )
    jobs.run(WORKER, (snapshot, (job.job_id,)))
    jobs.run(API, jobs.move(job, "cancelled"))
    jobs.age(job, "30 days")
    jobs.run(WORKER, jobs.delete_content(job))
    assert database.admin("SELECT count(*) FROM ds.source_snapshots WHERE job_id = %s", (job.job_id,)) == [(0,)]
