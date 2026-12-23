"""The connector's rows in its own connectors-table partition (1.0.0).

``PK = CONNECTOR_STATE_PK`` (the connector's partition) is the only partition the
connector's role may touch. Beside the connector record live:

* ``SK = SOURCE#{sourceRef}`` — written by the connectors API: ``source_ref``,
  ``label``, ``config``, ``status`` (``watching``), ``added_at``, ``added_by``. Read here
  only.
* ``SK = SOURCESTATE#{sourceRef}`` — 1.0.0 keeps translation state and the status fields
  connector health and the sources section read, never whether a derived asset was registered:

  - written at registration (:mod:`register`): ``asset_id``, ``store`` (the store's host
    token), ``clock``, and the scope the snapshot read: ``renditions_scope_source_ids``,
    ``flow_ids``, ``playing_external_id``, ``playing_flow_ids``. The connectors service's
    scope route (``PUT /connectors/{id}/sources/{ref}/scope``) rewrites the same four
    after every complete snapshot, with its own ``UpdateItem`` of those fields only;
  - the cumulative ``head`` and ``available_from`` the worker has published (ns strings,
    never lowered), the delivery that last raised each (``head_delivery``,
    ``available_from_delivery``, so a redelivered delivery publishes the same answer) and
    the value before it (``available_from_previous``), ``head_moved_at``, ``end`` (set by
    ``TamsSourceIdle {complete}``, removed by the next head move), ``segments_updated``;
  - ``renditions_requested_at`` (when an event last asked for a rendition refresh),
    ``write_since`` (the head when ``createDerivedAssetSources`` was first seen on) and,
    in poll mode, ``poll_roots`` (``{flow id: growing | stopped}`` of the top-level flows
    the last poll saw);
  - ``observed_at``, ``report_interval``, ``error`` (``{code, message, origin}``, origin
    ``store_read`` | ``webhook_check`` | ``publish``), ``failure_count``, ``succeeded_at``.

  Every write of this worker is an ``UpdateItem`` of the fields it changes, conditioned on
  the row's ``rev`` (optimistic: re-read and recomputed on a conflict), so the
  translator, the tick and the scope route never overwrite each other's fields.
* ``SK = WEBHOOK#`` — webhook mode only (:class:`WebhookRow`): the store webhook this
  worker registered, the filters it last sent, its state and its key's version. The
  connectors service creates the row's commit (``pending`` → ``active``), sets
  ``deactivating`` and deletes it; this worker writes ``pending`` and moves it between
  ``active``, ``repairing`` and ``degraded``, always conditional on the state it read, so
  it never overwrites a ``deactivating`` the service wrote meanwhile.

1.0.0 writes no ``CUTSTORE#`` or ``CUTDELETE#`` row: derived assets and their own store
Sources belong to the TAMS pipelines.

Timeline positions are Unix-epoch nanoseconds stored as decimal strings: they are
signed 64-bit values and must survive DynamoDB's number type exactly.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

SOURCE_PREFIX = "SOURCE#"
STATE_PREFIX = "SOURCESTATE#"
#: The one store-webhook row in the partition (webhook mode).
WEBHOOK_SK = "WEBHOOK#"
WATCHING = "watching"

#: ``error.origin``: which job wrote the error, so a clean outcome clears only its own.
STORE_READ = "store_read"
WEBHOOK_CHECK = "webhook_check"
PUBLISH = "publish"
ERROR_ORIGINS = (STORE_READ, WEBHOOK_CHECK, PUBLISH)

#: How many times a conflicting state write is re-read and recomputed.
UPDATE_ATTEMPTS = 6

_NS_FIELDS = frozenset({"head", "end", "available_from", "available_from_previous", "write_since"})


@dataclass(frozen=True)
class SourceState:
    """What the worker last published about one source (see the module docstring)."""

    source_ref: str
    asset_id: str | None = None
    store: str | None = None
    renditions_scope_source_ids: tuple[str, ...] = ()
    flow_ids: tuple[str, ...] = ()
    playing_external_id: str | None = None
    playing_flow_ids: tuple[str, ...] = ()
    head: int | None = None
    head_delivery: str | None = None
    head_moved_at: str | None = None
    end: int | None = None
    available_from: int | None = None
    available_from_delivery: str | None = None
    available_from_previous: int | None = None
    #: The store's time of the newest playing-flow segment (ISO-8601).
    segments_updated: str | None = None
    renditions_requested_at: str | None = None
    write_since: int | None = None
    poll_roots: dict[str, str] = field(default_factory=dict)
    observed_at: str | None = None
    report_interval: int | None = None
    #: ``{code, message, origin}`` of the newest failure; ``None`` once its job is clean.
    error: dict[str, str] | None = None
    succeeded_at: str | None = None
    failure_count: int = 0
    clock: str | None = None
    #: ``clockOffsetSeconds`` as last stamped; ``None`` on a row no tick has stamped yet.
    clock_offset_seconds: float | None = None
    #: The optimistic-lock counter of the row; ``None`` before the worker first wrote it.
    rev: int | None = None

    def with_(self, **changes: Any) -> SourceState:
        return replace(self, **changes)

    @property
    def error_origin(self) -> str | None:
        """The job that wrote ``error`` (a row without an origin reads as a store read)."""
        if not self.error:
            return None
        return self.error.get("origin") or STORE_READ


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    return None if value is None or value == "" else int(value)


def native(value: Any) -> Any:
    """A stored value with JSON-native numbers (DynamoDB hands back Decimals)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [native(v) for v in value]
    return value


