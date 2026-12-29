from datetime import UTC, datetime

import pytest

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.domain.errors import ContractError, DependencyUnavailableError, IntegrityError
from merchandising_assistant.domain.models import RawObject
from merchandising_assistant.ingestion.cdc_reader import (
    ChangeBatch,
    Watermark,
    read_change_file,
    watermark_of,
    write_change_file,
)
from merchandising_assistant.ingestion.registry import sha256_of
from merchandising_assistant.ingestion.validator import validate
from merchandising_assistant.privacy.masking import mask
from merchandising_assistant_standins.pos import change_rows, write_pos_files

MARK = Watermark(datetime(2026, 12, 27, 23, 30, tzinfo=UTC), 2000)
RAW = RawObject("raw/pos/sale_line/x.jsonl", "abc")


def _staged(harness, rows):
    batch = read_change_file("x.jsonl", write_change_file(".jsonl", rows), "sales")
    return validate(batch, harness.contracts["sales"], RAW, MARK)


@pytest.mark.covers("T-106", "FR-ING-01")
def test_the_same_seed_gives_byte_identical_files_with_operation_time_and_position(harness, tmp_path):
    first, second = LocalRawStore(tmp_path / "a"), LocalRawStore(tmp_path / "b")
    keys = write_pos_files(first, 7)
    assert write_pos_files(second, 7) == keys
    for key in keys:
        assert first.get(key) == second.get(key)
    rows = read_change_file(keys[0], first.get(keys[0]), "sales").rows
    assert {"Op", "commit_time", "source_position"} <= set(rows[0])
    assert {r["Op"] for r in change_rows(7)["sale_line"]} == {"I", "U", "D"}


@pytest.mark.covers("T-106", "FR-ING-01")
def test_parquet_layout_round_trip(harness):
    pytest.importorskip("pyarrow", reason="BLOCKED: pyarrow is not installed, so Parquet is unproven")
    rows = change_rows(1)["sale_line"][:2]
    assert list(read_change_file("x.parquet", write_change_file(".parquet", rows), "sales").rows) == rows


@pytest.mark.covers("T-106")
def test_parquet_without_pyarrow_fails_with_a_named_dependency(harness, monkeypatch):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr("merchandising_assistant.ingestion.cdc_reader.importlib.import_module", missing)
    with pytest.raises(DependencyUnavailableError, match="pyarrow"):
        write_change_file(".parquet", [])


@pytest.mark.covers("T-107", "FR-PRIV-01", "SC-09")
def test_a_column_outside_the_contract_never_reaches_staged_rows(harness):
    staged = _staged(harness, change_rows(1)["sale_line"])
    contracted = set(harness.contracts["sales"].columns)
    assert all(set(row.values) <= contracted for row in staged.rows)
    assert "example.com" not in repr(staged.rows)
    assert staged.warnings == ("extra columns ignored: 3",)


@pytest.mark.covers("T-107", "FR-ING-02")
def test_a_renamed_column_fails_the_contract(harness):
    rows = [dict(r) for r in change_rows(1)["sale_line"]]
    for row in rows:
        row["qty"] = row.pop("quantity")
    with pytest.raises(ContractError) as failure:
        _staged(harness, rows)
    assert (failure.value.check, failure.value.columns) == ("schema", ("quantity",))


@pytest.mark.covers("T-114", "FR-DQ-02")
@pytest.mark.parametrize(
    ("column", "value", "check"),
    [
        ("quantity", "many", "types"),
        ("quantity", "NaN", "types"),
        ("net_amount", 1.5, "types"),
        ("event_date", "01/02/2026", "types"),
        ("line_no", "x", "types"),
        ("Op", "X", "envelope"),
        ("commit_time", "2026-12-27T00:00:00", "envelope"),
        ("source_position", "abc", "envelope"),
    ],
)
def test_a_wrong_type_or_envelope_fails_the_file_without_naming_the_value(harness, column, value, check):
    rows = [dict(r) for r in change_rows(1)["sale_line"]]
    rows[2][column] = value
    with pytest.raises(ContractError) as failure:
        _staged(harness, rows)
    assert failure.value.check == check
    assert str(value) not in str(failure.value) or len(str(value)) < 2


