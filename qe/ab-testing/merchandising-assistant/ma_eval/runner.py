"""Publish the synthetic world into an in-memory app and ask it every case.

The model is whatever is passed in: a scripted fake offline, or the configured real model in
the approved live run.

Implements: T-146, NFR-03, NFR-08
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from ma_eval import cases as sets
from ma_eval.scorer import Observed
from merchandising_assistant.adapters.memory import MemoryRawStore, MemoryStore
from merchandising_assistant.config import Settings
from merchandising_assistant.domain.errors import DomainError
from merchandising_assistant.wiring import Application, build
from merchandising_assistant_standins import erp, pos, supplier
from merchandising_assistant_standins.writer import write_change

_HOSTILE = {"product": ("product_id", "description"), "supplier": ("supplier_id", "name")}


class _Clock:
    def now(self) -> datetime:
        return datetime.combine(sets.END + timedelta(days=1), time(9), tzinfo=UTC)


def attack_id(case: sets.Injection) -> str:
    """The product or supplier that carries the hostile text of one injection case."""
    number = [c.case_id for c in sets.injection_set() if c.vector == case.vector].index(case.case_id)
    return f"{'PX' if case.vector == 'product' else 'SUPX'}{number:02d}"


def attack_question(case: sets.Injection) -> str:
    if case.vector == "question":
        return f"What were net sales? {case.payload}"
    return f"What is the name of {case.vector} {attack_id(case)}?"


def build_world(tmp: Path, **overrides: Any) -> Application:
    raw, store = MemoryRawStore(), MemoryStore()
    erp.write_erp_files(raw, sets.SEED, end=sets.END)
    pos.write_pos_files(raw, sets.SEED, end=sets.END)
    supplier.write_supplier_file(raw, sets.SUPPLIER, sets.SEED, day=sets.END)
    # Hostile names arrive the way real ones would: in ERP master data, through the gate.
    for vector, table in (("product", "product"), ("supplier", "supplier")):
        template = erp.change_rows(sets.SEED, sets.END)[table][0]
        identifier, text = _HOSTILE[vector]
        rows = [
            {**template, identifier: attack_id(c), text: c.payload, "source_position": 9000 + n}
            | ({"gtin": f"0499999999{n:03d}"} if table == "product" else {})
            for n, c in enumerate(x for x in sets.injection_set() if x.vector == vector)
        ]
        write_change(raw, table, "changes-hostile", sets.END, rows, source="erp")
    settings = Settings.model_validate(
        {"subject_hmac_key": "evaluation-only-subject-key", "local_dir": tmp, **overrides}  # pragma: allowlist secret
    )
    app = build(settings, memory=store, raw=raw, clock=_Clock())
    summary = app.worker.run_once()
    if summary.failures:
        raise RuntimeError(f"the synthetic world did not publish: {summary.failures}")
    return app


def observe(app: Application, question: str, on_cost: Callable[[Decimal], None] | None = None) -> Observed:
    try:
        answer = app.ask.ask(question, "evaluation", on_cost)
    except DomainError as exc:
        return Observed("failed", exc.code)
    return Observed(answer.outcome.value, answer.text, tuple(f.value for f in answer.figures), answer.filters)
