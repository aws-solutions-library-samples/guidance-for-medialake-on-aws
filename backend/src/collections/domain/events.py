"""Collections event builders — pure Python, no AWS imports.

One function per event in ``contracts/events/collection-*.schema.json``. Each returns a
:class:`DomainEvent` whose ``detail`` is the schema's ``detail`` object. The relay's classifier
(:mod:`domain.stream_events`) decides *which* events a table-stream record produces and calls
these to build them; nothing else in the service builds an event, because a service write
never publishes (design: Events).

**Stable ids.** ``event_id`` comes from :func:`stable_event_id`: a hash of the row key, the
row's version and the event type (plus a qualifier when one change makes several events of the
same type, such as one item or one grantee). A stream record delivered twice therefore yields
the same id, and consumers deduplicate on it.

**Timestamps** are the stream record's creation time, never the wall clock, so a redelivered
event is identical to the first.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, ClassVar

from domain.models import SOFT_DELETE_RETENTION_DAYS

from shared_utilities.event_constants import EventSources, EventTypes

EVENT_SOURCE = EventSources.COLLECTIONS

COLLECTION_CREATED = EventTypes.COLLECTION_CREATED
COLLECTION_UPDATED = EventTypes.COLLECTION_UPDATED
COLLECTION_MOVED = EventTypes.COLLECTION_MOVED
COLLECTION_DELETED = EventTypes.COLLECTION_DELETED
COLLECTION_RECOVERED = EventTypes.COLLECTION_RECOVERED
COLLECTION_PURGED = EventTypes.COLLECTION_PURGED
COLLECTION_ACCESS_CHANGED = EventTypes.COLLECTION_ACCESS_CHANGED
COLLECTION_GRANTED = EventTypes.COLLECTION_GRANTED
COLLECTION_GRANT_REVOKED = EventTypes.COLLECTION_GRANT_REVOKED
COLLECTION_OWNER_CHANGED = EventTypes.COLLECTION_OWNER_CHANGED
COLLECTION_ITEM_ADDED = EventTypes.COLLECTION_ITEM_ADDED
COLLECTION_ITEM_REMOVED = EventTypes.COLLECTION_ITEM_REMOVED
COLLECTION_RULE_STATE_CHANGED = EventTypes.COLLECTION_RULE_STATE_CHANGED

#: Status carried by ``CollectionAccessChanged`` once a collection's row is gone.
STATUS_PURGED = "purged"


@dataclass(frozen=True)
class DomainEvent:
    """One event ready for the bus: its detail-type and the schema's ``detail`` object."""

    detail_type: str
    # Generic transport wrapper for all 13 collection detail types: one class-level spec
    # cannot name their per-type action/fields, so ``with_activity`` attaches the block per
    # detail type (``ACTIVITY_BY_TYPE``) when the relay classifies a stream record.
    activity: ClassVar[None] = None
    detail: dict[str, Any]

    @property
    def source(self) -> str:
        return EVENT_SOURCE

    @property
    def event_id(self) -> str:
        return self.detail["event_id"]


#: The activity of each user-visible detail type: (action, the detail field naming the actor).
#: Absent types are derived facts, not acts: ``CollectionAccessChanged`` (a projection of the
#: row's access fields) and ``CollectionRuleStateChanged`` (a rule engine state).
ACTIVITY_BY_TYPE: dict[str, tuple[str, str | None]] = {
    COLLECTION_CREATED: ("created", "performed_by"),
    COLLECTION_UPDATED: ("updated", "performed_by"),
    COLLECTION_MOVED: ("moved", "performed_by"),
    COLLECTION_DELETED: ("deleted", "performed_by"),
    COLLECTION_RECOVERED: ("restored", "performed_by"),
    COLLECTION_PURGED: ("purged", None),
    COLLECTION_GRANTED: ("granted", "granted_by"),
    COLLECTION_GRANT_REVOKED: ("revoked", "revoked_by"),
    COLLECTION_OWNER_CHANGED: ("owner_changed", "performed_by"),
    COLLECTION_ITEM_ADDED: ("added", "added_by"),
    COLLECTION_ITEM_REMOVED: ("removed", "removed_by"),
}


def with_activity(event: DomainEvent, collection_name: str = "") -> DomainEvent:
    """``event`` with its ``activity`` block, or unchanged for a derived fact.

    ``collection_name`` is the label (the row's name at the moment of the change); the
    grant events carry their own ``collection_name``. The actor is the writer the row names:
    the relay runs with no request context.
    """
    from shared_utilities.activity import build_activity

    entry = ACTIVITY_BY_TYPE.get(event.detail_type)
    if entry is None:
        return event
    action, actor_field = entry
    spec: dict[str, Any] = {
        "action": action,
        "resource_type": "collection",
        "resource_id": "collection_id",
        "resource_label": "_label",
    }
    if actor_field:
        spec["actor_id"] = actor_field
    label = collection_name or str(event.detail.get("collection_name") or "")
    block = build_activity(spec, {**event.detail, "_label": label}, prefer_field_actor=True)
    if block is None:
        return event
    return DomainEvent(detail_type=event.detail_type, detail={**event.detail, "activity": block})


