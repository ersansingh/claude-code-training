"""Exact reasons, which stay in the database, and the general reason, which is all that others see.

An exact reason such as ``used record protected`` would tell operators, compliance reviewers and everyone
who reads a status that a specially protected record exists. So several exact reasons share one general
reason, and ``GeneralReason`` is the only one that types for replies, logs and alerts can hold.

Implements: T-207, FR-RES-09, FR-DRAFT-12, FR-AUTH-08
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from discharge_summary_service.domain.states import JobState


class FailureReason(StrEnum):
    """Why a job is failed or filing failed. Exact: never show it."""

    DRAFTING_TIMED_OUT = "drafting timed out"
    MODELS_UNAVAILABLE = "models unavailable"
    RECORD_TOO_LARGE = "record too large"
    SOURCE_DATA_FOREIGN = "source data of another patient"
    SOURCE_DATA_INVALID = "source data invalid"
    SOURCE_DATA_UNAVAILABLE = "source data unavailable"
    DRAFT_REFUSED = "draft refused"
    DRAFT_INCOMPLETE = "draft incomplete"
    DRAFT_MALFORMED = "draft malformed"
    REQUESTER_ACCESS_ENDED = "requester access ended"
    INTERNAL_ERROR = "internal error"
    TEXT_LOST = "text lost"
    EHR_UNAVAILABLE = "ehr unavailable"
    EHR_REJECTED = "ehr rejected"
    EHR_DETAILS_MISMATCH = "ehr details mismatch"
    CONTENT_HASH_MISMATCH = "stored text does not match its hash"
    RECORD_HASH_MISMATCH = "approval record does not match its hash"
    USED_RECORD_PROTECTED = "used record protected"
    USED_RECORD_MISSING = "used record missing"
    FILING_RESULT_UNKNOWN = "filing result unknown"
    EHR_COPY_CONFLICT = "ehr copy conflict"


class RefusalReason(StrEnum):
    """Why an action was refused. Exact: the audit trail shows only the general reason."""

    STATE_CONFLICT = "state conflict"
    SUMMARY_NOT_AVAILABLE = "summary not available"
    VERSION_NOT_CURRENT = "version not current"
    VERSION_NOT_OPENED = "version not opened"
    CONTENT_HASH_MISMATCH = "content hash mismatch"
    ENCOUNTER_MISMATCH = "encounter mismatch"
    FLAGS_UNDECIDED = "flags undecided"
    SOURCE_CHANGED = "source changed"
    PROTECTED_RECORD_ADDED = "protected record added"
    USED_RECORD_PROTECTED = "used record protected"
    USED_RECORD_MISSING = "used record missing"
    EHR_COPY_CONFLICT = "ehr copy conflict"
    TEXT_LOST = "text lost"
    CONTENT_DELETED = "content deleted"
    FILING_REPLAY_DISABLED = "filing replay disabled"
    REPLAY_WINDOW_CLOSED = "replay window closed"
    NEWER_JOB_EXISTS = "newer job exists"
    LEGAL_HOLD_ENDED = "legal hold ended"


class GeneralReason(StrEnum):
    """The only reasons that replies, lists, logs, metrics and alerts may hold."""

    DRAFTING_UNAVAILABLE = "drafting unavailable"
    RECORD_TOO_LARGE = "record too large"
    SOURCE_DATA_INVALID = "source data invalid"
    SOURCE_DATA_UNAVAILABLE = "source data unavailable"
    DRAFT_NOT_USABLE = "draft not usable"
    REQUESTER_ACCESS_ENDED = "requester access ended"
    INTERNAL_ERROR = "internal error"
    EHR_UNAVAILABLE = "ehr unavailable"
    EHR_REJECTED = "ehr rejected"
    FILING_CHECK_FAILED = "filing check failed"
    FILING_RESULT_UNKNOWN = "filing result unknown"
    EHR_COPY_CONFLICT = "ehr copy conflict"
    TEXT_LOST = "text lost"
    RULE_NOT_MET = "rule not met"


ExactReason = FailureReason | RefusalReason

_F, _G = FailureReason, GeneralReason
_DRAFTING, _FILING = frozenset({JobState.FAILED}), frozenset({JobState.FILING_FAILED})

#: Exact reason: its general reason, and the states in which a job may have it.
_FAILURES: Mapping[FailureReason, tuple[GeneralReason, frozenset[JobState]]] = MappingProxyType(
    {
        _F.DRAFTING_TIMED_OUT: (_G.DRAFTING_UNAVAILABLE, _DRAFTING),
        _F.MODELS_UNAVAILABLE: (_G.DRAFTING_UNAVAILABLE, _DRAFTING),
        _F.RECORD_TOO_LARGE: (_G.RECORD_TOO_LARGE, _DRAFTING),
        _F.SOURCE_DATA_FOREIGN: (_G.SOURCE_DATA_INVALID, _DRAFTING),
        _F.SOURCE_DATA_INVALID: (_G.SOURCE_DATA_INVALID, _DRAFTING),
        _F.SOURCE_DATA_UNAVAILABLE: (_G.SOURCE_DATA_UNAVAILABLE, _DRAFTING),
        _F.DRAFT_REFUSED: (_G.DRAFT_NOT_USABLE, _DRAFTING),
        _F.DRAFT_INCOMPLETE: (_G.DRAFT_NOT_USABLE, _DRAFTING),
        _F.DRAFT_MALFORMED: (_G.DRAFT_NOT_USABLE, _DRAFTING),
        _F.REQUESTER_ACCESS_ENDED: (_G.REQUESTER_ACCESS_ENDED, _DRAFTING),
        _F.INTERNAL_ERROR: (_G.INTERNAL_ERROR, _DRAFTING | _FILING),
        _F.TEXT_LOST: (_G.TEXT_LOST, _DRAFTING | _FILING),
        _F.EHR_UNAVAILABLE: (_G.EHR_UNAVAILABLE, _FILING),
        _F.EHR_REJECTED: (_G.EHR_REJECTED, _FILING),
        _F.EHR_DETAILS_MISMATCH: (_G.FILING_CHECK_FAILED, _FILING),
        _F.CONTENT_HASH_MISMATCH: (_G.FILING_CHECK_FAILED, _FILING),
        _F.RECORD_HASH_MISMATCH: (_G.FILING_CHECK_FAILED, _FILING),
        _F.USED_RECORD_PROTECTED: (_G.FILING_CHECK_FAILED, _FILING),
        _F.USED_RECORD_MISSING: (_G.FILING_CHECK_FAILED, _FILING),
        _F.FILING_RESULT_UNKNOWN: (_G.FILING_RESULT_UNKNOWN, _FILING),
        _F.EHR_COPY_CONFLICT: (_G.EHR_COPY_CONFLICT, _FILING),
    }
)


def general(reason: ExactReason) -> GeneralReason:
    """What others may see. Every refusal looks the same, so that none points to a protected record."""
    return _FAILURES[reason][0] if isinstance(reason, FailureReason) else GeneralReason.RULE_NOT_MET


def valid_in(reason: FailureReason, state: JobState) -> bool:
    return state in _FAILURES[reason][1]
