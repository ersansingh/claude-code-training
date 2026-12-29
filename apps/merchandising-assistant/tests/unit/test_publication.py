from dataclasses import replace
from datetime import date

import pytest

from merchandising_assistant.domain.errors import DatasetBusyError, LineageMissingError
from merchandising_assistant.pipeline.registry import copy_of, sources_for, transformation
from merchandising_assistant_standins.pos import change_rows
from merchandising_assistant_standins.writer import write_change


def _visible(store, table="curated.sale_line"):
    pin = store.pin_snapshot().datasets
    publish_id = pin["sales" if table.endswith("sale_line") else "returns"].publish_id
    return {r.key: dict(r.values) for r in store.rows if r.table == table and r.visible_at(publish_id)}


def _put(harness, name, rows):
    write_change(harness.raw, "sale_line", name, date(2026, 12, 28), rows)


@pytest.mark.covers("T-108", "FR-DQ-01", "ADR-05")
def test_publication_applies_updates_and_deletes_with_history(harness):
    summary = harness.load()
    assert len(summary.publications) == 2 and not summary.failures
    rows = change_rows(1)["sale_line"]
    visible = _visible(harness.store)
    assert visible[(rows[0]["sale_id"], "1")]["quantity"] == 6
    assert (rows[1]["sale_id"], "1") not in visible
    deleted = [r for r in harness.store.rows if r.key == (rows[1]["sale_id"], "1")]
    assert deleted[0].valid_to_publish == deleted[0].valid_from_publish
    assert {r.raw_object_id for r in harness.store.rows} == {p.raw_object_id for p in harness.store.publications}


@pytest.mark.covers("T-107", "T-105", "FR-ING-03", "BR-02")
def test_a_repeated_hash_is_skipped_and_a_replay_under_another_name_changes_nothing(harness):
    harness.load()
    before = _visible(harness.store)
    assert harness.worker.run_once().skipped == 2
    older = change_rows(1)["sale_line"][:5]  # original values, older source positions
    _put(harness, "replay", older)
    assert harness.worker.run_once().publications[0].rows_changed == 0
    assert _visible(harness.store) == before


@pytest.mark.covers("T-108", "FR-ING-03")
def test_point_in_time_query_keeps_the_old_figure_after_a_later_change(harness):
    harness.load()
    old = harness.store.pin_snapshot().datasets["sales"].publish_id
    args = ("curated.sale_line", "net_amount")
    none = (None, None, None, None)
    before = harness.store.sum_column(*args, old, *none)
    first = change_rows(1)["sale_line"][0]
    _put(harness, "later", [{**first, "Op": "U", "source_position": 9000, "net_amount": "0.00"}])
    harness.worker.run_once()
    new = harness.store.pin_snapshot().datasets["sales"].publish_id
    assert harness.store.sum_column(*args, old, *none) == before
    assert harness.store.sum_column(*args, new, *none)[0] < before[0]
    assert harness.store.sum_column(*args, new, date(2030, 1, 1), None, None, None) == (0, 0)


@pytest.mark.covers("T-108", "ADR-04", "FR-DQ-01")
def test_a_failed_publication_leaves_nothing_and_a_rerun_gives_identical_rows(harness, monkeypatch):
    harness.load()
    expected = harness.store.rows
    fresh = type(harness)()

    def fail(self, publication, object_sha256):
        raise RuntimeError("injected")

    target = "merchandising_assistant.adapters.memory._MemoryTransaction.record_publication"
    with monkeypatch.context() as patch:
        patch.setattr(target, fail)
        assert set(fresh.load().failures.values()) == {"RuntimeError"}
    assert fresh.store.rows == [] and fresh.store.publications == [] and fresh.store.lineage == []
    assert {status for _, status, _ in fresh.store.runs.values()} == {"failed"}
    fresh.worker.run_once()
    assert [r.values for r in fresh.store.rows] == [r.values for r in expected]


@pytest.mark.covers("T-108", "FR-DQ-01", "FR-ING-02")
def test_a_broken_file_holds_its_dataset_and_leaves_the_last_publication(harness):
    harness.load()
    before = _visible(harness.store)
    bad = [{k: v for k, v in r.items() if k != "quantity"} for r in change_rows(2)["sale_line"]]
    _put(harness, "bad", [{**r, "source_position": 5000 + n} for n, r in enumerate(bad)])
    good = [{**change_rows(1)["sale_line"][0], "Op": "U", "source_position": 6000, "quantity": "9"}]
    _put(harness, "good", good)
    summary = harness.worker.run_once()
    assert summary.failures == {"sales": "CONTRACT_VIOLATION"}
    assert summary.publications == [] and _visible(harness.store) == before


@pytest.mark.covers("T-105", "FR-ING-03")
def test_one_writer_per_dataset(harness):
    with harness.store.publish_transaction("sales"):
        with pytest.raises(DatasetBusyError), harness.store.publish_transaction("sales"):
            pass
        with harness.store.publish_transaction("returns"):
            pass


@pytest.mark.covers("T-108", "FR-LIN-02", "ADR-04")
def test_weekly_net_sales_lineage_shows_the_amount_and_refund_columns(harness):
    harness.load()
    found = sources_for(harness.store.lineage, ["curated.sale_line.net_amount", "curated.return_line.refund_amount"])
    assert found == {
        "curated.sale_line.net_amount": ("pos.sale_line.net_amount",),
        "curated.return_line.refund_amount": ("pos.return_line.refund_amount",),
    }


@pytest.mark.covers("T-108", "FR-LIN-02", "ADR-04")
def test_every_published_column_has_lineage_or_publication_fails(harness):
    harness.load()
    targets = {e.target for e in harness.store.lineage}
    for row in harness.store.rows:
        assert {f"{row.table}.{c}" for c in row.values} <= targets

    contract = harness.contracts["sales"]
    complete = copy_of(contract)
    partial = replace(complete, sources={k: v for k, v in complete.sources.items() if k != "quantity"})
    values = {name: "1" for name in contract.columns}
    with pytest.raises(LineageMissingError, match="quantity"):
        partial.run(values)
    with pytest.raises(LineageMissingError):
        sources_for(harness.store.lineage, ["curated.sale_line.unknown"])

    @transformation("curated.x", {})
    def unmapped(row):
        return {"a": "1"}

    with pytest.raises(LineageMissingError):
        unmapped.run({})
