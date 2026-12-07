"""S3 Explorer domain logic — pure, no I/O.

The Explorer lets operators browse a connected bucket (objects + a folders-only prefix tree),
see each object's storage class / restore state / checksum, and — via a connector overlay —
whether the object registered as an Asset and the outcome. This module owns the pure shaping,
path-syntax validation, restore-state parsing, and registration classification; the S3 and
Asset-Service I/O lives in the gateway/route.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ExplorerObject:
    """One object row in the Explorer."""

    key: str
    name: str
    size: int = 0
    storage_class: str = "STANDARD"
    last_modified: str = ""
    etag: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "size": self.size,
            "storageClass": self.storage_class,
            "lastModified": self.last_modified,
            "etag": self.etag,
        }


@dataclass
class ExplorerListing:
    """A single page of an Explorer browse: folders (common prefixes) + objects + cursor."""

    prefix: str = ""
    folders: list[str] = field(default_factory=list)
    objects: list[ExplorerObject] = field(default_factory=list)
    next_token: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "prefix": self.prefix,
            "folders": [{"prefix": f, "name": _basename(f)} for f in self.folders],
            "objects": [o.to_dict() for o in self.objects],
            "nextToken": self.next_token,
            "hasMore": self.next_token is not None,
        }


def _basename(prefix: str) -> str:
    """Last path segment of a prefix (folder display name)."""
    trimmed = prefix.rstrip("/")
    return trimmed.rsplit("/", 1)[-1] if "/" in trimmed else trimmed


def shape_listing(response: dict[str, Any], current_prefix: str) -> ExplorerListing:
    """Convert an S3 ``list_objects_v2`` (delimiter='/') response into an ExplorerListing.

    Folder placeholder keys (a key exactly equal to the browsed prefix) are dropped so an empty
    "folder marker" object doesn't show as a row.
    """
    folders = [cp["Prefix"] for cp in response.get("CommonPrefixes", []) if cp.get("Prefix")]
    objects: list[ExplorerObject] = []
    for item in response.get("Contents", []):
        key = item.get("Key", "")
        if not key or key == current_prefix:
            continue
        last_modified = item.get("LastModified")
        objects.append(
            ExplorerObject(
                key=key,
                name=_basename(key),
                size=int(item.get("Size", 0) or 0),
                storage_class=item.get("StorageClass") or "STANDARD",
                last_modified=(
                    last_modified.isoformat()
                    if hasattr(last_modified, "isoformat")
                    else str(last_modified or "")
                ),
                etag=(item.get("ETag") or "").strip('"'),
            )
        )
    next_token = response.get("NextContinuationToken") if response.get("IsTruncated") else None
    return ExplorerListing(
        prefix=current_prefix, folders=folders, objects=objects, next_token=next_token
    )


def validate_prefix(path: str) -> bool:
    """Validate an S3 prefix/path a user typed: no leading slash, no traversal, printable.

    Empty string (bucket root) is valid. Rejects a leading ``/``, ``..`` segments, ``//`` runs,
    and control characters.
    """
    if path == "":
        return True
    if path.startswith("/") or "//" in path or ".." in path:
        return False
    return all(ch.isprintable() for ch in path)


#: Classes whose bytes need a restore before a GET. ``GLACIER_IR`` is deliberately absent:
#: Glacier Instant Retrieval answers a plain GET in milliseconds and S3 rejects
#: ``RestoreObject`` on it, so the explorer must match the asset service's reading.
ARCHIVE_CLASSES = frozenset({"GLACIER", "DEEP_ARCHIVE"})


def restore_status_from_head(storage_class: str | None, restore_header: str | None) -> str:
    """Classify an object's restore state from its storage class + S3 ``Restore`` header.

    Returns ``available`` for hot classes, else ``not-restored`` / ``restoring`` / ``restored``.
    """
    if (storage_class or "STANDARD") not in ARCHIVE_CLASSES:
        return "available"
    header = restore_header or ""
    if 'ongoing-request="true"' in header:
        return "restoring"
    if 'ongoing-request="false"' in header:
        return "restored"
    return "not-restored"


# Registration status vocabulary — distinct, never conflated.
REG_REGISTERED = "registered"
REG_NO_OP = "no_op"
REG_DUPLICATE_REVIEW = "duplicate_review"
REG_PREFIX_EXCLUDED = "prefix_excluded"
REG_FAILED = "failed"
REG_PENDING = "pending"
#: The object is not in this connector's bucket, or is outside its base prefix: it can
#: never be registered through this connector.
REG_OUTSIDE_ROOT = "outside_root"


def classify_registration(
    *,
    asset_hit: dict[str, Any] | None = None,
    prefix_matched: bool | None = None,
    hr_item: dict[str, Any] | None = None,
    in_root: bool = True,
) -> dict[str, Any]:
    """Resolve an object's inline registration status from the gathered signals.

    Precedence: outside the connector's storage root → a live Asset (registered / no-op /
    duplicate-review) → a Human Review failure → a prefix exclusion → otherwise pending (not
    yet processed / unknown). States are distinct.
    """
    if not in_root:
        return {"status": REG_OUTSIDE_ROOT}
    if asset_hit:
        decision = asset_hit.get("decision") or "new_asset"
        if decision == "duplicate_review":
            return {"status": REG_DUPLICATE_REVIEW, "decision": decision, "assetId": None}
        status = REG_NO_OP if decision == "no_op" else REG_REGISTERED
        return {"status": status, "decision": decision, "assetId": asset_hit.get("assetId")}
    if hr_item:
        return {
            "status": REG_FAILED,
            "errorCode": hr_item.get("error_code"),
            "reason": hr_item.get("failure_class"),
        }
    if prefix_matched is False:
        return {"status": REG_PREFIX_EXCLUDED}
    return {"status": REG_PENDING}


def in_storage_root(storage_uri: str, *, bucket: str, prefix: str | None) -> bool:
    """Whether ``storage_uri`` names an object in the connector's bucket and base prefix.

    The key is split by hand, not with ``urlparse``, which would cut it at ``?`` or ``#``.
    """
    if "://" not in storage_uri:
        return False
    rest = storage_uri.split("://", 1)[1]
    object_bucket, _, key = rest.partition("/")
    if not key or object_bucket != bucket:
        return False
    return key.startswith(prefix or "")
