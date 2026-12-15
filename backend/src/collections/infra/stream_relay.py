"""Relay of a batch of table-stream records to the event bus.

The handler passes the stream's records here and gets back what to report: the records that
failed (so only they retry, then reach the dead-letter queue) and the tallies the metrics need.

* **Classification** is pure (:mod:`domain.stream_events`): the old and new image of each row
  decide the events. A record that cannot be classified fails; retrying will not help, so it
  ends in the dead-letter queue instead of being dropped.
* **Publishing** goes out in as few ``PutEvents`` calls as the bus allows (the shared helper
  chunks by entry count and size) and the bus judges every entry on its own. A record fails
  when any of its events was not accepted.
* **Realtime** messages (:mod:`domain.realtime`) are coalesced per batch and published in the
  same call. They are best effort: a rejected one is counted and never fails a record.
* **Order per collection.** Records of one collection share a partition key, so they arrive in
  write order. When a record fails, every later record of the same collection in the batch is
  reported failed too, so the retry replays them in order. Some of them may already have been
  published; the retry publishes them again under the same event ids, which the bus and the
  consumers deduplicate, and every version-carrying event is last-writer-wins at the consumer.
* **Redelivery** is harmless: an event id is a hash of the row key, the row's version and the
  event type (see :mod:`domain.events`), and its timestamp is the record's, not the clock's.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger
from domain.events import DomainEvent
from domain.index_documents import tenant_of_partition
from domain.keys import collection_id_from_pk
from domain.realtime import Signalled, coalesce
from domain.stream_events import Classified, NotACollectionRow, UnprocessableRow, classify

logger = Logger(child=True)

#: Publishes prepared events and returns one acceptance verdict per event, in order.
Publisher = Callable[[list[DomainEvent]], list[bool]]


@dataclass
class RelayOutcome:
    """What a batch did. ``failed`` holds sequence numbers, ready for ``batchItemFailures``."""

    failed: list[str] = field(default_factory=list)
    published: int = 0
    rejected: int = 0
    unprocessable: int = 0
    #: Rows of the table that are not a collection's (types, favorites): passed over, not failed.
    skipped: int = 0
    #: Realtime messages are best effort: a rejected one is counted, never retried.
    realtime_published: int = 0
    realtime_rejected: int = 0
    max_lag_seconds: float = 0.0


def process_batch(
    records: list[dict[str, Any]], publish: Publisher, now: float | None = None
) -> RelayOutcome:
    """Classify ``records``, publish their events and report which records failed.

    Raises ``ValueError`` when a record has no sequence number, because such a record cannot
    be reported as a partial failure and would be silently dropped otherwise.
    """
    outcome = RelayOutcome()
    classified: list[Classified | None] = []
    sequences: list[str] = []
    scopes: list[tuple[str, str]] = []
    skipped_positions: set[int] = set()

    for record in records:
        dynamodb = record.get("dynamodb") or {}
        sequence = dynamodb.get("SequenceNumber")
        if not sequence:
            raise ValueError("stream record has no sequence number")
        created = dynamodb.get("ApproximateCreationDateTime")
        if now is not None and created:
            outcome.max_lag_seconds = max(outcome.max_lag_seconds, now - float(created))
        sequences.append(sequence)
        try:
            result: Classified | None = classify(record)
        except NotACollectionRow:
            logger.debug("Skipped a row that is not a collection's", extra={"sequence": sequence})
            outcome.skipped += 1
            skipped_positions.add(len(classified))
            result = None
        except UnprocessableRow:
            logger.exception("Unprocessable record", extra={"sequence": sequence})
            outcome.unprocessable += 1
            result = None
        classified.append(result)
        scopes.append(_scope(record, result))

    flat: list[DomainEvent] = []
    owners: list[int] = []
    for position, result in enumerate(classified):
        if result is None:
            continue
        for event in result.events:
            flat.append(event)
            owners.append(position)

    # Realtime messages go out in the same call, after the events. They never fail a record: a
    # message lost to a bus error is replaced by the next change, and a client resyncs on connect.
    messages = coalesce(
        [
            Signalled(c.sequence, c.tenant_id, c.collection_id, c.timestamp, c.signals)
            for c in classified
            if c is not None and c.signals
        ]
    )
    verdicts = _publish(publish, [*flat, *messages])
    event_verdicts, message_verdicts = verdicts[: len(flat)], verdicts[len(flat) :]
    failed_positions = {pos for pos, ok in zip(owners, event_verdicts, strict=True) if not ok}
    outcome.published = sum(event_verdicts)
    outcome.rejected = len(event_verdicts) - outcome.published
    outcome.realtime_published = sum(message_verdicts)
    outcome.realtime_rejected = len(message_verdicts) - outcome.realtime_published
    failed_positions.update(
        pos
        for pos, result in enumerate(classified)
        if result is None and pos not in skipped_positions
    )

    blocked: set[tuple[str, str]] = set()
    for position in range(len(records)):
        scope = scopes[position]
        if position in failed_positions:
            blocked.add(scope)
        elif scope in blocked:
            failed_positions.add(position)
    outcome.failed = [sequences[pos] for pos in sorted(failed_positions)]
    return outcome


def _publish(publish: Publisher, events: list[DomainEvent]) -> list[bool]:
    if not events:
        return []
    try:
        verdicts = publish(events)
    except Exception:  # noqa: BLE001 - nothing was acknowledged: every record retries
        logger.exception("Publish raised", extra={"events": len(events)})
        return [False] * len(events)
    if len(verdicts) != len(events):
        logger.error("Publisher answered for a different number of events")
        return [False] * len(events)
    return verdicts


def _scope(record: dict[str, Any], result: Classified | None) -> tuple[str, str]:
    """The ordering scope of a record: its tenant and collection (its partition key).

    A record that did not classify is scoped by its raw partition key, so the records after
    it in the same collection still wait for it.
    """
    if result is not None:
        return result.tenant_id, result.collection_id
    dynamodb = record.get("dynamodb") or {}
    pk = ((dynamodb.get("Keys") or {}).get("PK") or {}).get("S")
    if isinstance(pk, str):
        tenant_id = tenant_of_partition(pk)
        try:
            return tenant_id or "", collection_id_from_pk(pk)
        except ValueError:
            return "", pk
    return "", str(dynamodb["SequenceNumber"])
