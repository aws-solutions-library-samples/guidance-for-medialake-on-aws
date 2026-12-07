"""Entity Activity: the immutable record of every committed change.

An Activity row is written in the SAME transaction as the change it describes, in
the partition of every entity the change affected. This module is the pure half:
operation identity, ordering timestamps, the row shape and its size limits. The
transaction itself is ``infra.entity_writes``.

Identity
    ``operation_id`` names one committed operation. A change touching several
    entities writes one row per entity, ``activity_id = {operation_id}#{entity_id}``,
    so every row is unique and a retry of the same operation cannot add a second
    row. One row is ``primary`` (it will carry the domain event); the rest are
    ``mirror``.

Content
    Rows store ids, never related-object names: names are resolved at read time
    against the caller's permissions. A core change stores the version pair and the
    changed field names, not the values; the values are read from the two
    ``CORE#V#`` snapshots when someone looks. Other changes may carry a small
    ``details`` dict, capped at :data:`MAX_INLINE_DETAILS_BYTES`.

Pure domain code — no AWS imports.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

__all__ = [
    "ACTOR_TYPES",
    "KINDS",
    "MAX_INLINE_DETAILS_BYTES",
    "ROLE_MIRROR",
    "ROLE_PRIMARY",
    "ActivityContext",
    "activity_id",
    "activity_view",
    "plain_value",
    "actor_from_stamp",
    "redact_stamp",
    "bounded_details",
    "build_activity_row",
    "changed_fields",
    "new_operation_id",
    "occurred_at",
]

ROLE_PRIMARY: Final[str] = "primary"
ROLE_MIRROR: Final[str] = "mirror"

#: Inline ``details`` above this are replaced by their hash.
MAX_INLINE_DETAILS_BYTES: Final[int] = 64 * 1024

#: Every Activity kind. The UI renders one sentence template per kind; the read
#: API applies the existing per-kind permissions (face, evidence, match exclusion,
#: metadata namespace) as query filters, so a new kind must be added here first.
KINDS: Final[frozenset[str]] = frozenset(
    {
        "entity.created",
        "entity.updated",
        "entity.primary_asset_changed",
        "entity.trashed",
        "entity.restored",
        "entity.merged",
        "entity.absorbed",
        "metadata.written",
        "metadata.promoted",
        "metadata.rolled_back",
        "relationship.added",
        "relationship.removed",
        "evidence.attached",
        "evidence.removed",
        "face.attached",
        "face.removed",
        "match_exclusion.added",
        "match_exclusion.removed",
        "art.set",
        "art.removed",
        # The tenant voice registry: a voice cluster bound to the person,
        # and a cluster of theirs merged with another.
        "voice.bound",
        "voice.merged",
    }
)

#: Actor types, from the provenance stamp's ``origin``.
ACTOR_TYPES: Final[frozenset[str]] = frozenset(
    {"user", "api_key", "service", "system", "pipeline", "agent", "connector"}
)

_CORE_BOOKKEEPING: Final[frozenset[str]] = frozenset(
    {"updated_at", "updated_by", "core_version", "PK", "SK", "ENUM_PK", "ENUM_SK"}
)


def new_operation_id() -> str:
    """A fresh operation id: ``op-`` plus 32 hex characters, no ``#``."""
    return f"op-{uuid.uuid4().hex}"


def activity_id(operation_id: str, entity_id: str) -> str:
    """``{operation_id}#{entity_id}`` — unique per operation per entity."""
    if not operation_id or "#" in operation_id or not entity_id or "#" in entity_id:
        raise ValueError("operation and entity ids must be non-empty and contain no '#'")
    return f"{operation_id}#{entity_id}"


_clock_lock = threading.Lock()
_last_stamp: datetime | None = None


