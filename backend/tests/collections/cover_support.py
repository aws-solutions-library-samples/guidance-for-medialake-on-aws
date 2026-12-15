"""Fakes and builders for the cover tests: image bytes, a Display bucket, the Assets check."""

from __future__ import annotations

import base64
import hashlib
import struct
import zlib
from typing import Any

import boto3
from domain.cover_service import CoverService
from infra.cover_adapters import DisplayBucketImages

from .support import TENANT

BUCKET = "test-display-bucket"


def png(width: int = 600, height: int = 400, *, pad: int = 0) -> bytes:
    """A PNG whose header says ``width`` x ``height``. Only the header is read by the policy."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", b"\x00" * pad)
        + chunk(b"IEND", b"")
    )


def jpeg(width: int = 600, height: int = 400) -> bytes:
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8\xff\xe0\x00\x04\x00\x00" + sof + b"\xff\xd9"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def key_of(data: bytes, collection_id: str) -> str:
    digest = hashlib.sha256(data).hexdigest()
    return f"tenant/{TENANT}/collections/{collection_id}/cover/{digest}"


class FakeAssets:
    """Which asset ids exist. ``down`` makes Assets unreachable."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.existing = existing if existing is not None else {"a1", "a2"}
        self.down = False
        self.calls: list[str] = []

    def exists(self, tenant_id: str, asset_id: str) -> bool:
        self.calls.append(asset_id)
        if self.down:
            from shared_utilities.exceptions import CircuitBreakerOpenError

            raise CircuitBreakerOpenError("assets")
        return asset_id in self.existing


class RecordingReclaimer:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.fail = False

    def reclaim(self, tenant_id: str, keys) -> None:
        self.calls.append(list(keys))
        if self.fail:
            raise RuntimeError("tagging failed")

    @property
    def reclaimed(self) -> list[str]:
        return [k for call in self.calls for k in call]


def make_bucket() -> Any:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    return s3


def stored_keys(s3: Any) -> list[str]:
    return [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]


def cover_service(repo, collection_service, s3, assets, reclaimer) -> CoverService:
    return CoverService(
        collection_service,
        repo,
        tenant_id=TENANT,
        assets=assets,
        images=DisplayBucketImages(BUCKET, s3),
        reclaimer=reclaimer,
    )