def native_config(value: Any) -> dict[str, Any] | None:
    """A settings map with JSON-native numbers."""
    return native(value) if isinstance(value, dict) else None


def watched_sources(table: Any, pk: str) -> list[dict[str, Any]]:
    """Every ``SOURCE#`` row in the partition whose status is ``watching``."""
    from boto3.dynamodb.conditions import Key

    rows: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(SOURCE_PREFIX),
    }
    while True:
        page = table.query(**kwargs)
        rows.extend(
            item for item in page.get("Items", ()) if str(item.get("status") or "") == WATCHING
        )
        last = page.get("LastEvaluatedKey")
        if not last:
            return rows
        kwargs["ExclusiveStartKey"] = last


def source_ref_of(row: Mapping[str, Any]) -> str:
    return str(row.get("source_ref") or str(row["SK"]).split("#", 1)[1])


def load_source(table: Any, pk: str, source_ref: str) -> dict[str, Any] | None:
    return table.get_item(
        Key={"PK": pk, "SK": f"{SOURCE_PREFIX}{source_ref}"}, ConsistentRead=True
    ).get("Item")


def load_state(table: Any, pk: str, source_ref: str) -> SourceState:
    item = table.get_item(
        Key={"PK": pk, "SK": f"{STATE_PREFIX}{source_ref}"}, ConsistentRead=True
    ).get("Item")
    if not item:
        return SourceState(source_ref=source_ref)
    return state_from_item(source_ref, item)


def _strings(value: Any) -> tuple[str, ...]:
    return tuple(str(v) for v in value or ())


def state_from_item(source_ref: str, item: Mapping[str, Any]) -> SourceState:
    """A ``SOURCESTATE#`` row as read from the table."""
    error = item.get("error")
    roots = item.get("poll_roots")
    return SourceState(
        source_ref=source_ref,
        asset_id=item.get("asset_id") or None,
        store=item.get("store") or None,
        renditions_scope_source_ids=_strings(item.get("renditions_scope_source_ids")),
        flow_ids=_strings(item.get("flow_ids")),
        playing_external_id=item.get("playing_external_id") or None,
        playing_flow_ids=_strings(item.get("playing_flow_ids")),
        head=_int(item.get("head")),
        head_delivery=item.get("head_delivery") or None,
        head_moved_at=item.get("head_moved_at") or None,
        end=_int(item.get("end")),
        available_from=_int(item.get("available_from")),
        available_from_delivery=item.get("available_from_delivery") or None,
        available_from_previous=_int(item.get("available_from_previous")),
        segments_updated=item.get("segments_updated") or None,
        renditions_requested_at=item.get("renditions_requested_at") or None,
        write_since=_int(item.get("write_since")),
        poll_roots={str(k): str(v) for k, v in roots.items()} if isinstance(roots, dict) else {},
        observed_at=item.get("observed_at") or None,
        report_interval=_int(item.get("report_interval")),
        error=(
            {
                "code": str(error.get("code") or ""),
                "message": str(error.get("message") or ""),
                **({"origin": str(error["origin"])} if error.get("origin") else {}),
            }
            if isinstance(error, dict)
            else None
        ),
        succeeded_at=item.get("succeeded_at") or None,
        failure_count=_int(item.get("failure_count")) or 0,
        clock=item.get("clock") or None,
        clock_offset_seconds=_float(item.get("clock_offset_seconds")),
        rev=_int(item.get("rev")),
    )


