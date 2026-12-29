#!/usr/bin/env python3
"""Fail unless the paid release gate passed for the image being promoted.

Implements: T-146, NFR-03, NFR-08, SC-16

  gh api ".../actions/workflows/ma-evaluation.yml/runs?status=success" | python3 require_evaluation.py --tag <sha>

ma-evaluation names its runs "ma-evaluation <what> <sha>". Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from typing import Any


def passed(runs: list[dict[str, Any]], tag: str) -> bool:
    """A successful ``gate`` run on main whose commit is the image tag (or starts with it)."""
    if not re.fullmatch(r"[0-9a-f]{7,40}", tag):
        return False  # a digest cannot be matched to a commit
    for run in runs:
        words = str(run.get("display_title", "")).split()
        if (
            run.get("conclusion") == "success"
            and run.get("head_branch") == "main"
            and words[:2] == ["ma-evaluation", "gate"]
            and len(words) == 3
            and re.fullmatch(r"[0-9a-f]{40}", words[2])
            and words[2].startswith(tag)
        ):
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Require a passed release gate.")
    parser.add_argument("--tag", required=True)
    args = parser.parse_args(argv)
    runs = json.load(sys.stdin).get("workflow_runs", [])
    if not passed(runs, args.tag):
        print(f"error: no successful ma-evaluation gate run for {args.tag}: run it first", file=sys.stderr)
        return 1
    print(f"release gate passed for {args.tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
