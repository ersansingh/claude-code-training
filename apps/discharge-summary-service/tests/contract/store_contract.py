"""The rules every store must keep. Run on the in-memory store here, and on PostgreSQL later (T-212).

A test module subclasses ``StoreContract`` and gives a ``database`` fixture with:

- ``store(login)``: the store of one login;
- ``age(job_id, by)``: makes a job and its rows older, since a database clock cannot be moved.

This file is loaded by path from ``qe/itest`` too, so it imports nothing from the tests around it.
"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from discharge_summary_service.adapters.system import RandomIds
from discharge_summary_service.domain.hashing import KeyedHash, content_hash, record_hash
from discharge_summary_service.domain.models import (
    ApprovalRecord,
    AuditEvent,
    AuditResult,
    EncounterId,
    FlagDecision,
    LegalHold,
    Origin,
    PatientId,
    Section,
    SectionKey,
    Settlement,
    SettlementChoice,
    Statement,
    SummaryText,
    UserId,
)
from discharge_summary_service.domain.reasons import FailureReason, GeneralReason, RefusalReason
from discharge_summary_service.domain.rules import NotPermittedError, Rule, RuleRefusedError
from discharge_summary_service.domain.states import (
    APPROVED_ONCE,
    FINISHED,
    HAS_REASON,
    NEEDS_SETTLEMENT,
    RESTORE_CREATES,
    RESTORE_LEAVES,
    RESTORE_REACHES,
    UNFINISHED,
    ContentStatus,
    JobState,
    Login,
)
from discharge_summary_service.ports import ArchivedTimes, AttemptResult, Inserted, NewJob, RequestKey, RestoredJob

IDS = RandomIds()
S = JobState
API, WORKER, RESTORE = Login.API, Login.WORKER, Login.RESTORE
PATIENT, CLINICIAN, REVIEWER = PatientId("SYN-PATIENT-1"), UserId("clinician-1"), UserId("reviewer-1")
DAY, HOUR, SECOND = timedelta(days=1), timedelta(hours=1), timedelta(seconds=1)
REASON = {S.FAILED: FailureReason.TEXT_LOST, S.FILING_FAILED: FailureReason.EHR_UNAVAILABLE}


def now():
    return datetime.now(UTC)


def new_encounter():
    return EncounterId(f"SYN-{IDS.job_id()[-12:]}")


def summary(text="Invented text."):
    statement = Statement("stm_000000000001", text, Origin.MODEL, ("S1",))
    return SummaryText((Section(SectionKey.HOSPITAL_COURSE, "Hospital course", (statement,)),))


def new_job(encounter=None, key=None, body="aa", caller=CLINICIAN, key_version=1):
    return NewJob(
        job_id=IDS.job_id(),
        encounter_id=encounter or new_encounter(),
        requester_id=caller,
        filing_key=IDS.filing_key(),
        draft_deadline_at=now() + timedelta(minutes=30),
        request=RequestKey(caller, "requestSummary", key or IDS.event_id(), KeyedHash(body, key_version)),
    )


def approval_of(job, version=1, text=None):
    return ApprovalRecord(
        job_id=job.job_id,
        encounter_id=job.encounter_id,
        filing_key=job.filing_key,
        version=version,
        content_hash=content_hash(PATIENT, job.encounter_id, version, text or summary()),
        approver_id=CLINICIAN,
        approved_at=now(),
        signed_in_at=now(),
        sign_in_method="pwd",
        token_id="token-1",
        flags=(FlagDecision("flg_000000000001", "differs_from_source", "dose", "confirmed"),),
        changes=(),
        random_value=IDS.random_value(),
    )


def event(job_id, **changes):
    values = {
        "event_id": IDS.event_id(),
        "job_id": job_id,
        "actor_id": CLINICIAN,
        "actor_role": "sign",
        "action": "request",
        "result": AuditResult.SUCCEEDED,
    }
    return AuditEvent(**{**values, **changes})


def settlement(job_id, choice, at=None):
    automatic = choice is SettlementChoice.CLOSED
    return Settlement(job_id, choice, None if automatic else CLINICIAN, "other", "no_copy", at)


class Driver:
    """Short names for what the tests do again and again."""

    def __init__(self, database):
        self.database = database

    def tx(self, login):
        return self.database.store(login).transaction()

    async def get(self, job_id):
        async with self.tx(API) as tx:
            return await tx.get_job(job_id)

    async def move(self, login, job_id, frm, to, **options):
        async with self.tx(login) as tx:
            return await tx.transition(job_id, frm, to, **options)

    async def reach(self, state):
        """A new job in ``state``, taken there by the logins that may do it."""
        job = new_job()
        async with self.tx(API) as tx:
            await tx.insert_job(job)
        if state is S.QUEUED:
            return job
        if state in {S.CANCELLED, S.FAILED}:
            await self.move(API if state is S.CANCELLED else WORKER, job.job_id, S.QUEUED, state, **why(state))
            return job
        await self.move(WORKER, job.job_id, S.QUEUED, S.DRAFTING)
        if state is S.DRAFTING:
            return job
        async with self.tx(WORKER) as tx:
            await tx.save_version(job.job_id, 1, summary(), approval_of(job).content_hash)
            await tx.transition(job.job_id, S.DRAFTING, S.DRAFT_READY)
        if state is S.DRAFT_READY:
            return job
        if state in {S.REJECTED, S.EXPIRED}:
            await self.move(API if state is S.REJECTED else WORKER, job.job_id, S.DRAFT_READY, state)
            return job
        await self.approve(job)
        if state is S.APPROVED:
            return job
        await self.move(WORKER, job.job_id, S.APPROVED, S.FILING)
        if state is S.FILING:
            return job
        if state is S.FILED:
            await self.move(WORKER, job.job_id, S.FILING, S.FILED)
            return job
        await self.move(WORKER, job.job_id, S.FILING, S.FILING_FAILED, **why(S.FILING_FAILED))
        if state is S.CLOSED:
            self.database.age(job.job_id, 30 * DAY)
        if state in NEEDS_SETTLEMENT:
            await self.settle(WORKER if state is S.CLOSED else API, job.job_id, state)
        return job

    async def approve(self, job):
        async with self.tx(API) as tx:
            record = approval_of(job)
            await tx.insert_approval(record, record_hash(record))
            await tx.insert_filing(job.job_id, now() + DAY)
            assert await tx.transition(job.job_id, S.DRAFT_READY, S.APPROVED)

    async def settle(self, login, job_id, state):
        async with self.tx(login) as tx:
            await tx.insert_settlement(settlement(job_id, SettlementChoice(state.value)))
            return await tx.transition(job_id, S.FILING_FAILED, state)

    async def hold(self, job_id):
        hold = LegalHold(IDS.hold_id(), job_id, "audit", REVIEWER)
        async with self.tx(API) as tx:
            await tx.place_hold(hold)
        return hold.hold_id

    async def lift(self, hold_id):
        async with self.tx(API) as tx:
            await tx.lift_hold(hold_id, REVIEWER, "placed_in_error")

    async def restore_move(self, job, frm, to, times=None, with_settlement=True, **options):
        """What the restore tool does: approval, filing, settlement and move in one commit."""
        times = times or ArchivedTimes(now() - 40 * DAY, now() - 5 * DAY)
        stored = await self.get(job.job_id)
        async with self.tx(RESTORE) as tx:
            if to in APPROVED_ONCE and frm not in APPROVED_ONCE:
                record = approval_of(job)
                await tx.insert_approval(record, record_hash(record))
                await tx.insert_filing(job.job_id, now())
            if to in NEEDS_SETTLEMENT and with_settlement:
                await tx.insert_settlement(settlement(job.job_id, SettlementChoice(to.value), times.finished_at))
            assert stored.state is frm
            return await tx.transition(job.job_id, frm, to, archived=times, **(options or why(to)))


def why(state):
    return {"reason": REASON[state]} if state in HAS_REASON else {}


def refused(rule):
    return pytest.raises(RuleRefusedError, match=f"^{rule.value}$")


class StoreContract:
    @pytest.fixture
    def database(self):
        raise NotImplementedError

    @pytest.fixture
    def db(self, database):
        return Driver(database)

    # --- Requests

    async def test_a_repeated_key_returns_the_first_job_with_its_body_hash_and_key_version(self, db):
        first, again = new_job(key="k1", body="aa", key_version=1), new_job(key="k1", body="bb", key_version=2)
        async with db.tx(API) as tx:
            assert (await tx.insert_job(first)).outcome is Inserted.CREATED
        async with db.tx(API) as tx:
            answer = await tx.insert_job(again)
        assert (answer.outcome, answer.job_id) == (Inserted.SAME_KEY, first.job_id)
        assert answer.body == KeyedHash("aa", 1)
        assert await db.get(again.job_id) is None

    async def test_the_same_key_of_another_caller_is_another_request(self, db):
        async with db.tx(API) as tx:
            assert (await tx.insert_job(new_job(key="k2"))).outcome is Inserted.CREATED
            other = await tx.insert_job(new_job(key="k2", caller=UserId("clinician-2")))
        assert other.outcome is Inserted.CREATED

    async def test_an_encounter_has_one_open_job(self, db):
        job = await db.reach(S.DRAFTING)
        async with db.tx(API) as tx:
            answer = await tx.insert_job(new_job(job.encounter_id, key="k3"))
        assert (answer.outcome, answer.job_id) == (Inserted.OPEN_JOB, job.job_id)
        async with db.tx(API) as tx:
            assert (await tx.insert_job(new_job(job.encounter_id, key="k3"))).outcome is Inserted.SAME_KEY

    @pytest.mark.parametrize("state", sorted(FINISHED))
    async def test_a_finished_job_blocks_a_new_one_only_if_a_summary_exists(self, db, state):
        job = await db.reach(state)
        async with db.tx(API) as tx:
            answer = await tx.insert_job(new_job(job.encounter_id))
        blocked = state in {S.FILED, S.FILED_BY_HAND}
        assert answer.outcome is (Inserted.BLOCKED if blocked else Inserted.CREATED)

    async def test_two_requests_at_once_make_one_job(self, db):
        encounter = new_encounter()

        async def ask():
            async with db.tx(API) as tx:
                return await tx.insert_job(new_job(encounter))

        answers = await asyncio.gather(ask(), ask(), ask())
        assert sorted(a.outcome for a in answers) == [Inserted.CREATED, Inserted.OPEN_JOB, Inserted.OPEN_JOB]
        assert len({a.job_id for a in answers}) == 1

    async def test_a_failed_job_cannot_be_replayed_beside_a_newer_open_one(self, db):
        job = await db.reach(S.FAILED)
        async with db.tx(API) as tx:
            await tx.insert_job(new_job(job.encounter_id))
        with refused(Rule.OPEN_JOB):
            await db.move(API, job.job_id, S.FAILED, S.QUEUED)

    # --- States

    async def test_a_move_from_a_state_the_job_has_left_changes_nothing(self, db):
        job = await db.reach(S.DRAFTING)
        assert await db.move(WORKER, job.job_id, S.QUEUED, S.DRAFTING) is False
        assert await db.move(WORKER, IDS.job_id(), S.QUEUED, S.DRAFTING) is False
        assert (await db.get(job.job_id)).state is S.DRAFTING

    @pytest.mark.parametrize("state", sorted(FINISHED - {S.FAILED}))
    async def test_a_finished_job_does_not_change(self, db, state):
        job = await db.reach(state)
        assert (await db.get(job.job_id)).finished_at is not None
        for login in (API, WORKER, RESTORE):
            for to in JobState:
                with refused(Rule.MOVE_NOT_ALLOWED):
                    await db.move(login, job.job_id, state, to)

    async def test_a_failed_job_can_only_be_queued_again(self, db):
        job = await db.reach(S.FAILED)
        with refused(Rule.MOVE_NOT_ALLOWED):
            await db.move(API, job.job_id, S.FAILED, S.DRAFTING)
        assert await db.move(API, job.job_id, S.FAILED, S.QUEUED)
        stored = await db.get(job.job_id)
        assert (stored.exact_reason, stored.finished_at) == (None, None)

    async def test_a_failed_state_needs_a_reason_that_fits(self, db):
        job = await db.reach(S.QUEUED)
        for options in ({}, {"reason": FailureReason.USED_RECORD_MISSING}):
            with refused(Rule.REASON):
                await db.move(WORKER, job.job_id, S.QUEUED, S.FAILED, **options)
        with refused(Rule.REASON):
            await db.move(WORKER, job.job_id, S.QUEUED, S.DRAFTING, reason=FailureReason.INTERNAL_ERROR)

    async def test_the_first_failure_time_stays_through_file_again(self, db):
        job = await db.reach(S.FILING_FAILED)
        first = (await db.get(job.job_id)).first_failed_at
        await db.move(API, job.job_id, S.FILING_FAILED, S.FILING)
        await db.move(WORKER, job.job_id, S.FILING, S.FILING_FAILED, **why(S.FILING_FAILED))
        assert first is not None and (await db.get(job.job_id)).first_failed_at == first

    # --- What each login may do

    async def test_only_the_api_adds_jobs_in_normal_running(self, db):
        for login in (WORKER, RESTORE):
            with pytest.raises(NotPermittedError):
                async with db.tx(login) as tx:
                    await tx.insert_job(new_job())

    @pytest.mark.parametrize("login", [API, WORKER])
    async def test_only_restore_makes_a_job_in_a_later_state(self, db, login):
        with pytest.raises(NotPermittedError):
            async with db.tx(login) as tx:
                await tx.restore_job(restored(S.CANCELLED))

    async def test_the_worker_adds_no_approval_filing_edit_clinician_settlement_or_hold(self, db):
        ready, failed = await db.reach(S.DRAFT_READY), await db.reach(S.FILING_FAILED)
        record = approval_of(ready)
        actions = [
            lambda tx: tx.insert_approval(record, record_hash(record)),
            lambda tx: tx.insert_filing(ready.job_id, now()),
            lambda tx: tx.save_version(ready.job_id, 2, summary("b"), record.content_hash),
            lambda tx: tx.insert_settlement(settlement(failed.job_id, SettlementChoice.NOT_NEEDED)),
            lambda tx: tx.place_hold(LegalHold(IDS.hold_id(), ready.job_id, "audit", REVIEWER)),
            lambda tx: tx.lift_hold(IDS.hold_id(), REVIEWER, "other"),
        ]
        for action in actions:
            with pytest.raises(NotPermittedError):
                async with db.tx(WORKER) as tx:
                    await action(tx)

    async def test_the_api_writes_no_first_version_or_attempt_and_deletes_and_closes_nothing(self, db):
        drafting, failed = await db.reach(S.DRAFTING), await db.reach(S.FILING_FAILED)
        db.database.age(failed.job_id, 31 * DAY)
        actions = [
            lambda tx: tx.save_version(drafting.job_id, 1, summary(), approval_of(drafting).content_hash),
            lambda tx: tx.start_attempt(failed.job_id),
            lambda tx: tx.delete_content(failed.job_id),
            lambda tx: tx.insert_settlement(settlement(failed.job_id, SettlementChoice.CLOSED)),
        ]
        for action in actions:
            with pytest.raises(NotPermittedError):
                async with db.tx(API) as tx:
                    await action(tx)
        with refused(Rule.MOVE_NOT_ALLOWED):
            await db.move(API, failed.job_id, S.FILING_FAILED, S.CLOSED)

    async def test_restore_writes_no_version_or_attempt_and_sets_neither_note(self, db):
        job = await db.reach(S.FILING)
        actions = [
            lambda tx: tx.save_version(job.job_id, 1, summary(), approval_of(job).content_hash),
            lambda tx: tx.start_attempt(job.job_id),
            lambda tx: tx.end_attempt(job.job_id, 1, AttemptResult.CONFIRMED),
            lambda tx: tx.note_used_record_protected(job.job_id),
            lambda tx: tx.note_copy_conflict(job.job_id),
        ]
        for action in actions:
            with pytest.raises(NotPermittedError):
                async with db.tx(RESTORE) as tx:
                    await action(tx)

    async def test_api_and_worker_give_no_archived_times_and_mark_no_text_lost(self, db):
        job = await db.reach(S.QUEUED)
        for login in (API, WORKER):
            with pytest.raises(NotPermittedError):
                await db.move(login, job.job_id, S.QUEUED, S.FAILED, archived=ArchivedTimes(), **why(S.FAILED))
            with pytest.raises(NotPermittedError):
                async with db.tx(login) as tx:
                    await tx.mark_text_lost(job.job_id)

    # --- Approval and filing

    async def test_no_job_is_approved_or_filed_without_approval_and_filing_row(self, db):
        job = await db.reach(S.DRAFT_READY)
        with refused(Rule.APPROVAL_MISSING):
            await db.move(API, job.job_id, S.DRAFT_READY, S.APPROVED)
        with refused(Rule.APPROVAL_MISSING):
            async with db.tx(API) as tx:
                await tx.insert_filing(job.job_id, now())
        with refused(Rule.FILING_MISSING):
            async with db.tx(API) as tx:
                await tx.insert_approval(approval_of(job), "sha256:x")
                await tx.transition(job.job_id, S.DRAFT_READY, S.APPROVED)
        with refused(Rule.APPROVAL_WITHOUT_MOVE):
            async with db.tx(API) as tx:
                await tx.insert_approval(approval_of(job), "sha256:x")
        assert (await db.get(job.job_id)).state is S.DRAFT_READY

    async def test_a_job_has_one_approval_and_one_filing(self, db):
        job = await db.reach(S.APPROVED)
        with refused(Rule.APPROVAL_EXISTS):
            async with db.tx(API) as tx:
                await tx.insert_approval(approval_of(job), "sha256:x")
        for login in (API, RESTORE):
            with refused(Rule.FILING_EXISTS):
                async with db.tx(login) as tx:
                    await tx.insert_filing(job.job_id, now())

    async def test_an_approval_names_this_job_and_its_current_text(self, db):
        job, other = await db.reach(S.DRAFT_READY), new_job()
        good = approval_of(job)
        for wrong in (
            replace(good, encounter_id=other.encounter_id),
            replace(good, filing_key=other.filing_key),
            approval_of(job, text=summary("other text")),
            replace(good, version=2),
        ):
            with refused(Rule.APPROVAL_MISMATCH):
                async with db.tx(API) as tx:
                    await tx.insert_approval(wrong, record_hash(wrong))

    async def test_versions_follow_each_other_and_stop_at_the_approval(self, db):
        job = await db.reach(S.DRAFT_READY)
        second = content_hash(PATIENT, job.encounter_id, 2, summary("edited"))
        with refused(Rule.VERSION_ORDER):
            async with db.tx(API) as tx:
                await tx.save_version(job.job_id, 3, summary("edited"), second)
        async with db.tx(API) as tx:
            await tx.save_version(job.job_id, 2, summary("edited"), second)
        with refused(Rule.APPROVAL_MISMATCH):
            async with db.tx(API) as tx:
                await tx.insert_approval(approval_of(job), "sha256:x")
        approved = await db.reach(S.APPROVED)
        with refused(Rule.VERSION_ORDER):
            async with db.tx(API) as tx:
                await tx.save_version(approved.job_id, 2, summary("late"), second)

    async def test_attempts_are_numbered_and_need_the_filing_state(self, db):
        job = await db.reach(S.FILING)
        async with db.tx(WORKER) as tx:
            assert await tx.start_attempt(job.job_id) == 1
            await tx.end_attempt(job.job_id, 1, AttemptResult.UNKNOWN)
            assert await tx.start_attempt(job.job_id) == 2
        approved = await db.reach(S.APPROVED)
        with refused(Rule.NOT_FILING):
            async with db.tx(WORKER) as tx:
                await tx.start_attempt(approved.job_id)

    # --- Used record now protected

    async def _note(self, db, login, job):
        async with db.tx(login) as tx:
            await tx.note_used_record_protected(job.job_id)

    @pytest.mark.parametrize("login", [API, WORKER])
    async def test_the_note_stops_approval_filing_and_attempts(self, db, login):
        ready, approved = await db.reach(S.DRAFT_READY), await db.reach(S.APPROVED)
        filing, failed = await db.reach(S.FILING), await db.reach(S.FILING_FAILED)
        for job in (ready, approved, filing, failed):
            await self._note(db, login, job)
        with refused(Rule.NOTE_SET):
            await db.approve(ready)
        with refused(Rule.NOTE_SET):
            await db.move(API, ready.job_id, S.DRAFT_READY, S.APPROVED)
        with refused(Rule.NOTE_SET):
            await db.move(WORKER, approved.job_id, S.APPROVED, S.FILING)
        with refused(Rule.NOTE_SET):
            async with db.tx(WORKER) as tx:
                await tx.start_attempt(filing.job_id)
        with refused(Rule.NOTE_SET):
            await db.move(API, failed.job_id, S.FILING_FAILED, S.FILING)
        assert await db.settle(API, failed.job_id, S.NOT_NEEDED)

    @pytest.mark.parametrize("note", [False, True])
    @pytest.mark.parametrize("to", [S.FILING_FAILED, S.FILED])
    async def test_the_worker_alone_ends_an_approved_job_without_a_write(self, db, to, note):
        job = await db.reach(S.APPROVED)
        if note:
            await self._note(db, WORKER, job)
        with refused(Rule.MOVE_NOT_ALLOWED):
            await db.move(API, job.job_id, S.APPROVED, to, **why(to))
        reason = {"reason": FailureReason.USED_RECORD_PROTECTED} if to is S.FILING_FAILED else {}
        assert await db.move(WORKER, job.job_id, S.APPROVED, to, **reason)
        stored = await db.get(job.job_id)
        assert (stored.state, stored.exact_reason) == (to, reason.get("reason"))
        assert (stored.first_failed_at is not None) is (to is S.FILING_FAILED)
        assert (stored.finished_at is not None) is (to is S.FILED)

    async def test_an_approved_job_fails_only_with_a_filing_reason(self, db):
        job = await db.reach(S.APPROVED)
        for options in ({}, {"reason": FailureReason.DRAFT_REFUSED}):
            with refused(Rule.REASON):
                await db.move(WORKER, job.job_id, S.APPROVED, S.FILING_FAILED, **options)

    async def test_ending_without_a_write_adds_no_attempt(self, db):
        job = await db.reach(S.APPROVED)
        await db.move(WORKER, job.job_id, S.APPROVED, S.FILING_FAILED, **why(S.FILING_FAILED))
        await db.move(API, job.job_id, S.FILING_FAILED, S.FILING)
        async with db.tx(WORKER) as tx:
            assert await tx.start_attempt(job.job_id) == 1

    async def test_a_noted_approved_job_stops_blocking_its_encounter_once_it_is_settled(self, db):
        job = await db.reach(S.APPROVED)
        await self._note(db, API, job)
        await db.move(WORKER, job.job_id, S.APPROVED, S.FILING_FAILED, reason=FailureReason.USED_RECORD_PROTECTED)
        async with db.tx(API) as tx:
            assert (await tx.insert_job(new_job(job.encounter_id))).outcome is Inserted.OPEN_JOB
        assert await db.settle(API, job.job_id, S.NOT_NEEDED)
        async with db.tx(API) as tx:
            assert (await tx.insert_job(new_job(job.encounter_id))).outcome is Inserted.CREATED

    @pytest.mark.parametrize("state", sorted(UNFINISHED))
    async def test_every_unfinished_state_has_a_way_out_with_all_marks_set(self, db, state):
        """Text lost, note, copy conflict and a hold in force at once: the job can still end."""
        job = await db.reach(state)
        async with db.tx(RESTORE) as tx:
            await tx.mark_text_lost(job.job_id)
        await self._note(db, WORKER, job)
        async with db.tx(WORKER) as tx:
            await tx.note_copy_conflict(job.job_id)
        await db.hold(job.job_id)
        if state in {S.QUEUED, S.DRAFTING}:
            await db.move(WORKER, job.job_id, state, S.FAILED, **why(S.FAILED))
        elif state is S.DRAFT_READY:
            await db.move(API, job.job_id, state, S.REJECTED)
        else:
            if state is not S.FILING_FAILED:
                await db.move(WORKER, job.job_id, state, S.FILING_FAILED, **why(S.FILING_FAILED))
            await db.settle(API, job.job_id, S.FILED_BY_HAND)
        assert (await db.get(job.job_id)).state in FINISHED

    async def test_the_note_keeps_its_first_time_and_no_method_clears_it(self, db):
        job = await db.reach(S.FILING)
        await self._note(db, WORKER, job)
        first = (await db.get(job.job_id)).used_record_protected_at
        await self._note(db, API, job)
        await db.move(WORKER, job.job_id, S.FILING, S.FILING_FAILED, reason=FailureReason.USED_RECORD_PROTECTED)
        assert (await db.get(job.job_id)).used_record_protected_at == first is not None

    async def test_a_missing_record_sets_no_note_and_file_again_stays_possible(self, db):
        job = await db.reach(S.FILING)
        await db.move(WORKER, job.job_id, S.FILING, S.FILING_FAILED, reason=FailureReason.USED_RECORD_MISSING)
        assert (await db.get(job.job_id)).used_record_protected_at is None
        assert await db.move(API, job.job_id, S.FILING_FAILED, S.FILING)

    # --- Close and settle

    async def test_a_close_waits_30_days_after_the_first_failure(self, db):
        job = await db.reach(S.FILING_FAILED)
        db.database.age(job.job_id, 30 * DAY - HOUR)
        with refused(Rule.TOO_EARLY):
            await db.settle(WORKER, job.job_id, S.CLOSED)
        db.database.age(job.job_id, HOUR)
        assert await db.settle(WORKER, job.job_id, S.CLOSED)

    async def test_a_close_waits_for_every_hold_and_12_hours_after_the_last_lift(self, db):
        job = await db.reach(S.FILING_FAILED)
        db.database.age(job.job_id, 31 * DAY)
        first, second = await db.hold(job.job_id), await db.hold(job.job_id)
        await db.lift(first)
        with refused(Rule.HOLD):
            await db.settle(WORKER, job.job_id, S.CLOSED)
        await db.lift(second)
        db.database.age(job.job_id, 12 * HOUR - 60 * SECOND)
        with refused(Rule.RECENT_LIFT):
            await db.settle(WORKER, job.job_id, S.CLOSED)
        db.database.age(job.job_id, 60 * SECOND)
        assert await db.settle(WORKER, job.job_id, S.CLOSED)

    async def test_an_ended_or_repeated_hold_is_refused(self, db):
        job = await db.reach(S.QUEUED)
        hold = await db.hold(job.job_id)
        await db.lift(hold)
        with refused(Rule.HOLD_ENDED):
            await db.lift(hold)
        with refused(Rule.HOLD_EXISTS):
            async with db.tx(API) as tx:
                await tx.place_hold(LegalHold(hold, job.job_id, "audit", REVIEWER))

    @pytest.mark.parametrize("login", [API, WORKER])
    async def test_a_copy_conflict_stops_the_close_but_not_filed_by_hand(self, db, login):
        job = await db.reach(S.FILING_FAILED)
        async with db.tx(login) as tx:
            await tx.note_copy_conflict(job.job_id)
        db.database.age(job.job_id, 40 * DAY)
        with refused(Rule.COPY_CONFLICT):
            await db.settle(WORKER, job.job_id, S.CLOSED)
        assert await db.settle(API, job.job_id, S.FILED_BY_HAND)

    async def test_a_settled_state_needs_its_own_settlement(self, db):
        job = await db.reach(S.FILING_FAILED)
        with refused(Rule.SETTLEMENT_MISSING):
            await db.move(API, job.job_id, S.FILING_FAILED, S.NOT_NEEDED)
        with refused(Rule.SETTLEMENT_MISSING):
            async with db.tx(API) as tx:
                await tx.insert_settlement(settlement(job.job_id, SettlementChoice.FILED_BY_HAND))
                await tx.transition(job.job_id, S.FILING_FAILED, S.NOT_NEEDED)

    async def test_only_the_automatic_close_has_no_person(self, db):
        job = await db.reach(S.FILING_FAILED)
        for wrong in (
            replace(settlement(job.job_id, SettlementChoice.NOT_NEEDED), decided_by=None),
            replace(settlement(job.job_id, SettlementChoice.CLOSED), decided_by=CLINICIAN),
        ):
            with refused(Rule.SETTLEMENT_KIND):
                async with db.tx(RESTORE) as tx:
                    await tx.insert_settlement(wrong)

    # --- Restore

    @pytest.mark.parametrize("to", sorted(JobState))
    @pytest.mark.parametrize("frm", sorted(JobState))
    async def test_restore_makes_only_the_moves_of_the_closed_list(self, db, frm, to):
        job = await db.reach(frm)
        loses_approval = frm in APPROVED_ONCE and to not in APPROVED_ONCE
        if frm in RESTORE_LEAVES and to in RESTORE_REACHES and frm is not to and not loses_approval:
            assert await db.restore_move(job, frm, to)
            assert (await db.get(job.job_id)).state is to
        else:
            with refused(Rule.MOVE_NOT_ALLOWED):
                await db.move(RESTORE, job.job_id, frm, to)

    @pytest.mark.parametrize("state", sorted(JobState))
    async def test_restore_creates_a_job_only_in_a_later_state_and_without_text(self, db, state):
        job = restored(state)
        if state not in RESTORE_CREATES:
            with refused(Rule.START_STATE):
                async with db.tx(RESTORE) as tx:
                    await tx.restore_job(job)
            return
        async with db.tx(RESTORE) as tx:
            await tx.restore_job(job)
            if state in APPROVED_ONCE:
                record = approval_of(job)
                await tx.insert_approval(record, record_hash(record))
                await tx.insert_filing(job.job_id, now())
            if state in NEEDS_SETTLEMENT:
                await tx.insert_settlement(settlement(job.job_id, SettlementChoice(state.value), job.times.finished_at))
        stored = await db.get(job.job_id)
        assert (stored.state, stored.content_status) == (state, ContentStatus.LOST)
        assert stored.filing_key == job.filing_key

    @pytest.mark.parametrize("to", sorted(NEEDS_SETTLEMENT))
    async def test_a_restored_settled_state_needs_the_settlement_with_its_original_time(self, db, to):
        job = await db.reach(S.FILING_FAILED)
        with refused(Rule.SETTLEMENT_MISSING):
            await db.restore_move(job, S.FILING_FAILED, to, with_settlement=False)
        times = ArchivedTimes(now() - 40 * DAY, now() - 5 * DAY)
        with refused(Rule.SETTLEMENT_MISSING):
            async with db.tx(RESTORE) as tx:
                other_time = times.finished_at + SECOND
                await tx.insert_settlement(settlement(job.job_id, SettlementChoice(to.value), other_time))
                await tx.transition(job.job_id, S.FILING_FAILED, to, archived=times)
        with refused(Rule.ORIGINAL_TIME):
            async with db.tx(RESTORE) as tx:
                await tx.insert_settlement(settlement(job.job_id, SettlementChoice(to.value)))
        with refused(Rule.ORIGINAL_TIME):
            await db.move(RESTORE, job.job_id, S.FILING_FAILED, to)
        with refused(Rule.ORIGINAL_TIME):
            await db.restore_move(job, S.FILING_FAILED, to, times=ArchivedTimes(None, now() + DAY))

    async def test_a_restored_close_counts_30_days_between_the_archived_times(self, db):
        job = await db.reach(S.FILING_FAILED)
        first = now() - 400 * DAY
        with refused(Rule.TOO_EARLY):
            await db.restore_move(job, S.FILING_FAILED, S.CLOSED, times=ArchivedTimes(first, first + 29 * DAY))
        times = ArchivedTimes(first, first + 30 * DAY)
        assert await db.restore_move(job, S.FILING_FAILED, S.CLOSED, times=times)
        stored = await db.get(job.job_id)
        assert (stored.first_failed_at, stored.finished_at) == (times.first_failed_at, times.finished_at)

    async def test_a_restored_close_ignores_hold_lift_conflict_and_note_but_deletion_obeys_the_hold(self, db):
        job = await db.reach(S.FILING_FAILED)
        async with db.tx(WORKER) as tx:
            await tx.note_copy_conflict(job.job_id)
            await tx.note_used_record_protected(job.job_id)
        await db.lift(await db.hold(job.job_id))
        hold = await db.hold(job.job_id)
        times = ArchivedTimes(now() - 80 * DAY, now() - 45 * DAY)
        assert await db.restore_move(job, S.FILING_FAILED, S.CLOSED, times=times)
        stored = await db.get(job.job_id)
        assert stored.copy_conflict_at and stored.used_record_protected_at
        for login in (WORKER, RESTORE):
            with refused(Rule.HOLD):
                async with db.tx(login) as tx:
                    await tx.delete_content(job.job_id)
        await db.lift(hold)
        for login in (WORKER, RESTORE):
            with refused(Rule.RECENT_LIFT):
                async with db.tx(login) as tx:
                    await tx.delete_content(job.job_id)

    async def test_an_approval_is_restored_in_spite_of_the_note(self, db):
        job = await db.reach(S.DRAFT_READY)
        await self._note(db, WORKER, job)
        assert await db.restore_move(job, S.DRAFT_READY, S.FILING_FAILED, reason=FailureReason.TEXT_LOST)

    @pytest.mark.parametrize("to", sorted(FINISHED - APPROVED_ONCE))
    async def test_a_job_with_an_approval_is_refused_a_state_without_one_before_the_commit(self, db, to):
        ready, new = await db.reach(S.DRAFT_READY), restored(to)
        async with db.tx(RESTORE) as tx:
            await tx.insert_approval(approval_of(ready), "sha256:x")
            with refused(Rule.APPROVAL_WITHOUT_MOVE):
                await tx.transition(ready.job_id, S.DRAFT_READY, to, **why(to))
            # The archive's own last state for this job is still possible.
            await tx.insert_filing(ready.job_id, now())
            await tx.transition(ready.job_id, S.DRAFT_READY, S.FILING_FAILED, **why(S.FILING_FAILED))
        with refused(Rule.APPROVAL_WITHOUT_MOVE):
            async with db.tx(RESTORE) as tx:
                await tx.restore_job(new)
                await tx.insert_approval(approval_of(new), "sha256:x")
        assert await db.get(new.job_id) is None

    async def test_open_job_approval_and_filing_rules_still_apply_to_restore(self, db):
        open_job = await db.reach(S.DRAFTING)
        with refused(Rule.OPEN_JOB):
            async with db.tx(RESTORE) as tx:
                await tx.restore_job(replace(restored(S.FILING_FAILED), encounter_id=open_job.encounter_id))
        with refused(Rule.APPROVAL_MISSING):
            async with db.tx(RESTORE) as tx:
                await tx.restore_job(restored(S.FILED))
        with refused(Rule.APPROVAL_MISSING):
            async with db.tx(RESTORE) as tx:
                await tx.insert_filing(open_job.job_id, now())
        with refused(Rule.FILING_KEY_TAKEN):
            async with db.tx(RESTORE) as tx:
                await tx.restore_job(replace(restored(S.FAILED), filing_key=open_job.filing_key))

    async def test_a_lost_text_is_not_approved_or_filed_but_a_new_draft_may_be_made(self, db):
        failed, ready = await db.reach(S.FILING_FAILED), await db.reach(S.DRAFT_READY)
        for job in (failed, ready):
            async with db.tx(RESTORE) as tx:
                await tx.mark_text_lost(job.job_id)
        with refused(Rule.TEXT_NOT_STORED):
            await db.move(API, failed.job_id, S.FILING_FAILED, S.FILING)
        with refused(Rule.TEXT_NOT_STORED):
            await db.move(API, ready.job_id, S.DRAFT_READY, S.APPROVED)
        with refused(Rule.TEXT_NOT_STORED):
            async with db.tx(RESTORE) as tx:
                await tx.mark_text_lost(failed.job_id)
        await db.restore_move(ready, S.DRAFT_READY, S.FAILED)
        await db.move(API, ready.job_id, S.FAILED, S.QUEUED)
        await db.move(WORKER, ready.job_id, S.QUEUED, S.DRAFTING)
        async with db.tx(WORKER) as tx:
            await tx.save_version(ready.job_id, 1, summary(), approval_of(ready).content_hash)
        assert (await db.get(ready.job_id)).content_status is ContentStatus.STORED

    async def test_a_hold_keeps_an_older_text_from_being_marked_as_lost(self, db):
        with_text, without = await db.reach(S.FILING_FAILED), await db.reach(S.FAILED)
        for job in (with_text, without):
            await db.hold(job.job_id)
        with refused(Rule.HOLD):
            async with db.tx(RESTORE) as tx:
                await tx.mark_text_lost(with_text.job_id)
        async with db.tx(RESTORE) as tx:
            await tx.mark_text_lost(without.job_id)
        assert (await db.get(with_text.job_id)).content_status is ContentStatus.STORED

    async def test_a_hold_is_restored_with_its_original_times(self, db):
        job = await db.reach(S.QUEUED)
        placed, lifted = now() - 9 * DAY, now() - 8 * DAY
        hold = LegalHold(IDS.hold_id(), job.job_id, "audit", REVIEWER, placed, "other", REVIEWER, lifted)
        async with db.tx(RESTORE) as tx:
            await tx.place_hold(hold)
        assert (await db.get(job.job_id)).last_lift_at == lifted
        with refused(Rule.ORIGINAL_TIME):
            async with db.tx(RESTORE) as tx:
                await tx.place_hold(LegalHold(IDS.hold_id(), job.job_id, "audit", REVIEWER))

    # --- Deletion

    async def test_content_is_deleted_30_days_after_the_job_finished_and_only_once(self, db):
        job, unfinished = await db.reach(S.REJECTED), await db.reach(S.DRAFT_READY)
        for job_id, rule in ((job.job_id, Rule.TOO_EARLY), (unfinished.job_id, Rule.NOT_FINISHED)):
            with refused(rule):
                async with db.tx(WORKER) as tx:
                    await tx.delete_content(job_id)
        db.database.age(job.job_id, 30 * DAY)
        async with db.tx(WORKER) as tx:
            assert await tx.delete_content(job.job_id) is True
            assert await tx.delete_content(job.job_id) is False
        assert (await db.get(job.job_id)).content_status is ContentStatus.DELETED

    # --- Audit

    async def test_state_and_audit_are_rolled_back_together(self, db):
        job = await db.reach(S.QUEUED)
        with pytest.raises(RuntimeError):
            async with db.tx(API) as tx:
                await tx.transition(job.job_id, S.QUEUED, S.CANCELLED)
                await tx.append_audit(event(job.job_id))
                raise RuntimeError("the audit store failed")
        assert (await db.get(job.job_id)).state is S.QUEUED
        async with db.tx(API) as tx:
            assert await tx.audit_events(job.job_id) == []

    async def test_a_rule_at_the_commit_rolls_back_the_audit_row_too(self, db):
        job = await db.reach(S.DRAFT_READY)
        with refused(Rule.APPROVAL_MISSING):
            async with db.tx(API) as tx:
                await tx.append_audit(event(job.job_id))
                await tx.transition(job.job_id, S.DRAFT_READY, S.APPROVED)
        async with db.tx(API) as tx:
            assert await tx.audit_events(job.job_id) == []

    async def test_the_store_writes_the_login_and_both_reasons_on_each_audit_row(self, db):
        job = await db.reach(S.QUEUED)
        exact = RefusalReason.USED_RECORD_PROTECTED
        for login in (API, WORKER, RESTORE):
            async with db.tx(login) as tx:
                await tx.append_audit(event(job.job_id, result=AuditResult.REFUSED, exact_reason=exact))
        async with db.tx(API) as tx:
            stored = await tx.audit_events(job.job_id)
        assert [row.login for row in stored] == [API, WORKER, RESTORE]
        assert {(row.event.exact_reason, row.event.general_reason) for row in stored} == {
            (exact, GeneralReason.RULE_NOT_MET)
        }

    async def test_every_state_can_be_reached(self, db):
        """Guards the helper that the other tests use."""
        for state in JobState:
            job = await db.reach(state)
            assert (await db.get(job.job_id)).state is state
        assert set(JobState) == UNFINISHED | FINISHED


def restored(state):
    finished = now() - 5 * DAY if state in FINISHED else None
    return RestoredJob(
        job_id=IDS.job_id(),
        encounter_id=new_encounter(),
        requester_id=CLINICIAN,
        filing_key=IDS.filing_key(),
        state=state,
        created_at=now() - 60 * DAY,
        times=ArchivedTimes(now() - 40 * DAY if state in APPROVED_ONCE else None, finished),
        reason=REASON.get(state),
    )
