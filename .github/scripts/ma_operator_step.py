#!/usr/bin/env python3
"""Write one operator step of merchandising-assistant into an environment's values file.

Implements: T-136, T-148, NFR-09, SC-20

  python .github/scripts/ma_operator_step.py --env prod --action deletion-request --actor octocat --run 42

The ma-operator workflow opens a pull request with the result; merging it is the second person's
approval. Only the top-level ``deletionJob:`` or ``discardJob:`` block changes. A person's identifier
is never an input. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

APP = "merchandising-assistant"
ENVS = ("dev", "test", "pre-prod", "prod")
ACTIONS = ("deletion-request", "deletion-approve", "discard-request", "discard-approve", "clear")
ACTOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
RUN = re.compile(r"\d{1,20}")
REQUEST_ID = re.compile(r"del_[0-9a-f]{16}")
LOAD_ID = re.compile(r"[0-9a-f]{32}")
# Free text goes into Git: no address, and no run of digits long enough to be a phone number.
REASON = re.compile(r"(?!.*\d(?:[ .-]?\d){5})[A-Za-z0-9 .,;:()_/'-]{3,200}")


class StepError(Exception):
    pass


def _need(pattern: re.Pattern[str], value: str, name: str) -> str:
    if not pattern.fullmatch(value):
        raise StepError(f"{name} is missing or not allowed")
    return value


def blocks(action: str, actor: str, run: str, request_id: str, load_id: str, reason: str) -> dict[str, dict[str, str]]:
    """The values blocks to write; ``clear`` removes both."""
    if action == "clear":
        return {"deletionJob": {}, "discardJob": {}}
    kind, step = action.split("-")
    values = {"step": step, "actor": _need(ACTOR, actor, "actor"), "run": _need(RUN, run, "run")}
    if kind == "deletion":
        if step == "approve":
            values["requestId"] = _need(REQUEST_ID, request_id, "request_id")
        return {"deletionJob": values}
    values["loadId"] = _need(LOAD_ID, load_id, "load_id")
    if step == "request":
        values["reason"] = _need(REASON, reason, "reason (no personal data)")
    return {"discardJob": values}


def replace_block(text: str, name: str, values: dict[str, str]) -> str:
    """Drop the top-level block ``name`` and append the new one, keeping every other line."""
    kept: list[str] = []
    inside = False
    for line in text.splitlines():
        if re.match(rf"{name}:", line):
            inside = True
            continue
        if inside and (not line.strip() or line[0].isspace()):
            continue
        inside = False
        kept.append(line)
    body = "\n".join(kept).rstrip("\n") + "\n"
    if values:
        body += f"{name}:\n" + "".join(f"  {k}: {json.dumps(v)}\n" for k, v in values.items())
    return body


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write one operator step into a values file.")
    parser.add_argument("--env", required=True, choices=ENVS)
    parser.add_argument("--action", required=True, choices=ACTIONS)
    parser.add_argument("--actor", default="")
    parser.add_argument("--run", default="")
    parser.add_argument("--request-id", default="")
    parser.add_argument("--load-id", default="")
    parser.add_argument("--reason", default="")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        wanted = blocks(args.action, args.actor, args.run, args.request_id, args.load_id, args.reason)
    except StepError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    path = args.root / "deploy" / APP / args.env / "values.yaml"
    text = path.read_text(encoding="utf-8")
    for name, values in wanted.items():
        text = replace_block(text, name, values)
    path.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
