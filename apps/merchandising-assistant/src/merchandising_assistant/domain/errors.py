"""Domain errors. Messages carry dataset, check, column names and counts, never record values.

Implements: T-105, SC-30
"""

from __future__ import annotations


class DomainError(Exception):
    """Base class; ``code`` is the machine-readable reason."""

    code = "DOMAIN_ERROR"


class ConfigError(DomainError):
    code = "CONFIG_INVALID"


class DependencyUnavailableError(DomainError):
    code = "DEPENDENCY_UNAVAILABLE"


class IntegrityError(DomainError):
    """A raw object is missing, was overwritten or does not match its registered hash."""

    code = "RAW_INTEGRITY"


class ObjectChangedError(IntegrityError):
    """A conditional write was refused: the object changed after it was read."""

    code = "RAW_CHANGED"


class ContractError(DomainError):
    """A file breaks its contract, so nothing from it may be published."""

    code = "CONTRACT_VIOLATION"

    def __init__(self, dataset: str, check: str, count: int = 1, columns: tuple[str, ...] = ()) -> None:
        detail = f" columns={','.join(columns)}" if columns else ""
        super().__init__(f"{dataset}: {check} failed, count={count}{detail}")
        self.dataset, self.check, self.count, self.columns = dataset, check, count, columns


class LineageMissingError(DomainError):
    code = "LINEAGE_MISSING"


class DatasetBusyError(DomainError):
    """Another writer holds the dataset lock."""

    code = "DATASET_BUSY"


class UnsupportedFigureError(DomainError):
    """The model's text holds a number or reference that no result supports."""

    code = "ANSWER_REJECTED"


class ModelError(DomainError):
    code = "MODEL_ERROR"


class ModelRefusedError(ModelError):
    code = "MODEL_REFUSED"


class ModelBusyError(ModelError):
    code = "MODEL_BUSY"


class ModelTimeoutError(ModelError):
    code = "MODEL_TIMEOUT"


class ProvenanceError(DomainError):
    """The provenance record could not be committed, so no answer may be shown (BR-07)."""

    code = "PROVENANCE_UNAVAILABLE"


class GateBlockedError(DomainError):
    """A blocking check failed, so the publication transaction is abandoned."""

    code = "GATE_BLOCKED"

    def __init__(self, dataset: str, check: str, count: int, results: tuple[object, ...]) -> None:
        super().__init__(f"{dataset}: {check} failed, count={count}")
        self.dataset, self.check, self.count, self.results = dataset, check, count, results


class NotFoundError(DomainError):
    code = "NOT_FOUND"


class StateConflictError(DomainError):
    code = "STATE_CONFLICT"


class InvalidCorrectionError(DomainError):
    code = "INVALID_CORRECTION"


class AccessError(DomainError):
    """A request that may not be served; the API maps ``code`` to a status."""

    code = "ACCESS_DENIED"


class UnauthenticatedError(AccessError):
    code = "UNAUTHENTICATED"


class CsrfError(AccessError):
    code = "CSRF_INVALID"


class SignInError(DomainError):
    code = "SIGN_IN_INVALID"


class IdentityProviderError(DomainError):
    code = "IDENTITY_PROVIDER_ERROR"


class RateLimitedError(DomainError):
    code = "RATE_LIMITED"

    def __init__(self, retry_after: int) -> None:
        super().__init__("a request limit was reached")
        self.retry_after = retry_after


class DailyLimitError(RateLimitedError):
    code = "DAILY_LIMIT_REACHED"


class AssistantDisabledError(DomainError):
    code = "ASSISTANT_DISABLED"


class FeedbackDisabledError(DomainError):
    code = "FEEDBACK_DISABLED"
