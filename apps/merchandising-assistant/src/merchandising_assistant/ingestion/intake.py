"""Object-created events for supplier files (C-03). Foreign buckets and prefixes are ignored.

The handler only registers the object, which fixes its arrival order; the worker then processes it.

Implements: T-117, T-118, SC-06, SC-08
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import unquote_plus

from merchandising_assistant.ingestion.supplier import supplier_of


@dataclass(frozen=True)
class ObjectEvent:
    bucket: str
    key: str
    size: int


def parse_event(body: str) -> list[ObjectEvent]:
    """S3 event notification. Raises ValueError on a malformed body, so it ends in the DLQ."""
    try:
        records = json.loads(body)["Records"]
        return [
            ObjectEvent(
                str(r["s3"]["bucket"]["name"]),
                unquote_plus(str(r["s3"]["object"]["key"])),
                int(r["s3"]["object"]["size"]),
            )
            for r in records
        ]
    except (KeyError, TypeError, ValueError):
        raise ValueError("malformed object event") from None


def accepted(event: ObjectEvent, bucket: str | None) -> bool:
    return (bucket is None or event.bucket == bucket) and supplier_of(event.key) is not None
