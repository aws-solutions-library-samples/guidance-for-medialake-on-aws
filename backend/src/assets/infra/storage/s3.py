"""S3 adapter for :class:`domain.storage.StorageProvider`, scoped by storage root.

The client is pinned to ``root.locator.region``, the Region the connector recorded when
it was created, with SigV4 and virtual-hosted addressing. There is no bucket-Region
lookup and no fallback to this deployment's Region: a URL signed for the wrong Region
fails or redirects, and the root already knows the right one.

Credentials come from a ``session_for(root)`` callable. The default is the function's
own role; per-root delivery roles plug in there without changing
any caller. The callable should return the same session object for the same
credentials, since clients are cached per session.

Every call runs :func:`domain.storage.check_access` (or ``check_prefix``) first, so an
out-of-scope key never reaches S3.
"""

from __future__ import annotations

import os
import threading
import time
import weakref
from collections.abc import Callable
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from domain.download_names import content_disposition
from domain.storage import (
    Address,
    Capabilities,
    ObjectArchived,
    ObjectChanged,
    ObjectInfo,
    ObjectNotFound,
    StorageAccessDenied,
    StorageAccessError,
    check_access,
    check_prefix,
)
from domain.storage_roots import StorageRoot

_CONFIG = Config(
    signature_version="s3v4",
    s3={"addressing_style": "virtual"},
    retries={"max_attempts": 8, "mode": "adaptive"},
    max_pool_connections=64,
)
#: A URL is never promised to outlive the credentials that signed it, minus this margin.
_CREDENTIAL_MARGIN_SECONDS = 60
#: S3's own ceiling on a SigV4 presigned URL.
_MAX_PRESIGN_SECONDS = 7 * 24 * 3600

_CAPABILITIES = Capabilities(presign=True, range_reads=True, list=True, restore=True, versions=True)


_shared_session: boto3.Session | None = None


def _default_session(_root: StorageRoot) -> boto3.Session:
    """The function's own role, one session per container."""
    global _shared_session
    if _shared_session is None:
        _shared_session = boto3.Session()
    return _shared_session


def _error(exc: ClientError) -> StorageAccessError:
    error = exc.response.get("Error", {})
    code = error.get("Code", "")
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code in ("NoSuchKey", "NotFound", "NoSuchBucket", "NoSuchVersion") or status == 404:
        return ObjectNotFound(code or "not found")
    if code in ("AccessDenied", "Forbidden", "AllAccessDisabled") or status == 403:
        return StorageAccessDenied(code or "access denied")
    if code == "PreconditionFailed" or status == 412:
        return ObjectChanged("the object changed")
    if code == "InvalidObjectState":
        return ObjectArchived("the object is archived")
    err = StorageAccessError(code or "S3 error")
    err.code = code or "STORAGE_ERROR"
    return err


def _version(params: dict[str, Any], version_id: str | None) -> dict[str, Any]:
    if version_id:
        params["VersionId"] = version_id
    return params


class S3StorageProvider:
    def __init__(
        self, session_for: Callable[[StorageRoot], boto3.Session] = _default_session
    ) -> None:
        self._session_for = session_for
        self._lock = threading.Lock()
        # Clients per session and Region. Keyed weakly so a session the factory drops
        # (expired role credentials) takes its clients with it.
        self._clients: weakref.WeakKeyDictionary[boto3.Session, dict[str, Any]] = (
            weakref.WeakKeyDictionary()
        )

    # -- plumbing ---------------------------------------------------------------

    def _region(self, root: StorageRoot) -> str:
        return (
            root.locator.region
            or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        )

    def _session_and_client(self, root: StorageRoot) -> tuple[boto3.Session, Any]:
        session = self._session_for(root)
        region = self._region(root)
        with self._lock:
            by_region = self._clients.setdefault(session, {})
            client = by_region.get(region)
            if client is None:
                client = session.client("s3", region_name=region, config=_CONFIG)
                by_region[region] = client
        return session, client

    def _client(self, root: StorageRoot) -> Any:
        return self._session_and_client(root)[1]

    # -- port -------------------------------------------------------------------

    def capabilities(self, root: StorageRoot) -> Capabilities:  # noqa: ARG002 - one S3 shape
        return _CAPABILITIES

    def resolve_address(
        self, root: StorageRoot, key: str, version_id: str | None = None
    ) -> Address:
        check_access(root, key)
        return Address(
            provider="s3",
            bucket=root.locator.bucket,
            key=key,
            region=self._region(root),
            version_id=version_id or None,
        )

    def head(self, root: StorageRoot, key: str, version_id: str | None = None) -> ObjectInfo:
        check_access(root, key)
        params = _version({"Bucket": root.locator.bucket, "Key": key}, version_id)
        try:
            resp = self._client(root).head_object(**params)
        except ClientError as exc:
            raise _error(exc) from exc
        return ObjectInfo(
            key=key,
            size=int(resp.get("ContentLength") or 0),
            etag=resp.get("ETag", ""),
            version_id=resp.get("VersionId") or version_id,
            content_type=resp.get("ContentType", ""),
            last_modified=resp.get("LastModified"),
            storage_class=resp.get("StorageClass") or "STANDARD",
            restore=resp.get("Restore"),
        )

    def read_range(
        self,
        root: StorageRoot,
        key: str,
        start: int,
        end: int,
        *,
        version_id: str | None = None,
        etag: str = "",
    ) -> bytes:
        check_access(root, key)
        if end <= start:
            return b""
        params = _version(
            {"Bucket": root.locator.bucket, "Key": key, "Range": f"bytes={start}-{end - 1}"},
            version_id,
        )
        if etag:
            params["IfMatch"] = etag
        try:
            return self._client(root).get_object(**params)["Body"].read()
        except ClientError as exc:
            raise _error(exc) from exc

    def list(self, root: StorageRoot, prefix: str, *, limit: int) -> list[ObjectInfo]:
        check_prefix(root, prefix)
        found: list[ObjectInfo] = []
        try:
            paginator = self._client(root).get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=root.locator.bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    if obj["Key"].endswith("/"):
                        continue  # a zero-byte "folder" marker
                    found.append(
                        ObjectInfo(
                            key=obj["Key"],
                            size=int(obj.get("Size") or 0),
                            etag=obj.get("ETag", ""),
                            last_modified=obj.get("LastModified"),
                            storage_class=obj.get("StorageClass") or "STANDARD",
                        )
                    )
                    if len(found) >= limit:
                        return found
        except ClientError as exc:
            raise _error(exc) from exc
        return found

    def presign(
        self,
        root: StorageRoot,
        key: str,
        *,
        version_id: str | None = None,
        filename: str = "",
        content_type: str = "",
        ttl_seconds: int,
    ) -> tuple[str, int]:
        check_access(root, key)
        session, client = self._session_and_client(root)
        now = time.time()
        expires = now + min(ttl_seconds, _MAX_PRESIGN_SECONDS)
        credentials = session.get_credentials()
        expiry = getattr(credentials, "_expiry_time", None) if credentials else None
        if expiry is not None:
            # A presigned URL dies with the credentials that signed it.
            expires = min(expires, expiry.timestamp() - _CREDENTIAL_MARGIN_SECONDS)
        ttl = max(60, int(expires - now))
        params: dict[str, Any] = _version({"Bucket": root.locator.bucket, "Key": key}, version_id)
        if filename:
            params["ResponseContentDisposition"] = content_disposition(filename)
        if content_type:
            params["ResponseContentType"] = content_type
        url = client.generate_presigned_url("get_object", Params=params, ExpiresIn=ttl)
        return url, int(now + ttl)
