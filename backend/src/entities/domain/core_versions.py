"""Core version reads: the entity's own snapshot history.

Every ``CORE`` change writes an immutable ``CORE#V#{n}`` snapshot of the whole core
state, so a diff between two versions is a field comparison of two snapshots. The
change vocabulary is the metadata-diff one (``added``/``removed``/``modified``).
Core versions never mix metadata versions; namespaces have their own routes.

Pure domain code — no AWS imports.
"""

from __future__ import annotations

from typing import Any, Final

from domain.activity import plain_value
from domain.metadata_service import diff_values

__all__ = ["diff_core_versions", "version_summary"]

#: Snapshot fields that are bookkeeping about the snapshot itself, never compared.
_SNAPSHOT_FIELDS: Final[frozenset[str]] = frozenset(
    {"item_type", "core_version", "snapshot_at", "updated_at", "updated_by"}
)


def version_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    """One entry of ``contracts/entity-activity/core-versions.schema.json``."""
    out: dict[str, Any] = {
        "version": int(snapshot["core_version"]),
        "snapshotAt": str(snapshot.get("snapshot_at") or snapshot.get("updated_at") or ""),
    }
    for field, api in (("updated_by", "updatedBy"), ("status", "status"), ("name", "name")):
        if snapshot.get(field) is not None:
            out[api] = str(snapshot[field])
    return out


def diff_core_versions(
    entity_id: str, before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    """``contracts/entity-activity/core-version-diff.schema.json`` for two snapshots."""
    old = {k: plain_value(v) for k, v in before.items() if k not in _SNAPSHOT_FIELDS}
    new = {k: plain_value(v) for k, v in after.items() if k not in _SNAPSHOT_FIELDS}
    return {
        "entityId": entity_id,
        "fromVersion": int(before["core_version"]),
        "toVersion": int(after["core_version"]),
        "changes": diff_values(old, new),
    }
