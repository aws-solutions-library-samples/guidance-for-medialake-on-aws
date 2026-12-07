"""Display-name history and tombstones — owner-side rows plus the stream relay.

Every renamable resource (prompt, pipeline, block, …) has a *stable id* and a
*display name*. The name is a label: provenance stamps snapshot it at write time
(``nameAtWrite``) and never change, so to let a reader correlate "Pegasus News
Segments" on an old version with "News Story Segmentation" today the OWNER keeps
the full name timeline.

Two rules make the timeline trustworthy:

1. **Written in the owner's transaction.** The ``NAMEREV#`` row is one more item
   in the same ``TransactWriteItems`` as the rename itself, with an
   ``attribute_not_exists`` condition. A rename that committed has its history
   row; a history row never exists for a rename that did not.
2. **Announced from the stream, not the handler.** ``publish_event`` after a
   write can be lost (the handler dies, the bus throttles). The owner's
   DynamoDB stream delivers every committed row at least once, and
   :func:`relay_stream_records` turns ``NAMEREV#`` / ``TOMBSTONE#`` inserts into
   ``ResourceRenamed`` / ``ResourceDeleted`` events with a deterministic
   ``event_id``, so a projector can de-duplicate without state and a late or
   redelivered revision can never roll a current name backwards (projectors
   keep the highest revision they have seen).

Key layout (inside the owner's tenant partition ``PK``)::

    SK = NAMEREV#{kind}#{resource_id}#{revision:06d}
    SK = TOMBSTONE#{kind}#{resource_id}

The owner decides its own ``PK``; this module only knows the ``SK`` shapes.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from typing import Any

from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer

NAME_REVISION_PREFIX = "NAMEREV#"
TOMBSTONE_PREFIX = "TOMBSTONE#"
RECORD_TYPE_NAME_REVISION = "NAME_REVISION"
RECORD_TYPE_TOMBSTONE = "TOMBSTONE"

#: Attribute on the resource's own item that holds its current revision number,
#: so the owner can assign ``revision + 1`` under a condition and two concurrent
#: renames cannot both claim the same revision.
NAME_REVISION_ATTR = "name_revision"

REASON_CREATED = "created"
REASON_RENAMED = "renamed"
REASON_SUPERSEDED = "superseded"
REASON_DELETED = "deleted"

_deserializer = TypeDeserializer()


# ---------------------------------------------------------------------------
# Key shapes
# ---------------------------------------------------------------------------


def name_revision_sk(kind: str, resource_id: str, revision: int) -> str:
    """Sort key of one name revision; zero-padded so a range query sorts numerically."""
    return f"{NAME_REVISION_PREFIX}{kind}#{resource_id}#{revision:06d}"


def name_revision_sk_prefix(kind: str, resource_id: str) -> str:
    """Sort-key prefix of every revision of one resource."""
    return f"{NAME_REVISION_PREFIX}{kind}#{resource_id}#"


def tombstone_sk(kind: str, resource_id: str) -> str:
    return f"{TOMBSTONE_PREFIX}{kind}#{resource_id}"


def name_revision_event_id(kind: str, resource_id: str, revision: int) -> str:
    """Deterministic ``ResourceRenamed`` event id — identical on every redelivery."""
    return f"namerev:{kind}:{resource_id}:{revision}"


def tombstone_event_id(kind: str, resource_id: str) -> str:
    return f"tombstone:{kind}:{resource_id}"


# ---------------------------------------------------------------------------
# Items (for the owner's transaction)
# ---------------------------------------------------------------------------


def name_revision_item(
    *,
    pk: str,
    tenant_id: str,
    kind: str,
    resource_id: str,
    revision: int,
    name: str,
    previous_name: str | None,
    changed_at: str,
    changed_by: str | None,
    reason: str,
    event_source: str,
    coordinate: str | None = None,
) -> dict[str, Any]:
    """The ``NAMEREV#`` row for one revision, ready for the owner's ``Put``.

    ``event_source`` is the owner's EventBridge source (``media-lake.prompts``),
    stored on the row so the relay can announce it without knowing which table
    it is reading.
    """
    if revision < 1:
        raise ValueError("name revisions start at 1")
    if revision == 1 and previous_name is not None:
        raise ValueError("revision 1 is the creation and has no previous name")
    item: dict[str, Any] = {
        "PK": pk,
        "SK": name_revision_sk(kind, resource_id, revision),
        "record_type": RECORD_TYPE_NAME_REVISION,
        "tenant_id": tenant_id,
        "resource_kind": kind,
        "resource_id": resource_id,
        "revision": revision,
        "name": name,
        "previous_name": previous_name,
        "changed_at": changed_at,
        "reason": reason,
        "event_source": event_source,
    }
    if changed_by:
        item["changed_by"] = changed_by
    if coordinate:
        item["coordinate"] = coordinate
    return item


def tombstone_item(
    *,
    pk: str,
    tenant_id: str,
    kind: str,
    resource_id: str,
    last_name: str,
    deleted_at: str,
    deleted_by: str | None,
    event_source: str,
    coordinate: str | None = None,
    superseded_by: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The ``TOMBSTONE#`` row that outlives a deleted resource.

    Old provenance stamps still name the resource by id; the tombstone is what
    lets the owner answer "what was this, and what replaced it" after the
    resource item is gone.
    """
    item: dict[str, Any] = {
        "PK": pk,
        "SK": tombstone_sk(kind, resource_id),
        "record_type": RECORD_TYPE_TOMBSTONE,
        "tenant_id": tenant_id,
        "resource_kind": kind,
        "resource_id": resource_id,
        "last_name": last_name,
        "deleted_at": deleted_at,
        "event_source": event_source,
    }
    if deleted_by:
        item["deleted_by"] = deleted_by
    if coordinate:
        item["coordinate"] = coordinate
    if superseded_by:
        item["superseded_by"] = dict(superseded_by)
    return item


