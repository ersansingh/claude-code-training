"""Interfaces to everything outside: database, EHR, Claude, audit archive, time and random IDs.

Services depend on these protocols; only the wiring chooses an adapter.

Implements: T-209, NFR-18, FR-REQ-02, SC-20, FR-DRAFT-12
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import NewType, Protocol

from discharge_summary_service.domain.errors import ServiceError
from discharge_summary_service.domain.hashing import KeyedHash
from discharge_summary_service.domain.models import (
    ApprovalRecord,
    AuditEvent,
    ContentHash,
    EncounterId,
    FilingKey,
    HoldId,
    Job,
    JobId,
    LegalHold,
    PatientId,
    RecordId,
    RemovalReason,
    Settlement,
    StoredAuditEvent,
    SummaryText,
    UserId,
)
from discharge_summary_service.domain.reasons import FailureReason
from discharge_summary_service.domain.states import JobState

ModelId = NewType("ModelId", str)

# --- Time and IDs -----------------------------------------------------------------------------------------


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdSource(Protocol):
    """Random identifiers. They say nothing about the patient or the stay (SC-05)."""

    def job_id(self) -> JobId: ...

    def filing_key(self) -> FilingKey: ...

    def hold_id(self) -> HoldId: ...

    def event_id(self) -> str: ...

    def random_value(self) -> bytes: ...


# --- Store ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RequestKey:
    """The client's idempotency key. ``body`` tells a repeat from a reuse with another body."""

    caller: UserId
    operation: str
    key: str
    body: KeyedHash


@dataclass(frozen=True)
class NewJob:
    job_id: JobId
    encounter_id: EncounterId = field(repr=False)
    requester_id: UserId
    filing_key: FilingKey
    draft_deadline_at: datetime
    request: RequestKey
    trace_id: str | None = None


class Inserted(StrEnum):
    CREATED = "created"
    SAME_KEY = "same key"
    OPEN_JOB = "open job"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class JobInsert:
    """``job_id`` is the job that now answers the request, or the filed one that blocks it.

    With ``SAME_KEY``, ``body`` is the stored hash: the caller compares it with the new body.
    """

    outcome: Inserted
    job_id: JobId
    body: KeyedHash


@dataclass(frozen=True)
class ArchivedTimes:
    """Original times from the audit archive. Only a restore gives them."""

    first_failed_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class RestoredJob:
    """A job that the restored database lacks. Its text is gone, so its content status becomes lost."""

    job_id: JobId
    encounter_id: EncounterId = field(repr=False)
    requester_id: UserId
    filing_key: FilingKey
    state: JobState
    created_at: datetime
    times: ArchivedTimes
    reason: FailureReason | None = field(default=None, repr=False)


class AttemptResult(StrEnum):
    CONFIRMED = "confirmed"
    REFUSED = "refused"
    UNKNOWN = "unknown"


class Tx(Protocol):
    """One transaction of one login. A rule that refuses raises ``RuleRefusedError`` and rolls everything back.

    Some rules can only be checked at the end, such as "no approved job without an approval". They raise
    when the transaction commits.
    """

    async def insert_job(self, job: NewJob) -> JobInsert: ...

    async def restore_job(self, job: RestoredJob) -> None: ...

    async def get_job(self, job_id: JobId) -> Job | None: ...

    async def transition(
        self,
        job_id: JobId,
        frm: JobState,
        to: JobState,
        *,
        reason: FailureReason | None = None,
        archived: ArchivedTimes | None = None,
    ) -> bool:
        """False if the job is no longer in ``frm``. The caller answers that the state moved on."""
        ...

    async def save_version(self, job_id: JobId, version: int, text: SummaryText, content_hash: ContentHash) -> None: ...

    async def insert_approval(self, record: ApprovalRecord, record_hash: str) -> None: ...

    async def insert_filing(self, job_id: JobId, send_until: datetime) -> None: ...

    async def start_attempt(self, job_id: JobId) -> int: ...

    async def end_attempt(self, job_id: JobId, attempt: int, result: AttemptResult) -> None: ...

    async def insert_settlement(self, settlement: Settlement) -> None: ...

    async def place_hold(self, hold: LegalHold) -> None: ...

    async def lift_hold(
        self, hold_id: HoldId, lifted_by: UserId, reason: str, lifted_at: datetime | None = None
    ) -> None: ...

    async def note_used_record_protected(self, job_id: JobId) -> None:
        """For an explicit protection mark only, never for a missing record. Nothing clears it."""
        ...

    async def note_copy_conflict(self, job_id: JobId) -> None: ...

    async def mark_text_lost(self, job_id: JobId) -> None: ...

    async def delete_content(self, job_id: JobId) -> bool:
        """The retention routine. False if there is no stored text."""
        ...

    async def append_audit(self, event: AuditEvent) -> None:
        """The store adds the writing login and the time."""
        ...

    async def audit_events(self, job_id: JobId) -> Sequence[StoredAuditEvent]: ...


