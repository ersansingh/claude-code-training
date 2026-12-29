"""Run the web application and the worker in one process, on the in-memory store.

A local stand-in for the two workloads, with the stub identity provider and, unless
configured otherwise, the stub model. State is lost when it stops.

Implements: T-128, T-138
"""

from __future__ import annotations

import threading

import uvicorn

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.memory import MemoryStore
from merchandising_assistant.api.app import create_app
from merchandising_assistant.config import load_settings
from merchandising_assistant.wiring import build, build_web
from merchandising_assistant_standins import erp, pos, supplier
from merchandising_assistant_standins.writer import yesterday


def serve(host: str, port: int, seed: int) -> None:
    settings = load_settings()
    if settings.store_backend != "memory":
        raise SystemExit("serve runs only with MA_STORE_BACKEND=memory")
    memory = MemoryStore()
    raw = LocalRawStore(settings.local_dir / f"serve-{seed}" / "objects")
    if not raw.list("raw/"):
        end = yesterday()
        erp.write_erp_files(raw, seed, ".jsonl", end)
        pos.write_pos_files(raw, seed, ".jsonl", end)
        supplier.write_supplier_file(raw, "SUP001", seed, "valid", end)
    app = build(settings, memory=memory, raw=raw)
    app.worker.run_once()

    # A second per cycle, so a trace or a backfill does not wait for minutes on a laptop.
    def wait(_: float) -> bool:
        return app.worker.stop.wait(1)

    thread = threading.Thread(target=app.worker.run_forever, args=(app.monitor, wait), daemon=True)
    thread.start()
    try:
        uvicorn.run(
            create_app(services=build_web(settings, memory=memory)),
            host=host,
            port=port,
            log_config=None,
            # The sign-in callback allows parameters longer than the server's default request line.
            h11_max_incomplete_event_size=131_072,
        )
    finally:
        app.worker.stop.set()
