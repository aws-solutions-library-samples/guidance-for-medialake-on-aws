"""Collections domain events — pure Python, no AWS imports.

Detail-type names come from ``shared_utilities.event_constants.EventTypes`` and
are registered there (the canonical registry). ``source`` is always
``media-lake.collections``.

Events carry identifiers and pointers — never bulk metadata values.
"""

from dataclasses import dataclass, field
from typing import Any

_SOURCE = "media-lake.collections"


@dataclass
class CollectionCreated:
    """A collection was created."""

    collection_id: str = ""
    tenant_id: str = ""
    name: str = ""
    collection_type_id: str = ""
    owner_id: str | None = None
    owner_team_id: str | None = None
    parent_collection_id: str | None = None
    membership_type: str = ""
    creation_source: str = "manual"
    performed_by: str = ""
    performed_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionCreated", init=False)


@dataclass
class CollectionUpdated:
    """Collection metadata changed. ``changes`` maps field → {old,new}."""

    collection_id: str = ""
    tenant_id: str = ""
    changes: dict[str, Any] = field(default_factory=dict)
    version: int = 0
    performed_by: str = ""
    performed_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionUpdated", init=False)


@dataclass
class CollectionDeleted:
    """A collection was soft-deleted (recoverable until ``recoverable_until``)."""

    collection_id: str = ""
    tenant_id: str = ""
    name: str = ""
    collection_type_id: str = ""
    owner_id: str | None = None
    owner_team_id: str | None = None
    asset_count: int = 0
    deletion_type: str = "soft"
    recoverable_until: str | None = None
    performed_by: str = ""
    performed_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionDeleted", init=False)


@dataclass
class CollectionRecovered:
    """A soft-deleted collection was restored within the retention window."""

    collection_id: str = ""
    tenant_id: str = ""
    performed_by: str = ""
    performed_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionRecovered", init=False)


@dataclass
class CollectionMoved:
    """A collection was re-parented.

    The subtree's denormalized ``ancestor_ids`` are re-indexed asynchronously by
    a worker consuming this event (the move API only repoints the moved node).
    """

    collection_id: str = ""
    tenant_id: str = ""
    old_parent_collection_id: str | None = None
    new_parent_collection_id: str | None = None
    performed_by: str = ""
    performed_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionMoved", init=False)


@dataclass
class CollectionOwnershipTransferred:
    """Ownership moved between teams (or user → team)."""

    collection_id: str = ""
    tenant_id: str = ""
    source_team_id: str | None = None
    target_team_id: str | None = None
    performed_by: str = ""
    performed_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionOwnershipTransferred", init=False)


@dataclass
class CollectionItemAdded:
    """An item (a whole asset or an asset segment) became a member of a collection.

    ``ref`` is the platform reference; ``ref_key`` its canonical key; ``asset_id`` the
    OWNING asset, kept flat so consumers that index by asset (search, per-asset
    history) need no join.
    """

    collection_id: str = ""
    tenant_id: str = ""
    ref: dict = field(default_factory=dict)
    ref_key: str = ""
    asset_id: str = ""
    added_by: str = ""
    added_via: str = "manual"
    new_item_count: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionItemAdded", init=False)


@dataclass
class CollectionItemsRemoved:
    """One or more items stopped being members of a collection.

    One event per collection per operation (not per item): the purge-cleanup worker
    may remove every segment of an asset from a collection at once, and the count it
    reports is the collection's after the whole removal.
    """

    collection_id: str = ""
    tenant_id: str = ""
    ref_keys: list[str] = field(default_factory=list)
    asset_ids: list[str] = field(default_factory=list)
    removed_by: str = ""
    removed_via: str = "manual"
    new_item_count: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionItemsRemoved", init=False)


@dataclass
class CollectionShared:
    """A collection was shared with a user or team (member added/updated)."""

    collection_id: str = ""
    tenant_id: str = ""
    principal_type: str = "user"
    principal_id: str = ""
    permission: str = "viewer"
    shared_by: str = ""
    shared_at: str = ""
    expires_at: str | None = None
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionShared", init=False)


@dataclass
class ShareRevoked:
    """A user's or team's access to a collection was revoked."""

    collection_id: str = ""
    tenant_id: str = ""
    principal_type: str = "user"
    principal_id: str = ""
    revoked_by: str = ""
    revoked_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ShareRevoked", init=False)


@dataclass
class CollectionFavorited:
    """A user favorited a collection."""

    collection_id: str = ""
    tenant_id: str = ""
    user_id: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionFavorited", init=False)


@dataclass
class CollectionUnfavorited:
    """A user un-favorited a collection."""

    collection_id: str = ""
    tenant_id: str = ""
    user_id: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionUnfavorited", init=False)


@dataclass
class DynamicRuleEvaluated:
    """A dynamic-rule evaluation pass finished for one collection.

    Evaluation is bidirectional: it adds newly-matching assets and removes
    assets that no longer match (honouring exclusions and manual pins).
    """

    collection_id: str = ""
    tenant_id: str = ""
    rule_id: str = ""
    rule_name: str = ""
    assets_added: int = 0
    assets_removed: int = 0
    total_matches: int = 0
    evaluation_duration_ms: int = 0
    triggered_by: str = "scheduler"
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DynamicRuleEvaluated", init=False)


@dataclass
class CollectionTypeCreated:
    """A collection type was created."""

    tenant_id: str = ""
    type_id: str = ""
    name: str = ""
    performed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionTypeCreated", init=False)


@dataclass
class CollectionTypeUpdated:
    """A collection type was updated."""

    tenant_id: str = ""
    type_id: str = ""
    performed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionTypeUpdated", init=False)


@dataclass
class CollectionTypeDeleted:
    """A collection type was deleted."""

    tenant_id: str = ""
    type_id: str = ""
    performed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CollectionTypeDeleted", init=False)
