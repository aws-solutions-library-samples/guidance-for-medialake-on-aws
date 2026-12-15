"""A content record's local copy of the collections it is a member of.

Assets and Entities each keep which collections hold them, so their search document can carry
``collection_ids`` without reading the Collections table. The copy is fed by the Collections
events ``CollectionItemAdded`` and ``CollectionItemRemoved`` (``contracts/events``), which fire on
presence transitions only and carry the item row's ``itemVersion``.

The copy is a map from ``{collection_id}|{ref_key}`` to ``{"c": collection_id, "v": itemVersion,
"p": present}``. One entry per item, because one asset can be in a collection several times (the
asset and any number of its segments). A removal keeps its entry with ``p`` false: the version is
what makes a late ``CollectionItemAdded`` lose to the removal that overtook it. ``collection_ids``
is derived from the map, so two events that race can never leave a set that disagrees with the
versions.

Pure Python, no AWS imports. Both consumers (an asset's ``META#CORE`` row and an entity's
membership row) and both indexers use these functions, so the rule lives in one place.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ASSET_KINDS",
    "ENTITY_KINDS",
    "ITEMS_ATTRIBUTE",
    "ITEM_ADDED",
    "ITEM_REMOVED",
    "MembershipChange",
    "collection_ids_of",
    "entry_key",
    "parse_change",
]

#: The attribute that holds the map on the owning record.
ITEMS_ATTRIBUTE = "collection_items"

#: ``kind`` values of an item event that belong to the Assets domain (a segment item counts for
#: its owning asset) and to the Entities domain.
ASSET_KINDS = frozenset({"asset", "asset_segment"})
ENTITY_KINDS = frozenset({"entity"})

ITEM_ADDED = "CollectionItemAdded"
ITEM_REMOVED = "CollectionItemRemoved"


@dataclass(frozen=True)
class MembershipChange:
    """One item event reduced to what a consumer writes."""

    tenant_id: str
    collection_id: str
    ref_key: str
    owner_id: str
    version: int
    present: bool

    @property
    def key(self) -> str:
        return entry_key(self.collection_id, self.ref_key)

    @property
    def entry(self) -> dict[str, Any]:
        return {"c": self.collection_id, "v": self.version, "p": self.present}


def entry_key(collection_id: str, ref_key: str) -> str:
    """The map key of one (collection, item) pair."""
    return f"{collection_id}|{ref_key}"


def collection_ids_of(items: Mapping[str, Any] | None) -> list[str]:
    """The sorted, distinct collection ids with at least one present item in ``items``."""
    ids: set[str] = set()
    for entry in (items or {}).values():
        if isinstance(entry, Mapping) and entry.get("p") and entry.get("c"):
            ids.add(str(entry["c"]))
    return sorted(ids)


def parse_change(
    detail_type: str, detail: Mapping[str, Any], *, kinds: frozenset[str]
) -> MembershipChange | None:
    """Reduce an item event to a :class:`MembershipChange`, or ``None`` when it is not ours.

    ``None`` for a detail-type that is not an item event and for a ``kind`` outside ``kinds``
    (the Assets consumer ignores an entity item, and the reverse). A missing field raises
    ``ValueError``: a malformed event is retried and then dead-lettered, never skipped.
    """
    if detail_type not in (ITEM_ADDED, ITEM_REMOVED):
        return None
    kind = str(detail.get("kind") or "")
    if kind not in kinds:
        return None
    ref = detail.get("ref") if isinstance(detail.get("ref"), Mapping) else {}
    if kind in ENTITY_KINDS:
        owner = ref.get("entityId")
    else:
        owner = detail.get("asset_id") or ref.get("assetId")
    tenant_id = str(detail.get("tenant_id") or "")
    collection_id = str(detail.get("collection_id") or "")
    ref_key = str(detail.get("ref_key") or "")
    version = detail.get("itemVersion")
    missing = [
        name
        for name, value in (
            ("tenant_id", tenant_id),
            ("collection_id", collection_id),
            ("ref_key", ref_key),
            ("owner id", owner),
        )
        if not value
    ]
    if missing or isinstance(version, bool) or not isinstance(version, int | float):
        raise ValueError(f"{detail_type} is missing {missing or ['itemVersion']}")
    return MembershipChange(
        tenant_id=tenant_id,
        collection_id=collection_id,
        ref_key=ref_key,
        owner_id=str(owner),
        version=int(version),
        present=detail_type == ITEM_ADDED,
    )
