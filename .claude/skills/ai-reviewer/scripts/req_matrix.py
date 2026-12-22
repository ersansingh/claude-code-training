"""List each requirement of a use case with the source and test files that mention its ID."""

import argparse
import re
import sys
from pathlib import Path

ROW = re.compile(r"^\|\s*((?:FR|NFR|BR)-(?:[A-Z]+-)?\d+)\s*\|(.*)$", re.MULTILINE)
PRIORITY = re.compile(r"\|\s*(Must|Should|Could|Won't)\s*\|")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--use-case", required=True)
    args = ap.parse_args()

    docs = args.repo / "docs" / "use-cases" / args.use_case
    requirements: dict[str, str] = {}
    for doc in sorted(docs.glob("*requirements*.md")):
        for match in ROW.finditer(doc.read_text(encoding="utf-8")):
            priority = PRIORITY.search("|" + match[2])
            requirements.setdefault(match[1], priority[1] if priority else "-")
    if not requirements:
        print(f"no requirement rows found under {docs}", file=sys.stderr)
        return 1

    app = args.repo / "apps" / args.use_case
    groups = {
        "code": [app / "src", args.repo / "libs", args.repo / "deploy", args.repo / ".github"],
        "tests": [app / "tests", args.repo / "qe"],
    }
    texts: dict[str, list[tuple[str, str]]] = {}
    for group, roots in groups.items():
        texts[group] = [
            (path.relative_to(args.repo).as_posix(), path.read_text(encoding="utf-8", errors="ignore"))
            for root in roots
            for path in sorted(root.rglob("*"))
            if path.suffix in {".py", ".yaml", ".yml", ".tf"}
            and not {".venv", ".terraform", "build"} & set(path.parts)
        ]

    print("| ID | Priority | Code mentions | Test mentions |")
    print("|----|----------|---------------|---------------|")
    for rid, priority in requirements.items():
        word = re.compile(rf"(?<![\w-]){rid}(?![\w-])")
        cells = [", ".join(name for name, text in texts[g] if word.search(text)) or "none" for g in ("code", "tests")]
        print(f"| {rid} | {priority} | {cells[0]} | {cells[1]} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
