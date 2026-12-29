"""The four pages. Every value is escaped by the template engine; the script uses text nodes.

No Markdown, links or markup from the model or a source system is ever interpreted.

Implements: T-134, FR-ASK-02, FR-ASK-05, NFR-11, NFR-12, SC-04, SC-10, SC-14
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from merchandising_assistant.api import schemas
from merchandising_assistant.api.services import WebServices
from merchandising_assistant.assistant.entities import coverage
from merchandising_assistant.domain.records import Match, Session, WorkKind

WEB_DIR = Path(__file__).parent
EXAMPLES = (
    "What were net sales last week?",
    "What is the return rate for a product this month?",
    "Which supplier lead time applies to a product?",
)
# entity type -> (master table, dataset, ID column, name column)
_MASTERS = {
    "store": ("curated.store", "store", "store_id", "name"),
    "product": ("curated.product", "product", "product_id", "description"),
    "supplier": ("curated.supplier", "supplier", "supplier_id", "name"),
}


class Pages:
    def __init__(self, services: WebServices) -> None:
        self._s = services
        self._env = Environment(
            loader=FileSystemLoader(WEB_DIR / "templates"),
            autoescape=select_autoescape(default=True, default_for_string=True),
        )

    def _render(self, template: str, session: Session, **context: Any) -> HTMLResponse:
        return HTMLResponse(self._env.get_template(template).render(csrf=session.csrf_token, **context))

    def match_names(self) -> dict[tuple[str, str], str]:
        snapshot = self._s.reader.pin_snapshot()
        names = {}
        for entity, (table, dataset, id_column, name_column) in _MASTERS.items():
            entry = snapshot.datasets.get(dataset)
            if entry is None:
                continue
            for row in self._s.reader.rows_at(table, entry.publish_id):
                names[(entity, str(row.values[id_column]))] = str(row.values.get(name_column, ""))
        return names

    def match_body(self, match: Match, status: str, names: dict[tuple[str, str], str]) -> dict[str, Any]:
        return {
            "match_id": match.match_id,
            "entity_type": match.entity_type,
            "similarity": float(match.score),
            "status": status,
            "candidates": [
                # Master records come from the ERP feed.
                {"source_system": "erp", "source_id": i, "name": names.get((match.entity_type, i), i)}
                for i in (match.left_id, match.right_id)
            ],
        }

    def _datasets(self) -> dict[str, dict[str, object]]:
        return coverage(self._s.reader, self._s.reader.pin_snapshot())

    def ask(self, session: Session) -> HTMLResponse:
        records = self._s.store.answers(session.subject, None, 10)
        marked = self._s.store.feedback([r.answer_id for r in records])
        answers = [schemas.answer_body(r, marked.get(r.answer_id)) for r in records]
        return self._render(
            "ask.html",
            session,
            examples=EXAMPLES,
            datasets=self._datasets(),
            answers=answers,
            enabled=self._s.settings.assistant_enabled,
            feedback=self._s.settings.feedback_enabled,
        )

    def review(self, session: Session) -> HTMLResponse:
        desk = self._s.desk
        names = self.match_names()
        items = desk.items()
        return self._render(
            "review.html",
            session,
            loads=[schemas.blocked_body(x) for x in desk.blocked_loads() if x.status not in ("resolved", "discarded")],
            items=[schemas.item_body(i, self._s.contracts) for i in items if i.kind != "late" and i.status == "open"],
            late=[schemas.late_body(i, self._s.contracts) for i in items if i.kind == "late" and i.status == "held"],
            matches=[self.match_body(m, s, names) for m, s in desk.matches() if s == "pending"],
        )

    def audit(self, session: Session, answer_id: str | None) -> HTMLResponse:
        record = self._s.store.answer(answer_id) if answer_id else None
        detail = schemas.provenance_body(record, self._s.store.lineage_entries()) if record else None
        records = self._s.store.answers(None, None, 25)
        marked = self._s.store.feedback([r.answer_id for r in records])
        return self._render(
            "audit.html",
            session,
            answers=[schemas.summary_body(r, r.answer_id in marked) for r in records],
            detail=detail,
            missing=bool(answer_id) and record is None,
        )

    def operations(self, session: Session) -> HTMLResponse:
        kinds: tuple[WorkKind, ...] = ("backfill",)
        found = self._s.store.work_requests(kinds)
        return self._render(
            "operations.html",
            session,
            datasets=self._datasets(),
            backfills=[schemas.backfill_body(r) for r in reversed(found)],
        )
