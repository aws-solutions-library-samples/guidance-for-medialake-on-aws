"""Test helpers for Locations named by storage root and key.

Tests describe objects the way they always have, as ``s3://bucket/key``, and :func:`wire_loc`
turns that into the wire shape ``{rootId, key}``. Every root id resolves to a synthetic
root (:func:`synthetic_root`):

* ``managed:*`` — the managed root, on the bucket last registered for it with :func:`wire_loc`
  (else ``<name>-bucket``);
* ``r-<bucket>`` — a whole-bucket root on ``<bucket>``;
* any other id (a connector id) — a whole-bucket root on the bucket registered for it with
  :func:`wire_loc` (``root_id=``), else ``b``.

So a test that registers ``wire_loc("s3://b/k.mp4")`` still sees ``uri == "s3://b/k.mp4"`` in
what was stored.
"""

from __future__ import annotations

from domain.storage_roots import (
    MANAGED_ROOT_IDS,
    Locator,
    StorageRoot,
    managed_root,
    resolve_location,
)

#: Connector id -> bucket, filled by :func:`wire_loc`.
ROOT_BUCKETS: dict[str, str] = {}
DEFAULT_BUCKET = "b"


def managed_bucket(root_id: str) -> str:
    return ROOT_BUCKETS.get(root_id) or f"{root_id.split(':', 1)[1]}-bucket"


def split_uri(uri: str) -> tuple[str, str]:
    assert uri.startswith("s3://"), uri
    bucket, _, key = uri[len("s3://") :].partition("/")
    return bucket, key


def wire_loc(uri: str, root_id: str | None = None, **extra) -> dict:
    """The wire Location for ``uri``: ``{"rootId": …, "key": …, **extra}``."""
    bucket, key = split_uri(uri)
    if root_id is None:
        root_id = f"r-{bucket}"
    elif not root_id.startswith("r-"):
        # A connector or managed root: tests name its bucket by the URI they register.
        ROOT_BUCKETS[root_id] = bucket
    return {"rootId": root_id, "key": key, **extra}


def synthetic_root(tenant_id: str, root_id: str) -> StorageRoot:
    if root_id in MANAGED_ROOT_IDS:
        return managed_root(root_id, tenant_id, bucket=managed_bucket(root_id), region="us-east-1")
    bucket = root_id[2:] if root_id.startswith("r-") else ROOT_BUCKETS.get(root_id, DEFAULT_BUCKET)
    return StorageRoot(
        root_id=root_id,
        tenant_id=tenant_id,
        locator=Locator(provider="s3", bucket=bucket, region="us-east-1"),
        config_rev=1,
    )


def resolve_synthetic(ref, tenant_id: str | None = None) -> None:
    """Bind one request Location against its synthetic root.

    Without ``tenant_id`` (a domain test resolving lazily), a managed root's tenant is
    read from the key's tenant segment, so a test's ``tenant/t1/…`` key resolves.
    """
    if tenant_id is None:
        parts = ref.key.split("/")
        tenant_id = parts[1] if ref.root_id in MANAGED_ROOT_IDS and len(parts) > 2 else "t"
    ref.bind(
        resolve_location(
            synthetic_root(tenant_id, ref.root_id),
            root_id=ref.root_id,
            key=ref.key,
            object_version_id=ref.object_version_id,
        )
    )
