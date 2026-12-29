"""Delete a person's data from raw files (ADR-14). Deletion overrides raw retention.

An operator records the request, a second person approves it, and the run rewrites each raw
object without the person's values, keeps every row number, removes all earlier versions,
verifies that none still holds the person, and records the old and new hashes.

Implements: T-136, NFR-09, NFR-10, SC-20, SC-37, ADR-14
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import secrets
from dataclasses import dataclass, replace
from typing import Any

from common_logging import log_event
from merchandising_assistant.domain.errors import DomainError, IntegrityError, NotFoundError, StateConflictError
from merchandising_assistant.ingestion.cdc_reader import read_change_file, write_change_file
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.supplier import read_csv, supplier_of
from merchandising_assistant.ports import Clock, DeletionRequest, DeletionStore, RawPurger
from merchandising_assistant.privacy.subject_index import subject_hash

_log = logging.getLogger(__name__)


class DeletionIncompleteError(DomainError):
    code = "DELETION_INCOMPLETE"


@dataclass(frozen=True)
class DeletionResult:
    objects: int
    rows: int
    versions_removed: int


class DeletionService:
    def __init__(
        self,
        store: DeletionStore,
        raw: RawPurger,
        contracts: tuple[Contract, ...],
        clock: Clock,
        subject_key: bytes,
        max_file_bytes: int,
        max_file_rows: int,
    ) -> None:
        self._store, self._raw, self._contracts, self._clock = store, raw, contracts, clock
        self._key, self._max_bytes, self._max_rows = subject_key, max_file_bytes, max_file_rows

    def request(self, identifier: str, requested_by: str) -> str:
        """Only the keyed hash of the identifier is stored."""
        # "cleared" is what the runbook leaves in the request secret between requests.
        if identifier.strip().casefold() in ("", "cleared") or not requested_by.strip():
            raise ValueError("an identifier and a requester are required")
        request = DeletionRequest(
            f"del_{secrets.token_hex(8)}", subject_hash(identifier, self._key), requested_by, self._clock.now()
        )
        self._store.save_deletion(request)
        return request.request_id

    def _get(self, request_id: str) -> DeletionRequest:
        request = self._store.deletion(request_id)
        if request is None:
            raise NotFoundError("no such deletion request")
        return request

    def approve(self, request_id: str, approver: str) -> None:
        request = self._get(request_id)
        if not approver.strip() or approver.strip().casefold() == request.requested_by.strip().casefold():
            raise StateConflictError("a second person must approve")
        self._store.save_deletion(replace(request, approved_by=approver))

    def _personal_columns(self, key: str) -> tuple[Contract, tuple[str, ...]]:
        supplier = supplier_of(key)
        for contract in self._contracts:
            if supplier is not None and contract.supplier_id == supplier:
                return contract, contract.personal_data
            if supplier is None and not contract.supplier_id and key.startswith(contract.raw_prefix):
                return contract, contract.personal_data
        raise IntegrityError(f"no contract covers {key}")

    def _rows(self, key: str, data: bytes, dataset: str) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
        if supplier_of(key) is not None:
            # A file rejected for its size is indexed too, and a deletion must still rewrite it.
            limits = (max(self._max_bytes, len(data)), max(self._max_rows, len(data)))
            header, rows = read_csv(data, dataset, *limits)
            return header, list(rows)
        batch = read_change_file(key, data, dataset)
        return batch.columns, [dict(r) for r in batch.rows]

    def _holds(self, row: dict[str, Any], columns: tuple[str, ...], wanted: str) -> bool:
        return any(row.get(c) and subject_hash(str(row[c]), self._key) == wanted for c in columns)

    def _rewrite(self, key: str, data: bytes, wanted: str) -> tuple[bytes, int]:
        contract, columns = self._personal_columns(key)
        header, rows = self._rows(key, data, contract.dataset)
        found = 0
        for row in rows:
            if self._holds(row, columns, wanted):
                found += 1
                row.update({c: "" for c in columns if c in row})
        if not found:
            return data, 0
        if supplier_of(key) is None:
            suffix = key[key.rindex(".") :]
            return write_change_file(suffix, rows), found
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(header), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return out.getvalue().encode("utf-8"), found

    def _clean(self, key: str, data: bytes, wanted: str) -> bool:
        contract, columns = self._personal_columns(key)
        _, rows = self._rows(key, data, contract.dataset)
        return not any(self._holds(row, columns, wanted) for row in rows)

    def run(self, request_id: str) -> DeletionResult:
        """Safe to run again after a failure: a clean object is left as it is."""
        request = self._get(request_id)
        if request.approved_by is None:
            raise StateConflictError("the request is not approved")
        objects = rows = removed = 0
        for sha256 in self._store.subject_objects(request.subject_hash):
            location = self._store.raw_location(sha256)
            if location is None:
                raise DeletionIncompleteError("an indexed object is not registered")
            key, current = location
            data = self._raw.get(key, current)
            rewritten, found = self._rewrite(key, data, request.subject_hash)
            if found:
                new = hashlib.sha256(rewritten).hexdigest()
                # Recorded first: a crash after the write still leaves a readable hash chain.
                self._store.record_rewrite(key, current, new, request_id, self._clock.now())
                self._raw.replace(key, rewritten)
                objects, rows = objects + 1, rows + found
            for version in self._raw.versions(key)[1:]:
                self._raw.delete_version(key, version)
                removed += 1
            for version in self._raw.versions(key):
                if not self._clean(key, self._raw.read_version(key, version), request.subject_hash):
                    raise DeletionIncompleteError("a version still holds the person's data")
        log_event(_log, "deletion_completed", kind="deletion", count=rows)
        return DeletionResult(objects, rows, removed)
