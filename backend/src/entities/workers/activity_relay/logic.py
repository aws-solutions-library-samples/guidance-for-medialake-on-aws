"""Activity relay: deliver committed Activity rows to their two sinks.

An Activity row is the transactional outbox of the change it records. Two sinks
read it, each tracked by its own sparse index key so they never block each other:

``event``
    Primary rows carry the operation's domain events (``events``). The relay
    publishes them to EventBridge and clears ``RELAY_EVENT_PK``/``_SK``.
``index``
    Every row is indexed into the Activity search index, then ``RELAY_INDEX_*``
    is cleared.

:func:`deliver` is the one delivery path. The stream handler calls it as rows are
inserted (the fast path); the sweeper calls it for rows still pending after a
grace period (the durable path, which does not depend on the 24-hour stream).
Delivery is at least once: a crash between a sink and the key clear repeats the
sink. Index writes use a stable document id, and every event carries the
operation id as ``event_id``, so a repeat is harmless.

Activity payloads are never logged; only their coordinates are.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Final

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities import entity_keys as ek

logger = Logger(child=True)

SINK_EVENT: Final[str] = "event"
SINK_INDEX: Final[str] = "index"
SINKS: Final[tuple[str, str]] = (SINK_EVENT, SINK_INDEX)

_KEY_ATTRS: Final[dict[str, tuple[str, str]]] = {
    SINK_EVENT: ("RELAY_EVENT_PK", "RELAY_EVENT_SK"),
    SINK_INDEX: ("RELAY_INDEX_PK", "RELAY_INDEX_SK"),
}


@dataclass(frozen=True)
class Coordinates:
    """Where an Activity row is: enough to re-read it, nothing about its content."""

    pk: str
    sk: str

    def __str__(self) -> str:
        return f"{self.pk}|{self.sk}"


@dataclass
class Sinks:
    """The side effects, injectable so the relay is testable without AWS."""

    publish: Callable[[list[dict[str, Any]]], list[bool]]
    index: Callable[[list[dict[str, Any]]], list[bool]]
    table: Any
    #: Partitions (``PK``) whose entity is purging or already purged, among the rows
    #: given. Their Activity is NOT indexed: the purge deletes it all, and a late row
    #: indexed after that deletion would be an orphan nothing removes. The
    #: row is still cleared, since there is nowhere left for it to go. ``None`` indexes
    #: everything (the sweeper-less unit tests; production always sets it).
    purged: Callable[[list[dict[str, Any]]], set[str]] | None = None


def pending_sinks(row: dict[str, Any]) -> list[str]:
    """The sinks this row is still waiting for."""
    return [sink for sink in SINKS if row.get(_KEY_ATTRS[sink][0])]


def _clear(table: Any, coords: Coordinates, sink: str) -> None:
    pk_attr, sk_attr = _KEY_ATTRS[sink]
    try:
        table.update_item(
            Key={"PK": coords.pk, "SK": coords.sk},
            UpdateExpression="REMOVE #p, #s",
            ConditionExpression="attribute_exists(#p)",
            ExpressionAttributeNames={"#p": pk_attr, "#s": sk_attr},
        )
    except ClientError as exc:
        # Already cleared by a concurrent delivery — the sink ran twice, harmlessly.
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


@dataclass(frozen=True)
class Delivery:
    """The outcome of one :func:`deliver_detailed` call.

    ``failed`` is every row left pending (the union); ``publish_failed`` and
    ``index_failed`` are the rows whose event or index sink failed. A row can be in both.
    """

    failed: list[Coordinates]
    publish_failed: list[Coordinates]
    index_failed: list[Coordinates]


def deliver(rows: Iterable[dict[str, Any]], sinks: Sinks) -> list[Coordinates]:
    """Deliver each row to every sink it still needs; return the rows that failed."""
    return deliver_detailed(rows, sinks).failed


def deliver_detailed(rows: Iterable[dict[str, Any]], sinks: Sinks) -> Delivery:
    """Deliver each row to every sink it still needs; say which sink failed each row.

    Rows are full Activity items (with ``PK``/``SK``). Sinks are called in batches
    across rows. A row is reported failed if any of its pending sinks failed; the
    sinks that succeeded are still cleared, so a retry repeats only the failure.
    """
    rows = [r for r in rows if r.get("PK") and r.get("SK")]
    failed: set[Coordinates] = set()
    publish_failed: set[Coordinates] = set()
    index_failed: set[Coordinates] = set()

    def coords(row: dict[str, Any]) -> Coordinates:
        return Coordinates(str(row["PK"]), str(row["SK"]))

    # Event sink: one PutEvents call (split by the helper) for every pending event.
    event_rows = [r for r in rows if SINK_EVENT in pending_sinks(r)]
    entries: list[dict[str, Any]] = []
    owners: list[int] = []
    for position, row in enumerate(event_rows):
        for entry in row.get("events") or []:
            entries.append(entry)
            owners.append(position)
    published = sinks.publish(entries) if entries else []
    ok_rows = [True] * len(event_rows)
    for owner, ok in zip(owners, published, strict=True):
        ok_rows[owner] = ok_rows[owner] and ok
    for row, ok in zip(event_rows, ok_rows, strict=True):
        if ok:
            _clear(sinks.table, coords(row), SINK_EVENT)
        else:
            failed.add(coords(row))
            publish_failed.add(coords(row))

    # Index sink.
    index_rows = [r for r in rows if SINK_INDEX in pending_sinks(r)]
    skipped: list[dict[str, Any]] = []
    if index_rows and sinks.purged is not None:
        try:
            gone = sinks.purged(index_rows)
        except Exception:  # noqa: BLE001 - cannot tell, so do not index: the row stays pending
            logger.warning(
                "Could not check entity state; Activity rows stay pending",
                extra={"rows": len(index_rows)},
            )
            failed.update(coords(r) for r in index_rows)
            index_failed.update(coords(r) for r in index_rows)
            index_rows, gone = [], set()
        skipped = [r for r in index_rows if str(r.get("PK")) in gone]
        index_rows = [r for r in index_rows if str(r.get("PK")) not in gone]
    for row in skipped:
        _clear(sinks.table, coords(row), SINK_INDEX)
    if skipped:
        logger.info("Activity not indexed for purged entities", extra={"rows": len(skipped)})
    try:
        indexed = sinks.index(index_rows) if index_rows else []
    except Exception:  # noqa: BLE001 - a down index fails these rows, not the batch
        logger.warning(
            "Activity index unavailable; rows stay pending", extra={"rows": len(index_rows)}
        )
        indexed = [False] * len(index_rows)
    for row, ok in zip(index_rows, indexed, strict=True):
        if ok:
            _clear(sinks.table, coords(row), SINK_INDEX)
        else:
            failed.add(coords(row))
            index_failed.add(coords(row))

    if failed:
        logger.warning(
            "Activity relay left rows pending",
            extra={
                "failed": len(failed),
                "coordinates": [str(c) for c in sorted(failed, key=str)][:20],
            },
        )
    return Delivery(
        failed=sorted(failed, key=str),
        publish_failed=sorted(publish_failed, key=str),
        index_failed=sorted(index_failed, key=str),
    )


def load_rows(table: Any, keys: Iterable[Coordinates]) -> list[dict[str, Any]]:
    """Strongly consistent reads of rows named by coordinates (the sweeper's input).

    Through the resource's client, which takes and returns plain Python values.
    """
    wanted = list(dict.fromkeys(keys))
    rows: list[dict[str, Any]] = []
    for start in range(0, len(wanted), 100):
        request: dict[str, Any] = {
            table.name: {
                "Keys": [{"PK": c.pk, "SK": c.sk} for c in wanted[start : start + 100]],
                "ConsistentRead": True,
            }
        }
        while request:
            response = table.meta.client.batch_get_item(RequestItems=request)
            rows.extend(response.get("Responses", {}).get(table.name, []))
            request = response.get("UnprocessedKeys") or {}
    return rows


def pending_coordinates(table: Any, sink: str, *, older_than: str, limit: int) -> list[Coordinates]:
    """Rows still pending *sink* whose ``occurredAt`` is before *older_than*.

    One query per shard of the sink's sparse index; keys only, then the caller
    reads the rows. The grace window keeps the sweeper from racing the stream.
    """
    from boto3.dynamodb.conditions import Key

    index = ek.RELAY_EVENT_INDEX if sink == SINK_EVENT else ek.RELAY_INDEX_INDEX
    pk_attr, sk_attr = _KEY_ATTRS[sink]
    found: list[Coordinates] = []
    for shard in range(ek.SHARDS):
        kwargs: dict[str, Any] = {
            "IndexName": index,
            "KeyConditionExpression": Key(pk_attr).eq(f"RELAY#{sink}#{shard:02d}")
            & Key(sk_attr).lt(older_than),
            "Limit": max(1, limit - len(found)),
        }
        response = table.query(**kwargs)
        found.extend(Coordinates(str(i["PK"]), str(i["SK"])) for i in response.get("Items", []))
        if len(found) >= limit:
            break
    return found
