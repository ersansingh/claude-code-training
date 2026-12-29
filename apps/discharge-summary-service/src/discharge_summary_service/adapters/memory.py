"""In-memory store for tests and local runs. It refuses what the database refuses.

Each transaction works on a copy and replaces the data when it commits, so a failure leaves nothing behind.
One transaction runs at a time. A store belongs to one login, as a database connection does.

Implements: T-209, NFR-18, FR-REQ-02, FR-REQ-03, FR-REQ-04, FR-REV-04, SC-21, SC-30, SC-46, FR-DRAFT-12
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from discharge_summary_service.domain.hashing import KeyedHash
from discharge_summary_service.domain.models import (
    ApprovalRecord,
    AuditEvent,
    ContentHash,
    HoldId,
    Job,
    JobId,
    LegalHold,
    Settlement,
    SettlementChoice,
    StoredAuditEvent,
    SummaryText,
    UserId,
)
from discharge_summary_service.domain.reasons import FailureReason, valid_in
from discharge_summary_service.domain.rules import (
    DELETE_AFTER,
    NotPermittedError,
    Rule,
    RuleRefusedError,
    check_archived_close,
    check_move,
    check_no_hold,
    check_place_for_approval,
)
from discharge_summary_service.domain.states import (
    APPROVED_ONCE,
    BLOCKS_ENCOUNTER,
    FINISHED,
    HAS_REASON,
    NEEDS_SETTLEMENT,
    UNFINISHED,
    ContentStatus,
    JobState,
    Login,
    may_create,
    may_set_content,
)
from discharge_summary_service.ports import (
    ArchivedTimes,
    AttemptResult,
    Clock,
    Inserted,
    JobInsert,
    NewJob,
    RestoredJob,
)


@dataclass
class _Filing:
    send_until: datetime
    attempts: list[AttemptResult | None] = field(default_factory=list)


@dataclass
class _Data:
    jobs: dict[JobId, Job] = field(default_factory=dict)
    requests: dict[tuple[str, str, str], tuple[JobId, KeyedHash]] = field(default_factory=dict)
    versions: dict[JobId, list[tuple[SummaryText, ContentHash]]] = field(default_factory=dict)
    approvals: dict[JobId, tuple[ApprovalRecord, str]] = field(default_factory=dict)
    filings: dict[JobId, _Filing] = field(default_factory=dict)
    settlements: list[Settlement] = field(default_factory=list)
    holds: dict[HoldId, LegalHold] = field(default_factory=dict)
    audit: list[StoredAuditEvent] = field(default_factory=list)

    def copy(self) -> _Data:
        """Everything stored is immutable except the lists and ``_Filing``, so only those are copied deeper."""
        return _Data(
            jobs=dict(self.jobs),
            requests=dict(self.requests),
            versions={job_id: list(versions) for job_id, versions in self.versions.items()},
            approvals=dict(self.approvals),
            filings={job_id: _Filing(f.send_until, list(f.attempts)) for job_id, f in self.filings.items()},
            settlements=list(self.settlements),
            holds=dict(self.holds),
            audit=list(self.audit),
        )


class MemoryDatabase:
    """The shared data. ``store`` gives the view of one login."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._data = _Data()
        self._lock = asyncio.Lock()

    def store(self, login: Login) -> MemoryStore:
        return MemoryStore(self, login)

    @asynccontextmanager
    async def begin(self, login: Login) -> AsyncIterator[MemoryTx]:
        async with self._lock:
            tx = MemoryTx(self._data.copy(), login, self._clock.now())
            yield tx
            tx.check_at_commit()
            self._data = tx.data

    def age(self, job_id: JobId, by: timedelta) -> None:
        """For tests: make everything about a job older, as if ``by`` had passed."""

        def older(item: Any, *names: str) -> Any:
            return replace(item, **{name: value - by for name in names if (value := getattr(item, name)) is not None})

        data = self._data
        data.jobs[job_id] = older(
            data.jobs[job_id],
            "created_at",
            "updated_at",
            "first_failed_at",
            "finished_at",
            "last_lift_at",
            "copy_conflict_at",
            "used_record_protected_at",
        )
        data.settlements = [older(s, "decided_at") if s.job_id == job_id else s for s in data.settlements]
        for hold_id, hold in data.holds.items():
            if hold.job_id == job_id:
                data.holds[hold_id] = older(hold, "placed_at", "lifted_at")


