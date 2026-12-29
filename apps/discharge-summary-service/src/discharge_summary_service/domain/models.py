"""Data of the service: jobs, text, approvals, settlements, holds and audit events.

Types that leave the service (``JobView``, ``ApprovalView``) are separate from the stored ones and cannot
hold an exact reason, a protected change or the random value of an approval.

Implements: T-207, FR-REQ-05, FR-DRAFT-12, FR-AUTH-08, SC-17, SC-46
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import NewType

from discharge_summary_service.domain.reasons import ExactReason, FailureReason, GeneralReason, general
from discharge_summary_service.domain.states import ContentStatus, JobState, Login

JobId = NewType("JobId", str)
EncounterId = NewType("EncounterId", str)
PatientId = NewType("PatientId", str)
UserId = NewType("UserId", str)
FilingKey = NewType("FilingKey", str)
RecordId = NewType("RecordId", str)
HoldId = NewType("HoldId", str)
ContentHash = NewType("ContentHash", str)

RANDOM_VALUE_BYTES = 32


def in_utc(value: datetime) -> datetime:
    """The same moment in UTC. A time without a zone is refused, because it could mean any moment."""
    if value.tzinfo is None:
        raise ValueError("a time needs a time zone")
    return value.astimezone(UTC)


# --- Text -------------------------------------------------------------------------------------------------


class SectionKey(StrEnum):
    """The 11 sections of requirements 7.2, in the order in which they are shown and filed."""

    PATIENT_ENCOUNTER_DATES = "patient_encounter_dates"
    REASON_FOR_HOSPITALIZATION = "reason_for_hospitalization"
    DIAGNOSES = "diagnoses"
    HOSPITAL_COURSE = "hospital_course"
    PROCEDURES_AND_TREATMENT = "procedures_and_treatment"
    ALLERGIES = "allergies"
    DISCHARGE_MEDICATIONS = "discharge_medications"
    CONDITION_AT_DISCHARGE = "condition_at_discharge"
    DISPOSITION = "disposition"
    FOLLOW_UP = "follow_up"
    PENDING_RESULTS = "pending_results"


class Origin(StrEnum):
    MODEL = "model"
    SERVICE = "service"
    CLINICIAN = "clinician"


@dataclass(frozen=True)
class Statement:
    statement_id: str
    text: str = field(repr=False)
    origin: Origin
    source_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Section:
    key: SectionKey
    title: str
    statements: tuple[Statement, ...]


@dataclass(frozen=True)
class SummaryText:
    """The text of one version. ``notices`` are written by code, such as "some records were withheld"."""

    sections: tuple[Section, ...]
    notices: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len({section.key for section in self.sections}) != len(self.sections):
            raise ValueError("a section appears twice")


# --- Source changes ---------------------------------------------------------------------------------------


class ChangeKind(StrEnum):
    ADDED = "added"
    CHANGED = "changed"
    REMOVED = "removed"
    PROTECTED_ADDED = "protected added"
    UNUSED_RECORD_MISSING = "unused record missing"  # no reason stated: it may have become protected (A-38)
    USED_RECORD_PROTECTED = "used record protected"
    USED_RECORD_MISSING = "used record missing"

    @property
    def can_be_acknowledged(self) -> bool:
        """Not when the text itself draws on a record that may no longer be used (FR-DRAFT-12)."""
        return self not in {ChangeKind.USED_RECORD_PROTECTED, ChangeKind.USED_RECORD_MISSING}

    @property
    def is_listed(self) -> bool:
        """A clinician is told only that something changed when listing it could point to a protected record."""
        return self in {ChangeKind.ADDED, ChangeKind.CHANGED, ChangeKind.REMOVED}

    @property
    def sets_the_note(self) -> bool:
        """Only an explicit protection mark does. A missing record may come back."""
        return self is ChangeKind.USED_RECORD_PROTECTED


class RemovalReason(StrEnum):
    """Reasons an EHR may state for a record it no longer returns. Any other reason counts as none given."""

    ENTERED_IN_ERROR = "entered in error"


@dataclass(frozen=True)
class SourceChange:
    kind: ChangeKind
    record_id: RecordId = field(repr=False)
    category: str = field(repr=False)
    removal_reason: RemovalReason | None = None

    def __post_init__(self) -> None:
        if (self.kind is ChangeKind.REMOVED) != (self.removal_reason is not None):
            raise ValueError("a removed record, and only that, carries the reason the EHR stated")


# --- Approval ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FlagDecision:
    flag_id: str
    kind: str
    subject: str
    decision: str


@dataclass(frozen=True)
class ApprovalRecord:
    """Everything the record hash covers. It stays inside the service; ``ApprovalView`` is what others see."""

    job_id: JobId
    encounter_id: EncounterId = field(repr=False)
    filing_key: FilingKey
    version: int
    content_hash: ContentHash
    approver_id: UserId
    approved_at: datetime
    signed_in_at: datetime | None
    sign_in_method: str | None
    token_id: str | None = field(repr=False)
    flags: tuple[FlagDecision, ...]
    changes: tuple[SourceChange, ...] = field(repr=False)
    random_value: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.random_value) != RANDOM_VALUE_BYTES:
            raise ValueError(f"the random value needs {RANDOM_VALUE_BYTES} bytes")
        if not all(change.kind.can_be_acknowledged for change in self.changes):
            raise ValueError("this change cannot be acknowledged")
        object.__setattr__(self, "approved_at", in_utc(self.approved_at))
        if self.signed_in_at is not None:
            object.__setattr__(self, "signed_in_at", in_utc(self.signed_in_at))


@dataclass(frozen=True)
class ApprovalView:
    """An approval as a reply may show it. No random value, token ID or protected change."""

    approver_id: UserId
    approved_at: datetime
    version: int
    content_hash: ContentHash
    signed_in_at: datetime | None
    sign_in_method: str | None
    flags: tuple[FlagDecision, ...]
    changes: tuple[SourceChange, ...] | None

    @classmethod
    def of(cls, record: ApprovalRecord) -> ApprovalView:
        """Looks the same for no changes and for changes that are never listed: ``changes`` is None in both."""
        listed = tuple(change for change in record.changes if change.kind.is_listed)
        return cls(
            approver_id=record.approver_id,
            approved_at=record.approved_at,
            version=record.version,
            content_hash=record.content_hash,
            signed_in_at=record.signed_in_at,
            sign_in_method=record.sign_in_method,
            flags=record.flags,
            changes=listed or None,
        )


# --- Jobs -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class JobView:
    """A job as replies, logs and alerts may show it: IDs, times and the general reason only."""

    job_id: JobId
    state: JobState
    created_at: datetime
    updated_at: datetime
    reason: GeneralReason | None


@dataclass(frozen=True)
class Job:
    """A stored job. ``finished_at`` is the closing time: when it reached its finished state."""

    job_id: JobId
    encounter_id: EncounterId = field(repr=False)
    requester_id: UserId
    filing_key: FilingKey
    state: JobState
    created_at: datetime
    updated_at: datetime
    draft_deadline_at: datetime | None = None
    trace_id: str | None = None
    first_failed_at: datetime | None = None
    finished_at: datetime | None = None
    exact_reason: FailureReason | None = field(default=None, repr=False)
    content_status: ContentStatus = ContentStatus.NONE
    last_lift_at: datetime | None = None
    copy_conflict_at: datetime | None = None
    used_record_protected_at: datetime | None = field(default=None, repr=False)

    def view(self) -> JobView:
        reason = general(self.exact_reason) if self.exact_reason else None
        return JobView(self.job_id, self.state, self.created_at, self.updated_at, reason)


# --- Settlement and holds ---------------------------------------------------------------------------------


class SettlementChoice(StrEnum):
    FILE_AGAIN = "file again"
    FILED_BY_HAND = "filed by hand"
    NOT_NEEDED = "not needed"
    CLOSED = "closed"  # the automatic close, never a clinician's choice


@dataclass(frozen=True)
class Settlement:
    """How a failed filing ended. ``decided_by`` is None for the automatic close.

    ``decided_at`` is set by the store, except in a restore, which must give the original time.
    """

    job_id: JobId
    choice: SettlementChoice
    decided_by: UserId | None
    reason: str
    search_result: str
    decided_at: datetime | None = None


@dataclass(frozen=True)
class LegalHold:
    hold_id: HoldId
    job_id: JobId
    reason: str
    placed_by: UserId
    placed_at: datetime | None = None
    lift_reason: str | None = None
    lifted_by: UserId | None = None
    lifted_at: datetime | None = None


# --- Audit ------------------------------------------------------------------------------------------------


class AuditResult(StrEnum):
    SUCCEEDED = "succeeded"
    DENIED = "denied"
    REFUSED = "refused"
    FAILED = "failed"


@dataclass(frozen=True)
class AuditEvent:
    """Who did what. It has no field for the database login: the store adds that itself."""

    event_id: str
    job_id: JobId | None
    actor_id: UserId | None
    actor_role: str
    action: str
    result: AuditResult
    exact_reason: ExactReason | None = field(default=None, repr=False)
    category: str | None = None
    version: int | None = None
    content_hash: ContentHash | None = None
    record_hash: str | None = field(default=None, repr=False)
    hold_id: HoldId | None = None
    archive_entry: str | None = None

    def __post_init__(self) -> None:
        if self.result is AuditResult.REFUSED and self.exact_reason is None:
            raise ValueError("a refusal needs its exact reason")

    @property
    def general_reason(self) -> GeneralReason | None:
        if self.result is AuditResult.REFUSED:
            return GeneralReason.RULE_NOT_MET
        return general(self.exact_reason) if self.exact_reason else None


@dataclass(frozen=True)
class StoredAuditEvent:
    event: AuditEvent
    login: Login
    occurred_at: datetime
