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

from merchandising_assistant.domain.errors import IntegrityError, ObjectChangedError
from merchandising_assistant.domain.records import ObjectInfo

_CHUNK = 1024 * 1024
# What S3 answers when an If-Match write finds another object, none, or a write in progress.
_REFUSED = ("PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey")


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

    def head(self, key: str) -> ObjectInfo | None:
        # From a listing, so that it compares exactly with what stat() says.
        return next((i for i in self.stat(key) if i.key == key), None)

    def replace(self, key: str, data: bytes, if_tag: str) -> str:
        try:
            reply = self._client.put_object(Bucket=self._bucket, Key=key, Body=data, IfMatch=if_tag)
        except Exception as exc:  # botocore's ClientError, matched by shape so boto3 stays optional
            if getattr(exc, "response", {}).get("Error", {}).get("Code") in _REFUSED:
                raise ObjectChangedError("the raw object changed before it could be rewritten") from None
            raise
        return str(reply["ETag"])

    def _data_versions(self, prefix: str) -> Iterator[dict[str, Any]]:
        """Delete markers hold no data, so only versions are listed."""
        args: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
        while True:
            page = self._client.list_object_versions(**args)
            yield from page.get("Versions", [])
            if not page.get("IsTruncated"):
                return
            args["KeyMarker"] = page["NextKeyMarker"]
            args["VersionIdMarker"] = page["NextVersionIdMarker"]

    def history_keys(self, prefix: str) -> builtins.list[str]:
        """Every key that still holds data, including one hidden behind a delete marker."""
        return sorted({entry["Key"] for entry in self._data_versions(prefix)})

    def versions(self, key: str) -> builtins.list[str]:
        found = [(e["IsLatest"], e["VersionId"]) for e in self._data_versions(key) if e["Key"] == key]
        return [v for _, v in sorted(found, key=lambda f: not f[0])]

    def read_version(self, key: str, version: str) -> bytes:
        data: bytes = self._client.get_object(Bucket=self._bucket, Key=key, VersionId=version)["Body"].read()
        return data

    def delete_version(self, key: str, version: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=key, VersionId=version)
