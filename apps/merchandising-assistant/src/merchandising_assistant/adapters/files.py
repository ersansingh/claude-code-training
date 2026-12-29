"""Local-disk stand-ins: a write-once raw folder and an append-only provenance file.

Implements: T-105, T-131, T-136, FR-LIN-01, SC-19, SC-20
"""

from __future__ import annotations

import builtins
import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from merchandising_assistant.domain.errors import IntegrityError
from merchandising_assistant.domain.models import ProvenanceRecord
from merchandising_assistant.domain.records import ObjectInfo


class LocalRawStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, key: str) -> Path:
        parts = key.split("/")
        if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
            raise IntegrityError("invalid raw object key")
        return self._root.joinpath(*parts)

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as handle:
                handle.write(data)
        except FileExistsError:
            raise IntegrityError(f"raw object already exists: {key}") from None

    def get(self, key: str, sha256: str | None = None) -> bytes:
        try:
            data = self._path(key).read_bytes()
        except OSError:
            raise IntegrityError(f"raw object not found: {key}") from None
        if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
            raise IntegrityError(f"raw object hash mismatch: {key}")
        return data

    def chunks(self, key: str) -> Iterator[bytes]:
        try:
            with self._path(key).open("rb") as handle:
                while piece := handle.read(1024 * 1024):
                    yield piece
        except OSError:
            raise IntegrityError(f"raw object not found: {key}") from None

    def list(self, prefix: str) -> list[str]:
        if not self._root.is_dir():
            return []
        keys = (p.relative_to(self._root).as_posix() for p in self._root.rglob("*") if p.is_file())
        return sorted(k for k in keys if k.startswith(prefix))

    def stat(self, prefix: str) -> builtins.list[ObjectInfo]:
        found = []
        for key in self.list(prefix):
            status = self._path(key).stat()
            modified = datetime.fromtimestamp(status.st_mtime, UTC)
            found.append(ObjectInfo(key, status.st_size, f"{status.st_mtime_ns}-{status.st_size}", modified))
        return found

    # RawLinker and RawPurger. Earlier versions live beside the store, never inside it.
    def link(self, key: str, expires_seconds: int) -> str:
        digest = hashlib.sha256(self.get(key)).hexdigest()
        return f"https://raw.stub.invalid/{digest}?expires={expires_seconds}"

    def _older(self, key: str) -> Path:
        self._path(key)  # validates the key
        return self._root.parent / f"{self._root.name}-versions" / hashlib.sha256(key.encode()).hexdigest()

    def replace(self, key: str, data: bytes) -> None:
        folder = self._older(key)
        folder.mkdir(parents=True, exist_ok=True)
        kept = [int(p.name) for p in folder.iterdir()]
        (folder / str(max(kept, default=-1) + 1)).write_bytes(self.get(key))
        temporary = folder.parent / f"{folder.name}.tmp"
        temporary.write_bytes(data)
        os.replace(temporary, self._path(key))

    def versions(self, key: str) -> builtins.list[str]:
        if not self._path(key).is_file():
            return []
        folder = self._older(key)
        kept = sorted((int(p.name) for p in folder.iterdir()), reverse=True) if folder.is_dir() else []
        return ["current", *(str(n) for n in kept)]

    def read_version(self, key: str, version: str) -> bytes:
        return self.get(key) if version == "current" else (self._older(key) / str(int(version))).read_bytes()

    def delete_version(self, key: str, version: str) -> None:
        if version == "current":
            raise IntegrityError("the current version cannot be deleted")
        (self._older(key) / str(int(version))).unlink()


class FileProvenanceStore:
    """One JSON line per answer, flushed to disk before the answer is shown."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def insert_answer(self, record: ProvenanceRecord) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(asdict(record), default=str, sort_keys=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
