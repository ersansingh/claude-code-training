"""The operations of the API specification, each with the roles allowed to call it.

One table declares them, so a route cannot exist without a declared role. Authentication,
role and CSRF are checked before any input is parsed.

Implements: T-128, T-129, T-130, T-131, T-132, T-133, T-134, FR-ASK-01, FR-ASK-02, FR-ASK-04,
FR-ASK-05, FR-LIN-01, FR-LIN-02, FR-LIN-03, FR-PRIV-02, FR-DQ-07, FR-ING-05, FR-ING-06
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, TypeVar

from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ValidationError

from common_logging import log_event
from merchandising_assistant.api import schemas
from merchandising_assistant.api.auth import HOME, LOGIN_COOKIE, ROLES, SESSION_COOKIE, Sessions
from merchandising_assistant.api.authz import require_owner
from merchandising_assistant.api.limits import Limits
from merchandising_assistant.api.problems import invalid
from merchandising_assistant.api.services import WebServices
from merchandising_assistant.domain.errors import (
    FeedbackDisabledError,
    NotFoundError,
    SignInError,
    StateConflictError,
)
from merchandising_assistant.domain.models import ProvenanceRecord
from merchandising_assistant.domain.records import (
    BlockedLoad,
    Feedback,
    QuarantineItem,
    Session,
    WorkKind,
    WorkRequest,
)
from merchandising_assistant.privacy.masking import mask_counted
from merchandising_assistant.web.pages import Pages

_log = logging.getLogger(__name__)
_Model = TypeVar("_Model", bound=BaseModel)
MAX_BODY_BYTES = 65_536
BACKFILLS: tuple[WorkKind, ...] = ("backfill",)


@dataclass
class Context:
    """One request, after authentication."""

    services: WebServices
    sessions: Sessions
    limits: Limits
    pages: Pages
    operation: str
    path: Mapping[str, str]
    query: Mapping[str, str]
    headers: Mapping[str, str]
    cookies: Mapping[str, str]
    body: bytes
    base_url: str
    session: Session | None = None

    @property
    def user(self) -> Session:
        assert self.session is not None  # noqa: S101 - only public routes lack a session
        return self.session

    def parse(self, model: type[_Model]) -> _Model:
        if len(self.body) > MAX_BODY_BYTES:
            raise invalid("body", "too large")
        try:
            data = json.loads(self.body or b"null")
        except (ValueError, RecursionError):
            raise invalid("body", "not valid JSON") from None
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            first = exc.errors()[0]
            raise invalid(".".join(str(p) for p in first["loc"]) or "body", str(first["msg"])) from None

    def redirect_uri(self) -> str:
        return self.services.settings.oidc_redirect_uri or f"{self.base_url}auth/callback"


Handler = Callable[[Context], Response]


@dataclass(frozen=True)
class Route:
    operation: str
    method: str
    path: str
    roles: tuple[str, ...]  # empty: public
    handler: Handler
    page: bool = field(default=False)


def _json(body: Any, status: int = 200, location: str | None = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Location": location} if location else None)


def _path_id(ctx: Context, name: str) -> str:
    value = ctx.path[name]
    if not 1 <= len(value) <= 64:
        raise NotFoundError("no such resource")
    return value


# --- paging ----------------------------------------------------------------------------


def _decode_cursor(value: str) -> list[str]:
    try:
        key = json.loads(base64.urlsafe_b64decode(value.encode("ascii")))
    except (ValueError, binascii.Error):
        raise invalid("cursor", "not a cursor") from None
    if not isinstance(key, list) or len(key) != 2 or not all(isinstance(k, str) for k in key):
        raise invalid("cursor", "not a cursor")
    return key


def _encode_cursor(key: tuple[str, str]) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(key)).encode()).decode()


def _limit(ctx: Context) -> int:
    raw = ctx.query.get("limit", "25")
    if not (raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 100):
        raise invalid("limit", "must be 1 to 100")
    return int(raw)


def _page[T](
    ctx: Context,
    items: list[T],
    key: Callable[[T], tuple[str, str]],
    body: Callable[[T], Any],
    newest_first: bool = False,
) -> JSONResponse:
    limit = _limit(ctx)
    ordered = sorted(items, key=key, reverse=newest_first)
    if ctx.query.get("cursor"):
        after = tuple(_decode_cursor(ctx.query["cursor"]))
        ordered = [i for i in ordered if (key(i) < after if newest_first else key(i) > after)]
    page = ordered[:limit]
    cursor = _encode_cursor(key(page[-1])) if len(ordered) > limit else None
    return _json({"items": [body(i) for i in page], "next_cursor": cursor})


def _status(ctx: Context, allowed: tuple[str, ...]) -> str:
    value = ctx.query.get("status", allowed[0])
    if value not in allowed:
        raise invalid("status", f"must be one of {', '.join(allowed)}")
    return value


# --- sign-in ---------------------------------------------------------------------------


def start_sign_in(ctx: Context) -> Response:
    # Before the login row is written. The load balancer appends the caller's address last.
    forwarded = ctx.headers.get("x-forwarded-for", "")
    ctx.limits.sign_in(forwarded.rsplit(",", 1)[-1].strip())
    url, cookie = ctx.sessions.start_login(ctx.redirect_uri())
    response = RedirectResponse(url, 302)
    response.set_cookie(LOGIN_COOKIE, cookie, max_age=600, path="/", secure=True, httponly=True, samesite="lax")
    return response


def complete_sign_in(ctx: Context) -> Response:
    code, state = ctx.query.get("code"), ctx.query.get("state")
    if ctx.query.get("error") or not code or not state or len(code) > 4096 or len(state) > 4096:
        raise SignInError("the identity provider did not return a code")
    cookie, session = ctx.sessions.complete_login(code, state, ctx.cookies.get(LOGIN_COOKIE), ctx.redirect_uri())
    home = next(HOME[r] for r in ROLES if r in session.roles)
    response = RedirectResponse(home, 302)
    response.set_cookie(SESSION_COOKIE, cookie, path="/", secure=True, httponly=True, samesite="lax")
    response.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return response


def sign_out(ctx: Context) -> Response:
    ctx.sessions.end(ctx.user)
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return response


# --- questions and answers --------------------------------------------------------------


def ask_question(ctx: Context) -> Response:
    request = ctx.parse(schemas.QuestionRequest)
    ctx.limits.question(ctx.user.subject)
    answer = ctx.services.ask.ask(request.question, ctx.user.subject, ctx.limits.spend)
    return _json(schemas.answer_body(answer.record, None))


def _answer(ctx: Context) -> ProvenanceRecord:
    record = ctx.services.store.answer(_path_id(ctx, "answerId"))
    if record is None:
        raise NotFoundError("no such answer")
    return record


def _summaries(ctx: Context, records: list[ProvenanceRecord]) -> dict[str, Feedback]:
    return ctx.services.store.feedback([r.answer_id for r in records])


def list_answers(ctx: Context) -> Response:
    limit = _limit(ctx)
    before = None
    if ctx.query.get("cursor"):
        created, answer_id = _decode_cursor(ctx.query["cursor"])
        try:
            before = (datetime.fromisoformat(created), answer_id)
        except ValueError:
            raise invalid("cursor", "not a cursor") from None
    owner = None if "auditor" in ctx.user.roles else ctx.user.subject
    found = ctx.services.store.answers(owner, before, limit + 1)
    page = found[:limit]
    marked = _summaries(ctx, page)
    cursor = _encode_cursor((page[-1].created_at.isoformat(), page[-1].answer_id)) if len(found) > limit else None
    items = [schemas.summary_body(r, r.answer_id in marked) for r in page]
    return _json({"items": items, "next_cursor": cursor})


def get_answer(ctx: Context) -> Response:
    record = _answer(ctx)
    if "auditor" not in ctx.user.roles:
        require_owner(ctx.services, ctx.user, record.user_subject, ctx.operation)
    return _json(schemas.answer_body(record, _summaries(ctx, [record]).get(record.answer_id)))


def mark_answer_wrong(ctx: Context) -> Response:
    if not ctx.services.settings.feedback_enabled:
        raise FeedbackDisabledError("feedback is switched off")
    request = ctx.parse(schemas.FeedbackRequest)
    record = _answer(ctx)
    require_owner(ctx.services, ctx.user, record.user_subject, ctx.operation)
    comment = None
    if request.comment is not None:
        comment, hits = mask_counted(request.comment)
        if hits:
            log_event(_log, "redaction_hit", kind="comment", count=hits)
    feedback = Feedback(record.answer_id, comment, ctx.services.clock.now())
    ctx.services.store.save_feedback(feedback)
    log_event(_log, "answer_marked_wrong", answer_id=record.answer_id, count=1)  # AI quality signal
    return _json(schemas.feedback_body(feedback))


def get_provenance(ctx: Context) -> Response:
    record = _answer(ctx)
    return _json(schemas.provenance_body(record, ctx.services.store.lineage_entries()))


# --- broker requests --------------------------------------------------------------------


def _new_request(ctx: Context, kind: WorkKind, target: str, payload: Mapping[str, Any]) -> WorkRequest:
    now = ctx.services.clock.now()
    return WorkRequest(f"wr_{secrets.token_hex(12)}", kind, target, ctx.user.subject, now, dict(payload))


def _own_request(ctx: Context, name: str, kind: WorkKind) -> WorkRequest:
    request = ctx.services.store.work_request(_path_id(ctx, name))
    if request is None or request.kind != kind:
        raise NotFoundError("no such request")
    return request


def request_trace(ctx: Context) -> Response:
    record = _answer(ctx)
    settings = ctx.services.settings
    ctx.limits.daily(ctx.user.subject, "trace", settings.trace_daily_user, settings.trace_daily_total)
    request = _new_request(ctx, "trace", record.answer_id, {})
    ctx.services.store.add_requests([request], lambda _: False)
    log_event(_log, "trace_requested", answer_id=record.answer_id, count=1)
    return _json(schemas.trace_body(request, [], None), 202, f"/v1/traces/{request.request_id}")


def get_trace(ctx: Context) -> Response:
    request = _own_request(ctx, "traceId", "trace")
    limit = _limit(ctx)
    start = 0
    if ctx.query.get("cursor"):
        kind, offset = _decode_cursor(ctx.query["cursor"])
        if kind != "offset" or not (offset.isascii() and offset.isdigit() and len(offset) <= 9):
            raise invalid("cursor", "not a cursor")
        start = int(offset)
    items = request.result.get("items", [])
    cursor = _encode_cursor(("offset", str(start + limit))) if start + limit < len(items) else None
    return _json(schemas.trace_body(request, list(items[start : start + limit]), cursor))


def _supplier_files(ctx: Context) -> set[str]:
    """Files a steward can see in the queues; anything else is not found here."""
    seen: list[BlockedLoad | QuarantineItem] = [*ctx.services.desk.blocked_loads(), *ctx.services.desk.items()]
    return {x.raw_object_id for x in seen if x.dataset.startswith("supplier_offer:")}


def request_supplier_file(ctx: Context) -> Response:
    file_id = _path_id(ctx, "fileId")
    if file_id not in _supplier_files(ctx):
        raise NotFoundError("no such supplier file")
    settings = ctx.services.settings
    ctx.limits.daily(ctx.user.subject, "retrieval", settings.retrieval_daily_user, settings.retrieval_daily_total)
    request = _new_request(ctx, "retrieval", file_id, {})
    ctx.services.store.add_requests([request], lambda _: False)
    log_event(_log, "retrieval_requested", count=1)
    body = schemas.retrieval_body(request, ctx.services.clock.now())
    return _json(body, 202, f"/v1/review/retrievals/{request.request_id}")


def get_supplier_file_retrieval(ctx: Context) -> Response:
    request = _own_request(ctx, "retrievalId", "retrieval")
    require_owner(ctx.services, ctx.user, request.requested_by, ctx.operation)
    return _json(schemas.retrieval_body(request, ctx.services.clock.now()))


# --- steward review ---------------------------------------------------------------------


def list_blocked_loads(ctx: Context) -> Response:
    status = _status(ctx, ("blocked", "replay_pending", "resolved"))
    loads = [x for x in ctx.services.desk.blocked_loads() if x.status == status]
    return _page(ctx, loads, lambda x: (x.blocked_at.isoformat(), x.load_id), schemas.blocked_body)


def get_blocked_load(ctx: Context) -> Response:
    load_id = _path_id(ctx, "loadId")
    for load in ctx.services.desk.blocked_loads():
        if load.load_id == load_id:
            return _json(schemas.blocked_body(load))
    raise NotFoundError("no such load")


def replay_blocked_load(ctx: Context) -> Response:
    load = ctx.services.desk.replay(_path_id(ctx, "loadId"), ctx.user.subject)
    return _json(schemas.blocked_body(load), 202, f"/v1/review/blocked-loads/{load.load_id}")


def _quarantined(ctx: Context) -> list[QuarantineItem]:
    return [i for i in ctx.services.desk.items() if i.kind != "late"]


def _item_key(item: QuarantineItem) -> tuple[str, str]:
    return item.created_at.isoformat(), item.item_id


def list_quarantine_items(ctx: Context) -> Response:
    status = _status(ctx, ("open", "correction_pending", "resolved", "superseded"))
    items = [i for i in _quarantined(ctx) if i.status == status]
    return _page(ctx, items, _item_key, lambda i: schemas.item_body(i, ctx.services.contracts))


def get_quarantine_item(ctx: Context) -> Response:
    item_id = _path_id(ctx, "itemId")
    for item in _quarantined(ctx):
        if item.item_id == item_id:
            return _json(schemas.item_body(item, ctx.services.contracts))
    raise NotFoundError("no such record")


def correct_quarantine_item(ctx: Context) -> Response:
    request = ctx.parse(schemas.CorrectionRequest)
    values = {
        k: "" if v is None else str(v).lower() if isinstance(v, bool) else str(v) for k, v in request.values.items()
    }
    item = ctx.services.desk.correct(_path_id(ctx, "itemId"), values, request.reason, ctx.user.subject)
    location = f"/v1/review/quarantine-items/{item.item_id}"
    return _json(schemas.item_body(item, ctx.services.contracts), 202, location)


def list_late_records(ctx: Context) -> Response:
    status = _status(ctx, ("held", "release_pending", "released", "rejected"))
    items = [i for i in ctx.services.desk.items() if i.kind == "late" and i.status == status]
    return _page(ctx, items, _item_key, lambda i: schemas.late_body(i, ctx.services.contracts))


def decide_late_records(ctx: Context) -> Response:
    request = ctx.parse(schemas.LateDecisionRequest)
    items = ctx.services.desk.decide_late(request.record_ids, request.decision, request.reason, ctx.user.subject)
    return _json({"records": [schemas.late_body(i, ctx.services.contracts) for i in items]}, 202)


def list_entity_matches(ctx: Context) -> Response:
    status = _status(ctx, ("pending", "merged", "kept_separate"))
    names = ctx.pages.match_names()
    found = [(m, s) for m, s in ctx.services.desk.matches() if s == status]
    return _page(ctx, found, lambda x: (x[0].match_id, ""), lambda x: ctx.pages.match_body(x[0], x[1], names))


def decide_entity_match(ctx: Context) -> Response:
    request = ctx.parse(schemas.MatchDecisionRequest)
    match, status = ctx.services.desk.decide_match(
        _path_id(ctx, "matchId"), request.decision, request.reason, ctx.user.subject
    )
    return _json(ctx.pages.match_body(match, status, ctx.pages.match_names()))


# --- backfills --------------------------------------------------------------------------


def request_backfill(ctx: Context) -> Response:
    wanted = ctx.parse(schemas.BackfillRequest)
    start, end = wanted.start_date.isoformat(), wanted.end_date.isoformat()
    payload = {"source_system": wanted.source_system, "start_date": start, "end_date": end}
    request = _new_request(ctx, "backfill", "", payload)
    request = replace(request, target_id=request.request_id)

    def overlaps(pending: Any) -> bool:
        return any(
            r.payload["source_system"] == wanted.source_system
            and r.payload["start_date"] <= end
            and start <= r.payload["end_date"]
            for r in pending
        )

    try:
        ctx.services.store.add_requests([request], overlaps)
    except StateConflictError:
        raise StateConflictError("an unfinished backfill covers part of this range") from None
    return _json(schemas.backfill_body(request), 202, f"/v1/backfills/{request.request_id}")


def list_backfills(ctx: Context) -> Response:
    found = ctx.services.store.work_requests(BACKFILLS)
    return _page(
        ctx, found, lambda r: (r.created_at.isoformat(), r.request_id), schemas.backfill_body, newest_first=True
    )


def get_backfill(ctx: Context) -> Response:
    return _json(schemas.backfill_body(_own_request(ctx, "backfillId", "backfill")))


# --- pages ------------------------------------------------------------------------------


def ask_page(ctx: Context) -> Response:
    return ctx.pages.ask(ctx.user)


def review_page(ctx: Context) -> Response:
    return ctx.pages.review(ctx.user)


def audit_page(ctx: Context) -> Response:
    answer_id = ctx.query.get("answer_id")
    return ctx.pages.audit(ctx.user, answer_id[:64] if answer_id else None)


def operations_page(ctx: Context) -> Response:
    return ctx.pages.operations(ctx.user)


def health(ctx: Context) -> Response:
    raise AssertionError("served by common_api.health_router")


_ALL = ROLES
_M, _S, _A, _E = ("merchandiser",), ("data_steward",), ("auditor",), ("data_engineer",)
_MA = ("merchandiser", "auditor")
_REVIEW = "/v1/review"

ROUTES: tuple[Route, ...] = (
    Route("getHealth", "GET", "/health", (), health),
    Route("startSignIn", "GET", "/auth/login", (), start_sign_in),
    Route("completeSignIn", "GET", "/auth/callback", (), complete_sign_in),
    Route("signOut", "POST", "/auth/logout", _ALL, sign_out),
    Route("getAskPage", "GET", "/", _M, ask_page, page=True),
    Route("getReviewPage", "GET", "/review", _S, review_page, page=True),
    Route("getAuditPage", "GET", "/audit", _A, audit_page, page=True),
    Route("getOperationsPage", "GET", "/operations", _E, operations_page, page=True),
    Route("askQuestion", "POST", "/v1/questions", _M, ask_question),
    Route("listAnswers", "GET", "/v1/answers", _MA, list_answers),
    Route("getAnswer", "GET", "/v1/answers/{answerId}", _MA, get_answer),
    Route("markAnswerWrong", "PUT", "/v1/answers/{answerId}/feedback", _M, mark_answer_wrong),
    Route("getProvenance", "GET", "/v1/answers/{answerId}/provenance", _A, get_provenance),
    Route("requestTrace", "POST", "/v1/answers/{answerId}/traces", _A, request_trace),
    Route("getTrace", "GET", "/v1/traces/{traceId}", _A, get_trace),
    Route("listBlockedLoads", "GET", f"{_REVIEW}/blocked-loads", _S, list_blocked_loads),
    Route("getBlockedLoad", "GET", f"{_REVIEW}/blocked-loads/{{loadId}}", _S, get_blocked_load),
    Route("replayBlockedLoad", "POST", f"{_REVIEW}/blocked-loads/{{loadId}}/replays", _S, replay_blocked_load),
    Route("listQuarantineItems", "GET", f"{_REVIEW}/quarantine-items", _S, list_quarantine_items),
    Route("getQuarantineItem", "GET", f"{_REVIEW}/quarantine-items/{{itemId}}", _S, get_quarantine_item),
    Route(
        "correctQuarantineItem",
        "POST",
        f"{_REVIEW}/quarantine-items/{{itemId}}/corrections",
        _S,
        correct_quarantine_item,
    ),
    Route("listLateRecords", "GET", f"{_REVIEW}/late-records", _S, list_late_records),
    Route("decideLateRecords", "POST", f"{_REVIEW}/late-records/decisions", _S, decide_late_records),
    Route("listEntityMatches", "GET", f"{_REVIEW}/entity-matches", _S, list_entity_matches),
    Route("decideEntityMatch", "POST", f"{_REVIEW}/entity-matches/{{matchId}}/decision", _S, decide_entity_match),
    Route("requestSupplierFile", "POST", f"{_REVIEW}/supplier-files/{{fileId}}/retrievals", _S, request_supplier_file),
    Route("getSupplierFileRetrieval", "GET", f"{_REVIEW}/retrievals/{{retrievalId}}", _S, get_supplier_file_retrieval),
    Route("requestBackfill", "POST", "/v1/backfills", _E, request_backfill),
    Route("listBackfills", "GET", "/v1/backfills", _E, list_backfills),
    Route("getBackfill", "GET", "/v1/backfills/{backfillId}", _E, get_backfill),
)
