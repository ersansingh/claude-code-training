"""The one place where internal names meet the names of the API specification (version 0.3.1).

A unit test compares every value with the OpenAPI file, so a renamed code there fails here.

Implements: T-207, FR-AUTH-08
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from discharge_summary_service.domain.models import ChangeKind
from discharge_summary_service.domain.reasons import GeneralReason, RefusalReason

_G, _R = GeneralReason, RefusalReason

#: ``Failure.reason``: why a job is failed or filing failed.
FAILURE_REASON: Mapping[GeneralReason, str] = MappingProxyType(
    {
        _G.DRAFTING_UNAVAILABLE: "drafting_unavailable",
        _G.RECORD_TOO_LARGE: "record_too_large",
        _G.SOURCE_DATA_INVALID: "source_data_invalid",
        _G.SOURCE_DATA_UNAVAILABLE: "source_data_unavailable",
        _G.DRAFT_NOT_USABLE: "draft_not_usable",
        _G.REQUESTER_ACCESS_ENDED: "requester_access_ended",
        _G.INTERNAL_ERROR: "internal_error",
        _G.EHR_UNAVAILABLE: "ehr_unavailable",
        _G.EHR_REJECTED: "ehr_rejected",
        _G.FILING_CHECK_FAILED: "filing_check_failed",
        _G.FILING_RESULT_UNKNOWN: "filing_result_unknown",
        _G.EHR_COPY_CONFLICT: "ehr_copy_conflict",
        _G.TEXT_LOST: "summary_text_lost",
    }
)

#: ``AuditEvent.reason`` of every refusal.
AUDIT_REFUSAL = "RULE_NOT_MET"

#: ``Problem.code`` for the caller who was refused. That caller has live access to the patient.
PROBLEM_CODE: Mapping[RefusalReason, str] = MappingProxyType(
    {
        _R.STATE_CONFLICT: "STATE_CONFLICT",
        _R.SUMMARY_NOT_AVAILABLE: "SUMMARY_NOT_AVAILABLE",
        _R.VERSION_NOT_CURRENT: "VERSION_NOT_CURRENT",
        _R.VERSION_NOT_OPENED: "VERSION_NOT_OPENED",
        _R.CONTENT_HASH_MISMATCH: "CONTENT_HASH_MISMATCH",
        _R.ENCOUNTER_MISMATCH: "ENCOUNTER_MISMATCH",
        _R.FLAGS_UNDECIDED: "FLAGS_UNDECIDED",
        _R.SOURCE_CHANGED: "SOURCE_CHANGED",
        _R.PROTECTED_RECORD_ADDED: "SOURCE_CHANGED",
        _R.USED_RECORD_PROTECTED: "NEW_DRAFT_REQUIRED",
        _R.USED_RECORD_MISSING: "NEW_DRAFT_REQUIRED",
        _R.EHR_COPY_CONFLICT: "EHR_COPY_CONFLICT",
        _R.TEXT_LOST: "SUMMARY_TEXT_LOST",
        _R.CONTENT_DELETED: "CONTENT_DELETED",
        _R.FILING_REPLAY_DISABLED: "FILING_REPLAY_DISABLED",
        _R.REPLAY_WINDOW_CLOSED: "REPLAY_WINDOW_CLOSED",
        _R.NEWER_JOB_EXISTS: "NEWER_JOB_EXISTS",
        _R.LEGAL_HOLD_ENDED: "LEGAL_HOLD_ENDED",
    }
)

#: ``SourceChange.change``. Kinds that are not here are never listed: a protected record that was added
#: and an unused record that is missing only set ``protected_records_changed``; the other two give
#: ``NEW_DRAFT_REQUIRED``.
SOURCE_CHANGE: Mapping[ChangeKind, str] = MappingProxyType(
    {ChangeKind.ADDED: "added", ChangeKind.CHANGED: "updated", ChangeKind.REMOVED: "removed"}
)
