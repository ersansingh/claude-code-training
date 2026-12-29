"""The three read-only tools and the answer schema. No store, supplier or product names appear.

Implements: T-109, T-125, FR-ASK-01, ADR-02, SC-11
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from merchandising_assistant.domain.models import MetricRequest, Outcome
from merchandising_assistant.metrics.catalogue import Catalogue

QUERY_METRIC = "query_metric"
FIND_ENTITY = "find_entity"
GET_COVERAGE = "get_coverage"
_NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}]}
_ID = r"^[A-Za-z0-9_.\-]{1,64}$"


def _tool(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": list(properties),
        },
    }


def tool_definitions(catalogue: Catalogue) -> list[dict[str, Any]]:
    metrics = sorted(catalogue.metrics)
    described = " ".join(
        f"{name}: {catalogue.metrics[name].description} Filters: {', '.join(catalogue.metrics[name].dimensions)}."
        for name in metrics
    )
    return [
        _tool(
            QUERY_METRIC,
            "Compute one governed metric over published data. Dates are ISO 8601 and inclusive; weeks are "
            "ISO weeks. Pass null for a filter the question does not mention. " + described,
            {
                "metric": {"type": "string", "enum": metrics},
                "date_from": _NULLABLE_STRING,
                "date_to": _NULLABLE_STRING,
                "store_id": _NULLABLE_STRING,
                "product_id": _NULLABLE_STRING,
                "supplier_id": _NULLABLE_STRING,
            },
        ),
        _tool(
            FIND_ENTITY,
            "Find the ID of a store, product or supplier from a name or part of a name.",
            {"entity_type": {"type": "string", "enum": ["store", "product", "supplier"]}, "text": {"type": "string"}},
        ),
        _tool(GET_COVERAGE, "List the published datasets, their as-of times, date ranges and stores.", {}),
    ]


OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": [o.value for o in Outcome]},
        "text": {"type": "string"},
    },
    "required": ["outcome", "text"],
}


class QueryMetricInput(BaseModel):
    """Model output is untrusted: it is accepted only through these strict shapes."""

    model_config = ConfigDict(extra="forbid")

    metric: str
    date_from: date | None = None
    date_to: date | None = None
    store_id: str | None = Field(None, pattern=_ID)
    product_id: str | None = Field(None, pattern=_ID)
    supplier_id: str | None = Field(None, pattern=_ID)

    def to_request(self) -> MetricRequest:
        return MetricRequest(
            self.metric, self.date_from, self.date_to, self.store_id, self.product_id, self.supplier_id
        )


class FindEntityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_type: Literal["store", "product", "supplier"]
    text: str = Field(min_length=1, max_length=100)


class CoverageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FinalOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Outcome
    text: str = Field(min_length=1, max_length=2000)
