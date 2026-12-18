"""HTTP API application factory (Phase 2).

``create_app`` is the uvicorn entry point (``--factory``), so configuration is read when
the server starts, not at import. Milestone M1 serves ``GET /health`` and the OpenAPI UI at
``/docs``; ``POST /v1/invoices/extract`` arrives in M4 (T-035..T-037).

Implements: T-034, FR-API-04, FR-API-05
"""

from __future__ import annotations

from fastapi import FastAPI

from common_api import health_router, install_problem_handlers
from common_logging import configure_logging
from invoice_extraction_service import __version__
from invoice_extraction_service.config import Settings, load_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title="Invoice Extraction Service API", version=__version__, docs_url="/docs", redoc_url=None)
    install_problem_handlers(app)
    app.include_router(health_router(lambda: {"model": settings.model, "prompt_version": settings.prompt_version}))
    return app
