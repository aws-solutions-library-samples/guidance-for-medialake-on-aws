"""Event → projection row mapping. Pure: no AWS, no clock, no environment.

The projection table holds one row per access-controlled resource, keyed
``RESOURCE#{tenant}#{type}#{id}`` / ``ROW``. A resource type joins the projection by
registering one mapper in :data:`MAPPERS`: the writer, the queue plumbing and the
table are shared and know nothing about any type.

A mapper takes the event ``detail`` and returns a row dict that always carries the keys
the writer relies on: ``PK``, ``SK``, ``version``, ``path_version`` and ``status``. It
raises :class:`MalformedEvent` for anything the schema forbids. Fields the mapper does
not know are ignored (the event contracts are open-content).

Row shape for ``Collection`` (``contracts/events/collection-access-changed.schema.json``)::

    PK, SK="ROW", entity_type, tenant_id, resource_id,
    version, path_version, status, owner_kind, owner_id, parent_id,
    path (root first), inherit,
    grants {users|teams|tenant: {id: {level, expires_at?}}},
    last_event_id
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

ROW_SK = "ROW"
STATUS_PURGED = "purged"

COLLECTION = "Collection"

_STATUSES = frozenset({"active", "deleted", STATUS_PURGED})
_OWNER_KINDS = frozenset({"user", "team", "tenant"})
_LEVELS = frozenset({"viewer", "contributor", "editor", "admin"})
_GRANT_SETS = ("users", "teams", "tenant")

Row = dict[str, Any]


class MalformedEvent(ValueError):  # noqa: N818 - reads as a fact about the event, not an error class
    """The event can never be projected, however often it is retried."""


def resource_key(tenant_id: str, entity_type: str, resource_id: str) -> str:
    """The partition key of one resource row: ``RESOURCE#{tenant}#{type}#{id}``.

    ``#`` is the key separator, so an id that contains one could alias another
    resource's key. The producer mints ids, but the projection is the authorization
    store, so it refuses such an id instead of trusting that.
    """
    for label, value in (("tenant_id", tenant_id), ("type", entity_type), ("id", resource_id)):
        if not isinstance(value, str) or not value or "#" in value:
            raise MalformedEvent(f"{label} must be a non-empty string without '#'")
    return f"RESOURCE#{tenant_id}#{entity_type}#{resource_id}"


def _text(detail: Mapping[str, Any], field: str) -> str:
    value = detail.get(field)
    if not isinstance(value, str) or not value:
        raise MalformedEvent(f"{field} must be a non-empty string")
    return value


def _integer(detail: Mapping[str, Any], field: str, *, minimum: int, required: bool = True) -> int:
    value = detail.get(field)
    if value is None and not required:
        return minimum
    # bool is an int subclass; True would otherwise pass as version 1.
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise MalformedEvent(f"{field} must be an integer >= {minimum}")
    return value


def _grants(raw: Any) -> dict[str, dict[str, dict[str, str]]]:
    if not isinstance(raw, Mapping):
        raise MalformedEvent("grants must be an object")
    grants: dict[str, dict[str, dict[str, str]]] = {}
    for grant_set in _GRANT_SETS:
        entries = raw.get(grant_set)
        if not isinstance(entries, Mapping):
            raise MalformedEvent(f"grants.{grant_set} must be an object")
        mapped: dict[str, dict[str, str]] = {}
        for grantee, grant in entries.items():
            if not isinstance(grantee, str) or not grantee:
                raise MalformedEvent(f"grants.{grant_set} has an empty grantee id")
            if not isinstance(grant, Mapping) or grant.get("level") not in _LEVELS:
                raise MalformedEvent(f"grants.{grant_set}.{grantee} has no valid level")
            entry = {"level": grant["level"]}
            expires_at = grant.get("expiresAt")
            if expires_at is not None:
                if not isinstance(expires_at, str):
                    raise MalformedEvent(f"grants.{grant_set}.{grantee}.expiresAt must be a string")
                # Kept verbatim. Whether it is expired, or unparseable and so treated as
                # expired, is decided by the reader, not here.
                entry["expires_at"] = expires_at
            mapped[grantee] = entry
        grants[grant_set] = mapped
    return grants


def map_collection_access_changed(detail: Mapping[str, Any]) -> Row:
    """``CollectionAccessChanged`` detail → ``Collection`` row."""
    tenant_id = _text(detail, "tenant_id")
    collection_id = _text(detail, "collection_id")
    event_id = _text(detail, "event_id")
    version = _integer(detail, "version", minimum=1)
    path_version = _integer(detail, "pathVersion", minimum=0, required=False)
    status = detail.get("status")
    if status not in _STATUSES:
        raise MalformedEvent(f"status must be one of {sorted(_STATUSES)}")

    row: Row = {
        "PK": resource_key(tenant_id, COLLECTION, collection_id),
        "SK": ROW_SK,
        "entity_type": COLLECTION,
        "tenant_id": tenant_id,
        "resource_id": collection_id,
        "version": version,
        "path_version": path_version,
        "status": status,
        "last_event_id": event_id,
    }

    if status == STATUS_PURGED:
        # A tombstone: it exists so a late, older event cannot bring the collection
        # back, and it keeps nothing a decision could use. Owner, grants and path are
        # dropped, so a purged collection grants nobody anything.
        row.update(
            owner_kind=None,
            owner_id=None,
            parent_id=None,
            path=[],
            inherit=False,
            grants={grant_set: {} for grant_set in _GRANT_SETS},
        )
        return row

    owner = detail.get("owner")
    if (
        not isinstance(owner, Mapping)
        or owner.get("kind") not in _OWNER_KINDS
        or not isinstance(owner.get("id"), str)
        or not owner["id"]
    ):
        raise MalformedEvent("owner must have a kind (user, team, tenant) and an id")
    parent_id = detail.get("parent_id")
    if parent_id is not None and (not isinstance(parent_id, str) or not parent_id):
        raise MalformedEvent("parent_id must be a non-empty string or null")
    path = detail.get("path")
    if not isinstance(path, list) or not all(isinstance(p, str) and p for p in path):
        raise MalformedEvent("path must be a list of non-empty ids")
    inherit = detail.get("inherit")
    if not isinstance(inherit, bool):
        raise MalformedEvent("inherit must be a boolean")

    blocked = detail.get("pathRewriteBlocked")
    if blocked is not None and not isinstance(blocked, bool):
        raise MalformedEvent("pathRewriteBlocked must be a boolean")
    if blocked:
        # Only ever stored when true; a later event without it clears the flag (the row is
        # replaced whole), and the reader fails closed while it is set.
        row["path_rewrite_blocked"] = True

    row.update(
        owner_kind=owner["kind"],
        owner_id=owner["id"],
        parent_id=parent_id,
        path=list(path),
        inherit=inherit,
        grants=_grants(detail.get("grants")),
    )
    return row


@dataclass(frozen=True)
class ResourceMapper:
    """One registered source event: where it must come from and how it maps."""

    source: str
    map: Callable[[Mapping[str, Any]], Row]


#: detail-type → mapper. A new resource type adds one entry here and one EventBridge
#: pattern entry in the stack; nothing else changes.
MAPPERS: dict[str, ResourceMapper] = {
    "CollectionAccessChanged": ResourceMapper(
        source="media-lake.collections", map=map_collection_access_changed
    ),
}


def map_event(source: Any, detail_type: Any, detail: Any) -> Row:
    """Look up the mapper for an event and apply it."""
    mapper = MAPPERS.get(detail_type) if isinstance(detail_type, str) else None
    if mapper is None:
        raise MalformedEvent(f"no mapper registered for detail-type {detail_type!r}")
    if source != mapper.source:
        raise MalformedEvent(f"{detail_type} must come from {mapper.source}, not {source!r}")
    if not isinstance(detail, Mapping):
        raise MalformedEvent("detail must be an object")
    return mapper.map(detail)