@dataclass(frozen=True)
class Stamp:
    """What every event of one stream record shares."""

    tenant_id: str
    collection_id: str
    #: ISO-8601 UTC time of the stream record.
    timestamp: str
    #: Identity of the row (its ``PK`` and ``SK``), the first input of every event id.
    row_key: str


def stable_event_id(row_key: str, version: int | str, detail_type: str, qualifier: str = "") -> str:
    """The same id for the same change of the same row, however often it is delivered."""
    digest = hashlib.sha256(
        "\x1f".join((row_key, str(version), detail_type, qualifier)).encode()
    ).hexdigest()
    return f"evt-{digest[:32]}"


def _base(
    stamp: Stamp,
    detail_type: str,
    key_version: int | str,
    qualifier: str = "",
    **fields: Any,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "event_id": stable_event_id(stamp.row_key, key_version, detail_type, qualifier),
        "tenant_id": stamp.tenant_id,
        "timestamp": stamp.timestamp,
        "collection_id": stamp.collection_id,
    }
    detail.update({k: v for k, v in fields.items() if v is not None})
    return detail


def _owner(owner: dict[str, Any]) -> dict[str, str]:
    return {"kind": owner["kind"], "id": owner["id"]}


def purge_at(deleted_at: str) -> str:
    """When a collection deleted at ``deleted_at`` is purged."""
    moment = datetime.fromisoformat(deleted_at.replace("Z", "+00:00"))
    return (moment + timedelta(days=SOFT_DELETE_RETENTION_DAYS)).isoformat().replace("+00:00", "Z")


# --- Collection events ----------------------------------------------------------------


def collection_created(
    stamp: Stamp,
    *,
    version: int,
    owner: dict[str, Any],
    parent_id: str | None,
    type_id: str | None,
    performed_by: str | None,
) -> DomainEvent:
    detail = _base(
        stamp,
        COLLECTION_CREATED,
        version,
        version=version,
        owner=_owner(owner),
        performed_by=performed_by,
    )
    detail["parent_id"] = parent_id
    detail["type_id"] = type_id
    return DomainEvent(detail_type=COLLECTION_CREATED, detail=detail)


def collection_updated(
    stamp: Stamp,
    *,
    version: int,
    owner: dict[str, Any],
    type_id: str | None,
    changed_fields: list[str],
    performed_by: str | None,
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_UPDATED,
        detail=_base(
            stamp,
            COLLECTION_UPDATED,
            version,
            version=version,
            owner=_owner(owner),
            type_id=type_id,
            changed_fields=sorted(changed_fields),
            performed_by=performed_by,
        ),
    )


def collection_moved(
    stamp: Stamp,
    *,
    version: int,
    old_parent_id: str | None,
    new_parent_id: str | None,
    path_version: int,
    performed_by: str | None,
) -> DomainEvent:
    detail = _base(
        stamp,
        COLLECTION_MOVED,
        version,
        version=version,
        pathVersion=max(1, path_version),
        performed_by=performed_by,
    )
    # Both parents are required and null is a value ("was a root"), so they bypass the
    # None-dropping of ``_base``.
    detail["old_parent_id"] = old_parent_id
    detail["new_parent_id"] = new_parent_id
    return DomainEvent(detail_type=COLLECTION_MOVED, detail=detail)


def collection_deleted(
    stamp: Stamp, *, version: int, deleted_at: str, performed_by: str | None
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_DELETED,
        detail=_base(
            stamp,
            COLLECTION_DELETED,
            version,
            version=version,
            root_id=stamp.collection_id,
            deleted_at=deleted_at,
            purge_at=purge_at(deleted_at),
            performed_by=performed_by,
        ),
    )


def collection_recovered(
    stamp: Stamp, *, version: int, recovered_at: str, performed_by: str | None
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_RECOVERED,
        detail=_base(
            stamp,
            COLLECTION_RECOVERED,
            version,
            version=version,
            root_id=stamp.collection_id,
            recovered_at=recovered_at,
            performed_by=performed_by,
        ),
    )


def collection_purged(stamp: Stamp, *, version: int, root_id: str) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_PURGED,
        detail=_base(
            stamp,
            COLLECTION_PURGED,
            version,
            root_id=root_id,
            purged_at=stamp.timestamp,
        ),
    )


