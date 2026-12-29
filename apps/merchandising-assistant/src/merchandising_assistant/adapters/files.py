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

from merchandising_assistant.domain.errors import IntegrityError, ObjectChangedError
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
        return [info for key in self.list(prefix) if (info := self.head(key))]

    def head(self, key: str) -> ObjectInfo | None:
        path = self._path(key)
        if not path.is_file():
            return None
        status = path.stat()
        modified = datetime.fromtimestamp(status.st_mtime, UTC)
        return ObjectInfo(key, status.st_size, self._tag(status), modified)

    @staticmethod
    def _tag(status: os.stat_result) -> str:
        return f"{status.st_mtime_ns}-{status.st_size}"

    # RawLinker and RawPurger. Earlier versions live beside the store, never inside it. A version
    # keeps its number for good: the current one has the number it will be kept under.
    def link(self, key: str, expires_seconds: int) -> str:
        digest = hashlib.sha256(self.get(key)).hexdigest()
        return f"https://raw.stub.invalid/{digest}?expires={expires_seconds}"

    def _older(self, key: str) -> Path:
        self._path(key)  # validates the key
        return self._root.parent / f"{self._root.name}-versions" / hashlib.sha256(key.encode()).hexdigest()

    def _current_version(self, key: str) -> str:
        folder = self._older(key)
        used = [int(p.name.partition(".")[0]) for p in folder.iterdir()] if folder.is_dir() else []
        return str(max(used, default=-1) + 1)

    def replace(self, key: str, data: bytes, if_tag: str) -> str:
        """Takes the current file away first and puts the new one only where there is none, so a
        file written by someone else in between is never overwritten."""
        path, folder = self._path(key), self._older(key)
        folder.mkdir(parents=True, exist_ok=True)
        changed = ObjectChangedError("the raw object changed before it could be rewritten")
        temporary = folder.parent / f"{folder.name}.tmp"
        temporary.write_bytes(data)
        claimed = folder / self._current_version(key)
        try:
            try:
                os.rename(path, claimed)
            except FileNotFoundError:
                raise changed from None
            if self._tag(claimed.stat()) != if_tag:
                try:
                    os.link(claimed, path)
                    claimed.unlink()
                except FileExistsError:
                    pass  # something newer arrived; what was taken stays as an earlier version
                raise changed
            tag = self._tag(temporary.stat())
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise changed from None
            return tag
        finally:
            temporary.unlink(missing_ok=True)

    def history_keys(self, prefix: str) -> builtins.list[str]:
        """This store never removes an object, so every key with a version is listed."""
        return self.list(prefix)

    def versions(self, key: str) -> builtins.list[str]:
        if not self._path(key).is_file():
            return []
        folder = self._older(key)
        kept = (
            sorted((int(p.name) for p in folder.iterdir() if p.name.isdigit()), reverse=True) if folder.is_dir() else []
        )
        return [self._current_version(key), *(str(n) for n in kept)]

    def read_version(self, key: str, version: str) -> bytes:
        if version == self._current_version(key):
            return self.get(key)
        return (self._older(key) / str(int(version))).read_bytes()

    def delete_version(self, key: str, version: str) -> None:
        if version == self._current_version(key):
            raise IntegrityError("the current version cannot be deleted")
        (self._older(key) / str(int(version))).unlink()
        (self._older(key) / f"{int(version)}.deleted").touch()  # so the number is not used again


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
