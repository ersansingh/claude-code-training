"""Prompt and tool-schema registry.

The ``record_invoice`` tool schema is generated from ``InvoiceExtraction`` and serialised
deterministically (sorted keys), so the cacheable prefix is byte-identical across requests
and the schema Claude fills is exactly the one the validator checks.

Implements: T-011, FR-EXT-04, FR-EXT-06, FR-OPT-02, NFR-09, NFR-14, SC-03
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from typing import Any

from invoice_extraction_service.domain.models import InvoiceExtraction

TOOL_NAME = "record_invoice"
TOOL_DESCRIPTION = (
    "Record the fields printed on the supplier document. Call exactly once per document. "
    "Copy values as printed; use null for anything not printed."
)
USER_INSTRUCTION = "Extract this document by calling the record_invoice tool."


def system_prompt(version: str) -> str:
    """Return the system prompt for ``version`` (a file in the prompts package)."""
    resource = resources.files("invoice_extraction_service.prompts").joinpath(f"extraction-{version}.md")
    if not resource.is_file():
        raise ValueError(f"no prompt file for prompt_version {version}")
    return resource.read_text(encoding="utf-8")


def _strictify(node: Any) -> None:
    """Strict tools need every object closed and every property listed as required."""
    if isinstance(node, dict):
        node.pop("default", None)
        if node.get("type") == "object" and "properties" in node:
            node["additionalProperties"] = False
            node["required"] = sorted(node["properties"])
        for value in node.values():
            _strictify(value)
    elif isinstance(node, list):
        for item in node:
            _strictify(item)


@cache
def _tool_json() -> str:
    schema = InvoiceExtraction.model_json_schema()
    _strictify(schema)
    tool = {"name": TOOL_NAME, "description": TOOL_DESCRIPTION, "input_schema": schema, "strict": True}
    return json.dumps(tool, sort_keys=True, separators=(",", ":"))


def record_invoice_tool() -> dict[str, Any]:
    """The strict tool definition, as a fresh dict with deterministic key order."""
    tool: dict[str, Any] = json.loads(_tool_json())
    return tool


def tool_bytes() -> bytes:
    """Serialised tool definition, for byte-identity checks of the cache prefix."""
    return _tool_json().encode()
