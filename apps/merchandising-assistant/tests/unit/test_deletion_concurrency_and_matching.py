"""Review findings D1, D2 and D5.

D1: nothing uploaded while a deletion runs is lost, purged or taken as loaded, and success is
never reported while such content holds the person.
D2: an interrupted rewrite leaves one hold after the rerun, and its holds cannot be discarded before.
D5: an identifier never erases another one that shares its digits; a doubtful match is named.
D1 and D2 run on the in-memory, local-folder and S3 raw stores (S3 against a fake client).

Implements: T-136, NFR-09, FR-DQ-02, FR-DQ-07, FR-ING-02, SC-20
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from datetime import timedelta
from io import BytesIO

import pytest

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.memory import MemoryRawStore, MemoryStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.config import Settings
from merchandising_assistant.domain.errors import DependencyUnavailableError, StateConflictError
from merchandising_assistant.pipeline.deletion import DeletionIncompleteError
from merchandising_assistant.privacy.subject_index import subject_hash
from merchandising_assistant.wiring import build

pytestmark = pytest.mark.covers("NFR-09", "FR-DQ-02", "FR-ING-02", "T-136", "SC-20")

PAT = "pat@person.example"
SAM = "sam@person.example"
DAY = "2026-12-27"


class Clock:
    def __init__(self, value):
        self.value = value

    def now(self):
        return self.value


class S3Error(Exception):
    """The shape of botocore's ClientError."""

    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class VersionedS3:
    """A versioned bucket with conditional writes, as far as the adapter uses it."""

    def __init__(self, clock):
        self._clock, self._count = clock, 0
        self.objects = {}  # key -> versions, oldest first
        self.times = {}  # key -> arrival time set by a test

    def _add(self, key, data):
        self._count += 1
        entry = {
            "VersionId": f"v{self._count}",
            "data": bytes(data),
            "ETag": f'"{hashlib.md5(data, usedforsecurity=False).hexdigest()}"',
            "LastModified": self._clock.now() + timedelta(seconds=self._count),
        }
        self.objects.setdefault(key, []).append(entry)
        return entry

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None):  # noqa: N803
        current = self.objects.get(Key)
        if IfNoneMatch and current:
            raise S3Error("PreconditionFailed")
        if IfMatch is not None:
            if not current:
                raise S3Error("NoSuchKey")
            if current[-1]["ETag"] != IfMatch:
                raise S3Error("PreconditionFailed")
        self.times.pop(Key, None)
        return {"ETag": self._add(Key, Body)["ETag"]}

    def list_objects_v2(self, Bucket, Prefix):  # noqa: N803
        return {
            "Contents": [
                {
                    "Key": k,
                    "Size": len(v[-1]["data"]),
                    "ETag": v[-1]["ETag"],
                    "LastModified": self.times.get(k, v[-1]["LastModified"]),
                }
                for k, v in sorted(self.objects.items())
                if v and k.startswith(Prefix)
            ]
        }

    def list_object_versions(self, Bucket, Prefix):  # noqa: N803
        return {
            "Versions": [
                {"Key": k, "VersionId": e["VersionId"], "IsLatest": e is v[-1]}
                for k, v in sorted(self.objects.items())
                if k.startswith(Prefix)
                for e in reversed(v)
            ]
        }

    def get_object(self, Bucket, Key, VersionId=None):  # noqa: N803
        versions = self.objects[Key]
        entry = versions[-1] if VersionId is None else next(e for e in versions if e["VersionId"] == VersionId)
        return {"Body": BytesIO(entry["data"])}

    def delete_object(self, Bucket, Key, VersionId):  # noqa: N803
        self.objects[Key] = [e for e in self.objects[Key] if e["VersionId"] != VersionId]