class Store(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[Tx]: ...


# --- EHR --------------------------------------------------------------------------------------------------


class EhrError(ServiceError):
    """The EHR gave no usable answer. The caller says "try again" and changes nothing."""


class EhrUnavailableError(EhrError):
    """An error or a timeout."""


class MissingMark(EhrError):  # noqa: N818 (name set by the plan)
    """A record came without a readable protection mark. That never means "not protected"."""


class IncompleteListError(EhrError):
    """The EHR did not confirm that the list is complete. A record cut off must not look removed."""


@dataclass(frozen=True)
class RecordVersion:
    version: str
    protected: bool

    def __post_init__(self) -> None:
        if not isinstance(self.protected, bool):
            raise MissingMark("a record has no protection mark")


@dataclass(frozen=True)
class NotReturned:
    """A record the EHR no longer returns, with what it says about it. Both None: it is simply missing."""

    reason: RemovalReason | None = None
    replaced_by: RecordId | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SourceVersions:
    """The EHR's current list for one encounter. It can only be built from a complete one."""

    records: Mapping[RecordId, RecordVersion] = field(repr=False)
    not_returned: Mapping[RecordId, NotReturned] = field(repr=False, default=MappingProxyType({}))
    complete: bool = field(kw_only=True)

    def __post_init__(self) -> None:
        if self.complete is not True:
            raise IncompleteListError("the EHR did not confirm a complete list")

    def of(self, record_id: RecordId) -> RecordVersion | NotReturned:
        found = self.records.get(record_id)
        return found if found is not None else self.not_returned.get(record_id, NotReturned())


class AccessDecision(StrEnum):
    ALLOWED = "allowed"
    DENIED = "denied"


@dataclass(frozen=True)
class EncounterHeader:
    encounter_id: EncounterId = field(repr=False)
    patient_id: PatientId = field(repr=False)
    adult_inpatient: bool
    dischargeable: bool


@dataclass(frozen=True)
class FoundDocument:
    """All that a search reply is cut down to."""

    document_id: str = field(repr=False)
    content_hash: ContentHash
    patient_id: PatientId = field(repr=False)
    encounter_id: EncounterId = field(repr=False)


@dataclass(frozen=True)
class SearchResult:
    documents: tuple[FoundDocument, ...]


@dataclass(frozen=True)
class SourceRecord:
    record_id: RecordId = field(repr=False)
    patient_id: PatientId = field(repr=False)
    encounter_id: EncounterId = field(repr=False)
    version: str
    category: str
    recorded_at: datetime | None
    text: str = field(repr=False)


@dataclass(frozen=True)
class FilteredRecords:
    """Records without the protected ones, which the adapter drops before anything is stored."""

    records: tuple[SourceRecord, ...] = field(repr=False)
    protected_withheld: bool = field(repr=False)


@dataclass(frozen=True)
class ApprovedDocument:
    patient_id: PatientId = field(repr=False)
    encounter_id: EncounterId = field(repr=False)
    text: SummaryText = field(repr=False)
    content_hash: ContentHash
    approver_id: UserId
    approved_at: datetime


class WriteOutcome(StrEnum):
    CREATED = "created"
    REJECTED = "rejected"
    UNKNOWN = "unknown"  # a timeout is this, never a failure


@dataclass(frozen=True)
class WriteResult:
    outcome: WriteOutcome
    document_id: str | None = field(default=None, repr=False)


class EhrForApi(Protocol):
    """What the API may ask. Every method raises ``EhrError`` when there is no clear answer."""

    async def access(self, clinician: UserId, encounter: EncounterId) -> AccessDecision: ...

    async def header(self, encounter: EncounterId) -> EncounterHeader: ...

    async def versions(self, encounter: EncounterId) -> SourceVersions: ...

    async def find_documents(self, key: FilingKey, patient: PatientId) -> SearchResult: ...


class EhrForWorker(EhrForApi, Protocol):
    async def records(self, encounter: EncounterId) -> FilteredRecords: ...

    async def file(self, doc: ApprovedDocument, key: FilingKey) -> WriteResult: ...


# --- Claude -----------------------------------------------------------------------------------------------


class ModelError(ServiceError):
    """A call to Claude gave no draft."""


class Temporary(ModelError):  # noqa: N818 (name set by the plan)
    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__("temporary")
        self.retry_after = retry_after


class Permanent(ModelError):  # noqa: N818 (name set by the plan)
    """``code`` is the error type of the API, never its message."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SpendCapReached(ModelError):  # noqa: N818 (name set by the plan)
    """Stop and alert. Another model on the same route has the same cap."""


class Refused(ModelError):  # noqa: N818 (name set by the plan)
    pass


class Incomplete(ModelError):  # noqa: N818 (name set by the plan)
    def __init__(self, stop_reason: str) -> None:
        super().__init__(stop_reason)
        self.stop_reason = stop_reason


@dataclass(frozen=True)
class ModelInput:
    """What is sent to Claude: labelled records and nothing that names the patient."""

    records: tuple[tuple[str, str, str], ...] = field(repr=False)  # source label, category, text


@dataclass(frozen=True)
class ModelReply:
    model: ModelId
    output: str = field(repr=False)
    input_tokens: int
    output_tokens: int


class DraftModel(Protocol):
    async def attempt(self, request: ModelInput, model: ModelId, deadline: float) -> ModelReply: ...


# --- Audit archive ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ArchivedJob:
    """Kept for every job, so that a restore can re-create one the database lost."""

    job_id: JobId
    encounter_id: EncounterId = field(repr=False)
    requester_id: UserId
    filing_key: FilingKey
    created_at: datetime
    last_state: JobState
    first_failed_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class ArchivedApproval:
    """The record holds the random value, without which the record hash cannot be checked."""

    record: ApprovalRecord
    record_hash: str


ArchiveEntry = ArchivedJob | ArchivedApproval | Settlement | LegalHold | StoredAuditEvent


@dataclass(frozen=True)
class ArchiveBatch:
    """Batches are numbered without gaps, and each holds the hash of the one before."""

    number: int
    previous_hash: str
    created_at: datetime
    entries: tuple[ArchiveEntry, ...]


class ArchiveStore(Protocol):
    async def put_batch(self, batch: ArchiveBatch) -> None: ...

    def read_batches(self, since: datetime) -> AsyncIterator[ArchiveBatch]: ...
