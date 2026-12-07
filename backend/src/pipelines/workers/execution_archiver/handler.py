"""Execution archiver — sole owner of the DynamoDB Streams REMOVE path.

On TTL expiry (a Streams ``REMOVE`` carrying ``OLD_IMAGE``) this worker performs
the lossless hot→cold transition, in strict order:

    1. archive the full record to the cold tier (S3 Tables / Iceberg) via an
       idempotent MERGE on the natural key — never append, so a re-delivered
       REMOVE never duplicates a cold row;
    2. confirm the archive;
    3. write a durable cold-pointer (``COLDPTR#{executionId}``) so the record is
       retrievable by direct reference;
    4. only then delete the OpenSearch document.

That ORDERING now lives in ``shared_utilities.archival``, and the cold-store
adapter in ``shared_utilities.cold_store``. This worker keeps only what is
genuinely pipelines knowledge: the natural key, the cold schema, the pointer
write, and which rows are indexed.

WHY THE ORDERING MOVED
----------------------
It was previously implemented here, and the agents domain needed the same four
steps in the same order for its cost facts. Two copies of a sequence whose whole
purpose is "never delete the warm copy before the cold copy is confirmed" is two
places to get it wrong. It is now written once, tested by forcing a failure at
each step, and this worker supplies the four domain-specific pieces.

The adapter this always assumed also finally exists. ``ColdStore.merge`` used to
raise ``NotImplementedError`` and ``from infra.cold_store import
S3TablesColdStore`` referred to a module that was never written — a bare
``infra.*`` import that would have resolved to this domain's layer and been
unusable by anyone else. It is now
``shared_utilities.cold_store.AthenaIcebergColdStore``.

Because a single consumer owns the whole sequence, there is no archive/delete
race with the indexer (which handles only INSERT/MODIFY). If archival fails the
OS doc is NOT deleted, the failure is retried, and persistent failures surface
via the batch-item-failure response (→ SQS/Streams retry + DLQ) so no history is
lost. Parent ``EXEC#`` and child ``STEP#`` items expire as separate REMOVEs and
are archived per-item (eventually consistent).
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from infra.cold_mappings import (
    EXECUTIONS_COLUMN_TYPES,
    EXECUTIONS_KEY_COLUMNS,
    EXECUTIONS_TABLE,
    execution_row_key,
    is_step_row,
    step_name_of,
)
from infra.playback_mappings import STATE_WRITE_ALIAS

from shared_utilities import background_middleware
from shared_utilities.archival import ArchivalError, archive_expired_record
from shared_utilities.cold_store import AthenaIcebergColdStore

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

INDEX_NAME = STATE_WRITE_ALIAS
"""The warm tier this worker drops after archiving.

The Playback state WRITE alias, keyed by execution id — the same target the
dispatcher writes.

