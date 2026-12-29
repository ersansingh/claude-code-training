"""Review findings R1 and R2: a deletion keeps holds and order, and never claims more than it did.

R1: rewriting a file must not turn a blocked or not yet loaded file into a loaded one.
R2: success means no raw object holds the person; what cannot be searched is named.
Every case runs on the in-memory and on the local-folder raw store.

Implements: T-136, NFR-09, FR-DQ-02, FR-DQ-07, SC-20
"""

from __future__ import annotations

import contextlib
import json
import os
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.memory import MemoryRawStore, MemoryStore
from merchandising_assistant.adapters.postgres.jobs import PostgresJobStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.config import Settings
from merchandising_assistant.ingestion.cdc_reader import ChangeBatch
from merchandising_assistant.ingestion.registry import sha256_of
from merchandising_assistant.pipeline import raw_search
from merchandising_assistant.pipeline.deletion import DeletionIncompleteError
from merchandising_assistant.wiring import build

pytestmark = pytest.mark.covers("NFR-09", "FR-DQ-02", "T-136", "SC-20")

PAT = "pat@person.example"
SAM = "sam@person.example"
DAY = "2026-12-27"


class Clock:
    def __init__(self, value):
        self.value = value

    def now(self):
        return self.value


class World:
    def __init__(self, kind, tmp_path, start):
        self.clock, self.store, self.minute = Clock(start), MemoryStore(), 0
        self.raw = MemoryRawStore(self.clock.now) if kind == "memory" else LocalRawStore(tmp_path / "objects")
        settings = Settings(subject_hmac_key="k" * 32, local_dir=tmp_path)
        self.app = build(settings, memory=self.store, raw=self.raw, clock=self.clock)
        self.worker, self.deletions = self.app.worker, self.app.deletions
        self.worker._sleep = lambda _: None

    def put(self, key, data):
        """One raw object, arriving a minute after the one before."""
        data = data.encode() if isinstance(data, str) else data
        self.minute += 1
        arrived = self.clock.value - timedelta(hours=2) + timedelta(minutes=self.minute)
        self.raw.put(key, data)
        if isinstance(self.raw, MemoryRawStore):
            self.raw.modified[key] = arrived
        else:
            os.utime(self.raw._path(key), (arrived.timestamp(), arrived.timestamp()))
        return key

    def run(self):
        return self.worker.run_once()

    def limits(self, **values):
        self.worker._thresholds = self.worker._thresholds.model_copy(update=values)
        if "max_file_bytes" in values:  # one configuration serves the worker and the deletion job
            self.deletions._max_bytes = values["max_file_bytes"]

    def approved(self, identifier=PAT):
        request_id = self.deletions.request(identifier, "a")
        self.deletions.approve(request_id, "b")
        return request_id

    def delete(self, identifier=PAT):
        return self.deletions.run(self.approved(identifier))

    def holders(self, text=PAT):
        """Keys of which any version still holds the text."""
        return [
            key
            for key in self.raw.list("raw/")
            if any(text.encode() in self.raw.read_version(key, v) for v in self.raw.versions(key))
        ]

    def table(self, name):
        with self.store.ledger() as ledger:
            return {r.key: dict(r.values) for r in ledger.current_rows(f"curated.{name}")}

    def blocked(self):
        with self.store.ledger() as ledger:
            return [x for x in ledger.blocked_loads() if x.status == "blocked"]

    def published(self, dataset):
        return [p.raw_object_id for p in self.store.publications if p.dataset == dataset]

    def sha(self, key):
        return sha256_of(self.raw.get(key))


@pytest.fixture(params=["memory", "local"])
def world(request, tmp_path, harness):
    built = World(request.param, tmp_path, harness.clock.value)
    built.load_masters = lambda: _masters(built)
    return built


def _masters(world):
    from merchandising_assistant_standins.erp import write_erp_files

    write_erp_files(world.raw, 1)
    assert world.run().failures == {}