def partition(table: Any, pk: str) -> tuple[dict[str, dict[str, Any]], dict[str, SourceState]]:
    """The watched sources (``SOURCE#`` rows with status ``watching``) and every
    ``SOURCESTATE#`` row, keyed by ``sourceRef``: two sort-key-bounded paged queries."""
    from boto3.dynamodb.conditions import Key

    watched: dict[str, dict[str, Any]] = {}
    for item in watched_sources(table, pk):
        watched[source_ref_of(item)] = item
    states: dict[str, SourceState] = {}
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(STATE_PREFIX),
    }
    while True:
        page = table.query(**kwargs)
        for item in page.get("Items", ()):
            ref = str(item.get("SK") or "")[len(STATE_PREFIX) :]
            states[ref] = state_from_item(ref, item)
        last = page.get("LastEvaluatedKey")
        if not last:
            return watched, states
        kwargs["ExclusiveStartKey"] = last


# ------------------------------------------------------------------ state writes

#: Remove the attribute (a value in a change set).
REMOVE = object()


class StateChanged(RuntimeError):
    """The row changed under every attempt (``rev`` kept moving)."""


def _stored(name: str, value: Any) -> Any:
    if name in _NS_FIELDS and value is not None:
        return str(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def write_changes(table: Any, pk: str, state: SourceState, changes: Mapping[str, Any]) -> None:
    """One ``UpdateItem`` of ``changes`` (``REMOVE`` removes), conditioned on the ``rev``
    ``state`` was read at; raises ``ConditionalCheckFailedException`` (botocore) when the
    row moved meanwhile."""
    sets: list[str] = []
    removes: list[str] = []
    names: dict[str, str] = {"#rev": "rev", "#ref": "source_ref"}
    values: dict[str, Any] = {":one": 1, ":ref": state.source_ref}
    for index, (name, value) in enumerate(sorted(changes.items())):
        key = f"#f{index}"
        names[key] = name
        if value is REMOVE or value is None:
            removes.append(key)
        else:
            values[f":v{index}"] = _stored(name, value)
            sets.append(f"{key} = :v{index}")
    sets.append("#ref = :ref")
    sets.append("#rev = if_not_exists(#rev, :zero) + :one")
    values[":zero"] = 0
    expression = "SET " + ", ".join(sets)
    if removes:
        expression += " REMOVE " + ", ".join(removes)
    if state.rev is None:
        condition = "attribute_not_exists(#rev)"
    else:
        condition = "#rev = :expected"
        values[":expected"] = state.rev
    table.update_item(
        Key={"PK": pk, "SK": f"{STATE_PREFIX}{state.source_ref}"},
        UpdateExpression=expression,
        ConditionExpression=condition,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def update_state(
    table: Any,
    pk: str,
    source_ref: str,
    decide: Callable[[SourceState], tuple[Mapping[str, Any], Any]],
    *,
    state: SourceState | None = None,
) -> tuple[SourceState, Any]:
    """Read the row (or start from ``state``), let ``decide`` compute ``(changes,
    result)`` from it, and write the changes conditioned on its ``rev``. A conflict
    re-reads and decides again, so a decision always rests on the row it changes.
    Answers the state after the write and ``decide``'s result."""
    from botocore.exceptions import ClientError

    current = state if state is not None else load_state(table, pk, source_ref)
    for _attempt in range(UPDATE_ATTEMPTS):
        changes, result = decide(current)
        if not changes:
            return current, result
        try:
            write_changes(table, pk, current, changes)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            current = load_state(table, pk, source_ref)
            continue
        applied = {
            name: (None if value is REMOVE else value)
            for name, value in changes.items()
            if name in SourceState.__dataclass_fields__
        }
        return current.with_(**applied, rev=(current.rev or 0) + 1), result
    raise StateChanged(source_ref)


def failed(state: SourceState, code: str, message: str, origin: str) -> dict[str, Any]:
    """The changes recording one failure of ``origin``'s job (a store read also counts)."""
    changes: dict[str, Any] = {
        "error": {"code": code, "message": message[:500], "origin": origin},
    }
    if origin == STORE_READ:
        changes["failure_count"] = state.failure_count + 1
    return changes


def cleared(state: SourceState, origin: str, *, now: str | None = None) -> dict[str, Any]:
    """The changes after ``origin``'s job came out clean: its own error cleared (another
    job's stays), and for a store read ``succeeded_at`` and a reset ``failure_count``."""
    changes: dict[str, Any] = {}
    if state.error_origin == origin:
        changes["error"] = REMOVE
    if origin == STORE_READ:
        if now is not None:
            changes["succeeded_at"] = now
        if state.failure_count:
            changes["failure_count"] = 0
    return changes


# ---------------------------------------------------------------------- WEBHOOK#

#: The ``WEBHOOK#`` row's states. The worker writes ``pending``, ``active``,
#: ``repairing`` and ``degraded``; the connectors service commits ``pending`` to
#: ``active`` and writes ``deactivating``.
PENDING = "pending"
ACTIVE = "active"
REPAIRING = "repairing"
DEGRADED = "degraded"
DEACTIVATING = "deactivating"
#: The states in which the subscription is committed (webhook mode, with the queue set).
EFFECTIVE_STATES = frozenset({ACTIVE, REPAIRING, DEGRADED})


@dataclass(frozen=True)
class WebhookRow:
    """The store webhook this worker owns (``SK = WEBHOOK#``)."""

    webhook_id: str
    state: str = PENDING
    endpoint_id: str | None = None
    #: The connector endpoint the store posts to.
    url: str | None = None
    #: The store's host (for the runbook when a webhook is left in the store).
    store_host: str | None = None
    #: The filters last sent to the store.
    source_ids: tuple[str, ...] = ()
    flow_ids: tuple[str, ...] = ()
    #: The store's status at the last check (``created`` | ``started`` | …).
    store_status: str | None = None
    checked_at: str | None = None
    repaired_at: str | None = None
    repairs: int = 0
    #: Checks failed in a row; two make the row ``degraded``.
    check_failures: int = 0
    #: When the translator last handled a store hint (written at most once a minute).
    last_delivery_at: str | None = None
    #: The secret version id the store was last given, and when that key was made.
    key_version: str | None = None
    key_created_at: str | None = None
    #: ``{phase, version_id, rotated_at}`` while a key rotation waits for its second step.
    rotation: dict[str, str] | None = None
    #: Set while the administrator has paused the connector.
    paused: bool = False
    #: ``{code, message}`` of the last failure; ``None`` after a check succeeded.
    last_error: dict[str, str] | None = None

    def with_(self, **changes: Any) -> WebhookRow:
        return replace(self, **changes)


class WebhookRowChanged(RuntimeError):
    """The row's state changed (or the row went) since it was read: another writer,
    the connectors service's ``deactivating`` or its delete, comes first."""


def load_webhook_row(table: Any, pk: str) -> WebhookRow | None:
    """The ``WEBHOOK#`` row (one consistent read), or ``None``."""
    item = table.get_item(Key={"PK": pk, "SK": WEBHOOK_SK}, ConsistentRead=True).get("Item")
    if not item or not item.get("webhook_id"):
        return None
    rotation = item.get("rotation")
    error = item.get("last_error")
    return WebhookRow(
        webhook_id=str(item["webhook_id"]),
        state=str(item.get("state") or PENDING),
        endpoint_id=item.get("endpoint_id") or None,
        url=item.get("url") or None,
        store_host=item.get("store_host") or None,
        source_ids=tuple(str(s) for s in item.get("source_ids") or ()),
        flow_ids=tuple(str(f) for f in item.get("flow_ids") or ()),
        store_status=item.get("store_status") or None,
        checked_at=item.get("checked_at") or None,
        repaired_at=item.get("repaired_at") or None,
        repairs=_int(item.get("repairs")) or 0,
        check_failures=_int(item.get("check_failures")) or 0,
        last_delivery_at=item.get("last_delivery_at") or None,
        key_version=item.get("key_version") or None,
        key_created_at=item.get("key_created_at") or None,
        rotation=(
            {str(k): str(v) for k, v in rotation.items()} if isinstance(rotation, dict) else None
        ),
        paused=bool(item.get("paused")),
        last_error=(
            {"code": str(error.get("code") or ""), "message": str(error.get("message") or "")}
            if isinstance(error, dict)
            else None
        ),
    )


def save_webhook_row(table: Any, pk: str, row: WebhookRow, *, expected_state: str | None) -> None:
    """Write the whole row, only while its stored state is ``expected_state``; with
    ``None`` (activation), only while there is no row or it is ``pending``. Raises
    :class:`WebhookRowChanged` otherwise."""
    from botocore.exceptions import ClientError

    if expected_state is None:
        condition = "attribute_not_exists(SK) OR #state = :expected"
        expected = PENDING
    else:
        condition = "#state = :expected"
        expected = expected_state
    try:
        table.put_item(
            Item={
                "PK": pk,
                "SK": WEBHOOK_SK,
                "webhook_id": row.webhook_id,
                "state": row.state,
                "endpoint_id": row.endpoint_id,
                "url": row.url,
                "store_host": row.store_host,
                "source_ids": list(row.source_ids),
                "flow_ids": list(row.flow_ids),
                "store_status": row.store_status,
                "checked_at": row.checked_at,
                "repaired_at": row.repaired_at,
                "repairs": row.repairs,
                "check_failures": row.check_failures,
                "last_delivery_at": row.last_delivery_at,
                "key_version": row.key_version,
                "key_created_at": row.key_created_at,
                "rotation": row.rotation,
                "paused": row.paused,
                "last_error": row.last_error,
            },
            ConditionExpression=condition,
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":expected": expected},
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise WebhookRowChanged(row.webhook_id) from None
        raise
