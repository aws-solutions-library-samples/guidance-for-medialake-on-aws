"""Invocations archiver — drains the buffer queue into the cold Iceberg export.

Python inside an otherwise-TypeScript domain, for the reason ``__init__`` gives: the
validated Athena MERGE lives in the shared Python layer, and a second copy in
TypeScript would be two implementations of the history write path.

This module is deliberately thin. The mechanism — derive the partition, flatten the
nested objects, drop the empties, drain one SQS batch into one idempotent MERGE — is
identical for every domain that records invocations, so it lives in
``shared_utilities.invocation_cold`` and this module supplies only what is genuinely
Models knowledge: the table's schema and where to find it.

WHY THE WRITES ARE CONTINUOUS RATHER THAN AT TTL EXPIRY
-------------------------------------------------------
The pipelines archiver runs on the DynamoDB Streams ``REMOVE`` at TTL expiry, which is
why ``shared_utilities.archival`` exists: at that moment the hot row is the LAST copy,
so it enforces archive-before-delete ordering.

This worker runs on ``INSERT``/``MODIFY`` instead, so the cold row exists long before
the hot one expires. That makes the UI's archive fallback truthful — a record is
queryable in the lake while it is still in the hot window, not only after it vanishes —
and reduces the DynamoDB TTL to a hot-window knob with nothing to protect.
``archival.archive_expired_record`` is therefore deliberately NOT used here; it is
still correct for the TTL-driven cost-fact path.

The cost of writing continuously is that a record is written more than once, since
status, timing and cost all mutate after the row is first created. That is absorbed by
the MERGE being idempotent on the natural key — which at-least-once delivery already
required, so it is not extra machinery.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from invocations_archiver.cold_mappings import (
    INVOCATIONS_COLUMN_TYPES,
    INVOCATIONS_KEY_COLUMNS,
    INVOCATIONS_PARTITION_COLUMN,
    INVOCATIONS_TABLE,
    invocation_partition,
)

from shared_utilities import background_middleware
from shared_utilities.cold_store import AthenaIcebergColdStore
from shared_utilities.invocation_cold import ColdProjection, drain_to_cold

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_cold_store: AthenaIcebergColdStore | None = None

#: How this domain's cold table is shaped. The only Models-specific input the shared
#: drain needs.
PROJECTION = ColdProjection(
    column_types=INVOCATIONS_COLUMN_TYPES,
    partition_column=INVOCATIONS_PARTITION_COLUMN,
    partition_of=lambda started_at, granularity: invocation_partition(
        started_at, granularity=granularity
    ),
)


def cold_store() -> AthenaIcebergColdStore:
    """Cached adapter — reused across warm invocations."""
    global _cold_store
    if _cold_store is None:
        _cold_store = AthenaIcebergColdStore(
            database=os.environ["COLD_NAMESPACE"],
            table=os.environ.get("COLD_TABLE", INVOCATIONS_TABLE),
            workgroup=os.environ["COLD_WORKGROUP"],
            column_types=INVOCATIONS_COLUMN_TYPES,
            key_columns=INVOCATIONS_KEY_COLUMNS,
            # S3 Tables is addressed as ``s3tablescatalog/{table_bucket}``; the bare
            # catalog name resolves to no bucket and every query fails with a
            # misleading "database not found".
            catalog=os.environ["COLD_CATALOG"],
        )
    return _cold_store


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Drain one SQS batch into a single Iceberg commit."""
    records = event.get("Records", [])
    result = drain_to_cold(
        records,
        cold_store=cold_store(),
        projection=PROJECTION,
        granularity=os.environ.get("COLD_PARTITION_GRANULARITY", "day"),
        on_parse_error=lambda message_id, _exc: logger.exception(
            "Unparseable invocation message; isolating it to the DLQ",
            extra={"message_id": message_id},
        ),
        on_write_error=lambda _exc: logger.exception(
            "Cold-tier batch write failed; the batch will be redelivered"
        ),
    )
    if not result["batchItemFailures"]:
        logger.info("Archived invocations", extra={"messages": len(records)})
    return result
