import tomllib
from importlib import metadata, resources
from pathlib import Path

import pytest

import invoice_extraction_service

pytestmark = pytest.mark.covers("T-001", "NFR-16")
PROJECT = Path(__file__).resolve().parents[2]


def test_version_matches_installed_distribution():
    assert invoice_extraction_service.__version__ == metadata.version("invoice-extraction-service")


def test_cli_entry_point_is_declared():
    scripts = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["extract-invoices"] == "invoice_extraction_service.cli:main"


def test_package_is_typed_and_ships_its_prompts():
    package = resources.files("invoice_extraction_service")
    assert package.joinpath("py.typed").is_file()
    assert package.joinpath("prompts", "extraction-1.0.0.md").is_file()