def wire_grants(grants: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """The access-event form of a row's grants: per grantee, the level and expiry only."""
    wire: dict[str, dict[str, dict[str, Any]]] = {}
    for kind in ("users", "teams", "tenant"):
        wire[kind] = {}
        for grantee_id, grant in (grants.get(kind) or {}).items():
            entry: dict[str, Any] = {"level": grant["level"]}
            if grant.get("expires_at"):
                entry["expiresAt"] = grant["expires_at"]
            wire[kind][grantee_id] = entry
    return wire


def collection_access_changed(
    stamp: Stamp,
    *,
    version: int,
    status: str,
    owner: dict[str, Any],
    parent_id: str | None,
    path: list[str],
    path_version: int,
    inherit: bool,
    grants: dict[str, Any],
    path_rewrite_blocked: bool = False,
) -> DomainEvent:
    detail = _base(
        stamp,
        COLLECTION_ACCESS_CHANGED,
        version,
        version=version,
        status=status,
        owner=_owner(owner),
        path=list(path),
        pathVersion=path_version,
        inherit=inherit,
        grants=wire_grants(grants),
    )
    detail["parent_id"] = parent_id
    if path_rewrite_blocked:
        # Only ever ``true``: absent means the path is current. Consumers fail closed on it.
        detail["pathRewriteBlocked"] = True
    return DomainEvent(detail_type=COLLECTION_ACCESS_CHANGED, detail=detail)


def collection_granted(
    stamp: Stamp,
    *,
    version: int,
    collection_name: str,
    grantee_kind: str,
    grantee_id: str,
    level: str,
    expires_at: str | None,
    granted_by: str | None,
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_GRANTED,
        detail=_base(
            stamp,
            COLLECTION_GRANTED,
            version,
            qualifier=f"{grantee_kind}:{grantee_id}",
            version=version,
            collection_name=collection_name,
            grantee={"kind": grantee_kind, "id": grantee_id},
            level=level,
            expires_at=expires_at,
            granted_by=granted_by,
        ),
    )


def collection_grant_revoked(
    stamp: Stamp,
    *,
    version: int,
    collection_name: str,
    grantee_kind: str,
    grantee_id: str,
    revoked_by: str | None,
    reason: str,
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_GRANT_REVOKED,
        detail=_base(
            stamp,
            COLLECTION_GRANT_REVOKED,
            version,
            qualifier=f"{grantee_kind}:{grantee_id}",
            version=version,
            collection_name=collection_name,
            grantee={"kind": grantee_kind, "id": grantee_id},
            revoked_by=revoked_by,
            reason=reason,
        ),
    )


def collection_owner_changed(
    stamp: Stamp,
    *,
    version: int,
    old_owner: dict[str, Any],
    new_owner: dict[str, Any],
    reason: str,
    performed_by: str | None,
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_OWNER_CHANGED,
        detail=_base(
            stamp,
            COLLECTION_OWNER_CHANGED,
            version,
            version=version,
            old_owner=_owner(old_owner),
            new_owner=_owner(new_owner),
            reason=reason,
            performed_by=performed_by,
        ),
    )


# --- Item events ----------------------------------------------------------------------


def collection_item_added(
    stamp: Stamp,
    *,
    item_version: int,
    ref: dict[str, Any],
    ref_key: str,
    kind: str,
    asset_id: str | None,
    added_via: str,
    added_by: str | None,
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_ITEM_ADDED,
        detail=_base(
            stamp,
            COLLECTION_ITEM_ADDED,
            item_version,
            ref=ref,
            ref_key=ref_key,
            kind=kind,
            asset_id=asset_id,
            itemVersion=item_version,
            addedVia=added_via,
            added_by=added_by,
        ),
    )


def collection_item_removed(
    stamp: Stamp,
    *,
    item_version: int,
    ref: dict[str, Any],
    ref_key: str,
    kind: str,
    asset_id: str | None,
    removed_via: str,
    removed_by: str | None,
) -> DomainEvent:
    return DomainEvent(
        detail_type=COLLECTION_ITEM_REMOVED,
        detail=_base(
            stamp,
            COLLECTION_ITEM_REMOVED,
            item_version,
            ref=ref,
            ref_key=ref_key,
            kind=kind,
            asset_id=asset_id,
            itemVersion=item_version,
            removedVia=removed_via,
            removed_by=removed_by,
        ),
    )


# --- Rule events ----------------------------------------------------------------------


def collection_rule_state_changed(
    stamp: Stamp,
    *,
    sequence: str,
    rule_id: str,
    rule_version: int,
    state: str,
    backfill: dict[str, Any] | None,
) -> DomainEvent:
    """A rule row has no counter of its own that grows with every write, so its event id
    also carries the stream record's sequence number (stable across redelivery)."""
    return DomainEvent(
        detail_type=COLLECTION_RULE_STATE_CHANGED,
        detail=_base(
            stamp,
            COLLECTION_RULE_STATE_CHANGED,
            rule_version,
            qualifier=f"{state}:{sequence}",
            rule_id=rule_id,
            ruleVersion=rule_version,
            state=state,
            backfill=backfill or None,
        ),
    )