class World:
    def __init__(self, kind, tmp_path, start):
        self.kind, self.clock, self.store, self.minute = kind, Clock(start), MemoryStore(), 0
        if kind == "memory":
            self.raw = MemoryRawStore(self.clock.now)
        elif kind == "local":
            self.raw = LocalRawStore(tmp_path / "objects")
        else:
            self.client = VersionedS3(self.clock)
            self.raw = S3RawStore(self.client, "bucket")
        settings = Settings(subject_hmac_key="k" * 32, local_dir=tmp_path)
        self.app = build(settings, memory=self.store, raw=self.raw, clock=self.clock)
        self.worker, self.deletions = self.app.worker, self.app.deletions
        self.worker._sleep = lambda _: None

    def _arrived(self, key):
        self.minute += 1
        when = self.clock.value - timedelta(hours=2) + timedelta(minutes=self.minute)
        if self.kind == "memory":
            self.raw.modified[key] = when
        elif self.kind == "local":
            os.utime(self.raw._path(key), (when.timestamp(), when.timestamp()))
        else:
            self.client.times[key] = when

    def put(self, key, data):
        self.raw.put(key, data.encode())
        self._arrived(key)
        return key

    def upload(self, key, data):
        """A source writes over an existing key. Deliberately not through the deletion's own calls."""
        data = data.encode()
        if self.kind == "memory":
            self.raw._history.setdefault(key, []).append(self.raw._objects[key])
            self.raw._objects[key] = data
        elif self.kind == "local":
            folder = self.raw._older(key)
            folder.mkdir(parents=True, exist_ok=True)
            used = [int(p.name.partition(".")[0]) for p in folder.iterdir()]
            (folder / str(max(used, default=-1) + 1)).write_bytes(self.raw._path(key).read_bytes())
            self.raw._path(key).write_bytes(data)
        else:
            self.client._add(key, data)
        self._arrived(key)

    def run(self):
        return self.worker.run_once()

    def load_masters(self):
        from merchandising_assistant_standins.erp import write_erp_files

        write_erp_files(self.raw, 1)
        assert self.run().failures == {}

    def approved(self, identifier=PAT):
        request_id = self.deletions.request(identifier, "a")
        self.deletions.approve(request_id, "b")
        return request_id

    def delete(self, identifier=PAT):
        return self.deletions.run(self.approved(identifier))

    def everything(self, key):
        return [self.raw.read_version(key, v) for v in self.raw.versions(key)]

    def holders(self, text=PAT):
        return [k for k in self.raw.list("raw/") if any(text.encode() in data for data in self.everything(k))]

    def table(self, name):
        with self.store.ledger() as ledger:
            return {r.key: dict(r.values) for r in ledger.current_rows(f"curated.{name}")}

    def holds(self):
        with self.store.ledger() as ledger:
            return [x for x in ledger.blocked_loads() if x.status == "blocked"]

    def sha(self, key):
        return hashlib.sha256(self.raw.get(key)).hexdigest()


@pytest.fixture(params=["memory", "local", "s3"])
def world(request, tmp_path, harness):
    return World(request.param, tmp_path, harness.clock.value)


def sale(sale_id, position, email):
    return {
        "Op": "I",
        "commit_time": f"{DAY}T23:00:00+00:00",
        "source_position": position,
        "sale_id": sale_id,
        "line_no": 1,
        "store_id": "S001",
        "product_id": "P100",
        "quantity": "1",
        "net_amount": "10.00",
        "event_date": DAY,
        "customer_email": email,
    }


