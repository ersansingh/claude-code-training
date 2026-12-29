import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.covers("T-202")

APP = Path(__file__).parents[2]

IMPORT_ALL = """
import importlib, pkgutil, sys
import discharge_summary_service as package
names = [m.name for m in pkgutil.walk_packages(package.__path__, package.__name__ + ".")]
for name in names:
    importlib.import_module(name)
heavy = {"psycopg", "psycopg_pool", "opentelemetry", "boto3", "botocore", "anthropic"} & set(sys.modules)
print(len(names), sorted(heavy))
"""


def test_every_module_loads_without_the_database_telemetry_aws_and_claude_libraries():
    result = subprocess.run([sys.executable, "-c", IMPORT_ALL], capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr
    count, heavy = result.stdout.strip().split(" ", 1)
    assert int(count) >= 4
    assert heavy == "[]"


def test_the_libraries_that_are_not_installed_yet_are_declared():
    project = tomllib.loads((APP / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = " ".join(project["dependencies"])
    assert all(name in declared for name in ("psycopg[binary,pool]", "opentelemetry-sdk", "boto3"))
