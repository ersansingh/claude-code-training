import os

import pytest

from common_storage import InvalidKeyError, LocalObjectStore, ObjectStore, sha256_hex, validate_key

pytestmark = pytest.mark.covers("T-014", "FR-REV-04", "SC-06")


def test_write_read_list_round_trip(tmp_path):
    store = LocalObjectStore(tmp_path / "out")
    store.write_bytes("valid/a.json", b"{}")
    store.write_bytes("needs_review/b.json", b"[]")
    assert isinstance(store, ObjectStore)
    assert store.read_bytes("valid/a.json") == b"{}"
    assert store.exists("valid/a.json")
    assert not store.exists("valid/missing.json")
    assert store.list_keys() == ["needs_review/b.json", "valid/a.json"]
    assert store.list_keys("valid/") == ["valid/a.json"]


def test_overwrite_is_atomic_and_leaves_no_temp_files(tmp_path):
    store = LocalObjectStore(tmp_path)
    store.write_bytes("x.json", b"1")
    store.write_bytes("x.json", b"2")
    assert store.read_bytes("x.json") == b"2"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_failed_write_removes_temp_file_and_keeps_old_content(tmp_path, monkeypatch):
    store = LocalObjectStore(tmp_path)
    store.write_bytes("x.json", b"old")

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        store.write_bytes("x.json", b"new")
    assert store.read_bytes("x.json") == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


@pytest.mark.parametrize("key", ["", "../escape.json", "/abs.json", "a/../../b", "a//b", "a/./b", "sp ace.json"])
def test_unsafe_keys_are_rejected(tmp_path, key):
    with pytest.raises(InvalidKeyError):
        LocalObjectStore(tmp_path).write_bytes(key, b"x")
    with pytest.raises(InvalidKeyError):
        validate_key(key)


def test_sha256_hex():
    assert sha256_hex(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