def sale(sale_id, position, email=SAM, **over):
    row = {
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
    return {**row, **over}


def jsonl(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def sales_key(name, table="sale_line"):
    return f"raw/pos/{table}/2026/12/27/{name}.jsonl"


def offer_key(name, supplier="SUP002"):
    return f"raw/supplier/{supplier}/ingest_date=2026-12-28/{name}.csv"


def offers(*rows, header="product_id,unit_cost,available_quantity,lead_time_days,contact_email"):
    return "".join(f"{line}\r\n" for line in (header, *rows))


def offer(product="P100", cost="1.00", email=SAM):
    return f"{product},{cost},5,3,{email}"


class DataError(Exception):
    """Stands for psycopg's, which the worker matches by name and module."""


DataError.__module__ = "psycopg.errors"


def refuse_publications(world, monkeypatch):
    """The database refuses the next values, so the load is blocked; ``undo`` cures it."""
    publisher = world.worker._publisher

    def refuse(*args, **kwargs):
        raise DataError("out of range")

    patch = pytest.MonkeyPatch()
    patch.setattr(publisher, "publish", refuse)
    return patch


def block(world, monkeypatch, key, data):
    world.put(key, data)
    patch = refuse_publications(world, monkeypatch)
    assert world.run().failures
    patch.undo()
    [load] = world.blocked()
    return load


# --- R1: holds, order and discards survive the rewrite ------------------------------------


def test_r1_a_blocked_change_file_is_still_blocked_and_publishes_on_replay(world, monkeypatch):
    world.load_masters()
    load = block(world, monkeypatch, sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.put(sales_key("02"), jsonl(sale("S-2", 2)))
    world.run()
    assert world.delete().rows == 1 and world.holders() == []
    assert world.run().failures == {"sales": "BLOCKED"}
    assert world.table("sale_line") == {} and world.published("sales") == []
    [moved] = world.blocked()
    assert (moved.load_id, moved.raw_object_id) == (load.load_id, world.sha(sales_key("01")))
    world.app.review.replay(load.load_id, "steward")
    assert world.run().failures == {}
    assert sorted(world.table("sale_line")) == [("S-1", "1"), ("S-2", "1")]


def test_r1_a_rewritten_blocked_file_is_discarded_only_by_two_people(world, monkeypatch):
    world.load_masters()
    load = block(world, monkeypatch, sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.put(sales_key("02"), jsonl(sale("S-2", 2)))
    world.app.discards.request(load.load_id, "wrong extract", "steward")
    world.delete()
    world.run()
    assert world.table("sale_line") == {}
    world.app.discards.approve(load.load_id, "engineer")  # the request made before the rewrite stands
    assert world.run().failures == {}
    assert list(world.table("sale_line")) == [("S-2", "1")]


def test_r1_a_discarded_file_stays_discarded(world, monkeypatch):
    world.load_masters()
    load = block(world, monkeypatch, sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.app.discards.request(load.load_id, "wrong", "steward")
    world.app.discards.approve(load.load_id, "engineer")
    world.delete()
    assert world.run().failures == {} and world.table("sale_line") == {} and world.blocked() == []


def test_r1_a_loaded_file_is_not_published_again(world):
    world.load_masters()
    world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.run()
    before = world.published("sales")
    world.delete()
    assert world.run().failures == {} and world.published("sales") == before


def test_r1_a_file_the_worker_has_not_seen_is_still_published(world):
    world.load_masters()
    world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.delete()
    assert world.run().failures == {} and list(world.table("sale_line")) == [("S-1", "1")]


@pytest.mark.parametrize("seen", [True, False], ids=["seen", "arrived-since-the-last-cycle"])
def test_r1_delta_files_keep_their_hold_and_order_after_a_rewrite(world, monkeypatch, seen):
    world.load_masters()
    first = offer_key("a")
    load = block(world, monkeypatch, first, offers(offer(cost="1.00", email=PAT)))
    second = world.put(offer_key("b"), offers(offer(cost="2.00", email=PAT)))
    if seen:
        world.run()
    world.clock.value += timedelta(minutes=30)
    world.delete()
    assert world.run().failures == {"supplier_offer:SUP002": "BLOCKED"} and world.table("supplier_offer") == {}
    world.app.review.replay(load.load_id, "steward")
    assert world.run().failures == {}
    assert world.published("supplier_offer:SUP002") == [world.sha(first), world.sha(second)]
    assert str(world.table("supplier_offer")[("SUP002", "P100")]["unit_cost"]) == "2.00"


def test_r1_a_held_file_is_published_after_the_blocked_one_is_discarded(world, monkeypatch):
    world.load_masters()
    load = block(world, monkeypatch, offer_key("a"), offers(offer(cost="1.00")))
    second = world.put(offer_key("b"), offers(offer(cost="2.00", email=PAT)))
    world.run()
    world.delete()
    world.app.discards.request(load.load_id, "wrong", "steward")
    world.app.discards.approve(load.load_id, "engineer")
    assert world.run().failures == {}
    assert world.published("supplier_offer:SUP002") == [world.sha(second)]


def test_r1_a_held_file_that_blanks_to_the_bytes_of_a_loaded_one_is_still_published(world, monkeypatch):
    world.load_masters()
    world.put(offer_key("a"), offers(offer(cost="1.00", email=PAT)))
    world.run()
    load = block(world, monkeypatch, offer_key("b"), offers(offer(cost="9.00")))
    third = world.put(offer_key("c"), offers(offer(cost="1.00", email=PAT.upper())))
    world.run()
    world.delete()
    assert world.holders(PAT.upper()) == [] and world.sha(third) != world.sha(offer_key("a"))
    world.app.discards.request(load.load_id, "wrong", "steward")
    world.app.discards.approve(load.load_id, "engineer")
    assert world.run().failures == {}
    assert world.published("supplier_offer:SUP002")[-1] == world.sha(third)


@pytest.mark.parametrize("supplier", ["SUP002", "SUP999"], ids=["contract", "no-contract"])
def test_r1_a_file_rejected_for_its_size_stays_blocked_even_if_it_shrinks(world, supplier):
    world.load_masters()
    key = world.put(offer_key("a", supplier), offers(offer(email=PAT)))
    size = len(world.raw.get(key))
    world.limits(max_file_bytes=size - 1)
    world.run()
    [load] = world.blocked()
    world.delete()
    world.run()
    assert [x.load_id for x in world.blocked()] == [load.load_id] and world.table("supplier_offer") == {}
    if supplier == "SUP002":  # and it can still be replayed once the limit allows it
        world.limits(max_file_bytes=10_000)
        world.app.review.replay(load.load_id, "steward")
        assert world.run().publications and ("SUP002", "P100") in world.table("supplier_offer")


def test_r1_an_oversize_change_file_keeps_its_hold_and_its_discard(world):
    world.load_masters()
    world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.limits(max_file_bytes=50)
    world.run()
    [load] = world.blocked()
    world.delete()
    assert world.run().failures and world.table("sale_line") == {}
    assert [x.load_id for x in world.blocked()] == [load.load_id]
    world.app.discards.request(load.load_id, "too big", "steward")
    world.app.discards.approve(load.load_id, "engineer")
    assert world.run().failures == {} and world.blocked() == [] and world.table("sale_line") == {}


def test_r1_a_rewrite_leaves_no_ghost_waiting_in_the_age_monitor(world, monkeypatch):
    world.load_masters()
    load = block(world, monkeypatch, offer_key("a"), offers(offer(email=PAT)))
    world.delete()
    world.run()
    world.app.discards.request(load.load_id, "wrong", "steward")
    world.app.discards.approve(load.load_id, "engineer")
    world.run()
    assert [r.key for r in world.store.pending_raw() if r.key.startswith("raw/supplier/")] == []


# --- R2: success only when nothing in raw holds the person -------------------------------


def test_r2_a_delta_file_waiting_behind_a_blocked_one(world, monkeypatch):
    world.load_masters()
    block(world, monkeypatch, offer_key("a"), offers(offer()))
    world.put(offer_key("b"), offers(offer(email=PAT)))
    world.run()
    assert world.delete().rows == 1 and world.holders() == []


def test_r2_a_change_file_behind_a_blocked_one(world, monkeypatch):
    world.load_masters()
    block(world, monkeypatch, sales_key("01"), jsonl(sale("S-1", 1)))
    world.put(sales_key("02"), jsonl(sale("S-2", 2, PAT)))
    world.run()
    assert world.delete().rows == 1 and world.holders() == []


def test_r2_identical_content_under_two_keys(world):
    world.load_masters()
    data = offers(offer(email=PAT))
    world.put(offer_key("a"), data)
    world.put(offer_key("b"), data)
    world.run()
    assert world.delete().objects == 2 and world.holders() == []


@pytest.mark.parametrize("kind", ["change", "supplier"])
def test_r2_a_file_over_the_row_limit(world, kind):
    world.load_masters()
    if kind == "change":
        world.put(sales_key("01"), jsonl(sale("S-1", 1), sale("S-2", 2, PAT)))
    else:
        world.put(offer_key("a"), offers(offer(), offer("P200", email=PAT)))
    world.limits(max_file_rows=1)
    assert world.run().failures
    assert world.delete().rows == 1 and world.holders() == []


def test_r2_an_oversize_change_file(world):
    world.load_masters()
    world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.limits(max_file_bytes=50)
    world.run()
    assert world.delete().rows == 1 and world.holders() == []


@pytest.mark.parametrize("oversize", [False, True], ids=["normal", "oversize"])
def test_r2_a_supplier_with_no_contract(world, oversize):
    world.put(offer_key("a", "SUP999"), offers(offer(email=PAT)))
    if oversize:
        world.limits(max_file_bytes=50)
    world.run()
    held = [x.load_id for x in world.blocked()]
    assert held and world.delete().rows == 1 and world.holders() == []
    world.run()
    assert [x.load_id for x in world.blocked()] == held  # still refused, under the same ID


def test_r2_objects_received_before_and_never_indexed_are_searched(world):
    """Data from before this fix is in no index; nor is anything the worker never read."""
    keys = [
        world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT))),
        world.put("raw/pos/sale_line/backfill/bf1/extract-1.jsonl", jsonl({"sale_id": "S-9", "customer_email": PAT})),
        world.put("raw/other/unknown/x.jsonl", jsonl({"anything": PAT})),
    ]
    assert world.delete().objects == len(keys) and world.holders() == []
    assert world.store.state.subjects == set()


def test_r2_ragged_change_rows_and_free_text_outside_the_contract(world):
    key = world.put(
        sales_key("01"),
        jsonl(sale("S-1", 1), {"sale_id": "S-2", "note": f"call {PAT} back", "extra": {"mail": [PAT]}}),
    )
    assert world.delete().rows == 1 and world.holders() == []
    assert b"sam@person.example" in world.raw.get(key)


def test_r2_a_phone_number_written_another_way(world):
    key = world.put(offer_key("a"), offers("P100,1.00,5,3,+1 (555) 123-4567", header=_PHONE_HEADER))
    assert world.delete("555-123-4567").rows == 1
    assert b"123-4567" not in world.raw.get(key)


_PHONE_HEADER = "product_id,unit_cost,available_quantity,lead_time_days,contact_phone"


def refused(world, identifier=PAT):
    with pytest.raises(DeletionIncompleteError) as raised:
        world.delete(identifier)
    return str(raised.value)


@pytest.mark.parametrize(
    ("key", "data"),
    [
        (sales_key("bad"), jsonl(sale("S-1", 1)) + "{not json\n"),
        (offer_key("ragged"), offers(offer() + ",extra")),
        (offer_key("latin"), offers(offer()).encode() + b"\xff\xfe\n"),
        (offer_key("utf16"), offers(offer(email=PAT)).encode("utf-16-le")),
        ("raw/supplier/SUP002/ingest_date=2026-12-28/sheet.xlsx", b"PK\x03\x04\x00\x00"),
        ("raw/pos/sale_line/2026/12/27/x.parquet", b"PAR1\x00\x00PAR1"),
        (sales_key("twice"), f'{{"customer_email": "{PAT}", "customer_email": "x@y.example"}}\n'),
        (offer_key("short", "SUP999"), offers("12345", header="member_ref")),
    ],
    ids=[
        "bad-json",
        "ragged-csv",
        "not-utf8",
        "utf-16",
        "unknown-type",
        "parquet-without-reader",
        "repeated-name",
        "short-id",
    ],
)
def test_r2_an_object_that_cannot_be_searched_is_named_and_the_rest_is_still_deleted(world, key, data):
    good = world.put(sales_key("00"), jsonl(sale("S-0", 1, PAT)))
    world.put(key, data)
    if key.endswith("short.csv"):
        assert key in refused(world, "C-12345")
        return
    assert key in refused(world)
    assert PAT.encode() not in world.raw.get(good)


def test_r2_the_identifier_in_a_contracted_column_is_left_for_a_person(world):
    key = world.put(sales_key("01"), jsonl(sale("S-1", 1, store_id=PAT)))
    message = refused(world)
    assert key in message and PAT not in message


@pytest.mark.parametrize("name", ["totals/2026-12-27.json", "backfill/bf1/manifest.json"])
def test_r2_json_documents_are_searched(world, name):
    world.put("raw/pos/sale_line/totals/2026-12-26.json", json.dumps({"days": {}}))
    key = world.put(f"raw/pos/sale_line/{name}", json.dumps({"owner": PAT}, indent=2))
    assert key in refused(world)


def test_r2_an_object_named_after_the_person(world):
    world.put("raw/supplier/SUP002/ingest_date=2026-12-28/5551234567.csv", offers(offer()))
    message = refused(world, "555-123-4567")
    assert "object name" in message and "5551234567" not in message


def test_r2_an_object_too_large_to_search_is_named(world):
    key = world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    world.deletions._max_search_bytes = 10
    assert key in refused(world)


def test_r2_an_older_version_of_a_clean_object(world):
    key = world.put(offer_key("a"), offers(offer(email=PAT)))
    world.raw.replace(key, offers(offer()).encode(), world.raw.head(key).tag)  # the supplier sent the name again
    assert world.delete().versions_removed == 1 and world.holders() == []


def test_r2_an_object_that_arrives_while_the_deletion_runs(world, monkeypatch):
    world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))
    real, late = world.raw.replace, sales_key("02")

    def replace_then_arrive(*args):
        tag = real(*args)
        if late not in world.raw.list("raw/"):
            world.put(late, jsonl(sale("S-2", 2, PAT)))
        return tag

    monkeypatch.setattr(world.raw, "replace", replace_then_arrive)
    assert world.delete().objects == 2 and world.holders() == []


