"""Rate and daily limits counted in the database, so every replica sees the same numbers.

Implements: T-129, T-131, SC-05, NFR-15
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta
from decimal import Decimal

from common_logging import log_event
from merchandising_assistant.api.services import WebServices
from merchandising_assistant.domain.errors import DailyLimitError, RateLimitedError

_log = logging.getLogger(__name__)
TOTAL = "*"
_MICRO = 1_000_000


def _day(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _to_tomorrow(now: datetime) -> int:
    return int((_day(now) + timedelta(days=1) - now).total_seconds()) + 1


class Limits:
    def __init__(self, services: WebServices) -> None:
        self._s = services

    def question(self, subject: str) -> None:
        settings, store, now = self._s.settings, self._s.store, self._s.clock.now()
        if store.used(TOTAL, "cost_microusd", _day(now)) >= int(settings.daily_cost_cap_usd * _MICRO):
            raise DailyLimitError(_to_tomorrow(now))
        minute, wait = now.replace(second=0, microsecond=0), 60 - now.second
        for who, limit in ((subject, settings.rate_per_min_user), (TOTAL, settings.rate_per_min_total)):
            if not store.consume(who, "question_minute", minute, 1, limit):
                raise RateLimitedError(wait)
        if not store.consume(subject, "question_day", _day(now), 1, settings.daily_questions_user):
            raise DailyLimitError(_to_tomorrow(now))

    def sign_in(self, address: str) -> None:
        """Unauthenticated, and each call stores a login state: limit per address and in total."""
        settings, now = self._s.settings, self._s.clock.now()
        minute, wait = now.replace(second=0, microsecond=0), 60 - now.second
        limits = [(TOTAL, settings.login_rate_per_min_total)]
        if address:  # hashed, so no address is stored
            who = "ip:" + hashlib.sha256(address.encode()).hexdigest()[:32]
            limits.insert(0, (who, settings.login_rate_per_min_client))
        for who, limit in limits:
            if not self._s.store.consume(who, "login_minute", minute, 1, limit):
                raise RateLimitedError(wait)

    def daily(self, subject: str, kind: str, per_user: int, total: int) -> None:
        """Trace and supplier-file requests; the broker checks them again."""
        now = self._s.clock.now()
        for who, limit in ((subject, per_user), (TOTAL, total)):
            if not self._s.store.consume(who, kind, _day(now), 1, limit):
                raise DailyLimitError(_to_tomorrow(now))

    def spend(self, cost: Decimal) -> None:
        """Count what a question cost and emit the month-to-date spend (NFR-15)."""
        now = self._s.clock.now()
        micro = int(cost * _MICRO)
        month = _day(now).replace(day=1)
        self._s.store.consume(TOTAL, "cost_microusd", _day(now), micro, None)
        self._s.store.consume(TOTAL, "cost_month", month, micro, None)
        total = Decimal(self._s.store.used(TOTAL, "cost_month", month)) / _MICRO
        log_event(_log, "month_to_date_cost_usd", cost_usd=str(total))