NOT ``ml-pipeline-executions``. That legacy index was removed wholesale with the
legacy indexer when Playback landed, and its FGAC index pattern was removed with
it, so deleting from it fails with ``no permissions for
[indices:data/write/delete]`` — a permission error for an index that no longer
exists. Found by running the archiver end to end: the cold MERGE succeeded and
only step 4 failed, which is the archival ordering doing exactly its job.
"""

#: Cold schema for an execution row, from the one module that declares it. NOT
#: redeclared here: the CDK construct that creates the Iceberg table reads the
#: same module, and a drift between the two surfaces as an Athena "column not
#: found" at TTL-expiry time, on the last remaining copy of the record.
COLD_COLUMN_TYPES: dict[str, str] = EXECUTIONS_COLUMN_TYPES

#: ``(tenant_id, execution_id, row_key)`` — ``row_key`` is ``EXEC#`` for a parent
#: row and ``STEP#{step_name}#{attempt}`` for a step row, so an idempotent MERGE
#: never collides an execution row with its steps or duplicates on re-delivery.
#:
#: NOT the ``(tenant_id, execution_id, step_name, epoch)`` pair this comment used
#: to describe: those two columns are empty on a parent row, and Athena's
#: ExecutionParameters rejects a zero-length value — see ``execution_row_key``.
COLD_KEY_COLUMNS = EXECUTIONS_KEY_COLUMNS

_cold_store: AthenaIcebergColdStore | None = None


def _deserialize_image(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def natural_key(item: dict[str, Any]) -> dict[str, str]:
    """Cold-store MERGE natural key for an execution or step record.

    ``(tenant_id, execution_id, row_key)`` — where ``row_key`` is ``EXEC#`` for
    the parent and ``STEP#{step_name}#{attempt}`` for a step, so a step row can
    never collide with its parent and a redelivered REMOVE updates in place.

    One derived discriminator rather than a ``(step_name, epoch)`` pair that is
    empty on a parent row: Athena's ``ExecutionParameters`` rejects a zero-length
    value, so under the pair a parent execution row could not be written at all.
    Step name and attempt are still written, as ordinary columns.
    """
    return {
        "tenant_id": item.get("tenant_id", ""),
        "execution_id": item.get("execution_id", ""),
        "row_key": execution_row_key(
            row_type=str(item.get("type") or ""),
            # Normalised through the shared helper, NOT str(get(..., "")): an
            # explicit null step_name made that produce the truthy "None" and
            # keyed a parent row as STEP#None#0.
            step_name=step_name_of(item),
            attempt=item.get("attempt", 0),
        ),
    }


def cold_row(record: dict[str, Any]) -> dict[str, Any]:
    """Project a record onto the declared cold columns.

    The key columns are always present (see ``natural_key``); everything else is
    copied when the record carries it, so an added field does not break the write
    before the Iceberg table has the column. Empty and null values are left for
    the adapter to omit — Athena cannot bind them.
    """
    row: dict[str, Any] = dict(natural_key(record))
    for column in COLD_COLUMN_TYPES:
        if column in row:
            continue
        if column in record:
            row[column] = record[column]
    # step_name / epoch are no longer key columns, but they remain queryable
    # columns and a step row should still carry them. The SAME predicate that
    # chose the row key decides this — a second spelling of the rule here is what
    # let a record be a step row for the key and a parent row for the columns.
    if is_step_row(record):
        row["step_name"] = step_name_of(record)
        row["epoch"] = str(record.get("attempt", 0))
    return row


def cold_store() -> AthenaIcebergColdStore:
    """Cached adapter — reused across warm invocations."""
    global _cold_store
    if _cold_store is None:
        _cold_store = AthenaIcebergColdStore(
            database=os.environ.get("COLD_NAMESPACE", "pipeline_executions"),
            table=os.environ.get("COLD_TABLE", EXECUTIONS_TABLE),
            workgroup=os.environ.get("COLD_WORKGROUP", ""),
            column_types=COLD_COLUMN_TYPES,
            key_columns=COLD_KEY_COLUMNS,
            # S3 Tables is addressed as ``s3tablescatalog/{table_bucket}``; the
            # bare catalog name resolves to no bucket and every query fails with
            # a misleading "database not found".
            catalog=os.environ.get("COLD_CATALOG", "s3tablescatalog"),
        )
    return _cold_store


def _sk_of(record: dict[str, Any]) -> str:
    keys = record.get("dynamodb", {}).get("Keys", {})
    sk = keys.get("SK", {})
    return sk.get("S", "") if isinstance(sk, dict) else str(sk)


def process_stream_record(
    record: dict[str, Any],
    *,
    cold_store: Any,
    os_client: Any,
    write_cold_pointer,
) -> bool:
    """Process one Streams record; returns True if it was a REMOVE we archived.

    Delegates the ordering to ``shared_utilities.archival``; what stays here is
    which rows qualify and what the domain-specific steps are.

    Step rows get neither a cold pointer nor an OpenSearch delete: only ``EXEC#``
    rows are indexed and only they are retrievable by direct reference, so
    passing ``None`` for those callbacks is the accurate statement of intent
    rather than a no-op that pretends to do something.
    """
    if record.get("eventName") != "REMOVE":
        return False
    sk = _sk_of(record)
    if not sk.startswith("EXEC#"):
        return False
    if "#MODELCOST#" in sk:
        # Model-ledger rows are hot-only and carry no ttl, so this is a guard,
        # not a path: the parent/step classification below would file one as a
        # PARENT row and collide with the real execution on the cold natural key.
        return False

    old_image = record.get("dynamodb", {}).get("OldImage")
    if not old_image:
        logger.warning("REMOVE without OldImage; cannot archive", extra={"sk": sk})
        return False

    item = _deserialize_image(old_image)
    is_execution_row = "#STEP#" not in sk

    def _write_pointer(archived: dict[str, Any], key: dict[str, str]) -> None:
        write_cold_pointer(archived, key)

    def _delete_index(archived: dict[str, Any]) -> None:
        # 404-tolerant: an execution that was never indexed is not a failure, and
        # raising here would block the transition on a document that is already
        # absent.
        os_client.delete(index=INDEX_NAME, id=archived.get("execution_id", ""), ignore=[404])

    archive_expired_record(
        item,
        natural_key_fn=natural_key,
        cold_store=_RowShapingStore(cold_store),
        write_pointer_fn=_write_pointer if is_execution_row else None,
        delete_index_fn=(_delete_index if is_execution_row and os_client is not None else None),
    )
    return True


class _RowShapingStore:
    """Adapts a stream image to the cold column shape on the way through.

    The shared adapter takes a flat row it can bind to declared columns, while a
    stream ``OLD_IMAGE`` is the whole item. Projecting here keeps the domain's
    schema knowledge in this module and the SQL knowledge in the shared adapter.

    Deliberately does NOT try to support a legacy ``merge(record, key)`` signature
    by catching ``TypeError``: a TypeError raised *inside* the inner merge for an
    unrelated reason would be misread as an arity mismatch and retried with the
    wrong arguments. The shared ``ColdStore`` contract is ``merge(row)``, and
    callers conform to it.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def merge(self, record: dict[str, Any]) -> None:
        self._inner.merge(cold_row(record))


