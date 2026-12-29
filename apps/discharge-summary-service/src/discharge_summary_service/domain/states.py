"""Job states and who may move a job between them.

``TRANSITIONS`` is requirements 7.1. ``may_move`` narrows it by database login: a decision of a person comes
through the API, and only the worker closes a job. The restore login has its own closed list (plan section 9,
HLSA 7.3), because it repeats decisions that were made before the data was lost.

Implements: T-207, FR-REQ-05, FR-EHR-04, FR-RES-05, FR-RES-09, SC-21, SC-30
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType


class JobState(StrEnum):
    QUEUED = "queued"
    DRAFTING = "drafting"
    DRAFT_READY = "draft ready"
    APPROVED = "approved"
    FILING = "filing"
    FILING_FAILED = "filing failed"
    FAILED = "failed"
    FILED_BY_HAND = "filed by hand"
    NOT_NEEDED = "not needed"
    CLOSED = "closed"
    FILED = "filed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class Login(StrEnum):
    """The database logins that write job data. The migration login only changes the schema."""

    API = "api"
    WORKER = "worker"
    RESTORE = "restore"


class ContentStatus(StrEnum):
    NONE = "none"
    STORED = "stored"
    DELETED = "deleted"
    LOST = "lost"


_S = JobState

TRANSITIONS: Mapping[JobState, frozenset[JobState]] = MappingProxyType(
    {
        _S.QUEUED: frozenset({_S.DRAFTING, _S.CANCELLED, _S.FAILED}),
        _S.DRAFTING: frozenset({_S.DRAFT_READY, _S.CANCELLED, _S.FAILED}),
        _S.DRAFT_READY: frozenset({_S.APPROVED, _S.REJECTED, _S.EXPIRED, _S.CANCELLED}),
        _S.APPROVED: frozenset({_S.FILING, _S.FILING_FAILED, _S.FILED}),
        _S.FILING: frozenset({_S.FILED, _S.FILING_FAILED}),
        _S.FILING_FAILED: frozenset({_S.FILING, _S.FILED, _S.FILED_BY_HAND, _S.NOT_NEEDED, _S.CLOSED}),
        _S.FAILED: frozenset({_S.QUEUED}),
        _S.FILED_BY_HAND: frozenset(),
        _S.NOT_NEEDED: frozenset(),
        _S.CLOSED: frozenset(),
        _S.FILED: frozenset(),
        _S.REJECTED: frozenset(),
        _S.EXPIRED: frozenset(),
        _S.CANCELLED: frozenset(),
    }
)

UNFINISHED = frozenset({_S.QUEUED, _S.DRAFTING, _S.DRAFT_READY, _S.APPROVED, _S.FILING, _S.FILING_FAILED})
FINISHED = frozenset(JobState) - UNFINISHED
#: A job in one of these stops a second job for the same encounter.
BLOCKS_ENCOUNTER = UNFINISHED | {_S.FILED, _S.FILED_BY_HAND}
#: A job in one of these has an approval and a filing row.
APPROVED_ONCE = frozenset(
    {_S.APPROVED, _S.FILING, _S.FILING_FAILED, _S.FILED, _S.FILED_BY_HAND, _S.NOT_NEEDED, _S.CLOSED}
)
#: Final states with no place for an approval. A job that has one never ends here, not even in a restore.
NEVER_APPROVED = FINISHED - APPROVED_ONCE
#: Reached only together with a settlement row of the same time.
NEEDS_SETTLEMENT = frozenset({_S.FILED_BY_HAND, _S.NOT_NEEDED, _S.CLOSED})
#: Only in these does a job have a failure reason.
HAS_REASON = frozenset({_S.FAILED, _S.FILING_FAILED})

RESTORE_CREATES = FINISHED | {_S.FILING_FAILED}
RESTORE_LEAVES = UNFINISHED | {_S.FAILED}
RESTORE_REACHES = RESTORE_CREATES

_DECIDED_BY_A_PERSON = frozenset({_S.APPROVED, _S.REJECTED, _S.CANCELLED, _S.FILED_BY_HAND, _S.NOT_NEEDED, _S.QUEUED})


def may_move(login: Login, frm: JobState, to: JobState) -> bool:
    """True if this login may move a job from ``frm`` to ``to``.

    Only the worker ends an approved job without a write: it alone searches the EHR and compares the records.
    """
    if login is Login.RESTORE:
        if frm in APPROVED_ONCE and to in NEVER_APPROVED:
            return False
        return frm in RESTORE_LEAVES and to in RESTORE_REACHES and frm is not to
    if to not in TRANSITIONS[frm]:
        return False
    by_a_person = to in _DECIDED_BY_A_PERSON or (frm, to) == (_S.FILING_FAILED, _S.FILING)
    if login is Login.WORKER:
        return not by_a_person
    ended_without_a_write = frm is _S.APPROVED and to in {_S.FILING_FAILED, _S.FILED}
    return to is not _S.CLOSED and not ended_without_a_write


def may_create(login: Login, state: JobState) -> bool:
    """True if a job may start in ``state``. The store also asks whether the login may add jobs at all."""
    return state in RESTORE_CREATES if login is Login.RESTORE else state is _S.QUEUED


def may_set_content(login: Login, frm: ContentStatus, to: ContentStatus) -> bool:
    """Lost is set by a restore only. A new draft, made after a replay, may store text again."""
    if to is ContentStatus.LOST:
        return login is Login.RESTORE and frm in {ContentStatus.NONE, ContentStatus.STORED}
    if to is ContentStatus.STORED:
        return login is Login.WORKER and frm is not ContentStatus.STORED
    if to is ContentStatus.DELETED:
        return login in {Login.WORKER, Login.RESTORE} and frm is ContentStatus.STORED
    return False


def text_allows(content: ContentStatus, to: JobState) -> bool:
    """Approving and filing, "file again" included, need the stored text."""
    return content is ContentStatus.STORED or to not in {_S.APPROVED, _S.FILING}