def test_r2_a_failed_read_is_not_success(world, monkeypatch):
    key = world.put(sales_key("01"), jsonl(sale("S-1", 1, PAT)))

    def fail(*args):
        raise OSError("access denied")

    monkeypatch.setattr(world.raw, "read_version", fail)
    assert key in refused(world)


def test_r2_an_s3_object_behind_a_delete_marker_is_purged():
    """No current object, so no listing shows it, yet its versions still hold the data."""
    key = sales_key("01")
    versions = {"v1": jsonl(sale("S-1", 1, PAT)).encode()}

    class Client:
        def list_objects_v2(self, **kwargs):
            return {"Contents": []}

        def list_object_versions(self, **kwargs):
            return {
                "Versions": [{"Key": key, "VersionId": v, "IsLatest": False} for v in versions],
                "DeleteMarkers": [{"Key": key, "VersionId": "m", "IsLatest": True}],
            }

        def get_object(self, **kwargs):
            return {"Body": BytesIO(versions[kwargs["VersionId"]])}

        def delete_object(self, **kwargs):
            del versions[kwargs["VersionId"]]

    app = build(
        Settings(subject_hmac_key="k" * 32),
        memory=MemoryStore(),
        raw=S3RawStore(Client(), "bucket"),
        clock=Clock(datetime.now(UTC)),
    )
    request_id = app.deletions.request(PAT, "a")
    app.deletions.approve(request_id, "b")
    assert app.deletions.run(request_id).versions_removed == 1 and versions == {}


