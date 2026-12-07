"""Locations named by storage root and key, for nodes that register what they wrote.

The asset service takes a Location as ``{rootId, key, versionId?, storageClass?}`` and
derives the bucket and URI from the tenant's storage root; it never accepts a bucket or
a URI from a caller. A node writes to one of the platform's buckets, each of which is a
reserved root:

* ``managed:derived`` — the Derived bucket (proxies, thumbnails, tiles; CloudFront-served);
* ``managed:pipeline-data`` — the pipeline working bucket (``executions/{tenant}/…``);
* ``managed:media-assets`` — the platform upload bucket.

:meth:`StorageRoots.location` turns the ``s3://bucket/key`` a node already computes into
that shape, and refuses a bucket that is not one of them: a node cannot register an object
in a bucket the platform does not manage.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

MANAGED_DERIVED = "managed:derived"
MANAGED_PIPELINE_DATA = "managed:pipeline-data"
MANAGED_MEDIA_ASSETS = "managed:media-assets"


class UnknownStorageBucketError(ValueError):
    """The bucket is not one of the platform's managed roots."""


def split_s3_uri(uri: str) -> tuple[str, str]:
    """``s3://bucket/key`` -> ``(bucket, key)``, the key kept byte for byte."""
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        raise ValueError(f"not an s3:// URI: {uri!r}")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise ValueError(f"an s3:// URI needs a bucket and a key: {uri!r}")
    return bucket, key


@dataclass(frozen=True)
class StorageRoots:
    """The managed roots this node can write to, by root id."""

    buckets: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_environment(
        cls,
        *,
        derived_bucket: str = "",
        data_bucket: str = "",
        media_assets_bucket: str = "",
    ) -> StorageRoots:
        """The roots from the node's context, falling back to its environment."""
        buckets = {
            MANAGED_DERIVED: derived_bucket or os.environ.get("DERIVED_BUCKET", ""),
            MANAGED_PIPELINE_DATA: data_bucket
            or os.environ.get("PIPELINE_DATA_BUCKET", "")
            or os.environ.get("DATA_BUCKET", ""),
            MANAGED_MEDIA_ASSETS: media_assets_bucket or os.environ.get("MEDIA_ASSETS_BUCKET", ""),
        }
        return cls(buckets={root: bucket for root, bucket in buckets.items() if bucket})

    def root_for_bucket(self, bucket: str) -> str:
        for root_id, name in self.buckets.items():
            if name == bucket:
                return root_id
        raise UnknownStorageBucketError(
            f"bucket {bucket!r} is not a managed storage root "
            f"(known: {sorted(self.buckets.values())})"
        )

    def location(
        self,
        uri: str,
        *,
        version_id: str | None = None,
        storage_class: str | None = None,
    ) -> dict[str, Any]:
        """The asset service's Location for an object the node wrote at ``uri``.

        A prefix (``s3://bucket/frames/``) is a valid key: a sequence component's
        location is the prefix its members share.

        Raises:
            UnknownStorageBucketError: the bucket is not a managed root.
            ValueError: ``uri`` is not ``s3://bucket/key``.
        """
        bucket, key = split_s3_uri(uri)
        out: dict[str, Any] = {"rootId": self.root_for_bucket(bucket), "key": key}
        if version_id:
            out["versionId"] = version_id
        if storage_class:
            out["storageClass"] = storage_class
        return out

    def uri_of(self, location: Mapping[str, Any]) -> str | None:
        """The ``s3://`` URI a root-addressed Location names, if its root is known here."""
        bucket = self.buckets.get(str(location.get("rootId") or ""))
        key = location.get("key")
        if not bucket or not isinstance(key, str) or not key:
            return None
        return f"s3://{bucket}/{key}"


def derived_location(uri: str, *, bucket: str | None = None) -> dict[str, Any]:
    """The Location for an object a node wrote to the Derived bucket.

    For helpers that build a ready-to-register component without the node context. The
    root is ``managed:derived``; the asset service checks the key is the tenant's own.
    Pass ``bucket`` (the Derived bucket's name) when the helper knows it, to refuse a URI
    in any other bucket. A node with its context should use ``ctx.assets.location(uri)``.

    Raises:
        UnknownStorageBucketError: ``bucket`` is given and the URI names another bucket.
    """
    uri_bucket, key = split_s3_uri(uri)
    if bucket is not None and uri_bucket != bucket:
        raise UnknownStorageBucketError(f"{uri!r} is not in the Derived bucket {bucket!r}")
    return {"rootId": MANAGED_DERIVED, "key": key}
