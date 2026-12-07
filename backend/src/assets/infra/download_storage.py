"""S3 adapter for downloads — region-pinned clients, presigning, restores, multipart.

Clients are pinned to each bucket's ACTUAL region and use SigV4 with virtual-hosted
addressing (the Media Lake v1 lesson): a URL signed by a client in the wrong region
either redirects (an extra round trip on every download) or fails its signature
outright. The region is looked up once per bucket per container.

Every byte-reading call carries the ETag the job planned against (``IfMatch`` /
``CopySourceIfMatch``), so an object replaced mid-job fails the job loudly instead of
producing a zip whose header CRC describes different bytes.

Cross-account connector buckets are read with this function's own role: the bucket
policy must grant it ``s3:GetObject``, the same requirement the resolver's presigned
playback URLs already have. Retrievals are not made here: the connector Worker makes
them (``infra/download_retrieval.py``).
"""

from __future__ import annotations

import threading
import time
import zlib
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from domain.download_names import content_disposition
from domain.download_ports import (
    AccessDeniedError,
    ObjectArchivedError,
    ObjectChangedError,
    ObjectMissingError,
    StorageError,
    UploadGoneError,
)

_SIGV4 = Config(
    signature_version="s3v4",
    s3={"addressing_style": "virtual"},
    retries={"max_attempts": 8, "mode": "adaptive"},
    max_pool_connections=64,
)
_STREAM_CHUNK = 8 * 1024 * 1024
#: Credentials are treated as expiring this early, so a URL is never signed that dies
#: in the middle of the user starting it.
_CREDENTIAL_MARGIN_SECONDS = 60

_lock = threading.Lock()
_clients: dict[str, Any] = {}
_bucket_regions: dict[str, str] = {}


def _client(region: str | None = None) -> Any:
    key = region or "_default"
    with _lock:
        client = _clients.get(key)
        if client is None:
            client = boto3.client("s3", region_name=region, config=_SIGV4)
            _clients[key] = client
        return client


def _region_for(bucket: str) -> str | None:
    with _lock:
        if bucket in _bucket_regions:
            return _bucket_regions[bucket]
    try:
        resp = _client().head_bucket(Bucket=bucket)
        region = resp.get("ResponseMetadata", {}).get("HTTPHeaders", {}).get("x-amz-bucket-region")
    except ClientError as exc:
        headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
        region = headers.get("x-amz-bucket-region")
    region = region or None
    with _lock:
        _bucket_regions[bucket] = region  # type: ignore[assignment]
    return region


def _for(bucket: str) -> Any:
    return _client(_region_for(bucket))


def _error(exc: ClientError) -> StorageError:
    code = exc.response.get("Error", {}).get("Code", "")
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code == "NoSuchUpload":
        return UploadGoneError("the multipart upload no longer exists")
    if code in ("NoSuchKey", "NotFound", "NoSuchBucket") or status == 404:
        return ObjectMissingError(code or "not found")
    if code in ("AccessDenied", "Forbidden", "AllAccessDisabled") or status == 403:
        return AccessDeniedError(code or "access denied")
    if code in ("PreconditionFailed",) or status == 412:
        return ObjectChangedError("the object changed after the download was planned")
    if code == "InvalidObjectState":
        return ObjectArchivedError("the object is archived")
    err = StorageError(f"{code or 'S3 error'}")
    err.code = code or "STORAGE_ERROR"
    return err


def _credential_expiry() -> float | None:
    """Epoch at which the signing credentials expire, when botocore knows it."""
    try:
        creds = boto3.Session().get_credentials()
        expiry = getattr(creds, "_expiry_time", None)
        return expiry.timestamp() if expiry is not None else None
    except Exception:  # noqa: BLE001 — unknown expiry falls back to the requested TTL
        return None


def _version(version_id: str | None) -> dict[str, str]:
    """``{"VersionId": ...}`` when a source names an S3 object version, else nothing."""
    return {"VersionId": version_id} if version_id else {}


