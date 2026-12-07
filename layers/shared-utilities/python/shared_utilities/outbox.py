"""Transactional outbox: an event is recorded in the same DynamoDB transaction as the
change it announces, so a committed change can never lose its event.

Without it a writer commits, then publishes; a crash, timeout or bus error between the
two leaves the change with no event, and every projection built from events (search,
graph, pipeline triggers) silently misses it. EventsV2 orders and deduplicates what is
published; it cannot publish what was never sent.

**Write.** :func:`entry_for` envelopes the event now (``shared_utilities.events.prepare_event``:
its ``event_id`` is fixed from here on) and :meth:`OutboxEntry.transact_put` is the
``TransactWriteItems`` ``Put`` the writer adds to its own transaction. The outbox is a
separate table, so the domain table's stream and its purge never see these rows.

**Publish.** After the commit the writer calls :func:`publish_and_clear`: each accepted
event's row is deleted. A rejected or unsent event keeps its row.

**Recover.** :func:`sweep` (a scheduled worker) publishes every row older than a minute
and deletes it once accepted. A repeat publish carries the same ``event_id``, so EventsV2
returns ``DEDUPLICATED`` inside its five-minute window; past that, a consumer that must
not act twice keys on ``detail.event_id``. Rows are never deleted unpublished; a row
that keeps failing stays (``attempts`` counts) and the sweeper reports it as stuck. The
TTL is a fortnight-long backstop, far past the alarm.

**Keys.** ``PK = OUTBOX#{shard}``, one of 16 shards chosen from the event group, so one
aggregate's events share a shard and the sweeper republishes them oldest first.
``SK = {created_at}#{event_id}`` (fixed-width UTC), so "older than the cutoff" is one
key-range query per shard.

Pure boto3; no Powertools, so any domain's Lambda can use it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from boto3.dynamodb.types import TypeSerializer

from shared_utilities.events import PreparedEvent, prepare_event, publish_prepared

logger = logging.getLogger(__name__)

#: Env var naming the outbox table a Lambda writes to.
OUTBOX_TABLE_ENV = "OUTBOX_TABLE_NAME"

SHARDS = 16
#: How long an unpublished row lives before DynamoDB removes it (a backstop only).
RETENTION_SECONDS = 14 * 24 * 3600
#: A row this old was not published by its writer; the sweeper takes it.
DEFAULT_MIN_AGE_SECONDS = 60
#: Attempts after which a row counts as stuck (it is still retried).
STUCK_ATTEMPTS = 10

_serializer = TypeSerializer()
_table_resource: dict[str, Any] = {}


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(at: datetime) -> str:
    """Fixed-width UTC, so string order is time order."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _shard(group_id: str) -> str:
    return f"OUTBOX#{int(hashlib.sha256(group_id.encode()).hexdigest(), 16) % SHARDS:02x}"


def outbox_table_name() -> str:
    """The outbox table from :data:`OUTBOX_TABLE_ENV`; empty when not configured."""
    return os.environ.get(OUTBOX_TABLE_ENV, "")


@dataclass(frozen=True)
class OutboxEntry:
    """One recorded event and the key of its outbox row."""

    event: PreparedEvent
    pk: str
    sk: str
    created_at: str

    def item(self) -> dict[str, Any]:
        return {
            "PK": self.pk,
            "SK": self.sk,
            "event_id": self.event.event_id,
            "source": self.event.source,
            "detail_type": self.event.detail_type,
            "detail_json": self.event.detail_json,
            "group_id": self.event.group_id,
            "created_at": self.created_at,
            "attempts": 0,
            "ttl": int(time.time()) + RETENTION_SECONDS,
        }

    def transact_put(self, table_name: str) -> dict[str, Any]:
        """The ``TransactWriteItems`` entry recording this event (low-level client form)."""
        return {
            "Put": {
                "TableName": table_name,
                "Item": {k: _serializer.serialize(v) for k, v in self.item().items()},
                "ConditionExpression": "attribute_not_exists(SK)",
            }
        }


def entry_for(event: Any, *, at: datetime | None = None) -> OutboxEntry:
    """Envelope a domain event dataclass and key its outbox row."""
    return entry_for_prepared(prepare_event(event), at=at)


def entry_for_prepared(prepared: PreparedEvent, *, at: datetime | None = None) -> OutboxEntry:
    """Key the outbox row of an already enveloped event (``events.prepare_detail``)."""
    created = _stamp(at or _now())
    return OutboxEntry(
        event=prepared,
        pk=_shard(prepared.group_id),
        sk=f"{created}#{prepared.event_id}",
        created_at=created,
    )


def _table(table_name: str) -> Any:
    table = _table_resource.get(table_name)
    if table is None:
        table = boto3.resource("dynamodb").Table(table_name)
        _table_resource[table_name] = table
    return table


def _delete(table_name: str, pk: str, sk: str) -> bool:
    try:
        _table(table_name).delete_item(Key={"PK": pk, "SK": sk})
        return True
    except Exception:
        logger.warning(
            "Could not clear a published outbox row; the sweeper will republish it",
            extra={"pk": pk, "sk": sk},
            exc_info=True,
        )
        return False


