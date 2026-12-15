"""Indexer — the collections table stream into the collections and items indexes.

Triggered by the table stream, filtered to core rows (``META#CORE``) and item rows
(``ITEM#``). A core row becomes a collection document, an item row an item document
that carries its collection's ``path``. A stream ``REMOVE`` deletes the document.

Every write uses ``version_type=external`` with the row's ``version`` (core) or
``item_version`` (item), so an out-of-order write loses. Writes go out as one bulk and the
response is read per item: only the records whose write failed are returned in
``batchItemFailures``, so they retry and then reach the dead-letter queue.
A move (``path`` or ``path_version`` changed) rewrites the ``path`` of the collection's
item documents. See ``infra/stream_indexer.py`` for the batch logic.

Metrics: ``DocumentsIndexed``, ``DocumentsDeindexed``, ``StaleWritesDropped``,
``IndexFailures`` and ``IndexLagSeconds`` (the oldest record's age in the batch).
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.index_writer import IndexWriter
from infra.stream_indexer import process_batch

logger = Logger()
tracer = Tracer()
metrics = Metrics()

COLLECTIONS_INDEX = os.environ.get("OPENSEARCH_COLLECTION_INDEX", "")
ITEMS_INDEX = os.environ.get("OPENSEARCH_COLLECTION_ITEMS_INDEX", "")

_writer: IndexWriter | None = None


def _get_writer() -> IndexWriter:
    """One writer per warm container, so the client is built once."""
    global _writer
    if _writer is None:
        from opensearch_client import get_client

        _writer = IndexWriter(get_client(), COLLECTIONS_INDEX, ITEMS_INDEX)
    return _writer


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Project a batch of table-stream records. Returns ``batchItemFailures``."""
    outcome = process_batch(event.get("Records", []), _get_writer(), now=time.time())

    metrics.add_metric(name="DocumentsIndexed", unit=MetricUnit.Count, value=outcome.indexed)
    metrics.add_metric(name="DocumentsDeindexed", unit=MetricUnit.Count, value=outcome.deindexed)
    metrics.add_metric(name="StaleWritesDropped", unit=MetricUnit.Count, value=outcome.stale)
    metrics.add_metric(name="IndexFailures", unit=MetricUnit.Count, value=len(outcome.failed))
    metrics.add_metric(
        name="IndexLagSeconds", unit=MetricUnit.Seconds, value=outcome.max_lag_seconds
    )
    logger.info(
        "Index batch complete",
        extra={
            "indexed": outcome.indexed,
            "deindexed": outcome.deindexed,
            "stale": outcome.stale,
            "failed": len(outcome.failed),
            "path_rewrites": outcome.path_rewrites,
            "skipped": outcome.skipped,
        },
    )
    return {"batchItemFailures": [{"itemIdentifier": s} for s in outcome.failed]}