class MemoryStore:
    def __init__(self, database: MemoryDatabase, login: Login) -> None:
        self._database, self._login = database, login

    def transaction(self) -> AbstractAsyncContextManager[MemoryTx]:
        return self._database.begin(self._login)


class MemoryTx:
    def __init__(self, data: _Data, login: Login, now: datetime) -> None:
        self.data, self._login, self._now = data, login, now
        self._touched: set[JobId] = set()

    # --- Jobs

    async def insert_job(self, job: NewJob) -> JobInsert:
        self._only("add a job", Login.API)
        request = (job.request.caller, job.request.operation, job.request.key)
        if known := self.data.requests.get(request):
            return JobInsert(Inserted.SAME_KEY, *known)
        if other := self._blocking_job(job.encounter_id):
            if other.state not in UNFINISHED:
                return JobInsert(Inserted.BLOCKED, other.job_id, job.request.body)
            self.data.requests[request] = (other.job_id, job.request.body)
            return JobInsert(Inserted.OPEN_JOB, other.job_id, job.request.body)
        self._add(
            Job(
                job_id=job.job_id,
                encounter_id=job.encounter_id,
                requester_id=job.requester_id,
                filing_key=job.filing_key,
                state=JobState.QUEUED,
                created_at=self._now,
                updated_at=self._now,
                draft_deadline_at=job.draft_deadline_at,
                trace_id=job.trace_id,
            )
        )
        self.data.requests[request] = (job.job_id, job.request.body)
        return JobInsert(Inserted.CREATED, job.job_id, job.request.body)

    async def restore_job(self, job: RestoredJob) -> None:
        self._only("re-create a job", Login.RESTORE)
        if not may_create(self._login, job.state):
            raise RuleRefusedError(Rule.START_STATE)
        restored = Job(
            job_id=job.job_id,
            encounter_id=job.encounter_id,
            requester_id=job.requester_id,
            filing_key=job.filing_key,
            state=job.state,
            created_at=job.created_at,
            updated_at=self._now,
            exact_reason=job.reason,
            content_status=ContentStatus.LOST,
        )
        self._add(self._with_times(restored, job.times))

    async def get_job(self, job_id: JobId) -> Job | None:
        return self.data.jobs.get(job_id)

    async def transition(
        self,
        job_id: JobId,
        frm: JobState,
        to: JobState,
        *,
        reason: FailureReason | None = None,
        archived: ArchivedTimes | None = None,
    ) -> bool:
        job = self.data.jobs.get(job_id)
        if job is None or job.state is not frm:
            return False
        if archived is not None:
            self._only("give archived times", Login.RESTORE)
        check_move(self._login, job, to, self._holds(job_id), self._now)
        if job_id in self.data.approvals:
            check_place_for_approval(to)
        moved = replace(job, state=to, updated_at=self._now, exact_reason=reason, finished_at=None)
        self._put(self._with_times(moved, archived or ArchivedTimes()))
        return True

    def _with_times(self, job: Job, archived: ArchivedTimes) -> Job:
        """Set the first failure and the closing time, and check the reason and a restored closure."""
        if (job.exact_reason is not None) != (job.state in HAS_REASON) or (
            job.exact_reason and not valid_in(job.exact_reason, job.state)
        ):
            raise RuleRefusedError(Rule.REASON)
        first_failed = archived.first_failed_at or job.first_failed_at
        if first_failed is None and job.state is JobState.FILING_FAILED:
            first_failed = self._now
        finished = None
        if job.state in FINISHED:
            finished = archived.finished_at
            if finished is None:
                if self._login is Login.RESTORE and job.state in NEEDS_SETTLEMENT:
                    raise RuleRefusedError(Rule.ORIGINAL_TIME)
                finished = self._now
        if (first_failed and first_failed > self._now) or (finished and finished > self._now):
            raise RuleRefusedError(Rule.ORIGINAL_TIME)
        if self._login is Login.RESTORE and job.state is JobState.CLOSED and finished:
            check_archived_close(first_failed, finished)
        return replace(job, first_failed_at=first_failed, finished_at=finished)

    async def note_used_record_protected(self, job_id: JobId) -> None:
        self._only("set the note", Login.API, Login.WORKER)
        job = self._job(job_id)
        self._put(replace(job, used_record_protected_at=job.used_record_protected_at or self._now))

    async def note_copy_conflict(self, job_id: JobId) -> None:
        self._only("note a copy conflict", Login.API, Login.WORKER)
        job = self._job(job_id)
        self._put(replace(job, copy_conflict_at=job.copy_conflict_at or self._now))

    # --- Text

    async def save_version(self, job_id: JobId, version: int, text: SummaryText, content_hash: ContentHash) -> None:
        self._only("save a version", Login.API, Login.WORKER)
        if (self._login is Login.WORKER) != (version == 1):
            raise NotPermittedError(self._login, "save this version")
        job, versions = self._job(job_id), self.data.versions.setdefault(job_id, [])
        writable = JobState.DRAFTING if version == 1 else JobState.DRAFT_READY
        if version != len(versions) + 1 or job.state is not writable:
            raise RuleRefusedError(Rule.VERSION_ORDER)
        versions.append((text, content_hash))
        if version == 1:
            self._put(replace(job, content_status=ContentStatus.STORED))

    async def mark_text_lost(self, job_id: JobId) -> None:
        self._only("mark a text as lost", Login.RESTORE)
        job = self._job(job_id)
        if not may_set_content(self._login, job.content_status, ContentStatus.LOST):
            raise RuleRefusedError(Rule.TEXT_NOT_STORED)
        if self.data.versions.get(job_id):
            check_no_hold(job, self._holds(job_id), self._now)  # an older text is deleted, unless a hold keeps it
        self.data.versions.pop(job_id, None)
        self._put(replace(job, content_status=ContentStatus.LOST))

    async def delete_content(self, job_id: JobId) -> bool:
        self._only("delete content", Login.WORKER, Login.RESTORE)
        job = self._job(job_id)
        if job.finished_at is None:
            raise RuleRefusedError(Rule.NOT_FINISHED)
        if self._now - job.finished_at < DELETE_AFTER:
            raise RuleRefusedError(Rule.TOO_EARLY)
        check_no_hold(job, self._holds(job_id), self._now)
        if not may_set_content(self._login, job.content_status, ContentStatus.DELETED):
            return False
        self.data.versions.pop(job_id, None)
        self._put(replace(job, content_status=ContentStatus.DELETED))
        return True

    # --- Approval and filing

    async def insert_approval(self, record: ApprovalRecord, record_hash: str) -> None:
        self._only("add an approval", Login.API, Login.RESTORE)
        job = self._job(record.job_id)
        if record.job_id in self.data.approvals:
            raise RuleRefusedError(Rule.APPROVAL_EXISTS)
        if job.state is not JobState.FAILED:  # a failed job may still move on in this transaction
            check_place_for_approval(job.state)
        if (record.encounter_id, record.filing_key) != (job.encounter_id, job.filing_key):
            raise RuleRefusedError(Rule.APPROVAL_MISMATCH)
        if self._login is Login.API:
            if job.used_record_protected_at:
                raise RuleRefusedError(Rule.NOTE_SET)
            versions = self.data.versions.get(record.job_id, [])
            if record.version != len(versions) or versions[-1][1] != record.content_hash:
                raise RuleRefusedError(Rule.APPROVAL_MISMATCH)
        self.data.approvals[record.job_id] = (record, record_hash)
        self._touched.add(record.job_id)

    async def insert_filing(self, job_id: JobId, send_until: datetime) -> None:
        self._only("add a filing", Login.API, Login.RESTORE)
        self._job(job_id)
        if job_id not in self.data.approvals:
            raise RuleRefusedError(Rule.APPROVAL_MISSING)
        if job_id in self.data.filings:
            raise RuleRefusedError(Rule.FILING_EXISTS)
        self.data.filings[job_id] = _Filing(send_until)

    async def start_attempt(self, job_id: JobId) -> int:
        self._only("start a filing attempt", Login.WORKER)
        job = self._job(job_id)
        if job.used_record_protected_at:
            raise RuleRefusedError(Rule.NOTE_SET)
        if job.state is not JobState.FILING:
            raise RuleRefusedError(Rule.NOT_FILING)
        attempts = self.data.filings[job_id].attempts
        attempts.append(None)
        return len(attempts)

    async def end_attempt(self, job_id: JobId, attempt: int, result: AttemptResult) -> None:
        self._only("end a filing attempt", Login.WORKER)
        self.data.filings[job_id].attempts[attempt - 1] = result

    # --- Settlement and holds

    async def insert_settlement(self, settlement: Settlement) -> None:
        self._job(settlement.job_id)
        automatic = settlement.choice is SettlementChoice.CLOSED
        if automatic != (settlement.decided_by is None):
            raise RuleRefusedError(Rule.SETTLEMENT_KIND)
        self._only("add this settlement", Login.WORKER if automatic else Login.API, Login.RESTORE)
        self.data.settlements.append(replace(settlement, decided_at=self._time(settlement.decided_at)))
        self._touched.add(settlement.job_id)

    async def place_hold(self, hold: LegalHold) -> None:
        self._only("place a hold", Login.API, Login.RESTORE)
        self._job(hold.job_id)
        if hold.hold_id in self.data.holds:
            raise RuleRefusedError(Rule.HOLD_EXISTS)
        self.data.holds[hold.hold_id] = replace(
            hold, placed_at=self._time(hold.placed_at), lift_reason=None, lifted_by=None, lifted_at=None
        )
        if hold.lifted_at and hold.lifted_by and hold.lift_reason:
            self._only("place an ended hold", Login.RESTORE)
            await self.lift_hold(hold.hold_id, hold.lifted_by, hold.lift_reason, hold.lifted_at)

    async def lift_hold(
        self, hold_id: HoldId, lifted_by: UserId, reason: str, lifted_at: datetime | None = None
    ) -> None:
        self._only("lift a hold", Login.API, Login.RESTORE)
        hold = self.data.holds.get(hold_id)
        if hold is None or hold.lifted_at:
            raise RuleRefusedError(Rule.HOLD_ENDED)
        at = self._time(lifted_at)
        self.data.holds[hold_id] = replace(hold, lift_reason=reason, lifted_by=lifted_by, lifted_at=at)
        job = self._job(hold.job_id)
        self._put(replace(job, last_lift_at=max(at, job.last_lift_at or at)))

    # --- Audit

    async def append_audit(self, event: AuditEvent) -> None:
        self.data.audit.append(StoredAuditEvent(event, self._login, self._now))

    async def audit_events(self, job_id: JobId) -> Sequence[StoredAuditEvent]:
        return [stored for stored in self.data.audit if stored.event.job_id == job_id]

    # --- Checks

    def check_at_commit(self) -> None:
        """Rules about rows that belong together, whatever the order in which they were written."""
        for job_id in self._touched:
            job = self.data.jobs[job_id]
            if (job.state in APPROVED_ONCE) != (job_id in self.data.approvals):
                approved = job.state in APPROVED_ONCE
                raise RuleRefusedError(Rule.APPROVAL_MISSING if approved else Rule.APPROVAL_WITHOUT_MOVE)
            if job.state in APPROVED_ONCE and job_id not in self.data.filings:
                raise RuleRefusedError(Rule.FILING_MISSING)
            if job.state in NEEDS_SETTLEMENT and not any(
                (s.job_id, s.choice.value, s.decided_at) == (job_id, job.state.value, job.finished_at)
                for s in self.data.settlements
            ):
                raise RuleRefusedError(Rule.SETTLEMENT_MISSING)

    def _only(self, action: str, *logins: Login) -> None:
        if self._login not in logins:
            raise NotPermittedError(self._login, action)

    def _time(self, original: datetime | None) -> datetime:
        """Now, except in a restore, which must give the original time."""
        if self._login is not Login.RESTORE:
            return self._now
        if original is None or original > self._now:
            raise RuleRefusedError(Rule.ORIGINAL_TIME)
        return original

    def _job(self, job_id: JobId) -> Job:
        job = self.data.jobs.get(job_id)
        if job is None:
            raise RuleRefusedError(Rule.UNKNOWN_JOB)
        return job

    def _holds(self, job_id: JobId) -> list[LegalHold]:
        return [hold for hold in self.data.holds.values() if hold.job_id == job_id]

    def _blocking_job(self, encounter_id: str, other_than: JobId | None = None) -> Job | None:
        for job in self.data.jobs.values():
            if job.encounter_id == encounter_id and job.state in BLOCKS_ENCOUNTER and job.job_id != other_than:
                return job
        return None

    def _add(self, job: Job) -> None:
        if any(job.filing_key == other.filing_key or job.job_id == other.job_id for other in self.data.jobs.values()):
            raise RuleRefusedError(Rule.FILING_KEY_TAKEN)
        self._put(job)

    def _put(self, job: Job) -> None:
        if job.state in BLOCKS_ENCOUNTER and self._blocking_job(job.encounter_id, other_than=job.job_id):
            raise RuleRefusedError(Rule.OPEN_JOB)
        self.data.jobs[job.job_id] = job
        self._touched.add(job.job_id)
