"""The real clock and random identifiers.

Implements: T-209, SC-05, SC-17
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

from discharge_summary_service.domain.models import RANDOM_VALUE_BYTES, FilingKey, HoldId, JobId


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class RandomIds:
    def job_id(self) -> JobId:
        return JobId(f"job_{secrets.token_hex(16)}")

    def filing_key(self) -> FilingKey:
        return FilingKey(f"fil_{secrets.token_hex(16)}")

    def hold_id(self) -> HoldId:
        return HoldId(f"hold_{secrets.token_hex(16)}")

    def event_id(self) -> str:
        return f"evt_{secrets.token_hex(16)}"

    def random_value(self) -> bytes:
        return secrets.token_bytes(RANDOM_VALUE_BYTES)
