"""Response shaping for collections: what a caller may see of a collection row.

``json_response`` converts keys to camelCase. ``metadata`` is opaque user data and ``cover`` is built in camelCase
by :func:`domain.cover.cover_view`; both are listed in :data:`PRESERVE_KEYS` so their keys are left alone. Grants never appear: a
response carries the caller's ``my_permission`` and a ``share_count``.
"""

from __future__ import annotations

from typing import Any

from domain.cover import cover_view
from domain.ports import Counts
from domain.services import Resolved

PRESERVE_KEYS = frozenset({"metadata", "cover"})


def permission_view(resolved: Resolved) -> dict[str, Any]:
    """The caller's effective permission and where it came from.

    ``source_id`` is the ancestor whose grant gave it (``None`` for ownership, a grant on the
    collection itself, or the tenant admin role); ``inherited`` is true only for an ancestor.
    """
    access = resolved.access
    source = access.source_id
    own_id = resolved.collection.collection_id
    return {
        "level": access.level.name.lower(),
        "source_id": source if source and source != own_id else None,
        "inherited": bool(source and source != own_id),
        "can_delete": access.can_delete,
    }


def counts_view(counts: Counts | None) -> dict[str, Any]:
    counts = counts or Counts()
    return {
        "item_count": counts.item_count,
        "sub_collection_count": counts.sub_collection_count,
        "subtree_item_count": counts.subtree_item_count,
        "subtree_collection_count": counts.subtree_collection_count,
        "as_of": counts.as_of,
    }


def collection_view(resolved: Resolved, counts: Counts | None = None) -> dict[str, Any]:
    c = resolved.collection
    view: dict[str, Any] = {
        "id": c.collection_id,
        "name": c.name,
        "description": c.description,
        "owner": {"kind": c.owner.kind.value, "id": c.owner.id},
        "parent_id": c.parent_id,
        "path": list(c.path),
        "path_version": c.path_version,
        "type_id": c.type_id,
        "metadata": c.metadata,
        "cover": cover_view(c),
        "inherit": c.inherit,
        # Effective: a collection under a deleted one reads as deleted, as its DELETE says.
        "status": "deleted" if resolved.access.deleted else c.status.value,
        "version": c.version,
        "created_at": c.created_at,
        "created_by": c.created_by,
        "updated_at": c.updated_at,
        "updated_by": c.updated_by,
        "share_count": c.grants.count,
        "my_permission": permission_view(resolved),
        "counts": counts_view(counts),
    }
    if c.block_version:
        view["block_version"] = c.block_version
    if resolved.access.can_delete and c.deleted_at:
        view["deleted_at"] = c.deleted_at
        view["deleted_by"] = c.deleted_by
    return view
