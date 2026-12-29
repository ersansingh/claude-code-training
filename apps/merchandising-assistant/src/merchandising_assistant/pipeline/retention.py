"""Delete records past their retention, under the only role that may delete audit rows.

Raw objects expire through the bucket's lifecycle rules, which are infrastructure.

Implements: T-136, NFR-09, NFR-10, SC-23, SC-33
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from common_logging import log_event
from merchandising_assistant.ports import Clock, MaintenanceStore

_log = logging.getLogger(__name__)
STAGED_DAYS = 30
QUARANTINE_DAYS = 90
SESSION_DAYS = 1
COUNTER_DAYS = 62  # the month-to-date counter must outlive its month


def months_before(now: datetime, months: int) -> datetime:
    total = now.year * 12 + now.month - 1 - months
    year, month = divmod(total, 12)
    # The 28th exists in every month, so a record is never deleted a few days early.
    return now.replace(year=year, month=month + 1, day=min(now.day, 28))


def run_retention(store: MaintenanceStore, clock: Clock, audit_months: int) -> dict[str, int]:
    now = clock.now()
    audit = months_before(now, audit_months)
    removed = store.purge(
        {
            "audit": audit,
            "deletion": audit,
            "staged": now - timedelta(days=STAGED_DAYS),
            "quarantine": now - timedelta(days=QUARANTINE_DAYS),
            "session": now - timedelta(days=SESSION_DAYS),
            "counter": now - timedelta(days=COUNTER_DAYS),
        }
    )
    for name, count in removed.items():
        log_event(_log, "retention_removed", kind=name, count=count)
    return removed
