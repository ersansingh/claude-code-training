"""End-to-end fixtures: black-box access to a running environment.

``BASE_URL`` (required) and credentials come only from the environment; nothing here imports
the app. Locally a missing target skips; CI sets ``QE_REQUIRE_TARGET=1`` so it fails instead.

Against the local stack each test signs in through the identity stand-in. A deployed
environment has no stand-in, so there a session per role comes from
``E2E_SESSION_COOKIE_<ROLE>`` and ``E2E_CSRF_TOKEN_<ROLE>``.

Implements: T-110, T-138
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from urllib.parse import urljoin

import httpx
import pytest

from common_testkit import base_url, require_env

USERS = {
    "merchandiser": "merchandiser",
    "merchandiser2": "merchandiser2",
    "data_steward": "steward",
    "auditor": "auditor",
    "data_engineer": "engineer",
}
SignIn = Callable[[str], dict[str, str]]


@pytest.fixture(scope="session")
def target() -> str:
    return base_url()


@pytest.fixture
def api(target: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=target, timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        yield client


def _cookie(response: httpx.Response, name: str) -> str:
    """Read from the header: a Secure cookie is not replayed over a local plain-HTTP stack."""
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            return header.split(";", 1)[0]
    raise AssertionError(f"no {name} cookie")


def _stub_sign_in(target: str, user: str) -> dict[str, str] | None:
    with httpx.Client(base_url=target, timeout=30.0) as client:
        login = client.get("/auth/login")
        location = login.headers.get("location", "")
        if not location.startswith("/stub-idp/"):
            return None
        state = _cookie(login, "__Host-ma_login")
        callback = client.get(f"{location}&user={user}").headers["location"]
        done = client.get(urljoin(target, callback), headers={"Cookie": state})
        assert done.status_code == 302, done.text
        session = _cookie(done, "__Host-ma_session")
        page = client.get(done.headers["location"], headers={"Cookie": session})
        token = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
        assert token, "the signed-in page holds no CSRF token"
        return {"Cookie": session, "X-CSRF-Token": token[1]}


@pytest.fixture(scope="session")
def sign_in(target: str) -> SignIn:
    """Headers of a fresh session for one role."""

    def headers(role: str) -> dict[str, str]:
        stub = _stub_sign_in(target, USERS[role])
        if stub is not None:
            return stub
        name = role.upper()
        return {
            "Cookie": require_env(f"E2E_SESSION_COOKIE_{name}"),
            "X-CSRF-Token": require_env(f"E2E_CSRF_TOKEN_{name}"),
        }

    return headers
