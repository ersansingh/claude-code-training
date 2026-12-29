"""What the web workload is made of. It holds no raw store, ledger or subject index.

Implements: T-128, T-131, SC-21, SC-24
"""

from __future__ import annotations

from dataclasses import dataclass

from merchandising_assistant.assistant.orchestrator import AskService
from merchandising_assistant.config import Settings
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.metrics.catalogue import Catalogue
from merchandising_assistant.ports import AlertSink, Clock, CuratedReader, IdentityProvider, WebStore
from merchandising_assistant.review.requests import ReviewDesk


@dataclass(frozen=True)
class WebServices:
    settings: Settings
    store: WebStore
    reader: CuratedReader
    ask: AskService
    desk: ReviewDesk
    identity: IdentityProvider
    clock: Clock
    alerts: AlertSink
    catalogue: Catalogue
    contracts: dict[str, Contract]
    session_keys: tuple[str, ...]
    role_groups: dict[str, str]