def test_r1_the_hold_stays_when_the_write_fails_and_a_rerun_completes(world, monkeypatch):
    world.load_masters()
    load = block(world, monkeypatch, sales_key("01"), jsonl(sale("S-1", 1, PAT)))

    def fail(*args):
        raise OSError("no space")

    with monkeypatch.context() as patch:
        patch.setattr(world.raw, "replace", fail)
        refused(world)
    assert world.run().failures == {"sales": "BLOCKED"} and world.table("sale_line") == {}
    world.delete()
    assert world.run().failures == {"sales": "BLOCKED"} and world.table("sale_line") == {}
    assert load.load_id in [x.load_id for x in world.blocked()]


def test_r1_the_postgres_statements_copy_state_and_order_and_move_the_hold():
    statements = []

    class Cursor:
        def execute(self, query, params=()):
            statements.append((query, tuple(params)))
            assert query.count("%s") == len(params)

        def fetchone(self):
            return (False,)

    class Connection:
        def cursor(self):
            return contextlib.nullcontext(Cursor())

        def transaction(self):
            return contextlib.nullcontext()

    store = PostgresJobStore(Connection())
    assert store.rewrite_collides("raw/pos/sale_line/a.jsonl", "old", "new") is False
    store.record_rewrite("raw/pos/sale_line/a.jsonl", "old", "new", "del_1", datetime.now(UTC), "sales")
    store.complete_rewrite("old", "new", "sales")
    sql = " ".join(q for q, _ in statements)
    assert "SELECT scope, %s::text, %s::text, sequence, registered_at, processed FROM ops.raw_object" in sql
    assert "true" not in sql.lower(), "a rewrite never marks content as processed"
    assert "INSERT INTO ops.blocked_load" in sql and "jsonb_set(body, '{raw_object_id}'" in sql


