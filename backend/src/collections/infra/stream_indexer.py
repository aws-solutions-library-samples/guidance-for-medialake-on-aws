"""Projection of a batch of table-stream records into the two Collections indexes.

The handler passes the stream's records here and gets back what to report: the records
that failed (so only they retry, then reach the dead-letter queue) and the tallies the
metrics need.

Order inside a batch is the stream's order. Records of one collection share a partition
key, so they share a shard and arrive in write order; an out-of-order write across
batches is still harmless because every write carries the row's own version as the
external version, and a lower one loses.

An item document copies its collection's ``path``. The item row does not carry it, so
it is taken from, in order: a core row earlier in the same batch, then the collection's
indexed document. When the collection is not indexed yet the item record fails and
retries, which lets the core record's write land first.

When a core row's ``path`` or ``path_version`` changed, the item documents of that
collection are rewritten with an ``update_by_query`` after the batch's writes, bounded by
tenant and collection id. A stale core write (lost to a newer version) never fans out.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger
from domain.index_documents import (
    NotACollectionRow,
    Operation,
    RowKey,
    UnprocessableRow,
    collection_document,
    delete_operation,
    item_document,
    parse_key,
    path_changed,
    plain_row,
    upsert_operation,
)
from infra.index_writer import IndexWriter

logger = Logger(child=True)

_REMOVE = "REMOVE"


@dataclass
class BatchOutcome:
    """What a batch did. ``failed`` holds sequence numbers, ready for ``batchItemFailures``."""

    failed: list[str] = field(default_factory=list)
    indexed: int = 0
    deindexed: int = 0
    stale: int = 0
    path_rewrites: int = 0
    #: Rows of the table that are not a collection's (types, favorites): passed over, not failed.
    skipped: int = 0
    max_lag_seconds: float = 0.0


@dataclass
class _Planned:
    sequence: str
    operation: Operation | None = None
    #: ``(tenant, collection)`` when this core write moved the collection.
    rewrite: tuple[str, str] | None = None


def _image(record: dict[str, Any], name: str) -> dict[str, Any] | None:
    image = (record.get("dynamodb") or {}).get(name)
    return plain_row(image) if image else None


def process_batch(
    records: list[dict[str, Any]], writer: IndexWriter, now: float | None = None
) -> BatchOutcome:
    """Project ``records`` and report which ones failed.

    Raises ``ValueError`` when a record has no sequence number, because such a record
    cannot be reported as a partial failure and would be silently dropped otherwise.
    """
    outcome = BatchOutcome()
    failed: set[str] = set()
    plan: list[_Planned] = []
    paths: dict[tuple[str, str], list[str]] = {}

    for record in records:
        dynamodb = record.get("dynamodb") or {}
        sequence = dynamodb.get("SequenceNumber")
        if not sequence:
            raise ValueError("stream record has no sequence number")
        created = dynamodb.get("ApproximateCreationDateTime")
        if now is not None and created:
            outcome.max_lag_seconds = max(outcome.max_lag_seconds, now - float(created))
        planned = _Planned(sequence)
        try:
            _plan(record, writer, paths, planned)
        except NotACollectionRow:
            logger.debug("Skipped a row that is not a collection's", extra={"sequence": sequence})
            outcome.skipped += 1
            continue
        except UnprocessableRow:
            logger.exception("Unprocessable record", extra={"sequence": sequence})
            failed.add(sequence)
            continue
        except Exception:  # noqa: BLE001 - per-record isolation (a lookup failed)
            logger.exception("Record could not be planned", extra={"sequence": sequence})
            failed.add(sequence)
            continue
        if planned.operation is not None:
            plan.append(planned)

    operations = [p.operation for p in plan if p.operation is not None]
    result = writer.bulk(operations)
    outcome.indexed, outcome.deindexed, outcome.stale = (
        result.indexed,
        result.deindexed,
        result.stale,
    )
    for position in result.failed:
        failed.add(plan[position].sequence)

    # Fan-out: one rewrite per moved collection, to the path its indexed document holds
    # now. Reading the document (not the record) makes a stale record harmless and makes a
    # replay finish a rewrite whose core write had already landed.
    fan_out: dict[tuple[str, str], list[str]] = {}
    for position, planned in enumerate(plan):
        if planned.rewrite is None or position in result.failed:
            continue
        tenant_id, collection_id = planned.rewrite
        fan_out.setdefault((tenant_id, collection_id), []).append(planned.sequence)
    for (tenant_id, collection_id), sequences in fan_out.items():
        try:
            path = writer.collection_path(tenant_id, collection_id)
            ok = path is not None and writer.rewrite_item_paths(tenant_id, collection_id, path)
        except Exception:  # noqa: BLE001
            logger.exception("Item path rewrite failed", extra={"collection_id": collection_id})
            ok = False
        if ok:
            outcome.path_rewrites += 1
        else:
            failed.update(sequences)

    outcome.failed = [p.sequence for p in plan if p.sequence in failed]
    # Records that never reached the bulk (unprocessable, lookup failed) are failed too.
    planned_sequences = {p.sequence for p in plan}
    outcome.failed += sorted(s for s in failed if s not in planned_sequences)
    return outcome


def _plan(
    record: dict[str, Any],
    writer: IndexWriter,
    paths: dict[tuple[str, str], list[str]],
    planned: _Planned,
) -> None:
    old = _image(record, "OldImage")
    new = _image(record, "NewImage")
    if record.get("eventName") == _REMOVE:
        if old is None:
            raise UnprocessableRow("REMOVE record has no old image")
        key = parse_key(old)
        planned.operation = delete_operation(old)
        if key.is_core:
            paths.pop((key.tenant_id, key.collection_id), None)
        return
    if new is None:
        raise UnprocessableRow("record has no new image")

    key = parse_key(new)
    if key.is_core:
        _, doc, version = collection_document(new)
        planned.operation = upsert_operation(key, doc, version)
        paths[(key.tenant_id, key.collection_id)] = doc["path"]
        if path_changed(old, new):
            planned.rewrite = (key.tenant_id, key.collection_id)
        return

    path = _collection_path(key, writer, paths)
    _, doc, version = item_document(new, path)
    planned.operation = upsert_operation(key, doc, version)


def _collection_path(
    key: RowKey, writer: IndexWriter, paths: dict[tuple[str, str], list[str]]
) -> list[str]:
    cached = paths.get((key.tenant_id, key.collection_id))
    if cached is not None:
        return cached
    found = writer.collection_path(key.tenant_id, key.collection_id)
    if found is None:
        raise LookupError("collection is not indexed yet")
    paths[(key.tenant_id, key.collection_id)] = found
    return found
