"""Freshness and 3x volume, black box: write change files the way DMS does, then ask the API
until the answer's as-of time covers them.

Needs ``BASE_URL`` and a place to write that the target's worker reads: ``NFT_RAW_DIR`` (a
local stack) or ``NFT_RAW_BUCKET`` (with ``AWS_ENDPOINT_URL`` for LocalStack). The default
volume is three times the assumed 180,000 sale lines a day; ``NFT_VOLUME_LINES`` lowers it
for a smoke run, which then says nothing about NFR-05. All data is synthetic.

Implements: T-147, NFR-01, NFR-05
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
import pytest

from common_testkit import base_url, check_thresholds, load_thresholds, require_env

SUITE = Path(__file__).resolve().parents[1]
THRESHOLDS = {t.metric: t for t in load_thresholds(SUITE / "thresholds.yaml")}
DAILY_LINES = 180_000  # data strategy assumption: 60 stores
LINES_PER_FILE = 100_000  # stays under the 50 MB file limit
Writer = Callable[[str, bytes], None]


def _writer() -> Writer:
    if folder := os.environ.get("NFT_RAW_DIR"):

        def to_folder(key: str, data: bytes) -> None:
            path = Path(folder) / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        return to_folder
    bucket = require_env("NFT_RAW_BUCKET")
    boto3 = pytest.importorskip("boto3")
    client = boto3.client("s3", endpoint_url=os.environ.get("AWS_ENDPOINT_URL"))

    def to_bucket(key: str, data: bytes) -> None:
        client.put_object(Bucket=bucket, Key=key, Body=data)

    return to_bucket


def _encode(rows: list[dict[str, Any]], suffix: str) -> bytes:
    if suffix == ".jsonl":  # accepted by local and CI targets only
        return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode("utf-8")
    arrow = pytest.importorskip("pyarrow")
    parquet = pytest.importorskip("pyarrow.parquet")
    sink = io.BytesIO()
    parquet.write_table(arrow.Table.from_pylist(rows), sink)
    return sink.getvalue()


def publish_volume(write: Writer, lines: int, committed: datetime) -> None:
    """Change files in the DMS layout: raw/<source>/<table>/YYYY/MM/DD/<name>, with no marker."""
    suffix = os.environ.get("NFT_RAW_SUFFIX", ".jsonl")
    day = (committed - timedelta(days=1)).date().isoformat()
    run = uuid.uuid4().hex[:8]
    first = int(committed.timestamp() * 1000)
    for start in range(0, lines, LINES_PER_FILE):
        rows = [
            {
                "Op": "I",
                "commit_time": committed.isoformat(),
                "source_position": first + n,
                "sale_id": f"NFT-{run}-{n}",
                "line_no": 1,
                "store_id": f"S00{n % 3 + 1}",
                "product_id": f"P{n % 5 + 1}00",
                "quantity": "1",
                "net_amount": "1.00",
                "event_date": day,
            }
            for n in range(start, min(start + LINES_PER_FILE, lines))
        ]
        key = f"raw/pos/sale_line/{committed:%Y/%m/%d}/nft-{run}-{start:07d}{suffix}"
        write(key, _encode(rows, suffix))


def _headers(client: httpx.Client) -> dict[str, str]:
    cookie, token = os.environ.get("NFT_SESSION_COOKIE", ""), os.environ.get("NFT_CSRF_TOKEN", "")
    if cookie and token:
        return {"Cookie": cookie, "X-CSRF-Token": token}
    login = client.get("/auth/login")
    location = login.headers.get("location", "")
    if not location.startswith("/stub-idp/"):
        require_env("NFT_SESSION_COOKIE")
        require_env("NFT_CSRF_TOKEN")
    state = login.headers["set-cookie"].split(";", 1)[0]
    step = client.get(f"{location}&user=merchandiser").headers["location"]
    done = client.get(urljoin(str(client.base_url), step), headers={"Cookie": state})
    session = next(h for h in done.headers.get_list("set-cookie") if h.startswith("__Host-ma_session=")).split(";")[0]
    page = client.get(done.headers["location"], headers={"Cookie": session})
    found = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
    assert found, "no CSRF token on the signed-in page"
    return {"Cookie": session, "X-CSRF-Token": found[1]}


def _sales_as_of(client: httpx.Client, headers: dict[str, str]) -> datetime | None:
    reply = client.post("/v1/questions", json={"question": "What were net sales?"}, headers=headers)
    if reply.status_code != 200:
        return None
    stamps = [d["as_of"] for d in reply.json()["datasets"] if d["dataset"] == "sales"]
    return datetime.fromisoformat(stamps[0]) if stamps else None


@pytest.mark.covers("T-147", "NFR-01", "NFR-05")
def test_three_times_the_daily_volume_is_published_within_the_freshness_target():
    target, write = base_url(), _writer()
    lines = int(os.environ.get("NFT_VOLUME_LINES", str(DAILY_LINES * int(THRESHOLDS["volume_factor"].min or 0))))
    limit = THRESHOLDS["freshness_seconds"].max or 0
    with httpx.Client(base_url=target, timeout=60.0) as client:
        headers = _headers(client)
        committed = datetime.now(UTC).replace(microsecond=0)
        started = time.monotonic()
        publish_volume(write, lines, committed)
        seen = None
        while time.monotonic() - started <= limit:
            seen = _sales_as_of(client, headers)
            if seen is not None and seen >= committed:
                break
            time.sleep(10)  # stays under the default per-user rate limit
    elapsed = time.monotonic() - started
    assert seen is not None and seen >= committed, f"{lines} lines not visible after {elapsed:.0f} s (as of {seen})"
    violations = check_thresholds([THRESHOLDS["freshness_seconds"]], {"freshness_seconds": elapsed})
    assert not violations, "; ".join(str(v) for v in violations)