def publish_and_clear(entries: list[OutboxEntry], *, table_name: str | None = None) -> int:
    """Publish committed entries and delete the rows of those the bus accepted.

    Never raises: a change that committed must not fail its request because the bus is
    unwell; its rows stay for :func:`sweep`. Returns how many were left for the sweeper.
    """
    if not entries:
        return 0
    name = table_name or outbox_table_name()
    try:
        verdicts = publish_prepared([e.event for e in entries])
    except Exception:
        logger.warning("Outbox publish failed; the sweeper will retry", exc_info=True)
        verdicts = [False] * len(entries)
    left = 0
    for entry, accepted in zip(entries, verdicts, strict=True):
        if not accepted:
            left += 1
            continue
        if name:
            _delete(name, entry.pk, entry.sk)
    return left


@dataclass
class SweepResult:
    published: int = 0
    failed: int = 0
    stuck: int = 0
    #: Age in seconds of the oldest row that is still unpublished after this sweep.
    oldest_pending_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)


def _prepared_from(row: dict[str, Any]) -> PreparedEvent:
    detail_json = row["detail_json"]
    json.loads(detail_json)  # a corrupt row fails here, not at the bus
    return PreparedEvent(
        source=str(row["source"]),
        detail_type=str(row["detail_type"]),
        detail_json=str(detail_json),
        event_id=str(row["event_id"]),
        group_id=str(row["group_id"]),
    )


def _age_seconds(created_at: str, now: datetime) -> float:
    try:
        created = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, (now - created).total_seconds())


def sweep(
    *,
    table_name: str | None = None,
    min_age_seconds: int = DEFAULT_MIN_AGE_SECONDS,
    limit_per_shard: int = 100,
    now: datetime | None = None,
) -> SweepResult:
    """Publish every outbox row older than ``min_age_seconds``, oldest first per shard."""
    name = table_name or outbox_table_name()
    result = SweepResult()
    if not name:
        result.errors.append("no outbox table configured")
        return result
    at = now or _now()
    cutoff = _stamp(at - timedelta(seconds=min_age_seconds))
    table = _table(name)
    for n in range(SHARDS):
        pk = f"OUTBOX#{n:02x}"
        try:
            rows = table.query(
                KeyConditionExpression="PK = :pk AND SK < :cut",
                ExpressionAttributeValues={":pk": pk, ":cut": cutoff},
                ConsistentRead=True,
                Limit=limit_per_shard,
            ).get("Items", [])
        except Exception as exc:
            result.errors.append(f"{pk}: {exc}")
            continue
        ready: list[tuple[dict[str, Any], PreparedEvent]] = []
        for row in rows:
            try:
                ready.append((row, _prepared_from(row)))
            except (KeyError, TypeError, ValueError) as exc:
                result.errors.append(f"{pk}/{row.get('SK')}: unreadable row: {exc}")
                result.stuck += 1
        if not ready:
            continue
        try:
            verdicts = publish_prepared([p for _row, p in ready])
        except Exception as exc:
            result.errors.append(f"{pk}: publish failed: {exc}")
            verdicts = [False] * len(ready)
        for (row, _prepared), accepted in zip(ready, verdicts, strict=True):
            if accepted:
                result.published += 1
                _delete(name, row["PK"], row["SK"])
                continue
            result.failed += 1
            attempts = int(row.get("attempts") or 0) + 1
            if attempts >= STUCK_ATTEMPTS:
                result.stuck += 1
            result.oldest_pending_seconds = max(
                result.oldest_pending_seconds, _age_seconds(str(row.get("created_at")), at)
            )
            try:
                table.update_item(
                    Key={"PK": row["PK"], "SK": row["SK"]},
                    UpdateExpression="SET attempts = :a, last_attempt_at = :t",
                    ConditionExpression="attribute_exists(SK)",
                    ExpressionAttributeValues={":a": attempts, ":t": _stamp(at)},
                )
            except Exception:
                logger.warning("Could not count an outbox attempt", exc_info=True)
    return result


def sweep_and_report(metrics: Any, *, table_name: str | None = None) -> dict[str, Any]:
    """Run :func:`sweep` and add its counts to a Powertools ``Metrics``.

    The body of every domain's outbox sweep worker. Metric names: ``OutboxSwept``,
    ``OutboxPublishFailed``, ``OutboxStuck``, ``OutboxOldestPendingSeconds`` and
    ``OutboxSweepErrors``; the worker's ``Metrics(service=...)`` is the dimension its
    stack's alarms read.
    """
    from aws_lambda_powertools.metrics import MetricUnit

    result = sweep(table_name=table_name)
    metrics.add_metric(name="OutboxSwept", unit=MetricUnit.Count, value=result.published)
    metrics.add_metric(name="OutboxPublishFailed", unit=MetricUnit.Count, value=result.failed)
    metrics.add_metric(name="OutboxStuck", unit=MetricUnit.Count, value=result.stuck)
    metrics.add_metric(
        name="OutboxOldestPendingSeconds",
        unit=MetricUnit.Seconds,
        value=result.oldest_pending_seconds,
    )
    metrics.add_metric(name="OutboxSweepErrors", unit=MetricUnit.Count, value=len(result.errors))
    summary: dict[str, Any] = {
        "published": result.published,
        "failed": result.failed,
        "stuck": result.stuck,
        "oldest_pending_seconds": result.oldest_pending_seconds,
    }
    if result.errors:
        logger.error("outbox sweep had errors", extra={**summary, "errors": result.errors[:20]})
    elif result.published or result.failed:
        logger.info("outbox sweep finished", extra=summary)
    return summary
