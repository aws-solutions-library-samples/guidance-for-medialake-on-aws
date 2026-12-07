"""A connector's storage identity, and which connectors in one tenant may coexist.

The storage identity is what a connector *is*: provider, bucket, region, and prefix.
It is fixed when the connector is created. Changing what a connector watches means
creating a new connector, because every asset the old one registered names this
identity, and silently re-pointing it would re-point those assets too.

Two connectors in one tenant may not watch overlapping storage: the same bucket where
one prefix is a prefix of the other (an empty prefix is the whole bucket). Otherwise
one object event would be ingested twice, attributed to whichever connector won. The
same bucket in different tenants is allowed: storage, like everything else, is
tenant-scoped.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping

#: Fields of the stored record that make up the storage identity (snake_case).
STORAGE_IDENTITY_FIELDS = frozenset(
    {"connector_type", "bucket_name", "bucket_region", "prefix", "bucket_ownership"}
)


def prefixes_overlap(a: str | None, b: str | None) -> bool:
    """Whether two key prefixes of one bucket can both match some key.

    S3 prefixes are plain string prefixes, so ``media/`` and ``media/raw/`` overlap and
    ``media/`` and ``mediaX/`` do not. No prefix (``None`` or ``""``) is the whole bucket.
    """
    left, right = a or "", b or ""
    return left.startswith(right) or right.startswith(left)


class StorageOverlap(Exception):
    """A new connector's storage overlaps one the tenant already has."""

    def __init__(
        self, *, bucket: str, prefix: str, existing_connector_id: str, existing_prefix: str
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix
        self.existing_connector_id = existing_connector_id
        self.existing_prefix = existing_prefix
        super().__init__(str(self))

    def __str__(self) -> str:
        new = f"s3://{self.bucket}/{self.prefix}"
        old = f"s3://{self.bucket}/{self.existing_prefix}"
        return (
            f"{new} overlaps {old}, which connector {self.existing_connector_id} already "
            "watches. Use a prefix that neither contains nor is contained by it."
        )


def find_overlap(
    *,
    bucket: str,
    prefix: str | None,
    registered: Mapping[str, str],
) -> StorageOverlap | None:
    """The first registered connector (``connector_id -> prefix``) the new one overlaps."""
    for connector_id, existing in sorted(registered.items()):
        if prefixes_overlap(prefix, existing):
            return StorageOverlap(
                bucket=bucket,
                prefix=prefix or "",
                existing_connector_id=connector_id,
                existing_prefix=existing or "",
            )
    return None
