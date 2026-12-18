"""FastAPI helpers shared by every HTTP service.

``install_problem_handlers`` makes every error an RFC 9457 ``application/problem+json``
response with a machine-readable ``code`` (including FastAPI's own 404/405 and request
validation errors), and never echoes internal details in a 500. ``health_router`` gives
the ``GET /health`` endpoint the runtime contract and probes rely on.

Implements: T-034, T-037, FR-API-02, FR-API-04
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, cast

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

__all__ = ["PROBLEM_JSON", "ProblemError", "health_router", "install_problem_handlers", "problem_response"]

PROBLEM_JSON = "application/problem+json"
_log = logging.getLogger(__name__)


class ProblemError(Exception):
    """Raise from a route to return a problem response."""

    def __init__(
        self,
        status: int,
        title: str,
        code: str,
        detail: str | None = None,
        type_: str = "about:blank",
        errors: list[dict[str, str]] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(detail or title)
        self.status, self.title, self.code, self.detail = status, title, code, detail
        self.type_, self.errors, self.headers = type_, errors, dict(headers or {})


def problem_response(
    status: int,
    title: str,
    code: str,
    detail: str | None = None,
    type_: str = "about:blank",
    instance: str | None = None,
    errors: list[dict[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build an RFC 9457 problem response."""
    body: dict[str, Any] = {"type": type_, "title": title, "status": status, "code": code}
    if detail:
        body["detail"] = detail
    if instance:
        body["instance"] = instance
    if errors:
        body["errors"] = errors
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=dict(headers or {}))


_GENERIC = {
    401: ("Unauthorized", "UNAUTHORIZED"),
    404: ("Not Found", "NOT_FOUND"),
    405: ("Method Not Allowed", "METHOD_NOT_ALLOWED"),
}


def install_problem_handlers(app: FastAPI, problem_base: str = "/problems") -> None:
    """Register exception handlers so all errors are problem+json."""

    async def on_problem(request: Request, exc: Exception) -> JSONResponse:
        exc = cast(ProblemError, exc)
        return problem_response(
            exc.status, exc.title, exc.code, exc.detail, exc.type_, errors=exc.errors, headers=exc.headers
        )

    async def on_http(request: Request, exc: Exception) -> JSONResponse:
        exc = cast(StarletteHTTPException, exc)
        title, code = _GENERIC.get(exc.status_code, ("Error", f"HTTP_{exc.status_code}"))
        return problem_response(exc.status_code, title, code, headers=getattr(exc, "headers", None))

    async def on_validation(request: Request, exc: Exception) -> JSONResponse:
        exc = cast(RequestValidationError, exc)
        errors = [
            {
                "field": ".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "header")),
                "message": str(err.get("msg", "invalid")),
            }
            for err in exc.errors()
        ]
        return problem_response(
            422,
            "Invalid request",
            "INVALID_REQUEST",
            "The request is malformed.",
            f"{problem_base}/invalid-request",
            errors=errors,
        )

    async def on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        _log.error("unhandled error", extra={"event": "unhandled_error", "error_type": type(exc).__name__})
        return problem_response(500, "Internal Server Error", "INTERNAL_ERROR", "An unexpected error occurred.")

    app.add_exception_handler(ProblemError, on_problem)
    app.add_exception_handler(StarletteHTTPException, on_http)
    app.add_exception_handler(RequestValidationError, on_validation)
    app.add_exception_handler(Exception, on_unhandled)


def health_router(info: Callable[[], Mapping[str, str]]) -> APIRouter:
    """``GET /health`` returning ``{"status": "ok", **info()}``; public and secret-free."""
    router = APIRouter()

    @router.get("/health", operation_id="getHealth", tags=["Health"], summary="Report service health and configuration")
    async def get_health() -> dict[str, str]:
        return {"status": "ok", **info()}

    return router
