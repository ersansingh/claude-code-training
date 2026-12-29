"""The rules that the store enforces, whatever the calling code does. The SQL uses the same names.

``check_move`` holds the rules of one state change for the in-memory store; ``job_guard`` in the SQL holds
them for the database. One contract suite runs against both.

Implements: T-209, SC-21, SC-30, SC-46, FR-DRAFT-12, FR-RES-09
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum

from discharge_summary_service.domain.errors import ServiceError
from discharge_summary_service.domain.models import Job, LegalHold
from discharge_summary_service.domain.states import NEVER_APPROVED, JobState, Login, may_move, text_allows

CLOSE_AFTER = timedelta(days=30)
DELETE_AFTER = timedelta(days=30)
LIFT_WAIT = timedelta(hours=12)


class Rule(StrEnum):
    MOVE_NOT_ALLOWED = "move_not_allowed"
    START_STATE = "start_state"
    REASON = "reason"
    OPEN_JOB = "open_job"
    FILING_KEY_TAKEN = "filing_key_taken"
    TEXT_NOT_STORED = "text_not_stored"
    NOTE_SET = "note_set"
    TOO_EARLY = "too_early"
    HOLD = "hold"
    RECENT_LIFT = "recent_lift"
    COPY_CONFLICT = "copy_conflict"
    ORIGINAL_TIME = "original_time"
    SETTLEMENT_MISSING = "settlement_missing"
    SETTLEMENT_KIND = "settlement_kind"
    APPROVAL_MISSING = "approval_missing"
    APPROVAL_EXISTS = "approval_exists"
    APPROVAL_MISMATCH = "approval_mismatch"
    APPROVAL_WITHOUT_MOVE = "approval_without_move"
    FILING_MISSING = "filing_missing"
    FILING_EXISTS = "filing_exists"
    NOT_FILING = "not_filing"
    VERSION_ORDER = "version_order"
    HOLD_ENDED = "hold_ended"
    HOLD_EXISTS = "hold_exists"
    NOT_FINISHED = "not_finished"
    UNKNOWN_JOB = "unknown_job"
    IMMUTABLE = "immutable"
    APPEND_ONLY = "append_only"


class RuleRefusedError(ServiceError):
    """A rule of the store refused the change, and the whole transaction is rolled back."""

    def __init__(self, rule: Rule) -> None:
        super().__init__(rule.value)
        self.rule = rule


class NotPermittedError(ServiceError):
    """This login has no right to do this at all."""

    def __init__(self, login: Login, action: str) -> None:
        super().__init__(f"{login.value} may not {action}")


def check_move(login: Login, job: Job, to: JobState, holds: Iterable[LegalHold], now: datetime) -> None:
    """Raise if ``login`` may not move ``job`` to ``to`` now.

    A restore is exempt from the note, hold, lift and conflict rules for the move, because the decision it
    repeats passed them when it was made. ``check_archived_close`` is its own 30-day rule.
    """
    if not may_move(login, job.state, to):
        raise RuleRefusedError(Rule.MOVE_NOT_ALLOWED)
    if login is Login.RESTORE:
        return
    if not text_allows(job.content_status, to):
        raise RuleRefusedError(Rule.TEXT_NOT_STORED)
    if to in {JobState.APPROVED, JobState.FILING} and job.used_record_protected_at:
        raise RuleRefusedError(Rule.NOTE_SET)
    if to is JobState.CLOSED:
        if job.first_failed_at is None or now - job.first_failed_at < CLOSE_AFTER:
            raise RuleRefusedError(Rule.TOO_EARLY)
        check_no_hold(job, holds, now)
        if job.copy_conflict_at:
            raise RuleRefusedError(Rule.COPY_CONFLICT)


def check_place_for_approval(state: JobState) -> None:
    """A job with an approval cannot be, or become, rejected, expired, cancelled or failed (HLSA 7.3)."""
    if state in NEVER_APPROVED:
        raise RuleRefusedError(Rule.APPROVAL_WITHOUT_MOVE)


def check_archived_close(first_failed_at: datetime | None, closed_at: datetime) -> None:
    """The 30 days of a restored closure run between the two archived times, not to the day of the restore."""
    if first_failed_at is None or closed_at - first_failed_at < CLOSE_AFTER:
        raise RuleRefusedError(Rule.TOO_EARLY)


def check_no_hold(job: Job, holds: Iterable[LegalHold], now: datetime) -> None:
    if any(hold.lifted_at is None for hold in holds):
        raise RuleRefusedError(Rule.HOLD)
    if job.last_lift_at and now - job.last_lift_at < LIFT_WAIT:
        raise RuleRefusedError(Rule.RECENT_LIFT)