class S3DownloadStorage:
    """``StoragePort`` over boto3."""

    def head(self, bucket: str, key: str, *, version_id: str | None = None) -> dict:
        try:
            resp = _for(bucket).head_object(Bucket=bucket, Key=key, **_version(version_id))
        except ClientError as exc:
            raise _error(exc) from exc
        return {
            "size": int(resp.get("ContentLength") or 0),
            "etag": resp.get("ETag", ""),
            "content_type": resp.get("ContentType", ""),
            "last_modified": resp.get("LastModified"),
            "storage_class": resp.get("StorageClass") or "STANDARD",
            "restore": resp.get("Restore"),
            "archive_status": resp.get("ArchiveStatus"),
        }

    def list_prefix(self, bucket: str, prefix: str, *, limit: int) -> list[dict]:
        found: list[dict] = []
        try:
            paginator = _for(bucket).get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    if obj["Key"].endswith("/"):
                        continue  # a zero-byte "folder" marker, not a file
                    found.append(
                        {
                            "key": obj["Key"],
                            "size": int(obj.get("Size") or 0),
                            "etag": obj.get("ETag", ""),
                            "last_modified": obj.get("LastModified"),
                            "storage_class": obj.get("StorageClass") or "STANDARD",
                        }
                    )
                    if len(found) >= limit:
                        return found
        except ClientError as exc:
            raise _error(exc) from exc
        return found

    def presign_get(
        self,
        bucket: str,
        key: str,
        *,
        filename: str,
        content_type: str,
        ttl_seconds: int,
        version_id: str | None = None,
    ) -> tuple[str, int]:
        now = time.time()
        expires = now + ttl_seconds
        cred_expiry = _credential_expiry()
        if cred_expiry is not None:
            # A presigned URL dies with the credentials that signed it, whatever
            # ExpiresIn says. Report the real expiry rather than a promise.
            expires = min(expires, cred_expiry - _CREDENTIAL_MARGIN_SECONDS)
        ttl = max(60, int(expires - now))
        url = _for(bucket).generate_presigned_url(
            "get_object",
            Params={
                "Bucket": bucket,
                "Key": key,
                "ResponseContentDisposition": content_disposition(filename),
                "ResponseContentType": content_type or "application/octet-stream",
                **_version(version_id),
            },
            ExpiresIn=ttl,
        )
        return url, int(now + ttl)

    def get_range(
        self,
        bucket: str,
        key: str,
        start: int,
        end: int,
        *,
        etag: str,
        version_id: str | None = None,
    ) -> bytes:
        if end <= start:
            return b""
        params: dict[str, Any] = {
            "Bucket": bucket,
            "Key": key,
            "Range": f"bytes={start}-{end - 1}",
            **_version(version_id),
        }
        if etag:
            params["IfMatch"] = etag
        try:
            return _for(bucket).get_object(**params)["Body"].read()
        except ClientError as exc:
            raise _error(exc) from exc

    def get_object(self, bucket: str, key: str) -> bytes:
        try:
            return _for(bucket).get_object(Bucket=bucket, Key=key)["Body"].read()
        except ClientError as exc:
            raise _error(exc) from exc

    def crc32_range(
        self,
        bucket: str,
        key: str,
        start: int,
        end: int,
        *,
        etag: str,
        version_id: str | None = None,
    ) -> int:
        """Stream ``[start, end)`` and CRC it in 8 MiB chunks — constant memory."""
        if end <= start:
            return 0
        params: dict[str, Any] = {
            "Bucket": bucket,
            "Key": key,
            "Range": f"bytes={start}-{end - 1}",
            **_version(version_id),
        }
        if etag:
            params["IfMatch"] = etag
        try:
            body = _for(bucket).get_object(**params)["Body"]
            crc = 0
            for chunk in body.iter_chunks(_STREAM_CHUNK):
                crc = zlib.crc32(chunk, crc)
            return crc & 0xFFFFFFFF
        except ClientError as exc:
            raise _error(exc) from exc

    def put_object(self, bucket: str, key: str, body: bytes, *, content_type: str) -> str:
        try:
            return _for(bucket).put_object(
                Bucket=bucket, Key=key, Body=body, ContentType=content_type
            )["ETag"]
        except ClientError as exc:
            raise _error(exc) from exc

    def delete_object(self, bucket: str, key: str) -> None:
        try:
            _for(bucket).delete_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            raise _error(exc) from exc

    def delete_prefix(self, bucket: str, prefix: str) -> int:
        if not prefix or prefix == "/":
            raise ValueError("refusing to delete an empty prefix")
        client = _for(bucket)
        deleted = 0
        try:
            paginator = client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
                keys = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
                for i in range(0, len(keys), 1000):
                    client.delete_objects(
                        Bucket=bucket, Delete={"Objects": keys[i : i + 1000], "Quiet": True}
                    )
                    deleted += len(keys[i : i + 1000])
        except ClientError as exc:
            raise _error(exc) from exc
        return deleted

    def create_multipart(
        self, bucket: str, key: str, *, content_type: str, storage_class: str = "STANDARD"
    ) -> str:
        params: dict[str, Any] = {"Bucket": bucket, "Key": key, "ContentType": content_type}
        if storage_class and storage_class != "STANDARD":
            params["StorageClass"] = storage_class
        try:
            return _for(bucket).create_multipart_upload(**params)["UploadId"]
        except ClientError as exc:
            raise _error(exc) from exc

    def upload_part(self, bucket: str, key: str, upload_id: str, number: int, body: bytes) -> str:
        try:
            return _for(bucket).upload_part(
                Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=number, Body=body
            )["ETag"]
        except ClientError as exc:
            raise _error(exc) from exc

    def upload_part_copy(
        self,
        bucket: str,
        key: str,
        upload_id: str,
        number: int,
        *,
        source_bucket: str,
        source_key: str,
        start: int,
        end: int,
        etag: str,
        source_version_id: str | None = None,
    ) -> str:
        copy_source: dict[str, Any] = {"Bucket": source_bucket, "Key": source_key}
        if source_version_id:
            copy_source["VersionId"] = source_version_id
        params: dict[str, Any] = {
            "Bucket": bucket,
            "Key": key,
            "UploadId": upload_id,
            "PartNumber": number,
            "CopySource": copy_source,
            "CopySourceRange": f"bytes={start}-{end - 1}",
        }
        if etag:
            params["CopySourceIfMatch"] = etag
        try:
            return _for(bucket).upload_part_copy(**params)["CopyPartResult"]["ETag"]
        except ClientError as exc:
            raise _error(exc) from exc

    def complete_multipart(
        self, bucket: str, key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None:
        try:
            _for(bucket).complete_multipart_upload(
                Bucket=bucket,
                Key=key,
                UploadId=upload_id,
                MultipartUpload={"Parts": [{"PartNumber": n, "ETag": e} for n, e in sorted(parts)]},
            )
        except ClientError as exc:
            raise _error(exc) from exc

    def abort_multipart(self, bucket: str, key: str, upload_id: str) -> None:
        try:
            _for(bucket).abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        except ClientError as exc:
            err = _error(exc)
            if isinstance(err, UploadGoneError):
                return
            raise err from exc
