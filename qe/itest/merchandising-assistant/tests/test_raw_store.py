"""The S3 raw store against LocalStack."""

from __future__ import annotations

from typing import Any

import pytest

from merchandising_assistant.adapters.s3 import S3RawStore


@pytest.mark.docker
@pytest.mark.covers("T-105", "T-110", "SC-19")
def test_an_existing_raw_object_cannot_be_overwritten(localstack: Any) -> None:
    boto3 = pytest.importorskip("boto3", reason="BLOCKED: boto3 is not a locked dependency yet")
    endpoint = f"http://{localstack.get_container_host_ip()}:{localstack.get_exposed_port(4566)}"
    client = boto3.client(
        "s3", endpoint_url=endpoint, region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
    )
    client.create_bucket(Bucket="raw-itest")
    store = S3RawStore(client, "raw-itest")
    store.put("raw/pos/a", b"one")
    with pytest.raises(client.exceptions.ClientError):
        store.put("raw/pos/a", b"two")
    assert store.get("raw/pos/a") == b"one" and store.list("raw/") == ["raw/pos/a"]
