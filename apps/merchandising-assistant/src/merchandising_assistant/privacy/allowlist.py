"""Parse only contracted, non-personal columns (SC-09). There is no switch to turn this off.

Implements: T-107, FR-PRIV-01, SC-09
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from merchandising_assistant.ingestion.contracts import Contract


def project(row: Mapping[str, Any], contract: Contract) -> dict[str, Any]:
    """Keep the contract's columns. Anything else never leaves the raw object."""
    return {name: row.get(name) for name in contract.columns}
