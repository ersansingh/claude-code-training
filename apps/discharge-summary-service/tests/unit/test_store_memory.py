"""The in-memory store keeps the store contract (T-209)."""

import importlib.util
import sys
from pathlib import Path

import pytest

from discharge_summary_service.adapters.memory import MemoryDatabase
from discharge_summary_service.adapters.system import SystemClock

PATH = Path(__file__).parents[1] / "contract" / "store_contract.py"
spec = importlib.util.spec_from_file_location("store_contract", PATH)
contract = importlib.util.module_from_spec(spec)
sys.modules["store_contract"] = contract
spec.loader.exec_module(contract)

pytestmark = pytest.mark.covers("T-209", "SC-20", "SC-21", "SC-30", "SC-46")


class TestMemoryStore(contract.StoreContract):
    @pytest.fixture
    def database(self):
        return MemoryDatabase(SystemClock())
