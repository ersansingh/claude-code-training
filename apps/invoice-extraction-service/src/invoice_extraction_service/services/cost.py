"""Usage and cost ledger: every call priced with Decimal and logged as one JSONL line.

Implements: T-013, FR-COST-01, FR-COST-02, FR-COST-04, NFR-05
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal

from common_storage import ObjectStore
from invoice_extraction_service.config import Price
from invoice_extraction_service.domain.models import Usage, UsageSummary

MILLION = Decimal(1_000_000)


def cost_usd(usage: Usage, price: Price, batch: bool = False) -> Decimal:
    """Exact cost of ``usage`` at ``price`` (US$ per million tokens)."""
    total = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_creation_input_tokens * price.cache_write
        + usage.cache_read_input_tokens * price.cache_read
    ) / MILLION
    return total * price.batch_discount if batch else total


@dataclass
class CostLedger:
    """Records each model call for one run and keeps ``logs/usage-<run_id>.jsonl`` current."""

    store: ObjectStore
    run_id: str
    prices: dict[str, Price]
    default_model: str
    _lines: list[str] = field(default_factory=list)
    _per_source: dict[str, UsageSummary] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"logs/usage-{self.run_id}.jsonl"

    def record(self, source_sha256: str, attempt: int, model: str, usage: Usage, latency_ms: int) -> Decimal:
        """Price and log one call; returns its cost. Unknown served models are priced as the configured model."""
        priced_as = model if model in self.prices else self.default_model
        cost = cost_usd(usage, self.prices[priced_as])
        line = {
            "run_id": self.run_id,
            "source_sha256": source_sha256,
            "attempt": attempt,
            "model": model,
            "priced_as": priced_as,
            "latency_ms": latency_ms,
            **usage.model_dump(),
            "cost_usd": str(cost),
        }
        self._lines.append(json.dumps(line, sort_keys=True))
        self.store.write_bytes(self.key, ("\n".join(self._lines) + "\n").encode())
        prev = self._per_source.get(source_sha256, UsageSummary())
        merged = prev + usage
        self._per_source[source_sha256] = UsageSummary(
            **merged.model_dump(), calls=prev.calls + 1, cost_usd=prev.cost_usd + cost
        )
        return cost

    def summary_for(self, source_sha256: str) -> UsageSummary:
        return self._per_source.get(source_sha256, UsageSummary())

    @property
    def total_cost(self) -> Decimal:
        return sum((s.cost_usd for s in self._per_source.values()), Decimal(0))

    @property
    def calls(self) -> int:
        return len(self._lines)
