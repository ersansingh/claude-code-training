"""Supplier CSV files: the supplier comes from the path, never from the file (SC-06).

A supplier file is accepted or rejected as a whole, and the raw bytes stay as received.

Implements: T-118, FR-DQ-05, FR-ING-02, SC-06, SC-07, SC-08
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from merchandising_assistant.domain.errors import ContractError
from merchandising_assistant.domain.models import RawObject, StagedBatch
from merchandising_assistant.ingestion.cdc_reader import (
    COMMIT_TIME,
    OPERATION,
    POSITION,
    ChangeBatch,
    Watermark,
)
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.validator import validate
from merchandising_assistant.privacy.subject_index import subject_hashes

_KEY = re.compile(r"raw/supplier/([A-Za-z0-9_\-]{1,32})/ingest_date=\d{4}-\d{2}-\d{2}/[A-Za-z0-9_.\-]{1,100}\.csv")


def supplier_of(key: str) -> str | None:
    """The supplier ID in a well-formed supplier key, else None."""
    match = _KEY.fullmatch(key)
    return match[1] if match else None


def check_size(dataset: str, size: int, max_bytes: int) -> None:
    if size > max_bytes:
        raise ContractError(dataset, "file size")


def read_csv(data: bytes, dataset: str, max_bytes: int, max_rows: int) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    check_size(dataset, len(data), max_bytes)
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        header = tuple(next(reader, ()))
        if not header or len(set(header)) != len(header):
            raise ContractError(dataset, "header")
        rows: list[dict[str, str]] = []
        for record in reader:
            if len(record) != len(header):
                raise ContractError(dataset, "ragged rows")
            if len(rows) >= max_rows:
                raise ContractError(dataset, "row limit")
            rows.append(dict(zip(header, record, strict=True)))
    except (UnicodeDecodeError, csv.Error):
        raise ContractError(dataset, "file format") from None
    return header, rows


_MAX_LINE = 1024 * 1024


class _Hashing(io.RawIOBase):
    """A readable stream over chunks that hashes every byte it hands out."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self._chunks, self._pending = chunks, b""
        self.digest = hashlib.sha256()

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while not self._pending:
            piece = next(self._chunks, None)
            if piece is None:
                return 0
            self.digest.update(piece)
            self._pending = piece
        count = min(len(buffer), len(self._pending))
        buffer[:count], self._pending = self._pending[:count], self._pending[count:]
        return count


def _lines(text: io.TextIOWrapper) -> Iterator[str]:
    while line := text.readline(_MAX_LINE):
        if len(line) >= _MAX_LINE:
            raise csv.Error("line too long")
        yield line


def scan_personal_data(chunks: Iterator[bytes], columns: tuple[str, ...], key: bytes) -> tuple[str, set[str]]:
    """The content hash of a file too large to load, and the keyed hashes of the people in it.

    As for a file that is loaded, a file that is not well-formed CSV names nobody.
    """
    source = _Hashing(chunks)
    text = io.TextIOWrapper(io.BufferedReader(source), encoding="utf-8-sig", newline="")
    found: set[str] = set()
    try:
        reader = csv.reader(_lines(text), strict=True)
        header = tuple(next(reader, ()))
        if not header or len(set(header)) != len(header):
            raise csv.Error("header")
        for record in reader:
            if len(record) != len(header):
                raise csv.Error("ragged rows")
            found |= subject_hashes((dict(zip(header, record, strict=True)),), columns, key)
    except (UnicodeDecodeError, csv.Error):
        found = set()
    buffer = bytearray(_MAX_LINE)
    while source.readinto(buffer):  # the rest still counts towards the content hash
        pass
    return source.digest.hexdigest(), found


def parse_supplier_file(
    data: bytes, contract: Contract, raw: RawObject, position: int, received: datetime, max_bytes: int, max_rows: int
) -> StagedBatch:
    """Every row becomes an update at the file's arrival order, so an older file never wins."""
    dataset = contract.dataset
    header, rows = read_csv(data, dataset, max_bytes, max_rows)
    missing = tuple(c for c in contract.columns if c != "supplier_id" and c not in header)
    if missing:
        raise ContractError(dataset, "schema", len(missing), missing)
    envelope = {OPERATION: "U", POSITION: position, COMMIT_TIME: received.isoformat()}
    changes = ChangeBatch(
        tuple(dict.fromkeys((*header, "supplier_id", *envelope))),
        tuple({**row, "supplier_id": contract.supplier_id, **envelope} for row in rows),
    )
    batch = validate(changes, contract, raw, Watermark(received, position))
    if batch.rejected:
        raise ContractError(dataset, "validity", len(batch.rejected), (batch.rejected[0].reason_code,))
    return batch
