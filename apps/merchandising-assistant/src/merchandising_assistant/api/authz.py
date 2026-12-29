"""Deny-by-default role check with a denial log and an alert on repeated denials.

Implements: T-129, T-137, FR-PRIV-02, SC-03, SC-31
"""

from __future__ import annotations

import logging
from datetime import datetime

from common_logging import log_event
from merchandising_assistant.api.services import WebServices
from merchandising_assistant.domain.errors import AccessError
from merchandising_assistant.domain.records import Alert, Denial, Session

_log = logging.getLogger(__name__)
ALERT_AFTER = 10
_WINDOW_MINUTES = 5


def _window(now: datetime) -> datetime:
    return now.replace(minute=now.minute - now.minute % _WINDOW_MINUTES, second=0, microsecond=0)


def record_denial(services: WebServices, subject: str, operation: str) -> None:
    now = services.clock.now()
    services.store.record_denial(Denial(subject, operation, now))
    log_event(_log, "access_denied", logging.WARNING, operation=operation, count=1)
    window = _window(now)
    services.store.consume(subject, "denial", window, 1, None)
    # Exactly once per window: on the first denial past the threshold.
    if services.store.used(subject, "denial", window) == ALERT_AFTER + 1:
        services.alerts.send(Alert("access_denials", "api", "repeated_denial", ALERT_AFTER + 1, now))


def require(services: WebServices, session: Session, roles: frozenset[str], operation: str) -> None:
    if not roles & set(session.roles):
        record_denial(services, session.subject, operation)
        raise AccessError("the role does not allow this operation")


def require_owner(services: WebServices, session: Session, owner: str, operation: str) -> None:
    if owner != session.subject:
        record_denial(services, session.subject, operation)
        raise AccessError("this belongs to another user")
