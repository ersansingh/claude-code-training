"""The web application: the operations of the API specification and the static assets.

Implements: T-109, T-128, T-129, T-130, FR-ASK-01, FR-PRIV-02, SC-03
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from common_api import health_router, install_problem_handlers
from merchandising_assistant import __version__
from merchandising_assistant.api.auth import HOME, ROLES, SESSION_COOKIE, Sessions
from merchandising_assistant.api.authz import record_denial, require
from merchandising_assistant.api.headers import install_security_headers
from merchandising_assistant.api.limits import Limits
from merchandising_assistant.api.problems import problem
from merchandising_assistant.api.routes import MAX_BODY_BYTES, ROUTES, Context, Route
from merchandising_assistant.api.services import WebServices
from merchandising_assistant.config import Environment, Settings, load_settings
from merchandising_assistant.domain.errors import AccessError, CsrfError, DomainError, UnauthenticatedError
from merchandising_assistant.observability import setup_logging
from merchandising_assistant.web.pages import WEB_DIR, Pages


def create_app(settings: Settings | None = None, services: WebServices | None = None) -> FastAPI:
    if services is None:
        # Imported here: wiring picks the adapters and imports this package's types.
        from merchandising_assistant.wiring import build_web

        services = build_web(settings or load_settings())
    settings = services.settings
    setup_logging(settings.log_level)
    docs = settings.environment in (Environment.LOCAL, Environment.DEV, Environment.TEST)
    app = FastAPI(
        title="Merchandising Assistant",
        version=__version__,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    install_problem_handlers(app)
    install_security_headers(app)
    app.include_router(health_router(lambda: {"version": __version__}))
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    if stub_routes := getattr(services.identity, "router", None):
        app.include_router(stub_routes())

    sessions, limits, pages = Sessions(services), Limits(services), Pages(services)

    def dispatch(route: Route, request: Request, body: bytes) -> Response:
        ctx = Context(
            services,
            sessions,
            limits,
            pages,
            route.operation,
            request.path_params,
            request.query_params,
            request.headers,
            request.cookies,
            body,
            str(request.base_url),
        )
        try:
            if route.roles:
                ctx.session = sessions.current(request.cookies.get(SESSION_COOKIE))
                if ctx.session is None:
                    if route.page:
                        return RedirectResponse("/auth/login", 302)
                    # The specification documents no 401 for signing out, only 403.
                    if route.operation == "signOut":
                        raise AccessError("there is no session to end")
                    raise UnauthenticatedError("sign in first")
                if route.operation == "getAskPage" and "merchandiser" not in ctx.session.roles:
                    return RedirectResponse(next(HOME[r] for r in ROLES if r in ctx.session.roles), 302)
                require(services, ctx.session, frozenset(route.roles), route.operation)
                if route.method not in ("GET", "HEAD"):
                    try:
                        sessions.check_csrf(ctx.session, request.headers.get("x-csrf-token"))
                    except CsrfError:
                        record_denial(services, ctx.session.subject, route.operation)
                        raise
            return route.handler(ctx)
        except DomainError as exc:
            raise problem(exc) from exc

    for route in ROUTES:
        if route.operation != "getHealth":
            app.add_api_route(
                route.path,
                _endpoint(route, dispatch),
                methods=[route.method],
                operation_id=route.operation,
                name=route.operation,
                response_model=None,
            )
    return app


async def _bounded_body(request: Request) -> bytes:
    """Stop reading just past the limit, before authentication: the rest is never held in memory,
    and ``Context.parse`` refuses the oversize body."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            break
    return bytes(body[: MAX_BODY_BYTES + 1])


def _endpoint(route: Route, dispatch):  # type: ignore[no-untyped-def]
    async def endpoint(request: Request) -> Response:
        body = await _bounded_body(request) if route.method not in ("GET", "HEAD") else b""
        result: Response = await run_in_threadpool(dispatch, route, request, body)
        return result

    return endpoint