def occurred_at(now: datetime | None = None) -> str:
    """A fixed-width UTC stamp, strictly increasing within this process.

    Fixed width (microseconds always present) so lexicographic order is time order
    in the ``ACT#`` sort key. Strictly increasing so two operations from one batch,
    or two quick writes from one Lambda, never share a stamp and keep request order.
    """
    global _last_stamp  # noqa: PLW0603 - process-wide monotonic clock
    with _clock_lock:
        value = (now or datetime.now(UTC)).astimezone(UTC)
        if _last_stamp is not None and value <= _last_stamp:
            value = _last_stamp + timedelta(microseconds=1)
        _last_stamp = value
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def actor_from_stamp(stamp: dict[str, Any] | None) -> dict[str, str]:
    """``{"type", "id"}`` for the row's actor, derived from the provenance stamp.

    The stamp is already the one verified statement of who caused a write; the
    Activity actor is a projection of it so the two can never disagree.
    """
    stamp = stamp or {}
    origin = str(stamp.get("origin") or "system")
    actor = stamp.get("actor") or {}
    kind = str(actor.get("kind") or "")
    actor_type = {
        "user": "api_key" if kind == "api_key" else "user",
        "system": "service" if kind == "service" else "system",
    }.get(origin, origin)
    if actor_type not in ACTOR_TYPES:
        actor_type = "system"
    return {"type": actor_type, "id": str(actor.get("id") or "unknown")}


@dataclass
class IdempotencyClaim:
    """A batch operation's idempotency record, committed with its first write.

    ``item`` is the control-table row (keys included). The first transaction that
    carries it sets ``committed``, so a route that commits twice claims once.
    """

    item: dict[str, Any]
    committed: bool = False


@dataclass
class ActivityContext:
    """Who is making a write and under which operation — passed to every write.

    ``stamp`` is the provenance stamp for this write (``shared_utilities.provenance``).
    ``batch_id``/``batch_sequence`` are set by the batch API; ``run_id`` comes from
    the verified writer run when there is one.
    """

    stamp: dict[str, Any]
    operation_id: str = field(default_factory=new_operation_id)
    batch_id: str | None = None
    batch_sequence: int | None = None
    run_id: str | None = None
    occurred_at: str = field(default_factory=occurred_at)
    #: Set by the batch API on the context of an operation's first write; never
    #: copied to :meth:`child` contexts.
    idempotency: IdempotencyClaim | None = None

    @property
    def actor(self) -> dict[str, str]:
        return actor_from_stamp(self.stamp)

    @property
    def actor_id(self) -> str:
        return self.actor["id"]

    def child(self, index: int) -> ActivityContext:
        """A sub-operation of this one (one per namespace of a multi-namespace patch).

        Each sub-operation is a separate change with its own id and timestamp, so it
        gets its own Activity row and event; all of them still commit together.
        """
        return ActivityContext(
            stamp=self.stamp,
            operation_id=f"{self.operation_id}.{index}",
            batch_id=self.batch_id,
            batch_sequence=self.batch_sequence,
            run_id=self.run_id,
        )

    @classmethod
    def system(cls, service: str) -> ActivityContext:
        """A context for a platform worker acting on its own authority."""
        now = occurred_at()
        return cls(
            stamp={
                "contractVersion": 1,
                "origin": "system",
                "actor": {"kind": "service", "id": service},
                "contributions": [],
                "derivedFrom": [],
                "writtenAt": now,
            },
            occurred_at=now,
        )


def changed_fields(before: dict[str, Any] | None, after: dict[str, Any]) -> list[str]:
    """Sorted names of fields whose value differs, ignoring bookkeeping fields."""
    before = before or {}
    names = (set(before) | set(after)) - _CORE_BOOKKEEPING
    return sorted(n for n in names if before.get(n) != after.get(n))


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))


def bounded_details(details: dict[str, Any] | None) -> dict[str, Any] | None:
    """``details`` if it fits inline, else its hash and size."""
    if not details:
        return None
    encoded = _canonical(details)
    if len(encoded.encode("utf-8")) <= MAX_INLINE_DETAILS_BYTES:
        return details
    return {
        "truncated": True,
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "bytes": len(encoded.encode("utf-8")),
    }


