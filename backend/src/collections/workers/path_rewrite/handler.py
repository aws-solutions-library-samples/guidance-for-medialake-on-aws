"""Path rewrite worker — brings a moved collection's descendants to its new position.

Triggered by ``CollectionMoved`` through its SQS queue (an EventBridge envelope in each body).
For every message the worker reads the moved collection from the table, asks the collections
index for the ids whose ``path`` holds it, and conditionally rewrites each descendant's stored
``path`` (see ``infra/path_rewrite.py`` for the rules). It emits no event: the relay turns the
changed rows into ``CollectionAccessChanged`` and the indexer updates the item documents.

A message whose work is not complete (a descendant that kept changing, an index or table error,
a pass that ran out of time) is reported in ``batchItemFailures`` and retried, then dead-lettered.
A retry only touches what is still out of place. A message that cannot be parsed is reported too:
it waits in the dead-letter queue rather than being acknowledged and lost.

A descendant whose new path would reach the safety depth is not rewritten: it is flagged
``path_rewrite_blocked`` (access fails closed) and counted in ``DepthLimitExceeded``.

Metrics: ``PathRewriteLagSeconds`` (age of the oldest move handled in the invocation, at the end
of it; alarmed), ``DescendantsRewritten``, ``DescendantsSkipped`` and ``DescendantsFailed``.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.path_rewrite import (
    DeadlineExceeded,
    OpenSearchDescendants,
    rewrite_descendants,
    seconds_since,
)

logger = Logger()
tracer = Tracer()
metrics = Metrics()

COLLECTIONS_INDEX = os.environ.get("OPENSEARCH_COLLECTION_INDEX", "")
MOVED = "CollectionMoved"
#: Time kept back from the Lambda's limit to report the batch.
DEADLINE_MARGIN_SECONDS = 20.0

_cache: dict[str, Any] = {}


def _dynamodb() -> Any:
    if "dynamodb" not in _cache:
        import boto3

        _cache["dynamodb"] = boto3.resource("dynamodb")
    return _cache["dynamodb"]


def _descendants() -> Any:
    if "index" not in _cache:
        from opensearch_client import get_client

        _cache["index"] = OpenSearchDescendants(get_client(), COLLECTIONS_INDEX)
    return _cache["index"]


def _repository(tenant_id: str) -> Any:
    from infra.repositories import CollectionRepository

    return CollectionRepository(
        os.environ["COLLECTIONS_TABLE_NAME"], tenant_id, dynamodb=_dynamodb()
    )


def parse_move(record: dict[str, Any]) -> tuple[str, str, str | None]:
    """``(tenant_id, collection_id, timestamp)`` of a ``CollectionMoved`` envelope.

    Raises ``ValueError`` when the body is not one (retrying cannot fix it).
    """
    try:
        envelope = json.loads(record["body"])
        detail = envelope["detail"]
        if envelope.get("detail-type") != MOVED:
            raise ValueError(f"not a {MOVED} event")
        tenant_id, collection_id = detail["tenant_id"], detail["collection_id"]
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(f"not a {MOVED} envelope: {error!r}") from error
    if not isinstance(tenant_id, str) or not isinstance(collection_id, str):
        raise ValueError("tenant_id and collection_id must be strings")
    if not tenant_id or not collection_id:
        raise ValueError("tenant_id and collection_id must not be empty")
    timestamp = detail.get("timestamp")
    return tenant_id, collection_id, timestamp if isinstance(timestamp, str) else None


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Rewrite the descendants of each moved collection. Returns ``batchItemFailures``."""
    failures: list[dict[str, str]] = []
    rewritten = skipped = failed = blocked = 0
    lag = 0.0
    remaining_ms = getattr(context, "get_remaining_time_in_millis", None)
    deadline = (
        time.monotonic() + max(remaining_ms() / 1000.0 - DEADLINE_MARGIN_SECONDS, 1.0)
        if callable(remaining_ms)
        else None
    )
    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            tenant_id, collection_id, timestamp = parse_move(record)
        except ValueError:
            logger.exception("Unprocessable message", extra={"message_id": message_id})
            if message_id:
                failures.append({"itemIdentifier": message_id})
            continue
        age = seconds_since(timestamp, time.time())
        if age is None:
            sent = (record.get("attributes") or {}).get("SentTimestamp")
            age = max(0.0, time.time() - float(sent) / 1000.0) if sent else 0.0
        lag = max(lag, age)
        try:
            result = rewrite_descendants(
                _repository(tenant_id), _descendants(), collection_id, deadline=deadline
            )
        except DeadlineExceeded:
            logger.warning("Out of time", extra={"collection_id": collection_id})
            failures.append({"itemIdentifier": message_id})
            continue
        except Exception:  # noqa: BLE001 - the whole message retries
            logger.exception("Rewrite failed", extra={"collection_id": collection_id})
            failures.append({"itemIdentifier": message_id})
            continue
        rewritten += result.rewritten
        skipped += result.skipped
        failed += len(result.failed)
        blocked += len(result.blocked)
        if not result.complete:
            failures.append({"itemIdentifier": message_id})
        logger.info(
            "Path rewrite done",
            extra={
                "tenant_id": tenant_id,
                "collection_id": collection_id,
                "rewritten": result.rewritten,
                "skipped": result.skipped,
                "failed": len(result.failed),
                "blocked": len(result.blocked),
                "pages": result.pages,
                "passes": result.passes,
                "moved_missing": result.moved_missing,
            },
        )

    metrics.add_metric(name="DescendantsRewritten", unit=MetricUnit.Count, value=rewritten)
    metrics.add_metric(name="DescendantsSkipped", unit=MetricUnit.Count, value=skipped)
    metrics.add_metric(name="DescendantsFailed", unit=MetricUnit.Count, value=failed)
    # Descendants left on their old path because the new one would pass the safety depth
    # (flagged ``path_rewrite_blocked``; access to them fails closed). Alarmed.
    metrics.add_metric(name="DepthLimitExceeded", unit=MetricUnit.Count, value=blocked)
    metrics.add_metric(name="PathRewriteLagSeconds", unit=MetricUnit.Seconds, value=lag)
    return {"batchItemFailures": failures}
