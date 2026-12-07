"""One entity write = one DynamoDB transaction.

:class:`EntityWrite` collects every item an operation changes — across
``entities-data`` and ``entities-control`` — plus an Activity row per affected
entity and a lifecycle condition on every entity the operation touches, then
commits them in one ``TransactWriteItems``. Either all of it lands or none of it
does, so an entity's history can never disagree with its state.

Lifecycle conditions
    Every touched entity's ``CORE`` is checked, even when the operation does not
    change ``CORE`` (a metadata write, a link, a face). ``LIVE`` is the rule for
    ordinary writes: the entity exists, is active, and is not merged.
    ``REMOVABLE`` (link and match-exclusion removal, the only exceptions) also
    accepts an entity in Trash, but not a merged one. ``NOT_PURGING`` (trashing,
    claiming an erasure) accepts active, Trash and merged losers. When the operation updates ``CORE`` itself, the condition is folded into
    that update — DynamoDB forbids two items on one key in a transaction.

Core versions
    A ``CORE`` change increments ``core_version`` under an optimistic condition and
    writes the full after-state as an immutable ``CORE#V#{n}`` snapshot.

Failures
    A failed lifecycle or version condition becomes a named
    :class:`~domain.write_errors.EntityWriteError` (classified from the old item
    DynamoDB returns, so no extra read). A failed caller-labelled condition raises
    :class:`~domain.write_errors.ConditionFailed` with the label. A lost race
    (``TransactionConflict`` only) is retried up to five times with full jitter
    and then reported as ``CONFLICT_RETRY``.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any, Final

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError
from domain import write_errors as we
from domain.activity import (
    ROLE_PRIMARY,
    ActivityContext,
    IdempotencyClaim,
    build_activity_row,
    redact_stamp,
)

from shared_utilities import entity_keys as ek
from shared_utilities.events import outbox_entry

__all__ = [
    "ANY",
    "CONTROL",
    "DATA",
    "LIVE",
    "MAX_CORE_BYTES",
    "MAX_META_VERSION_BYTES",
    "MAX_METADATA_NAMESPACES",
    "MAX_TRANSACTION_ITEMS",
    "NOT_PURGING",
    "REMOVABLE",
    "EntityWrite",
    "core_snapshot",
    "ensure_metadata_fits",
    "marshal",
    "conflict_retries",
    "run_copy_item",
    "precheck_transaction",
    "transact",
]

DATA: Final[str] = "data"
CONTROL: Final[str] = "control"

#: Lifecycle modes for :meth:`EntityWrite.check`.
LIVE: Final[str] = "live"
REMOVABLE: Final[str] = "removable"
#: Trash and the erasure claim: active, deleted or a merged loser, never purging.
NOT_PURGING: Final[str] = "not_purging"
#: In Trash and nothing else: restore, and claiming a Trash entry for purge.
DELETED: Final[str] = "deleted"
#: Being purged: the purge saga's own final writes.
PURGING: Final[str] = "purging"
ANY: Final[str] = "any"

MAX_TRANSACTION_ITEMS: Final[int] = 100
MAX_TRANSACTION_BYTES: Final[int] = 4 * 1024 * 1024
#: ``CORE`` and each snapshot stay small so every lifecycle check is cheap.
MAX_CORE_BYTES: Final[int] = 32 * 1024

#: One metadata namespace version, and namespaces per entity. The version
#: limit leaves margin under DynamoDB's 400 KB item limit for keys and attributes.
MAX_META_VERSION_BYTES: Final[int] = 256 * 1024
MAX_METADATA_NAMESPACES: Final[int] = 32

_CONFLICT_ATTEMPTS: Final[int] = 5
#: Full jitter: sleep ``uniform(0, min(cap, base * 2**(attempt-1)))`` after each lost
#: attempt, so the four sleeps have ceilings 50/100/200/400 ms.
_BACKOFF_BASE_MS: Final[int] = 50
_BACKOFF_CAP_MS: Final[int] = 400

#: Module attribute so tests can drive the backoff without sleeping.
_sleep = time.sleep

#: Lost races re-sent by this process since it started. The batch API reads the
#: difference across a request to report how contended its writes were.
_retries = 0


def conflict_retries() -> int:
    """How many ``TransactionConflict`` re-sends this process has made so far."""
    return _retries


_serializer = TypeSerializer()
_deserializer = TypeDeserializer()
_client_cache: Any = None

#: Attributes that are table/index plumbing, never part of an entity's state.
_PLUMBING: Final[frozenset[str]] = frozenset(
    {"PK", "SK", *(a for _, pk, sk in ek.DATA_INDEXES for a in (pk, sk))}
)

_LIFECYCLE_NAMES: Final[dict[str, dict[str, str]]] = {
    LIVE: {"#st": "status", "#ls": "lifecycle_state"},
    REMOVABLE: {"#st": "status", "#ls": "lifecycle_state"},
    NOT_PURGING: {"#st": "status"},
    DELETED: {"#st": "status"},
    PURGING: {"#st": "status"},
    ANY: {},
}
_LIFECYCLE_EXPR: Final[dict[str, str]] = {
    LIVE: "attribute_exists(PK) AND #st = :active AND (attribute_not_exists(#ls) OR #ls <> :merged)",
    REMOVABLE: (
        "attribute_exists(PK) AND (#st = :active OR #st = :deleted)"
        " AND (attribute_not_exists(#ls) OR #ls <> :merged)"
    ),
    NOT_PURGING: "attribute_exists(PK) AND (#st = :active OR #st = :deleted)",
    DELETED: "attribute_exists(PK) AND #st = :deleted",
    PURGING: "attribute_exists(PK) AND #st = :purging",
    ANY: "attribute_exists(PK)",
}
_LIFECYCLE_VALUES: Final[dict[str, dict[str, str]]] = {
    LIVE: {":active": "active", ":merged": "merged"},
    REMOVABLE: {":active": "active", ":deleted": "deleted", ":merged": "merged"},
    NOT_PURGING: {":active": "active", ":deleted": "deleted"},
    DELETED: {":deleted": "deleted"},
    PURGING: {":purging": "purging"},
    ANY: {},
}
#: Which check wins when one write asks for two on the same entity. DELETED and
#: PURGING are exact states, never combined with another mode on one entity.
_STRENGTH: Final[dict[str, int]] = {
    ANY: 0,
    NOT_PURGING: 1,
    REMOVABLE: 2,
    LIVE: 3,
    DELETED: 4,
    PURGING: 4,
}


#: Per-event application limit, below EventBridge's 256 KB request cap.
MAX_EVENT_BYTES: Final[int] = 192 * 1024


def outbox_entries(
    operation_id: str, tenant_id: str, entity_id: str, events: list[Any]
) -> list[dict[str, Any]]:
    """The stored form of an operation's domain events.

    The first event's id is the operation id; later ones add ``.e{n}``. Ids are
    fixed now so a relayed duplicate carries the same id and consumers can dedupe.
    """
    entries = []
    for index, event in enumerate(events):
        event_id = operation_id if index == 0 else f"{operation_id}.e{index}"
        entry = outbox_entry(event, event_id=event_id, tenant_id=tenant_id)
        if len(entry["detail"].encode("utf-8")) > MAX_EVENT_BYTES:
            raise we.EntityWriteError(
                we.ENTITY_TOO_LARGE, entity_id, details={"event": entry["detail_type"]}
            )
        entries.append(entry)
    return entries


def _client() -> Any:
    global _client_cache  # noqa: PLW0603
    if _client_cache is None:
        _client_cache = boto3.client("dynamodb")
    return _client_cache


def _to_decimal(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_to_decimal(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_decimal(v) for k, v in value.items()}
    return value


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    return {k: _serializer.serialize(v) for k, v in _to_decimal(item).items()}


def marshal(item: dict[str, Any]) -> dict[str, Any]:
    """*item* in DynamoDB's wire form, for a hand-built transaction item."""
    return _marshal(item)


