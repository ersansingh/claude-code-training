"""Lateness: arrival date in the store's local time minus the event date (FR-ING-04, 05).

Implements: T-114, FR-ING-04, FR-ING-05, BR-03
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def store_zone(name: str, fallback_offset_hours: int) -> tzinfo:
    """Windows has no zone database without the ``tzdata`` package, so fall back to a fixed offset."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone(timedelta(hours=fallback_offset_hours))


def lateness_days(event_date: date, arrived_at: datetime, zone: tzinfo) -> int:
    return (arrived_at.astimezone(zone).date() - event_date).days
