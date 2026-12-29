"""Domain errors as the RFC 9457 problems the API specification names.

Details are fixed text per code, so no record value, question or secret can leak.

Implements: T-129, FR-PRIV-02, SC-30
"""

from __future__ import annotations

from common_api import ProblemError
from merchandising_assistant.domain.errors import DomainError, RateLimitedError

_PROBLEMS: dict[str, tuple[int, str, str]] = {
    "UNAUTHENTICATED": (401, "Not signed in", "Sign in first."),
    "ACCESS_DENIED": (403, "Access denied", "Your role does not allow this."),
    "CSRF_INVALID": (403, "CSRF check failed", "Send the X-CSRF-Token of your session."),
    "SIGN_IN_INVALID": (400, "Sign-in failed", "Start the sign-in again."),
    "IDENTITY_PROVIDER_ERROR": (502, "Identity provider error", "Sign-in is not available right now."),
    "NOT_FOUND": (404, "Not found", "No such resource."),
    "FEEDBACK_DISABLED": (404, "Feedback is switched off", "Feedback cannot be recorded."),
    "STATE_CONFLICT": (409, "State conflict", "The record is not in a state that allows this."),
    "INVALID_CORRECTION": (422, "Invalid request", "The corrected values do not satisfy the contract."),
    "RATE_LIMITED": (429, "Too many requests", "Wait before trying again."),
    "DAILY_LIMIT_REACHED": (429, "Daily limit reached", "Try again tomorrow."),
    "MODEL_ERROR": (502, "Model error", "The question could not be answered."),
    "MODEL_REFUSED": (502, "Model refused", "The question could not be answered."),
    "ANSWER_REJECTED": (502, "Answer rejected", "The answer failed its checks and is not shown."),
    "MODEL_BUSY": (503, "Model busy", "Try again shortly."),
    "PROVENANCE_UNAVAILABLE": (503, "Provenance unavailable", "No answer is shown without its record."),
    "ASSISTANT_DISABLED": (503, "Assistant disabled", "The assistant is switched off."),
    "DEPENDENCY_UNAVAILABLE": (503, "Service unavailable", "A dependency is unavailable."),
    "DATASET_BUSY": (503, "Service unavailable", "The data is being updated."),
    "MODEL_TIMEOUT": (504, "Model timeout", "The question took too long."),
}
_RENAMED = {
    "INVALID_CORRECTION": "INVALID_REQUEST",
    "DEPENDENCY_UNAVAILABLE": "SERVICE_UNAVAILABLE",
    "DATASET_BUSY": "SERVICE_UNAVAILABLE",
}


def problem(exc: DomainError) -> ProblemError:
    status, title, detail = _PROBLEMS.get(exc.code, (500, "Internal Server Error", "An unexpected error occurred."))
    code = _RENAMED.get(exc.code, exc.code) if exc.code in _PROBLEMS else "INTERNAL_ERROR"
    headers = {}
    if isinstance(exc, RateLimitedError):
        headers["Retry-After"] = str(exc.retry_after)
    elif status == 503:
        headers["Retry-After"] = "30"
    errors = [{"field": "values", "message": str(exc)}] if exc.code == "INVALID_CORRECTION" else None
    return ProblemError(status, title, code, detail, errors=errors, headers=headers)


def invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        422,
        "Invalid request",
        "INVALID_REQUEST",
        "The request is malformed.",
        errors=[{"field": field, "message": message}],
    )