def _unmarshal(item: dict[str, Any] | None) -> dict[str, Any] | None:
    if not item:
        return None
    return {k: _deserializer.deserialize(v) for k, v in item.items()}


def _item_bytes(marshalled: dict[str, Any]) -> int:
    return len(json.dumps(marshalled, separators=(",", ":"), default=str).encode("utf-8"))


def _table_name(table: str) -> str:
    return ek.data_table_name() if table == DATA else ek.control_table_name()


def core_snapshot(core: dict[str, Any]) -> dict[str, Any]:
    """The entity state a ``CORE#V#`` snapshot records: ``CORE`` without plumbing."""
    return {k: v for k, v in core.items() if k not in _PLUMBING}


def _classify(
    entity_id: str, old: dict[str, Any] | None, expected_version: int | None
) -> we.EntityWriteError:
    """Name why a lifecycle/version condition failed, from the item as it was."""
    if not old:
        return we.EntityWriteError(we.NOT_FOUND, entity_id)
    status = old.get("status")
    if status == "deleted":
        return we.EntityWriteError(we.ENTITY_TRASHED, entity_id)
    if status == "purging":
        return we.EntityWriteError(we.ENTITY_PURGING, entity_id)
    if old.get("lifecycle_state") == "merged":
        return we.EntityWriteError(
            we.ENTITY_MERGED, entity_id, details={"mergedInto": str(old.get("merged_into") or "")}
        )
    current = int(old.get("core_version") or 0)
    if expected_version is not None and current != expected_version:
        return we.EntityWriteError(
            we.VERSION_CONFLICT, entity_id, details={"currentVersion": current}
        )
    # Every lifecycle state the condition accepts was ruled out above, so the only
    # remaining cause is a status this code does not know: report it as a conflict.
    return we.EntityWriteError(we.VERSION_CONFLICT, entity_id, details={"currentVersion": current})