# --- production wiring (not exercised by unit tests) -----------------------


def _default_write_cold_pointer(
    record: dict[str, Any], key: dict[str, str]
) -> None:  # pragma: no cover
    from infra.repositories import ExecutionRepository

    repo = ExecutionRepository(os.environ.get("EXECUTIONS_TABLE", ""))
    repo.write_cold_pointer(
        record["tenant_id"],
        record["execution_id"],
        location=key,
        expected_step_count=record.get("expected_step_count"),
        retention_seconds=int(os.environ.get("COLD_RETENTION_DAYS", "395")) * 24 * 60 * 60,
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """DynamoDB Streams REMOVE handler — archive-before-delete to the cold tier."""
    store = cold_store()
    os_client = None
    try:
        from opensearch_client import get_client

        os_client = get_client()
    except Exception:  # noqa: BLE001
        logger.warning("OpenSearch client unavailable; will archive without OS delete")

    archived = 0
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        try:
            if process_stream_record(
                record,
                cold_store=store,
                os_client=os_client,
                write_cold_pointer=_default_write_cold_pointer,
            ):
                archived += 1
                from infra.observability import METRIC_ARCHIVE_SUCCESS, emit_metric

                emit_metric(metrics, METRIC_ARCHIVE_SUCCESS)
        except (ArchivalError, Exception):  # noqa: BLE001 — leave OS doc, retry
            from infra.observability import METRIC_ARCHIVE_FAILURE, emit_metric

            emit_metric(metrics, METRIC_ARCHIVE_FAILURE)
            logger.exception("Archive failed; will retry (no OS delete)")
            item_id = record.get("dynamodb", {}).get("SequenceNumber", "")
            failures.append({"itemIdentifier": item_id})

    logger.info("Archived execution records", extra={"archived": archived})
    return {"batchItemFailures": failures}
