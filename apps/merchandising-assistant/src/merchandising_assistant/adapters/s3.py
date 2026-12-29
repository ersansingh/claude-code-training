"""Raw store on S3 (C-02): conditional put only, hash checked on read.

The client is any object with the boto3 S3 methods used here. Proven only against a fake
client so far; boto3 and LocalStack were not available.

Implements: T-105, T-131, T-136, FR-ING-03, SC-19, SC-20
"""

from __future__ import annotations

import builtins
import hashlib
from collections.abc import Iterator
from typing import Any

from merchandising_assistant.domain.errors import IntegrityError
from merchandising_assistant.domain.records import ObjectInfo

_CHUNK = 1024 * 1024


class S3RawStore:
    def __init__(self, client: Any, bucket: str) -> None:
        self._client, self._bucket = client, bucket

    def put(self, key: str, data: bytes) -> None:
        # IfNoneMatch="*" makes S3 refuse to overwrite an existing key.
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data, IfNoneMatch="*")

    def stat(self, prefix: str) -> builtins.list[ObjectInfo]:
        found: builtins.list[ObjectInfo] = []
        args: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
        while True:
            page = self._client.list_objects_v2(**args)
            found += [
                ObjectInfo(item["Key"], int(item["Size"]), str(item["ETag"]), item.get("LastModified"))
                for item in page.get("Contents", [])
            ]
            if not page.get("IsTruncated"):
                return sorted(found, key=lambda i: i.key)
            args["ContinuationToken"] = page["NextContinuationToken"]

    def get(self, key: str, sha256: str | None = None) -> bytes:
        data: bytes = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
            raise IntegrityError(f"raw object hash mismatch: {key}")
        return data

    def chunks(self, key: str) -> Iterator[bytes]:
        body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"]
        while piece := body.read(_CHUNK):
            yield piece

    def list(self, prefix: str) -> list[str]:
        keys: list[str] = []
        args: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
        while True:
            page = self._client.list_objects_v2(**args)
            keys += [item["Key"] for item in page.get("Contents", [])]
            if not page.get("IsTruncated"):
                return sorted(keys)
            args["ContinuationToken"] = page["NextContinuationToken"]

    # RawLinker (broker) and RawPurger (deletion job) each run under their own IAM role.
    def link(self, key: str, expires_seconds: int) -> str:
        url: str = self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": key, "ResponseContentDisposition": "attachment"},
            ExpiresIn=expires_seconds,
        )
        return url

    def replace(self, key: str, data: bytes) -> None:
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data)

    def versions(self, key: str) -> builtins.list[str]:
        found: builtins.list[tuple[bool, str]] = []
        args: dict[str, Any] = {"Bucket": self._bucket, "Prefix": key}
        while True:
            page = self._client.list_object_versions(**args)
            for entry in (*page.get("Versions", []), *page.get("DeleteMarkers", [])):
                if entry["Key"] == key:
                    found.append((entry["IsLatest"], entry["VersionId"]))
            if not page.get("IsTruncated"):
                return [v for _, v in sorted(found, key=lambda f: not f[0])]
            args["KeyMarker"] = page["NextKeyMarker"]
            args["VersionIdMarker"] = page["NextVersionIdMarker"]

    def read_version(self, key: str, version: str) -> bytes:
        data: bytes = self._client.get_object(Bucket=self._bucket, Key=key, VersionId=version)["Body"].read()
        return data

    def delete_version(self, key: str, version: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=key, VersionId=version)
