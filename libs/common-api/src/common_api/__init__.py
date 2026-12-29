"""FastAPI helpers shared by every HTTP service.

``install_problem_handlers`` makes every error an RFC 9457 ``application/problem+json``
response with a machine-readable ``code`` (including FastAPI's own 404/405 and request
validation errors), and never echoes internal details in a 500. ``health_router`` gives
the ``GET /health`` endpoint the runtime contract and probes rely on.

Three options, off by default, serve APIs whose input is sensitive: ``request_ids`` gives every reply an
``X-Request-ID`` and every problem a ``request_id``; ``no_store`` forbids caching of every reply; and
``fixed_validation_text`` answers a 422 with fixed text, naming only fields of the API's own contract.

Implements: T-034, T-037, T-204, FR-API-02, FR-API-04, SC-07
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "PROBLEM_JSON",
    "ProblemError",
    "health_router",
    "install_problem_handlers",
    "problem_response",
    "request_id_of",
]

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
    request_id: str | None = None,
) -> JSONResponse:
    """Build an RFC 9457 problem response."""
    body: dict[str, Any] = {"type": type_, "title": title, "status": status, "code": code}
    if detail:
        body["detail"] = detail
    if instance:
        body["instance"] = instance
    if errors:
        body["errors"] = errors
    if request_id:
        body["request_id"] = request_id
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=dict(headers or {}))


_GENERIC = {
    401: ("Unauthorized", "UNAUTHORIZED"),
    404: ("Not Found", "NOT_FOUND"),
    405: ("Method Not Allowed", "METHOD_NOT_ALLOWED"),
}


_SCOPE_KEY = "common_api.request_id"

#: Fixed text per kind of rule. Anything else gets ``_INVALID``: pydantic's own text can repeat the input.
_INVALID = "This value is not valid."
_MESSAGES = {
    "missing": "This field is required.",
    "extra_forbidden": "An unknown field is not allowed here.",
    "json_invalid": "The body is not valid JSON.",
    "string_too_short": "This value is too short.",
    "string_too_long": "This value is too long.",
    "string_pattern_mismatch": "This value does not have the required format.",
    "too_short": "This list has too few items.",
    "too_long": "This list has too many items.",
}


def request_id_of(request: Request) -> str | None:
    """The ID of this request, or None if ``request_ids`` is off."""
    value = request.scope.get(_SCOPE_KEY)
    return value if isinstance(value, str) else None


class _ReplyHeaders:
    """Adds the opt-in headers. The ID is always made here: one sent by the caller could carry anything."""

    def __init__(self, app: ASGIApp, request_ids: bool, no_store: bool) -> None:
        self._app, self._request_ids, self._no_store = app, request_ids, no_store

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        if self._request_ids:
            scope[_SCOPE_KEY] = f"req_{secrets.token_hex(16)}"

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if self._request_ids:
                    headers["X-Request-ID"] = scope[_SCOPE_KEY]
                if self._no_store:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self._app(scope, receive, send_with_headers)


def _contract_names(app: FastAPI) -> frozenset[str]:
    """Every field and parameter name the API declares."""
    names: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            if isinstance(properties := node.get("properties"), Mapping):
                names.update(properties)
            if "in" in node and isinstance(node.get("name"), str):
                names.add(node["name"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(app.openapi())
    return frozenset(names)


def _fixed_error(error: Mapping[str, Any], known: frozenset[str]) -> dict[str, str]:
    location: Sequence[Any] = error.get("loc", ())
    kind = str(error.get("type", ""))
    path: list[str] = []
    if kind != "json_invalid":  # its location is a position in the text
        for part in location[1:]:
            if not isinstance(part, int) and part not in known:
                break  # an unknown name comes from the caller, so its parent is named
            path.append(str(part))
        if kind == "extra_forbidden" and len(path) == len(location) - 1:
            path.pop()
    place = str(location[0]) if location and location[0] in ("body", "query", "header", "path", "cookie") else "body"
    return {"field": ".".join(path) or place, "message": _MESSAGES.get(kind, _INVALID)}


def install_problem_handlers(
    app: FastAPI,
    problem_base: str = "/problems",
    *,
    request_ids: bool = False,
    no_store: bool = False,
    fixed_validation_text: bool = False,
) -> None:
    """Register exception handlers so all errors are problem+json.

    Call it after any other ``add_middleware``: the last one added sees every reply, and the opt-in
    headers belong on all of them, the ones another middleware sends included.
    """

    async def on_problem(request: Request, exc: Exception) -> JSONResponse:
        exc = cast(ProblemError, exc)
        return problem_response(
            exc.status,
            exc.title,
            exc.code,
            exc.detail,
            exc.type_,
            errors=exc.errors,
            headers=exc.headers,
            request_id=request_id_of(request),
        )

    async def on_http(request: Request, exc: Exception) -> JSONResponse:
        exc = cast(StarletteHTTPException, exc)
        title, code = _GENERIC.get(exc.status_code, ("Error", f"HTTP_{exc.status_code}"))
        return problem_response(
            exc.status_code, title, code, headers=getattr(exc, "headers", None), request_id=request_id_of(request)
        )

    async def on_validation(request: Request, exc: Exception) -> JSONResponse:
        exc = cast(RequestValidationError, exc)
        if fixed_validation_text:
            known = _contract_names(app)
            errors = [_fixed_error(err, known) for err in exc.errors()]
        else:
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
            request_id=request_id_of(request),
        )

    async def on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        _log.error("unhandled error", extra={"event": "unhandled_error", "error_type": type(exc).__name__})
        # Starlette sends this reply outside every middleware, so the headers are set here.
        request_id = request_id_of(request)
        headers = {"X-Request-ID": request_id} if request_id else {}
        if no_store:
            headers["Cache-Control"] = "no-store"
        return problem_response(
            500,
            "Internal Server Error",
            "INTERNAL_ERROR",
            "An unexpected error occurred.",
            headers=headers,
            request_id=request_id,
        )

    if request_ids or no_store:
        app.add_middleware(_ReplyHeaders, request_ids=request_ids, no_store=no_store)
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
