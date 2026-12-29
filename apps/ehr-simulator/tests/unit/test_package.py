import ast
import tomllib
from pathlib import Path

import pytest

import ehr_simulator

pytestmark = pytest.mark.covers("T-202")

APP = Path(__file__).parents[2]


def test_the_stand_in_shares_no_code_with_the_service():
    imported = set()
    for file in Path(ehr_simulator.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
    assert not {name for name in imported if name == "discharge_summary_service" or name.startswith("common_")}


def test_it_declares_its_version_and_no_shared_library():
    project = tomllib.loads((APP / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == ehr_simulator.__version__
    assert not [name for name in project["dependencies"] if name.startswith(("common-", "discharge-"))]