def test_r2_a_parquet_object_is_searched_and_rewritten(world, monkeypatch):
    """pyarrow is absent, so only the handling around the reader and writer is proven."""
    rows = [{"sale_id": "S-1", "customer_email": PAT, "customer_phone": 5551234567, "quantity": 1}]

    def read(key, data, dataset):
        return ChangeBatch(tuple(rows[0]), tuple(json.loads(data)))

    monkeypatch.setattr(raw_search, "read_change_file", read)
    monkeypatch.setattr(raw_search, "write_change_file", lambda suffix, out: json.dumps(out).encode())
    key = world.put("raw/pos/sale_line/2026/12/27/x.parquet", json.dumps(rows))
    assert world.delete().rows == 1 and world.holders() == []
    [after] = json.loads(world.raw.get(key))
    assert (after["customer_email"], after["customer_phone"], after["quantity"]) == ("", None, 1)


def test_r1_a_redelivery_of_the_original_does_not_take_over_the_moved_hold(world, monkeypatch):
    world.load_masters()
    data = offers(offer(email=PAT))
    load = block(world, monkeypatch, offer_key("a", "SUP001"), data)
    world.delete()
    world.put(offer_key("b", "SUP001"), data)
    patch = refuse_publications(world, monkeypatch)
    world.run()
    patch.undo()
    held = {x.load_id: x.raw_object_id for x in world.blocked()}
    assert len(held) == 2 and held[load.load_id] == world.sha(offer_key("a", "SUP001"))
