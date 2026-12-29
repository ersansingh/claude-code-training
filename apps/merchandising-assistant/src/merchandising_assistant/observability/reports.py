"""Operational reports, the daily provenance digest and the monthly sampling check.

Reports hold IDs, names of datasets and counts; never a record value or question text.

Implements: T-137, NFR-15, NFR-09, SC-23, SC-31, SC-33, SC-38
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from common_logging import log_event
from merchandising_assistant.domain.errors import IntegrityError
from merchandising_assistant.domain.models import ProvenanceRecord
from merchandising_assistant.ports import Clock, CuratedReader, MaintenanceStore, RawStore
from merchandising_assistant.privacy.detectors import detect

_log = logging.getLogger(__name__)
SAMPLE_SIZE = 200


def build_report(store: MaintenanceStore, reader: CuratedReader, clock: Clock) -> dict[str, Any]:
    now = clock.now()
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    answers = store.answers_between(month, now + timedelta(seconds=1))
    outcomes: dict[str, int] = {}
    for record in answers:
        outcomes[record.outcome.value] = outcomes.get(record.outcome.value, 0) + 1
    return {
        "generated_at": now.isoformat(),
        "gate_failures_30_days": store.gate_failures(now - timedelta(days=30)),
        "quarantine_backlog": store.backlog(),
        "watermark_age_minutes": {
            name: int((now - entry.as_of).total_seconds() // 60)
            for name, entry in sorted(reader.pin_snapshot().datasets.items())
        },
        "month_to_date_cost_usd": str(sum((r.cost_usd for r in answers), Decimal(0))),
        "month_to_date_answers": outcomes,
        "evaluation_accuracy": None,  # the evaluation set is task T-146
        "activity_90_days": store.actors(now - timedelta(days=90)),
    }


def _record_hash(record: ProvenanceRecord) -> str:
    body = json.dumps(asdict(record), default=str, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def digest_key(day: date) -> str:
    return f"audit-digest/{day.isoformat()}.json"


def write_digest(store: MaintenanceStore, target: RawStore, clock: Clock, day: date) -> str:
    """Hash one day's records, chained to the previous day's digest, into a write-once store."""
    start = datetime.combine(day, time.min, clock.now().tzinfo)
    records = store.answers_between(start, start + timedelta(days=1))
    previous_key = digest_key(day - timedelta(days=1))
    previous = hashlib.sha256(target.get(previous_key)).hexdigest() if target.list(previous_key) else None
    hashes = {r.answer_id: _record_hash(r) for r in records}
    body = {"date": day.isoformat(), "count": len(hashes), "records": hashes, "previous_sha256": previous}
    data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    key = digest_key(day)
    if target.list(key):
        if target.get(key) != data:
            log_event(_log, "digest_mismatch", logging.ERROR, kind="digest", count=1)
            raise IntegrityError(f"the records of {day.isoformat()} no longer match their digest")
    else:
        target.put(key, data)
    log_event(_log, "digest_written", kind="digest", count=len(hashes))
    return key


def sample_for_personal_data(store: MaintenanceStore, clock: Clock) -> dict[str, Any]:
    """Run the detectors over recent curated text and audit text (SC-38)."""
    now = clock.now()
    records = store.answers_between(now - timedelta(days=31), now + timedelta(seconds=1))[-SAMPLE_SIZE:]
    flagged = [r.answer_id for r in records if detect(r.question_redacted) or detect(r.answer_text)]
    comments = [t for t in store.curated_texts(SAMPLE_SIZE) if detect(t)]
    result = {
        "generated_at": now.isoformat(),
        "answers_sampled": len(records),
        "answers_flagged": flagged,
        "curated_values_flagged": len(comments),
    }
    log_event(_log, "pii_sample", kind="sample", count=len(flagged) + len(comments))
    return result
