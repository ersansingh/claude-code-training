"""Puts the suite's own ``ma_eval`` package on the path (pytest runs with importlib mode).

Implements: T-146
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
