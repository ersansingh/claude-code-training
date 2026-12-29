"""M0 exit: publish one simulated change file, then ask over real HTTP to a WireMock Claude.

Needs Docker only: the store is in memory, so this proves the wire format, not the database.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from merchandising_assistant.config import load_settings
from merchandising_assistant.wiring import build
from merchandising_assistant_standins.pos import write_pos_files
from merchandising_assistant_standins.writer import yesterday

FAKE_KEY = "sk-ant-itest-not-a-real-key-000000"  # pragma: allowlist secret


def _message(stop: str, content: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": "msg_itest",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-6",
        "content": content,
        "stop_reason": stop,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


@pytest.mark.docker
@pytest.mark.covers("EXIT-M0", "T-110", "FR-ASK-01", "FR-LIN-01", "ADR-02")
def test_published_change_file_is_answered_with_provenance(stub, tmp_path):
    arguments = {"metric": "net_sales", "date_from": None, "date_to": None, "store_id": None, "product_id": None}
    tool = {"type": "tool_use", "id": "toolu_1", "name": "query_metric", "input": arguments}
    final = {"type": "text", "text": json.dumps({"outcome": "answered", "text": "Net sales were {r1.value}."})}
    # Priority 1 matches once the request carries a tool result; otherwise the first mapping applies.
    for priority, body_matches, body in (
        (5, ".*", _message("tool_use", [tool])),
        (1, ".*tool_result.*", _message("end_turn", [final])),
    ):
        stub.add_mapping(
            {
                "priority": priority,
                "request": {
                    "method": "POST",
                    "urlPath": "/v1/messages",
                    "bodyPatterns": [{"matches": f"(?s){body_matches}"}],
                },
                "response": {"status": 200, "jsonBody": body, "headers": {"Content-Type": "application/json"}},
            }
        )
    app = build(
        load_settings(
            local_dir=tmp_path,
            model_backend="anthropic",
            anthropic_api_key=FAKE_KEY,
            anthropic_base_url=stub.base_url,
        )
    )
    write_pos_files(app.raw, 1, end=yesterday())
    assert not app.worker.run_once().failures

    answer = app.ask.ask("What were net sales?", "itest-user")

    assert answer.text.startswith("Net sales were USD ")
    record = json.loads((tmp_path / "provenance.jsonl").read_text(encoding="utf-8"))
    assert record["answer_id"] == answer.answer_id
    first, second = (call["json"] for call in stub.requests("/v1/messages"))
    assert first["tool_choice"] == {"type": "auto"} and first["inference_geo"] == "us"
    assert first["output_config"]["effort"] == "low" and first["tools"][0]["strict"] is True
    assert "thinking" not in first and "fallbacks" not in first
    assert second["messages"][-1]["content"][0]["type"] == "tool_result"
