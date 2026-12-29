"""The built image end to end on the local Compose stack: migrate, seed, ingest, sign in, ask.

The model is the WireMock stub, so nothing is spent. The stack is removed afterwards.

Implements: T-140, T-147
"""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from common_testkit import require_docker

ROOT = Path(__file__).resolve().parents[4]
COMPOSE = ROOT / "deploy" / "merchandising-assistant" / "local" / "compose.yaml"
APP = "http://127.0.0.1:8005"


def _compose(*args: str) -> None:
    command = ["docker", "compose", "-f", str(COMPOSE), *args]
    subprocess.run(command, check=True, timeout=1200)  # noqa: S603 - fixed arguments


def _sign_in(client: httpx.Client) -> dict[str, str]:
    login = client.get("/auth/login")
    state = login.headers["set-cookie"].split(";", 1)[0]
    step = client.get(f"{login.headers['location']}&user=merchandiser").headers["location"]
    done = client.get(step, headers={"Cookie": state})
    session = next(h for h in done.headers.get_list("set-cookie") if h.startswith("__Host-ma_session="))
    cookie = session.split(";", 1)[0]
    page = client.get(done.headers["location"], headers={"Cookie": cookie})
    found = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
    assert found, "no CSRF token on the signed-in page"
    return {"Cookie": cookie, "X-CSRF-Token": found[1]}


@pytest.mark.docker
@pytest.mark.covers("EXIT-M3", "T-140", "NFR-07")
def test_the_built_image_answers_a_question_on_the_compose_stack():
    require_docker()
    try:
        _compose("up", "--build", "--detach", "--wait", "app")
        with httpx.Client(base_url=APP, timeout=30) as client:
            headers = _sign_in(client)
            deadline = time.monotonic() + 120
            while True:  # the worker's first cycle publishes the seeded files
                reply = client.post("/v1/questions", json={"question": "What were net sales?"}, headers=headers)
                assert reply.status_code == 200, reply.text
                if reply.json()["outcome"] == "answered" or time.monotonic() > deadline:
                    break
                time.sleep(10)
        assert reply.json()["outcome"] == "answered", reply.text
        assert reply.json()["figures"]
    finally:
        _compose("down", "--volumes")
