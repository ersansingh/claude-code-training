import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from common_api import PROBLEM_JSON, ProblemError, health_router, install_problem_handlers

pytestmark = pytest.mark.covers("T-034", "T-037", "FR-API-02", "FR-API-04")


class Body(BaseModel):
    name: str


def _client():
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(health_router(lambda: {"model": "m", "prompt_version": "1.0.0"}))

    @app.post("/things")
    async def create(body: Body) -> dict[str, str]:
        if body.name == "big":
            raise ProblemError(
                413,
                "File too large",
                "FILE_TOO_LARGE",
                "too big",
                "/problems/file-too-large",
                headers={"X-Limit": "30MB"},
            )
        if body.name == "crash":
            raise RuntimeError("secret internals GB82WEST12345698765432")
        return {"ok": body.name}

    return TestClient(app, raise_server_exceptions=False)


def test_health_is_public_and_reports_configuration():
    r = _client().get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "model": "m", "prompt_version": "1.0.0"}


def test_problem_error_becomes_problem_json():
    r = _client().post("/things", json={"name": "big"})
    assert r.status_code == 413
    assert r.headers["content-type"] == PROBLEM_JSON
    assert r.headers["x-limit"] == "30MB"
    assert r.json() == {
        "type": "/problems/file-too-large",
        "title": "File too large",
        "status": 413,
        "code": "FILE_TOO_LARGE",
        "detail": "too big",
    }


def test_validation_error_is_422_problem_with_field_errors():
    r = _client().post("/things", json={})
    assert r.status_code == 422
    assert r.headers["content-type"] == PROBLEM_JSON
    body = r.json()
    assert body["code"] == "INVALID_REQUEST"
    assert body["errors"][0]["field"] == "name"


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [("get", "/nope", 404, "NOT_FOUND"), ("delete", "/health", 405, "METHOD_NOT_ALLOWED")],
)
def test_framework_errors_are_problems(method, path, status, code):
    r = getattr(_client(), method)(path)
    assert r.status_code == status
    assert r.json()["code"] == code


def test_unhandled_error_is_generic_500_without_internals():
    r = _client().post("/things", json={"name": "crash"})
    assert r.status_code == 500
    assert r.json()["code"] == "INTERNAL_ERROR"
    assert "GB82WEST" not in r.text and "secret" not in r.text
