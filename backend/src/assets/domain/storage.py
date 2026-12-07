"""Provider-neutral storage I/O, addressed by storage root and key.

A caller never builds a bucket name or a URI: it names a :class:`StorageRoot` and a key,
and the provider resolves where that is. Every operation checks, before any I/O, that
the root is readable and the key belongs to the root's tenant within the root's immutable
prefix, so a forged key cannot reach another tenant's objects or leave the connector's
scope.

Delivery and downloads branch on :class:`Capabilities`, never on ``provider == "s3"``.

Pure: the port and the checks. ``infra/storage/`` holds the adapters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from domain.storage_roots import StorageRoot


class StorageAccessError(Exception):
    """Base of the errors a provider raises before or instead of reading."""

    code = "STORAGE_ERROR"


class RootNotReadable(StorageAccessError):
    """The root's reads were revoked."""

    code = "ROOT_NOT_READABLE"


class KeyOutOfScope(StorageAccessError):
    """The key is outside the root's prefix, or outside its tenant's part of a shared root."""

    code = "KEY_OUT_OF_SCOPE"


class UnsupportedProvider(StorageAccessError):
    """No adapter handles this root's provider."""

    code = "UNSUPPORTED_PROVIDER"


class ObjectNotFound(StorageAccessError):
    code = "OBJECT_NOT_FOUND"


class StorageAccessDenied(StorageAccessError):
    """The provider refused the credentials (role, key policy or bucket policy)."""

    code = "STORAGE_ACCESS_DENIED"


class ObjectArchived(StorageAccessError):
    """The object must be restored before it can be read."""

    code = "OBJECT_ARCHIVED"


class ObjectChanged(StorageAccessError):
    """The object no longer matches the version or ETag the caller expected."""

    code = "OBJECT_CHANGED"


@dataclass(frozen=True)
class Address:
    """A physical object address, resolved from a root and a key."""

    provider: str
    bucket: str
    key: str
    region: str
    version_id: str | None = None


@dataclass(frozen=True)
class ObjectInfo:
    key: str
    size: int
    etag: str = ""
    version_id: str | None = None
    content_type: str = ""
    last_modified: datetime | None = None
    storage_class: str = "STANDARD"
    #: The provider's restore status, when the object is archived (S3 ``Restore`` header).
    restore: str | None = None


@dataclass(frozen=True)
class Capabilities:
    """What a root can do. Delivery chooses a path from these."""

    #: Short-lived direct URLs.
    presign: bool
    #: Byte ranges.
    range_reads: bool
    #: Listing a key prefix (frame and sprite sequences).
    list: bool
    #: Archived objects must be retrieved before reading. Retrieval is the connector
    #: Worker's (``restore_archived``); no adapter here makes one.
    restore: bool
    #: Objects carry provider version ids.
    versions: bool


class StorageProvider(Protocol):
    """Reads one provider's objects, scoped by root."""

    def capabilities(self, root: StorageRoot) -> Capabilities: ...

    def resolve_address(
        self, root: StorageRoot, key: str, version_id: str | None = None
    ) -> Address: ...

    def head(self, root: StorageRoot, key: str, version_id: str | None = None) -> ObjectInfo: ...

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
        """Bytes ``[start, end)``; ``ObjectChanged`` when ``etag`` no longer matches."""
        ...

    def list(self, root: StorageRoot, prefix: str, *, limit: int) -> list[ObjectInfo]:
        """Objects under ``prefix`` (which must be in scope), at most ``limit``."""
        ...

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
        """A GET URL and the epoch it expires at (never later than the signing credentials)."""
        ...


def check_access(root: StorageRoot, key: str) -> None:
    """Refuse a read the root does not allow. Called by every adapter before any I/O.

    Raises:
        RootNotReadable: reads on the root were revoked.
        KeyOutOfScope: the key is outside the root's scope or its tenant's part of it.
    """
    if not root.readable:
        raise RootNotReadable(f"root {root.root_id} is not readable")
    if not root.tenant_owns_key(key):
        raise KeyOutOfScope(f"key is outside root {root.root_id}")


def check_prefix(root: StorageRoot, prefix: str) -> None:
    """Refuse a listing that could return keys outside the root's scope.

    Every key the listing could return starts with ``prefix``, so it is safe exactly when
    any such key is in scope: the prefix extended by one character must be addressable.
    That refuses a prefix shorter than the root's (``mas`` under ``masters/``) and one
    that would match another tenant's keys (``tenant/t1`` also matches ``tenant/t10/``).
    """
    if not root.readable:
        raise RootNotReadable(f"root {root.root_id} is not readable")
    if not prefix.startswith(root.locator.prefix) or not root.tenant_owns_key(prefix + "_"):
        raise KeyOutOfScope(f"prefix is outside root {root.root_id}")
