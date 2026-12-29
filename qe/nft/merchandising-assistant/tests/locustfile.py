"""Locust load profile. One tagged task per load scenario named in thresholds.yaml.

``ask`` needs a signed-in session: the identity stand-in where the target has it, otherwise
``NFT_SESSION_COOKIE`` and ``NFT_CSRF_TOKEN`` of a test merchandiser. Raise the target's rate
and daily limits for a load run (README), or the limiter is what gets measured.

Implements: T-147, NFR-04, NFR-06
"""

from __future__ import annotations

import os
import re

from locust import HttpUser, between, tag, task
from locust.exception import StopUser

QUESTIONS = (
    "What were net sales?",
    "What were net sales for store S001?",
    "What were net sales for product P100?",
    "What were net sales for store S002?",
)


def _cookie(header: str, name: str) -> str:
    found = re.search(rf"(?:^|,\s*){re.escape(name)}=[^;,]+", header)
    return found[0].lstrip(", ") if found else ""


class ServiceUser(HttpUser):
    wait_time = between(0.5, 2.0)
    _headers: dict[str, str] | None = None
    _asked = 0

    @tag("health")
    @task
    def health(self) -> None:
        self.client.get("/health", name="health")

    @tag("ask")
    @task
    def ask(self) -> None:
        headers = self._headers or self._sign_in()
        question = QUESTIONS[self._asked % len(QUESTIONS)]
        self._asked += 1
        self.client.post("/v1/questions", json={"question": question}, headers=headers, name="ask")

    def _sign_in(self) -> dict[str, str]:
        cookie, token = os.environ.get("NFT_SESSION_COOKIE", ""), os.environ.get("NFT_CSRF_TOKEN", "")
        if not (cookie and token):
            cookie, token = self._stub_session()
        # Sent as a header: a Secure cookie is not replayed over a local plain-HTTP stack.
        self._headers = {"Cookie": cookie, "X-CSRF-Token": token}
        return self._headers

    def _stub_session(self) -> tuple[str, str]:
        login = self.client.get("/auth/login", name="sign-in", allow_redirects=False)
        location = login.headers.get("location", "")
        if not location.startswith("/stub-idp/"):
            raise StopUser("set NFT_SESSION_COOKIE and NFT_CSRF_TOKEN: the target has no identity stand-in")
        state = _cookie(login.headers.get("set-cookie", ""), "__Host-ma_login")
        step = self.client.get(f"{location}&user=merchandiser", name="sign-in", allow_redirects=False)
        done = self.client.get(
            step.headers["location"], name="sign-in", headers={"Cookie": state}, allow_redirects=False
        )
        session = _cookie(done.headers.get("set-cookie", ""), "__Host-ma_session")
        page = self.client.get(done.headers["location"], name="sign-in", headers={"Cookie": session})
        match = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
        if not match:
            raise StopUser("no CSRF token on the signed-in page")
        return session, match[1]