@pytest.mark.covers("T-115", "FR-DQ-03")
@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("quantity", "-1", "NEGATIVE_QUANTITY"),
        ("store_id", None, "MISSING_STORE_ID"),
        ("store_id", "a@b.com", "INVALID_STORE_ID"),
        ("net_amount", "9" * 20, "OUT_OF_RANGE_NET_AMOUNT"),
    ],
)
def test_a_bad_value_rejects_only_its_record_and_never_keeps_the_value(harness, column, value, reason):
    rows = [dict(r) for r in change_rows(1)["sale_line"]]
    rows[2][column] = value
    batch = _staged(harness, rows)
    assert [r.reason_code for r in batch.rejected] == [reason]
    assert len(batch.rows) == len(rows) - 1
    assert column not in batch.rejected[0].values


@pytest.mark.covers("T-107", "FR-ING-03", "FR-DQ-01")
def test_duplicate_business_key_at_one_position_and_bad_files_are_refused(harness):
    rows = change_rows(1)["sale_line"]
    with pytest.raises(ContractError, match="duplicate business key"):
        _staged(harness, [*rows, rows[0]])
    with pytest.raises(ContractError, match="empty file"):
        _staged(harness, [])
    for key, data in (("x.jsonl", b"not json"), ("x.jsonl", b"[1]"), ("x.csv", b""), ("x.jsonl", b'{"a":1}\n{}')):
        with pytest.raises(ContractError):
            read_change_file(key, data, "sales")
    with pytest.raises(ContractError, match="file type"):
        read_change_file("x.jsonl", b"{}", "sales", allow_jsonl=False)
    for bad in ((), ({"commit_time": "2026-01-01T00:00:00", "source_position": 1},)):
        with pytest.raises(ContractError):  # no commit time with a zone, so no watermark
            watermark_of(ChangeBatch(("commit_time",), bad), "sales")


@pytest.mark.covers("T-107", "T-105", "SC-19")
def test_raw_is_write_once_and_hash_checked(harness, tmp_path):
    for store in (LocalRawStore(tmp_path), harness.raw):
        store.put("raw/a", b"one")
        with pytest.raises(IntegrityError):
            store.put("raw/a", b"two")
        assert store.get("raw/a", sha256_of(b"one")) == b"one"
        with pytest.raises(IntegrityError, match="mismatch"):
            store.get("raw/a", sha256_of(b"two"))
        with pytest.raises(IntegrityError, match="not found"):
            store.get("raw/b")
        assert store.list("raw/") == ["raw/a"]
    with pytest.raises(IntegrityError):
        LocalRawStore(tmp_path).put("../escape", b"")
    assert LocalRawStore(tmp_path / "none").list("raw/") == []


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.put_args = []

    def put_object(self, **kwargs):
        self.put_args.append(kwargs)
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def get_object(self, **kwargs):
        data = self.objects[kwargs["Key"]]
        return {"Body": type("Body", (), {"read": lambda _self: data})()}

    def list_objects_v2(self, **kwargs):
        keys = sorted(k for k in self.objects if k.startswith(kwargs["Prefix"]))
        start = int(kwargs.get("ContinuationToken", 0))
        more = start + 1 < len(keys)
        return {
            "Contents": [{"Key": k} for k in keys[start : start + 1]],
            "IsTruncated": more,
            "NextContinuationToken": str(start + 1),
        }


@pytest.mark.covers("T-105", "SC-19")
def test_s3_adapter_puts_conditionally_pages_and_checks_the_hash(harness):
    client = FakeS3()
    store = S3RawStore(client, "bucket")
    store.put("raw/a", b"1")
    store.put("raw/b", b"2")
    assert client.put_args[0]["IfNoneMatch"] == "*"
    assert store.list("raw/") == ["raw/a", "raw/b"]
    with pytest.raises(IntegrityError):
        store.get("raw/a", sha256_of(b"2"))


@pytest.mark.covers("T-109", "FR-PRIV-01", "BR-05")
def test_emails_and_long_numbers_are_masked_but_dates_and_ids_are_not(harness):
    text = "sales for jo@example.com, +1 (212) 555-0100 and 4111 1111 1111 1111 from 2026-12-01 2026-12-31 store S001"
    assert mask(text) == "sales for [email], [phone] and [card] from 2026-12-01 2026-12-31 store S001"