def run_copy_item(tenant_id: str, entity_id: str, ctx: ActivityContext) -> dict[str, Any] | None:
    """The per-entity ``RUN#{batchId}`` copy of a batch's verified provenance, or ``None``.

    Insert-only: every attribute is ``if_not_exists``, so a later write from the same
    batch (a second operation on the entity, a replayed request that reuses the
    batch id) leaves the first copy untouched and never fails the transaction, which
    a ``Put`` with ``attribute_not_exists`` would. Only a write made inside a batch
    has one. The stamp is the redacted one: no raw prompt text.
    """
    if not ctx.batch_id:
        return None
    attributes: dict[str, Any] = {
        "item_type": "run",
        "tenant_id": tenant_id,
        "entity_id": entity_id,
        "batch_id": ctx.batch_id,
        "first_operation_id": ctx.operation_id,
        "recorded_at": ctx.occurred_at,
        "provenance": redact_stamp(ctx.stamp),
    }
    if ctx.run_id:
        attributes["run_id"] = ctx.run_id
    names: dict[str, str] = {}
    values: dict[str, Any] = {}
    parts = []
    for i, (name, value) in enumerate(attributes.items()):
        names[f"#a{i}"] = name
        values[f":a{i}"] = value
        parts.append(f"#a{i} = if_not_exists(#a{i}, :a{i})")
    return {
        "Update": {
            "TableName": _table_name(DATA),
            "Key": _marshal(
                {"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.run_sk(ctx.batch_id)}
            ),
            "UpdateExpression": "SET " + ", ".join(parts),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": _marshal(values),
        }
    }


def ensure_metadata_fits(
    entity_id: str, namespace: str, item: dict[str, Any], *, kind: str = "version"
) -> None:
    """Refuse a metadata version/alias row over 256 KB before DynamoDB sees it."""
    size = _item_bytes(_marshal(item))
    if size > MAX_META_VERSION_BYTES:
        raise we.EntityWriteError(
            we.ENTITY_TOO_LARGE,
            entity_id,
            details={
                "limit": "metadata_version",
                "namespace": namespace,
                "row": kind,
                "maxBytes": MAX_META_VERSION_BYTES,
            },
        )


def precheck_transaction(items: list[dict[str, Any]], subject: str) -> None:
    """Refuse a transaction over 100 items or 4 MB, and one that names an item twice."""
    seen: set[tuple[str, str, str]] = set()
    for body in items:
        part = next(iter(body.values()))
        key = part.get("Item") or part.get("Key") or {}
        if "PK" in key and "SK" in key:
            ident = (str(part.get("TableName")), str(key["PK"]), str(key["SK"]))
            if ident in seen:
                raise ValueError(f"item {ident[1:]} is already part of this write")
            seen.add(ident)
    if (
        len(items) > MAX_TRANSACTION_ITEMS
        or sum(_item_bytes(i) for i in items) > MAX_TRANSACTION_BYTES
    ):
        raise we.EntityWriteError(we.TRANSACTION_TOO_LARGE, subject, details={"items": len(items)})


def _lost_race(exc: ClientError) -> bool:
    """Cancelled only by contention: a TransactionConflict and no failed condition."""
    if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
        return False
    codes = {str(r.get("Code") or "") for r in exc.response.get("CancellationReasons") or []}
    return "TransactionConflict" in codes and "ConditionalCheckFailed" not in codes


def transact(
    items: list[dict[str, Any]],
    subject: str,
    *,
    classify: Callable[[ClientError], Exception | None] | None = None,
    client: Any = None,
) -> None:
    """Send one transaction: precheck, then retry lost races.

    ``TransactionConflict`` is retried up to five times with full jitter; exhaustion
    raises the retryable ``CONFLICT_RETRY``. ``classify`` maps a cancellation with a
    failed condition to the caller's named error; any other error is re-raised.
    ``client`` is a plain DynamoDB client (never a resource's, which would marshal
    the items a second time).
    """
    global _retries  # noqa: PLW0603 - a process-wide tally, read as a difference
    precheck_transaction(items, subject)
    for attempt in range(1, _CONFLICT_ATTEMPTS + 1):
        try:
            (client or _client()).transact_write_items(TransactItems=items)
            return
        except ClientError as exc:
            if not _lost_race(exc):
                if classify is not None and (named := classify(exc)) is not None:
                    raise named from exc
                raise
            if attempt == _CONFLICT_ATTEMPTS:
                raise we.EntityWriteError(we.CONFLICT_RETRY, subject) from exc
            _retries += 1
            ceiling = min(_BACKOFF_CAP_MS, _BACKOFF_BASE_MS * 2 ** (attempt - 1))
            _sleep(random.uniform(0, ceiling) / 1000.0)  # noqa: S311 - jitter, not security


class EntityWrite:
    """Build and commit one transactional entity write."""

    def __init__(self, tenant_id: str, ctx: ActivityContext):
        self.tenant_id = tenant_id
        self.ctx = ctx
        self._items: list[tuple[dict[str, Any], tuple[str, str, int | None]]] = []
        self._keys: set[tuple[str, str, str]] = set()
        self._checks: dict[str, str] = {}
        self._core_written: set[str] = set()
        self._activities: list[dict[str, Any]] = []
        self._run_copies: set[str] = set()

    # ------------------------------------------------------------------
    # Building
    # ------------------------------------------------------------------

    def _add(
        self, op: str, body: dict[str, Any], tag: tuple[str, str, int | None], table: str
    ) -> None:
        key = body.get("Item") or body.get("Key") or {}
        ident = (table, key["PK"]["S"], key["SK"]["S"])
        if ident in self._keys:
            raise ValueError(f"item {ident[1:]} is already part of this write")
        self._keys.add(ident)
        self._items.append(({op: {"TableName": _table_name(table), **body}}, tag))

    def check(self, entity_id: str, mode: str = LIVE) -> None:
        """Require *entity_id*'s lifecycle to satisfy *mode* when the write commits."""
        current = self._checks.get(entity_id)
        if current is None or _STRENGTH[mode] > _STRENGTH[current]:
            self._checks[entity_id] = mode

    def create_core(self, core: dict[str, Any]) -> int:
        """Insert a new entity's ``CORE`` (version 1) and its first snapshot."""
        entity_id = str(core["entity_id"])
        state = {**core_snapshot(core), "core_version": 1}
        if "provenance" in state:
            state["provenance"] = redact_stamp(state["provenance"])
        item = {
            **state,
            "PK": ek.entity_pk(self.tenant_id, entity_id),
            "SK": ek.CORE,
            **ek.enum_keys(self.tenant_id, entity_id),
        }
        marshalled = _marshal(item)
        if _item_bytes(marshalled) > MAX_CORE_BYTES:
            raise we.EntityWriteError(we.ENTITY_TOO_LARGE, entity_id)
        self._add(
            "Put",
            {"Item": marshalled, "ConditionExpression": "attribute_not_exists(PK)"},
            ("label", f"exists:{entity_id}", None),
            DATA,
        )
        self._snapshot(entity_id, 1, state, tag=("label", f"exists:{entity_id}", None))
        self._core_written.add(entity_id)
        self._checks.pop(entity_id, None)
        return 1

    def update_core(
        self,
        entity_id: str,
        before: dict[str, Any],
        *,
        set_fields: dict[str, Any] | None = None,
        remove_fields: Iterable[str] = (),
        mode: str = LIVE,
        expected_version: int | None = None,
        index_set: dict[str, str] | None = None,
        index_remove: Iterable[str] = (),
    ) -> tuple[int, dict[str, Any]]:
        """Update ``CORE`` to a new version; return ``(new_version, after_state)``.

        ``before`` is the caller's consistent read of ``CORE``. The update is
        conditional on ``expected_version`` (the caller's, or ``before``'s when the
        caller gave none) and on the lifecycle *mode*. ``index_set``/``index_remove``
        write sparse index attributes (the Trash keys), which are plumbing and never
        part of the entity's state or its snapshot.
        """
        current = int(before.get("core_version") or 0)
        expected = current if expected_version is None else expected_version
        new_version = expected + 1
        sets = {
            k: v
            for k, v in (set_fields or {}).items()
            if k not in _PLUMBING and k != "core_version"
        }
        removes = [k for k in remove_fields if k not in _PLUMBING and k not in sets]
        if "provenance" in sets:
            sets["provenance"] = redact_stamp(sets["provenance"])
        after = {**core_snapshot(before), **sets, "core_version": new_version}
        if "provenance" in after:
            after["provenance"] = redact_stamp(after["provenance"])
        for name in removes:
            after.pop(name, None)
        if _item_bytes(_marshal(after)) > MAX_CORE_BYTES:
            raise we.EntityWriteError(we.ENTITY_TOO_LARGE, entity_id)

        names = dict(_LIFECYCLE_NAMES[mode]) | {"#cv": "core_version"}
        values: dict[str, Any] = dict(_LIFECYCLE_VALUES[mode]) | {
            ":cv": expected,
            ":ncv": new_version,
        }
        set_parts = ["#cv = :ncv"]
        for i, (name, value) in enumerate(sets.items()):
            names[f"#s{i}"] = name
            values[f":s{i}"] = value
            set_parts.append(f"#s{i} = :s{i}")
        for i, (name, value) in enumerate((index_set or {}).items()):
            names[f"#x{i}"] = name
            values[f":x{i}"] = value
            set_parts.append(f"#x{i} = :x{i}")
        remove_parts = []
        for i, name in enumerate(removes):
            names[f"#r{i}"] = name
            remove_parts.append(f"#r{i}")
        for i, name in enumerate(n for n in index_remove if n not in (index_set or {})):
            names[f"#y{i}"] = name
            remove_parts.append(f"#y{i}")
        expr = "SET " + ", ".join(set_parts)
        if remove_parts:
            expr += " REMOVE " + ", ".join(remove_parts)
        condition = f"({_LIFECYCLE_EXPR[mode]}) AND " + (
            "#cv = :cv" if expected else "(attribute_not_exists(#cv) OR #cv = :cv)"
        )
        self._add(
            "Update",
            {
                "Key": _marshal({"PK": ek.entity_pk(self.tenant_id, entity_id), "SK": ek.CORE}),
                "UpdateExpression": expr,
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": _marshal(values),
                "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
            },
            ("lifecycle", entity_id, expected),
            DATA,
        )
        self._snapshot(entity_id, new_version, after)
        self._core_written.add(entity_id)
        self._checks.pop(entity_id, None)
        return new_version, after

    def _snapshot(
        self,
        entity_id: str,
        version: int,
        state: dict[str, Any],
        *,
        tag: tuple[str, str, int | None] | None = None,
    ) -> None:
        item = {
            **state,
            "PK": ek.entity_pk(self.tenant_id, entity_id),
            "SK": ek.core_version_sk(version),
            "item_type": "core_version",
            "core_version": version,
            "snapshot_at": self.ctx.occurred_at,
        }
        self._add(
            "Put",
            {"Item": _marshal(item), "ConditionExpression": "attribute_not_exists(PK)"},
            tag or ("lifecycle", entity_id, version - 1),
            DATA,
        )

    def put(
        self,
        item: dict[str, Any],
        *,
        table: str = DATA,
        condition: str | None = None,
        names: dict[str, str] | None = None,
        values: dict[str, Any] | None = None,
        label: str | None = None,
    ) -> None:
        body: dict[str, Any] = {"Item": _marshal(item)}
        self._with_condition(body, condition, names, values)
        self._add("Put", body, ("label", label or "put", None), table)

    def delete(
        self,
        key: dict[str, str],
        *,
        table: str = DATA,
        condition: str | None = None,
        names: dict[str, str] | None = None,
        values: dict[str, Any] | None = None,
        label: str | None = None,
    ) -> None:
        body: dict[str, Any] = {"Key": _marshal(key)}
        self._with_condition(body, condition, names, values)
        self._add("Delete", body, ("label", label or "delete", None), table)

    def update(
        self,
        key: dict[str, str],
        expression: str,
        *,
        table: str = DATA,
        names: dict[str, str] | None = None,
        values: dict[str, Any] | None = None,
        condition: str | None = None,
        label: str | None = None,
    ) -> None:
        body: dict[str, Any] = {"Key": _marshal(key), "UpdateExpression": expression}
        self._with_condition(body, condition, names, values)
        self._add("Update", body, ("label", label or "update", None), table)

    @staticmethod
    def _with_condition(
        body: dict[str, Any],
        condition: str | None,
        names: dict[str, str] | None,
        values: dict[str, Any] | None,
    ) -> None:
        if condition:
            body["ConditionExpression"] = condition
        if names:
            body["ExpressionAttributeNames"] = names
        if values:
            body["ExpressionAttributeValues"] = _marshal(values)

    def activity(
        self,
        entity_id: str,
        kind: str,
        *,
        role: str = ROLE_PRIMARY,
        ctx: ActivityContext | None = None,
        events: list[Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Add *entity_id*'s Activity row for this operation; return its content.

        ``ctx`` overrides the write's context for a sub-operation (see
        ``ActivityContext.child``). ``events`` are the operation's domain events
        (dataclasses with ``source``/``detail_type``): they are stored on this row,
        committed with the change, and published by the Activity relay. Only a
        primary row carries events, so an operation publishes each event once.
        """
        active = ctx or self.ctx
        row = build_activity_row(
            active,
            tenant_id=self.tenant_id,
            entity_id=entity_id,
            kind=kind,
            role=role,
            **fields,
        )
        item = {
            **row,
            "PK": ek.entity_pk(self.tenant_id, entity_id),
            "SK": ek.act_sk(row["occurred_at"], row["activity_id"]),
            **ek.relay_keys("index", row["activity_id"], row["occurred_at"], entity_id),
        }
        if events:
            if role != ROLE_PRIMARY:
                raise ValueError("only a primary Activity row carries domain events")
            item["events"] = outbox_entries(active.operation_id, self.tenant_id, entity_id, events)
            item.update(ek.relay_keys("event", row["activity_id"], row["occurred_at"], entity_id))
        self._add(
            "Put",
            {"Item": _marshal(item), "ConditionExpression": "attribute_not_exists(PK)"},
            ("label", f"activity:{entity_id}", None),
            DATA,
        )
        self._activities.append(row)
        self._run_copy(entity_id, active)
        return row

    def _run_copy(self, entity_id: str, ctx: ActivityContext) -> None:
        """Add this entity's ``RUN#{batchId}`` copy once per write."""
        if entity_id in self._run_copies:
            return
        item = run_copy_item(self.tenant_id, entity_id, ctx)
        if item is None:
            return
        self._run_copies.add(entity_id)
        self._add(
            "Update",
            {k: v for k, v in item["Update"].items() if k != "TableName"},
            ("label", f"run:{entity_id}", None),
            DATA,
        )

    # ------------------------------------------------------------------
    # Committing
    # ------------------------------------------------------------------

    def _transact_items(self) -> tuple[list[dict[str, Any]], list[tuple[str, str, int | None]]]:
        items = [i for i, _ in self._items]
        tags = [t for _, t in self._items]
        for entity_id, mode in self._checks.items():
            if entity_id in self._core_written:
                continue
            body: dict[str, Any] = {
                "TableName": _table_name(DATA),
                "Key": _marshal({"PK": ek.entity_pk(self.tenant_id, entity_id), "SK": ek.CORE}),
                "ConditionExpression": _LIFECYCLE_EXPR[mode],
                "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
            }
            if mode != ANY:
                body["ExpressionAttributeNames"] = dict(_LIFECYCLE_NAMES[mode])
                body["ExpressionAttributeValues"] = _marshal(dict(_LIFECYCLE_VALUES[mode]))
            items.append({"ConditionCheck": body})
            tags.append(("lifecycle", entity_id, None))
        return items, tags

    def commit(self) -> list[dict[str, Any]]:
        """Commit everything in one transaction; return this operation's Activity rows."""
        items, tags = self._transact_items()
        if not items:
            return []
        claim = self.ctx.idempotency
        if claim is not None and not claim.committed:
            items.append(idempotency_put(claim))
            tags.append(("label", "idempotency", None))
        primary = next(iter(self._checks), None) or next(iter(self._core_written), "")

        def classify(exc: ClientError) -> Exception | None:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                return None
            reasons = exc.response.get("CancellationReasons") or []
            failed = [
                (tags[i], reason)
                for i, reason in enumerate(reasons)
                if reason.get("Code") == "ConditionalCheckFailed" and i < len(tags)
            ]
            # A lifecycle failure outranks a labelled one: a link to a trashed
            # entity is "trashed", never "already exists".
            for (kind, subject, expected), reason in failed:
                if kind == "lifecycle":
                    return self._lifecycle_error(subject, reason, expected)
            if failed:
                return we.ConditionFailed(failed[0][0][1])
            return None

        transact(items, primary, classify=classify)
        if claim is not None:
            claim.committed = True
        return list(self._activities)

    def _lifecycle_error(
        self, entity_id: str, reason: dict[str, Any], expected: int | None
    ) -> we.EntityWriteError:
        old = _unmarshal(reason.get("Item"))
        if old is None:
            # Not every caller (or emulator) returns the old item; read it.
            response = _client().get_item(
                TableName=_table_name(DATA),
                Key=_marshal({"PK": ek.entity_pk(self.tenant_id, entity_id), "SK": ek.CORE}),
                ConsistentRead=True,
            )
            old = _unmarshal(response.get("Item"))
        return _classify(entity_id, old, expected)


# ----------------------------------------------------------------------
# Building blocks for repositories that assemble their own transaction
# (face attachment, with its own contention retry and cancellation codes).
# ----------------------------------------------------------------------


def idempotency_put(claim: IdempotencyClaim) -> dict[str, Any]:
    """The conditional ``Put`` of a batch idempotency record.

    Absent, or present but past its expiry (TTL deletion lags by up to days), is
    free to claim; a live record fails the transaction, and the batch handler
    re-reads it to answer replayed or mismatched.
    """
    return {
        "Put": {
            "TableName": _table_name(CONTROL),
            "Item": _marshal(claim.item),
            "ConditionExpression": "attribute_not_exists(PK) OR #ttl < :now",
            "ExpressionAttributeNames": {"#ttl": "ttl"},
            "ExpressionAttributeValues": _marshal({":now": int(time.time())}),
        }
    }


def idempotency_items(ctx: ActivityContext) -> list[dict[str, Any]]:
    """``[idempotency Put]`` for a hand-built transaction, or ``[]``. Append LAST, so
    the caller's cancellation-reason indexes are unchanged."""
    claim = ctx.idempotency
    return [idempotency_put(claim)] if claim is not None and not claim.committed else []


def mark_idempotency_committed(ctx: ActivityContext) -> None:
    if ctx.idempotency is not None:
        ctx.idempotency.committed = True


def lifecycle_check_item(tenant_id: str, entity_id: str, mode: str = LIVE) -> dict[str, Any]:
    """A ``ConditionCheck`` on *entity_id*'s ``CORE`` for *mode*, ready to append."""
    body: dict[str, Any] = {
        "TableName": _table_name(DATA),
        "Key": _marshal({"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.CORE}),
        "ConditionExpression": _LIFECYCLE_EXPR[mode],
        "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
    }
    if mode != ANY:
        body["ExpressionAttributeNames"] = dict(_LIFECYCLE_NAMES[mode])
        body["ExpressionAttributeValues"] = _marshal(dict(_LIFECYCLE_VALUES[mode]))
    return {"ConditionCheck": body}


def activity_item(
    ctx: ActivityContext, tenant_id: str, entity_id: str, kind: str, **fields: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(transact item, row)`` for one Activity row, ready to append."""
    row = build_activity_row(ctx, tenant_id=tenant_id, entity_id=entity_id, kind=kind, **fields)
    item = {
        **row,
        "PK": ek.entity_pk(tenant_id, entity_id),
        "SK": ek.act_sk(row["occurred_at"], row["activity_id"]),
        **ek.relay_keys("index", row["activity_id"], row["occurred_at"], entity_id),
    }
    return (
        {
            "Put": {
                "TableName": _table_name(DATA),
                "Item": _marshal(item),
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        },
        row,
    )


def lifecycle_error(tenant_id: str, entity_id: str, reason: dict[str, Any]) -> we.EntityWriteError:
    """The named error for a failed :func:`lifecycle_check_item`."""
    old = _unmarshal(reason.get("Item"))
    if old is None:
        response = _client().get_item(
            TableName=_table_name(DATA),
            Key=_marshal({"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.CORE}),
            ConsistentRead=True,
        )
        old = _unmarshal(response.get("Item"))
    return _classify(entity_id, old, None)