def jsonl(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def sales_key(name):
    return f"raw/pos/sale_line/2026/12/27/{name}.jsonl"


# --- D1: uploads during a run ----------------------------------------------------------------

FIRST, SECOND = sales_key("01"), sales_key("02")


def once(monkeypatch, target, name, then, when=lambda *a: True, before=False):
    """Do ``then`` around the first call of ``target.name`` that ``when`` accepts."""
    real, done = getattr(target, name), []

    def wrapper(*args, **kwargs):
        fire = not done and when(*args)
        if fire:
            done.append(True)
            if before:
                then()
        result = real(*args, **kwargs)
        if fire and not before:
            then()
        return result

    monkeypatch.setattr(target, name, wrapper)
    return done


TIMINGS = {
    "before-read": lambda w, m, go: once(m, w.raw, "history_keys", go),
    "between-read-and-write": lambda w, m, go: once(m, w.raw, "read_version", go, lambda k, v: k == FIRST),
    "between-write-and-state-update": lambda w, m, go: once(m, w.store, "complete_rewrite", go, before=True),
    "after-the-write": lambda w, m, go: once(m, w.raw, "delete_version", go),
    "after-the-key-is-done": lambda w, m, go: once(m, w.raw, "read_version", go, lambda k, v: k == SECOND),
}


@pytest.mark.parametrize("who", [PAT, SAM], ids=["holds-the-person", "does-not"])
@pytest.mark.parametrize("timing", TIMINGS)
def test_d1_an_upload_during_a_run_is_kept_searched_and_loaded(world, monkeypatch, timing, who):
    world.load_masters()
    world.put(FIRST, jsonl(sale("S-1", 1, PAT)))
    world.put(SECOND, jsonl(sale("S-9", 2, PAT)))
    assert world.run().failures == {}
    corrected = jsonl(sale("S-1", 1, PAT), sale("S-2", 3, who))
    fired = TIMINGS[timing](world, monkeypatch, lambda: world.upload(FIRST, corrected))

    world.delete()

    assert fired, "the upload never happened"
    assert world.holders() == []
    assert b"S-2" in world.raw.get(FIRST), "the upload was lost"
    if who == SAM:
        assert any(b"S-2" in data and b"S-1" in data for data in world.everything(FIRST))
    assert world.run().failures == {}
    assert ("S-2", "1") in world.table("sale_line"), "the upload was taken as already loaded"


def test_d1_an_upload_during_a_run_that_nothing_else_changes_is_left_byte_for_byte(world, monkeypatch):
    world.put(FIRST, jsonl(sale("S-1", 1, PAT)))
    clean = jsonl(sale("S-2", 2, SAM))
    once(monkeypatch, world.raw, "read_version", lambda: world.upload(FIRST, clean))
    world.delete()
    assert world.raw.get(FIRST) == clean.encode() and world.holders() == []


def test_d1_a_key_that_never_stops_changing_is_not_success(world, monkeypatch):
    world.put(FIRST, jsonl(sale("S-1", 1, PAT)))
    real, count = world.raw.read_version, []

    def read_then_upload(key, version):
        data = real(key, version)
        count.append(None)
        world.upload(key, jsonl(sale(f"S-{len(count) + 1}", 1, PAT)))
        return data

    monkeypatch.setattr(world.raw, "read_version", read_then_upload)
    with pytest.raises(DeletionIncompleteError) as error:
        world.delete()
    assert FIRST in str(error.value)
    latest = f"S-{len(count) + 1}".encode()
    assert latest in real(FIRST, world.raw.versions(FIRST)[0]), "the last upload was overwritten"


# --- D2: an interrupted rewrite --------------------------------------------------------------


def blocked_then_interrupted(world, monkeypatch):
    """A blocked file whose rewrite is written but never recorded as complete."""
    from merchandising_assistant.domain.errors import ContractError

    world.load_masters()
    world.put(FIRST, jsonl(sale("S-1", 1, PAT)))
    with monkeypatch.context() as patch:

        def refuse(*args, **kwargs):
            raise ContractError("sales", "refused")

        patch.setattr(world.worker._publisher, "publish", refuse)
        assert world.run().failures
    [load] = world.holds()

    def fail(*args):
        raise DependencyUnavailableError("database gone")

    with monkeypatch.context() as patch:
        patch.setattr(world.store, "complete_rewrite", fail)
        with pytest.raises(DeletionIncompleteError):
            world.delete()
    assert len(world.holds()) == 2 and world.holders() == []
    return load


def test_d2_the_rerun_completes_the_interrupted_rewrite(world, monkeypatch):
    load = blocked_then_interrupted(world, monkeypatch)
    world.delete()
    [left] = world.holds()
    assert (left.load_id, left.raw_object_id) == (load.load_id, world.sha(FIRST))
    assert world.run().failures == {"sales": "BLOCKED"} and world.table("sale_line") == {}
    world.app.review.replay(load.load_id, "steward")
    assert world.run().failures == {} and ("S-1", "1") in world.table("sale_line")


def test_d2_neither_hold_can_be_discarded_before_the_rerun(world, monkeypatch):
    blocked_then_interrupted(world, monkeypatch)
    for load in world.holds():
        with pytest.raises(StateConflictError, match="deletion"):
            world.app.discards.request(load.load_id, "duplicate", "steward")
    world.delete()
    [left] = world.holds()
    world.app.discards.request(left.load_id, "wrong extract", "steward")
    world.app.discards.approve(left.load_id, "engineer")


def test_d2_a_discard_requested_before_the_interruption_cannot_be_approved_until_the_rerun(world, monkeypatch):
    from merchandising_assistant.domain.errors import ContractError

    world.load_masters()
    world.put(FIRST, jsonl(sale("S-1", 1, PAT)))
    with monkeypatch.context() as patch:

        def refuse(*args, **kwargs):
            raise ContractError("sales", "refused")

        patch.setattr(world.worker._publisher, "publish", refuse)
        world.run()
    [load] = world.holds()
    world.app.discards.request(load.load_id, "wrong", "steward")

    def fail(*args):
        raise DependencyUnavailableError("database gone")

    with monkeypatch.context() as patch:
        patch.setattr(world.store, "complete_rewrite", fail)
        with pytest.raises(DeletionIncompleteError):
            world.delete()
    with pytest.raises(StateConflictError, match="deletion"):
        world.app.discards.approve(load.load_id, "engineer")


def test_d2_one_hold_is_left_when_the_file_was_uploaded_again_before_the_rerun(world, monkeypatch):
    blocked_then_interrupted(world, monkeypatch)
    world.upload(FIRST, jsonl(sale("S-2", 2, SAM)))
    world.delete()
    assert len(world.holds()) == 1
    assert world.run().failures == {} and ("S-2", "1") in world.table("sale_line")


# --- D5: identifiers that share digits -------------------------------------------------------

HEADER = "product_id,unit_cost,available_quantity,lead_time_days,contact_name,contact_email"
OFFER = "raw/supplier/SUP001/ingest_date=2026-12-28/n.csv"


@pytest.fixture
def single(tmp_path, harness):
    return World("memory", tmp_path, harness.clock.value)


def outcome(world, identifier, cell):
    world.put(OFFER, f"{HEADER}\r\nP100,1.00,5,3,{cell},{SAM}\r\n")
    before = world.raw.get(OFFER)
    try:
        rows = world.delete(identifier).rows
    except DeletionIncompleteError as error:
        assert OFFER in str(error) and cell not in str(error)
        assert world.raw.get(OFFER) == before, "a doubtful match was changed"
        return "named"
    after = world.raw.get(OFFER)
    if rows:
        assert cell.encode() not in after and SAM.encode() not in after
        return "erased"
    assert after == before
    return "kept"


@pytest.mark.parametrize(
    ("identifier", "cell", "expected"),
    [
        ("ACCT-7788", "CUST-7788", "kept"),
        ("ACCT-7788", "ACCT-7789", "kept"),
        ("CUST-1234567", "ACCT-1234567", "kept"),
        ("ACCT-7788", "ACCT-7788", "erased"),
        ("ACCT-7788", "acct 7788", "erased"),
        ("ACCT-7788", "Acct_7788", "erased"),
        ("acct7788", "ACCT-7788", "erased"),
        ("ACCT-7788", "ACCT\u20137788", "erased"),
        ("7788", "7788", "erased"),
        ("ACCT-7788", "7788", "named"),
        ("7788", "CUST-7788", "named"),
        ("ACCT-7788", "Pat (ACCT-7788)", "named"),
        ("ACCT-7788", "X-ACCT-7788", "named"),
        ("415-555-0100", "(415) 555-0100", "erased"),
        ("(415) 555-0100", "+1 415.555.0100", "erased"),
        ("+1 415 555 0100", "415/555/0100", "erased"),
        ("415-555-0100", "Tel: 415/555/0100", "erased"),
        ("415-555-0100", "phone 4155550100", "erased"),
        ("415-555-0100", "Pat 415-555-0100", "erased"),
        ("415-555-0100", "works 415/555/0100", "named"),
        ("4155550100", "CUST-4155550100", "named"),
        ("+44 20 7946 0958", "+442079460958", "erased"),
        ("Pat Smith", "pat smith", "erased"),
        ("Pat Smith", "Pat Smithson", "kept"),
    ],
)
def test_d5_an_identifier_matches_only_what_is_surely_it(single, identifier, cell, expected):
    assert outcome(single, identifier, cell) == expected


def test_d5_another_customers_record_survives_next_to_the_persons_own(single):
    single.put(OFFER, f"{HEADER}\r\nP100,1.00,5,3,ACCT-7788,{PAT}\r\nP200,2.00,5,3,CUST-7788,{SAM}\r\n")
    assert single.delete("ACCT-7788").rows == 1
    after = single.raw.get(OFFER)
    assert b"CUST-7788" in after and SAM.encode() in after and PAT.encode() not in after


def test_d5_a_doubtful_older_version_is_named_and_kept(single):
    single.put(OFFER, f"{HEADER}\r\nP100,1.00,5,3,7788,{SAM}\r\n")
    single.upload(OFFER, f"{HEADER}\r\nP100,1.00,5,3,Sam,{SAM}\r\n")
    with pytest.raises(DeletionIncompleteError, match="older version"):
        single.delete("ACCT-7788")
    assert any(b"7788" in data for data in single.everything(OFFER))


def test_d5_the_index_keeps_different_identifiers_apart_and_the_request_holds_no_identifier(single):
    key = b"k" * 32
    assert subject_hash("ACCT-7788", key) != subject_hash("CUST-7788", key)
    assert subject_hash("ACCT-7788", key) == subject_hash("acct 7788", key)
    assert subject_hash("+1 (415) 555-0100", key) == subject_hash("14155550100", key)
    request_id = single.deletions.request("ACCT-7788", "a")
    assert "7788" not in repr(single.store.deletion(request_id))


@pytest.mark.parametrize(
    ("key", "data"),
    [
        ("raw/supplier/SUP999/ingest_date=2026-12-28/a.csv", "member_ref\r\n7788123\r\n"),
        ("raw/supplier/SUP999/ingest_date=2026-12-28/b.csv", "member_ref\r\n7788123,extra\r\n"),
        ("raw/pos/sale_line/2026/12/27/c.jsonl", '["X-ACCT-7788123"]\n'),
        ("raw/pos/sale_line/totals/d.json", '{"note": "X-ACCT-7788123"}'),
    ],
    ids=["no-contract", "no-contract-ragged", "not-a-record", "json-document"],
)
def test_d5_a_doubtful_match_is_named_wherever_it_is(single, key, data):
    single.put(key, data)
    with pytest.raises(DeletionIncompleteError) as error:
        single.delete("ACCT-7788123")
    assert key in str(error.value) and single.raw.get(key) == data.encode()


def test_d2_the_postgres_statements_report_only_the_hold_a_rewrite_made():
    from merchandising_assistant.adapters.postgres.jobs import PostgresJobStore
    from merchandising_assistant.domain.records import load_id_of

    class Cursor:
        def execute(self, query, params=()):
            assert query.count("%s") == len(params)

        def fetchall(self):
            made = load_id_of("sales", "new")
            return [("k", "old", "new", made), ("k", "old", "other", "somebody-elses-load")]

    class Connection:
        def cursor(self):
            return contextlib.nullcontext(Cursor())

        def transaction(self):
            return contextlib.nullcontext()

    store = PostgresJobStore(Connection())
    assert store.unfinished_rewrites("k", "sales") == [("old", "new")]
    assert store.unfinished_rewrites("another", "sales") == []
    assert store.interrupted_rewrite("sales", "old") and store.interrupted_rewrite("sales", "new")
    assert not store.interrupted_rewrite("sales", "other")