def transact_put(table_name: str, item: dict[str, Any], marshal: Callable[[dict], dict]) -> dict:
    """A ``TransactWriteItems`` ``Put`` for a history row that must not already exist."""
    return {
        "Put": {
            "TableName": table_name,
            "Item": marshal(item),
            "ConditionExpression": "attribute_not_exists(PK)",
        }
    }


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def list_name_history(table: Any, pk: str, kind: str, resource_id: str) -> list[dict[str, Any]]:
    """Every revision of one resource, oldest first (resource-table ``Table`` API)."""
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk)
        & Key("SK").begins_with(name_revision_sk_prefix(kind, resource_id)),
    }
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        kwargs["ExclusiveStartKey"] = last
    return [revision_to_api(i) for i in items]


def get_tombstone(table: Any, pk: str, kind: str, resource_id: str) -> dict[str, Any] | None:
    resp = table.get_item(Key={"PK": pk, "SK": tombstone_sk(kind, resource_id)})
    item = resp.get("Item")
    return tombstone_to_api(item) if item else None


def revision_to_api(item: dict[str, Any]) -> dict[str, Any]:
    """The contract's ``nameRevision`` shape (camelCase) from a stored row."""
    out: dict[str, Any] = {
        "resource": {"kind": item["resource_kind"], "id": item["resource_id"]},
        "revision": int(item["revision"]),
        "name": item.get("name", ""),
        "previousName": item.get("previous_name"),
        "changedAt": item["changed_at"],
        "reason": item.get("reason", REASON_RENAMED),
    }
    if item.get("changed_by"):
        out["changedBy"] = item["changed_by"]
    if item.get("coordinate"):
        out["coordinate"] = item["coordinate"]
    return out


def tombstone_to_api(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "resource": {"kind": item["resource_kind"], "id": item["resource_id"]},
        "lastName": item.get("last_name", ""),
        "deletedAt": item["deleted_at"],
    }
    if item.get("deleted_by"):
        out["deletedBy"] = item["deleted_by"]
    if item.get("coordinate"):
        out["coordinate"] = item["coordinate"]
    if item.get("superseded_by"):
        out["supersededBy"] = dict(item["superseded_by"])
    return out


# ---------------------------------------------------------------------------
# Stream relay
# ---------------------------------------------------------------------------


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def events_for_stream_record(record: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """``(detail_type, source, detail)`` for one DynamoDB stream record, or ``[]``.

    Only ``INSERT`` of a ``NAMEREV#`` or ``TOMBSTONE#`` row produces an event.
    History rows are immutable, so ``MODIFY``/``REMOVE`` are never announced.
    """
    if record.get("eventName") != "INSERT":
        return []
    image = (record.get("dynamodb") or {}).get("NewImage")
    if not image:
        return []
    sk = (image.get("SK") or {}).get("S", "")
    if sk.startswith(NAME_REVISION_PREFIX):
        row = _deserialize(image)
        revision = int(row["revision"])
        detail = {
            "tenant_id": row["tenant_id"],
            "event_id": name_revision_event_id(row["resource_kind"], row["resource_id"], revision),
            "revision": revision_to_api(row),
        }
        return [("ResourceRenamed", row["event_source"], detail)]
    if sk.startswith(TOMBSTONE_PREFIX):
        row = _deserialize(image)
        api = tombstone_to_api(row)
        detail: dict[str, Any] = {
            "tenant_id": row["tenant_id"],
            "event_id": tombstone_event_id(row["resource_kind"], row["resource_id"]),
            "resource": api["resource"],
            "last_name": api["lastName"],
            "deleted_at": api["deletedAt"],
        }
        if "deletedBy" in api:
            detail["deleted_by"] = api["deletedBy"]
        if "coordinate" in api:
            detail["coordinate"] = api["coordinate"]
        if "supersededBy" in api:
            detail["superseded_by"] = api["supersededBy"]
        return [("ResourceDeleted", row["event_source"], detail)]
    return []


def relay_stream_records(
    records: Iterable[dict[str, Any]],
    *,
    put_events: Callable[[list[dict[str, Any]]], None] | None = None,
    event_bus_name: str | None = None,
) -> int:
    """Announce every history row in ``records``; returns the number of events sent.

    Raises on a failed ``PutEvents`` so the stream batch is retried — losing the
    announcement is exactly what this path exists to prevent. ``put_events`` is
    injectable for tests; the default sends to EventBridge in batches of 10.
    """
    entries: list[dict[str, Any]] = []
    bus = event_bus_name or os.environ.get("EVENT_BUS_NAME", "")
    for record in records:
        for detail_type, source, detail in events_for_stream_record(record):
            entries.append(
                {
                    "Source": source,
                    "DetailType": detail_type,
                    "Detail": json.dumps(detail, default=str),
                    "EventBusName": bus,
                }
            )
    if not entries:
        return 0
    sender = put_events or _default_put_events
    for start in range(0, len(entries), 10):
        sender(entries[start : start + 10])
    return len(entries)


def _default_put_events(entries: list[dict[str, Any]]) -> None:
    """Send through the shared transport (EventsV2 when ``EVENT_BUS_ARN`` is set).

    Raises on any rejected entry so the stream batch is retried.
    """
    from shared_utilities.events import put_entries_or_raise

    put_entries_or_raise(entries)
