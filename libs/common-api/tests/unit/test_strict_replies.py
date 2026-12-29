"""The opt-in rules for APIs whose input is sensitive (T-204)."""

import re

import pytest
from fastapi import FastAPI, Header
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request

from common_api import PROBLEM_JSON, ProblemError, health_router, install_problem_handlers, request_id_of

pytestmark = pytest.mark.covers("T-204", "SC-07")

NAME, VALUE = "MARKER_FIELD_jane_roe", "MARKER_VALUE_000-00-0000"
REQUEST_ID = re.compile(r"req_[0-9a-f]{32}")


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=5, pattern="^[a-z]*$")


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    encounter_id: str
    items: list[Item] = Field(default=[], max_length=2)
    notes: dict[str, int] = {}


def _app(**options):
    app = FastAPI()

    @app.middleware("http")
    async def refuse(request, call_next):
        if "x-refuse" in request.headers:
            return PlainTextResponse("refused", 403)
        return await call_next(request)

    install_problem_handlers(app, **options)
    app.include_router(health_router(dict))

    @app.post("/orders")
    async def create(body: Order, limit: int = 1, x_count: int = Header(1)) -> dict[str, str]:
        if body.encounter_id == "problem":
            raise ProblemError(409, "Conflict", "STATE_CONFLICT", headers={"Cache-Control": "public"})
        if body.encounter_id == "crash":
            raise RuntimeError(VALUE)
        return {"ok": "yes"}

    return app


@pytest.fixture
def client():
    app = _app(request_ids=True, no_store=True, fixed_validation_text=True)
    return TestClient(app, raise_server_exceptions=False)


def _replies(client):
    ok = {"encounter_id": "e"}
    return {
        200: client.get("/health"),
        404: client.get("/nope"),
        405: client.delete("/health"),
        403: client.get("/health", headers={"x-refuse": "1"}),
        409: client.post("/orders", json={"encounter_id": "problem"}),
        422: client.post("/orders", json={**ok, NAME: VALUE}),
        500: client.post("/orders", json={"encounter_id": "crash"}),
    }


def test_every_reply_has_a_request_id_and_is_not_stored(client):
    replies = _replies(client)
    for status, reply in replies.items():
        assert reply.status_code == status
        assert REQUEST_ID.fullmatch(reply.headers["X-Request-ID"]), status
        assert reply.headers.get_list("Cache-Control") == ["no-store"], status
        if reply.headers["content-type"] == PROBLEM_JSON:
            assert reply.json()["request_id"] == reply.headers["X-Request-ID"]
    assert len({reply.headers["X-Request-ID"] for reply in replies.values()}) == len(replies)


def test_a_request_id_sent_by_the_caller_is_not_used(client):
    reply = client.get("/health", headers={"X-Request-ID": VALUE})
    assert VALUE not in str(reply.headers)


@pytest.mark.parametrize(
    ("body", "field", "message"),
    [
        ({NAME: VALUE}, "body", "An unknown field is not allowed here."),
        ({"items": [{"text": "a"}, {"text": "a", NAME: VALUE}]}, "items.1", "An unknown field is not allowed here."),
        ({"notes": {NAME: VALUE}}, "notes", "This value is not valid."),
        ({"items": [{"text": VALUE}]}, "items.0.text", "This value is too long."),
        ({"items": [{"text": "A"}]}, "items.0.text", "This value does not have the required format."),
        ({"items": [{"text": "a"}] * 3}, "items", "This list has too many items."),
        ({"items": VALUE}, "items", "This value is not valid."),
        # A known name in the wrong place is still an unknown field there.
        ({"text": VALUE}, "body", "An unknown field is not allowed here."),
    ],
)
def test_a_422_names_the_contract_field_and_repeats_no_input(client, body, field, message):
    reply = client.post("/orders", json={"encounter_id": "e", **body})
    assert reply.status_code == 422
    assert reply.json()["errors"] == [{"field": field, "message": message}]
    assert NAME not in reply.text and VALUE not in reply.text


@pytest.mark.parametrize(
    ("request_args", "field", "message"),
    [
        ({"json": {}}, "encounter_id", "This field is required."),
        (
            {"content": f'{{"{NAME}": {VALUE}', "headers": {"content-type": "application/json"}},
            "body",
            "The body is not valid JSON.",
        ),
        ({"content": f'{{"{NAME}": {VALUE}'}, "body", "This value is not valid."),
        ({"json": {"encounter_id": "e"}, "params": {"limit": VALUE}}, "limit", "This value is not valid."),
        ({"json": {"encounter_id": "e"}, "headers": {"x-count": VALUE}}, "x-count", "This value is not valid."),
    ],
)
def test_missing_fields_bad_json_and_bad_parameters_get_fixed_text(client, request_args, field, message):
    reply = client.post("/orders", **request_args)
    assert reply.status_code == 422
    assert reply.json()["errors"] == [{"field": field, "message": message}]
    assert NAME not in reply.text and VALUE not in reply.text


def test_each_option_works_alone():
    only_ids = TestClient(_app(request_ids=True)).get("/health")
    assert "X-Request-ID" in only_ids.headers and "Cache-Control" not in only_ids.headers
    only_no_store = TestClient(_app(no_store=True), raise_server_exceptions=False)
    for reply in (only_no_store.get("/health"), only_no_store.post("/orders", json={"encounter_id": "crash"})):
        assert reply.headers["Cache-Control"] == "no-store" and "X-Request-ID" not in reply.headers


def test_with_the_options_off_replies_are_what_they_were():
    client = TestClient(_app(), raise_server_exceptions=False)
    for reply in _replies(client).values():
        assert "X-Request-ID" not in reply.headers
        assert reply.headers.get("Cache-Control") in (None, "public")
        assert "request_id" not in reply.text
    unknown = client.post("/orders", json={"encounter_id": "e", NAME: VALUE}).json()["errors"][0]
    assert unknown == {"field": NAME, "message": "Extra inputs are not permitted"}


def test_start_up_passes_through_and_a_request_without_an_id_has_none():
    with TestClient(_app(request_ids=True)):  # start-up and shut-down use the "lifespan" type
        assert request_id_of(Request({"type": "http"})) is None