def redact_stamp(value: Any) -> Any:
    """A copy of a provenance stamp with raw prompt text removed.

    Activity, ``CORE`` and core snapshots keep the prompt's identity (``id`` is the
    sha256 of the full text, plus ``length`` and ``truncated``) and every prompt
    ``id``/``version`` snapshot, but never the text itself. Applies to any
    ``inlinePrompt`` at any depth, so a stamp shape change cannot reintroduce it.
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "inlinePrompt" and isinstance(item, dict):
                out[key] = {k: v for k, v in item.items() if k != "text"}
            else:
                out[key] = redact_stamp(item)
        return out
    if isinstance(value, list):
        return [redact_stamp(v) for v in value]
    return value


def build_activity_row(
    ctx: ActivityContext,
    *,
    tenant_id: str,
    entity_id: str,
    kind: str,
    role: str = ROLE_PRIMARY,
    core_version: int | None = None,
    from_version: int | None = None,
    to_version: int | None = None,
    fields_changed: list[str] | None = None,
    related: list[dict[str, str]] | None = None,
    details: dict[str, Any] | None = None,
    namespace: str | None = None,
) -> dict[str, Any]:
    """The Activity row content (without table keys; ``infra`` adds those).

    ``related`` names other objects by ``{"kind", "id"}`` (plus an optional
    ``role``), never by name. ``namespace`` is set on metadata rows so the read side
    can filter by the caller's namespace grants.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown activity kind {kind!r}")
    if role not in (ROLE_PRIMARY, ROLE_MIRROR):
        raise ValueError(f"unknown activity role {role!r}")
    row: dict[str, Any] = {
        "item_type": "activity",
        "tenant_id": tenant_id,
        "entity_id": entity_id,
        "activity_id": activity_id(ctx.operation_id, entity_id),
        "operation_id": ctx.operation_id,
        "kind": kind,
        "role": role,
        "occurred_at": ctx.occurred_at,
        "actor": ctx.actor,
        "provenance": redact_stamp(ctx.stamp),
    }
    optional = {
        "core_version": core_version,
        "from_version": from_version,
        "to_version": to_version,
        "changed_fields": fields_changed or None,
        "related": related or None,
        "details": bounded_details(details),
        "batch_id": ctx.batch_id,
        "batch_sequence": ctx.batch_sequence,
        "run_id": ctx.run_id,
        "namespace": namespace,
    }
    row.update({k: v for k, v in optional.items() if v is not None})
    return row


_VIEW_FIELDS: Final[dict[str, str]] = {
    "activity_id": "activityId",
    "operation_id": "operationId",
    "entity_id": "entityId",
    "kind": "kind",
    "role": "role",
    "occurred_at": "occurredAt",
    "actor": "actor",
    "provenance": "provenance",
    "core_version": "coreVersion",
    "from_version": "fromVersion",
    "to_version": "toVersion",
    "changed_fields": "changedFields",
    "related": "related",
    "details": "details",
    "namespace": "namespace",
    "batch_id": "batchId",
    "batch_sequence": "batchSequence",
    "run_id": "runId",
}


def plain_value(value: Any) -> Any:
    """DynamoDB numbers back to int/float so the view is JSON-native."""
    if isinstance(value, dict):
        return {k: plain_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain_value(v) for v in value]
    if type(value).__name__ == "Decimal":
        return int(value) if value == int(value) else float(value)
    return value


def activity_view(row: dict[str, Any]) -> dict[str, Any]:
    """The API shape of an Activity row (``contracts/entity-activity/activity.schema.json``)."""
    return {
        api: plain_value(row[name])
        for name, api in _VIEW_FIELDS.items()
        if row.get(name) is not None
    }
