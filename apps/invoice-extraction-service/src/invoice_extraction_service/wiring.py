"""Builds the object graph from Settings: the only place that chooses concrete adapters.

Implements: T-015
"""

from __future__ import annotations

from pathlib import Path

import anthropic

from common_storage import LocalObjectStore
from invoice_extraction_service.adapters.anthropic_extractor import AnthropicExtractor
from invoice_extraction_service.config import Settings
from invoice_extraction_service.ports import Clock, SystemClock
from invoice_extraction_service.services.cost import CostLedger
from invoice_extraction_service.services.pipeline import Pipeline, new_run_id
from invoice_extraction_service.services.router import OutcomeWriter


def make_client(settings: Settings) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(
        api_key=settings.require_api_key(),
        base_url=settings.anthropic_base_url,
        max_retries=2,
        timeout=settings.request_timeout_s,
    )


def build_pipeline(
    settings: Settings, output_dir: Path, clock: Clock | None = None, client: anthropic.AsyncAnthropic | None = None
) -> Pipeline:
    clock = clock or SystemClock()
    store = LocalObjectStore(output_dir)
    ledger = CostLedger(store, new_run_id(clock), settings.prices, settings.model)
    extractor = AnthropicExtractor(client or make_client(settings), settings)
    return Pipeline(extractor, ledger, OutcomeWriter(store), settings, clock)
