"""Purge worker — removes a deleted root's subtree when its schedule fires.

Triggered by the one-shot EventBridge Scheduler schedule that a root deletion created. The
schedule delivers ``{"tenant_id", "collection_id"}`` to this function's SQS queue (batch size
1). The logic is ``domain/purge.py``: re-read the root, exit if it is gone, recovered or not yet
due, otherwise claim it and remove the subtree in resumable batches (descendants from the
collections index by ``path``, then a by-parent walk, then the root). It never scans.

A record is acknowledged when the run is finished or has nothing to do. It is reported failed
(and so retried, then dead-lettered) when the message cannot be read, a call failed, or the
run ran out of time. What a run finished stays done, so a retry continues where it stopped.

Metrics: ``CollectionsPurged``, ``RulesRemoved``, ``RowsRemoved``, ``FavoritesRemoved``,
``CoversReclaimed``, ``UnindexedFound`` (collections only the by-parent walk reached),
``PurgeSkipped`` (gone, recovered or not due), ``PurgeIncomplete`` and ``PurgeFailures``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.models import get_current_timestamp
from domain.purge import PurgeOutcome, PurgePlan, PurgeResult

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: The run stops this long before the function's timeout, so it can report instead of being killed.
TIME_MARGIN_MS = 90_000

_cache: dict[str, Any] = {}


def _dynamodb() -> Any:
    if "dynamodb" not in _cache:
        import boto3

        _cache["dynamodb"] = boto3.resource("dynamodb")
    return _cache["dynamodb"]


def _opensearch() -> Any:
    if "opensearch" not in _cache:
        from opensearch_client import get_client

        _cache["opensearch"] = get_client()
    return _cache["opensearch"]


def build_plan(tenant_id: str, has_time: Callable[[], bool]) -> PurgePlan:
    """The purge of one tenant, wired to the table, the index, Search and the Display bucket."""
    from infra.cover_adapters import DisplayBucketReclaimer
    from infra.purge_adapters import (
        OpenSearchSubtreeIndex,
        SearchSavedMatches,
    )
    from infra.purge_scheduler import SchedulerPurgeScheduler
    from infra.purge_store import PurgeRepository

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    return PurgePlan(
        PurgeRepository(table, tenant_id, dynamodb=_dynamodb()),
        OpenSearchSubtreeIndex(_opensearch(), os.environ["OPENSEARCH_COLLECTION_INDEX"]),
        SearchSavedMatches(),
        DisplayBucketReclaimer(os.environ.get("DISPLAY_BUCKET", "")),
        SchedulerPurgeScheduler.from_env(),
        now=lambda: datetime.now(UTC),
        timestamp=get_current_timestamp,
        has_time=has_time,
    )


#: ``(tenant_id, has_time) -> PurgePlan``. Replaced in tests.
plan_factory: Callable[[str, Callable[[], bool]], PurgePlan] = build_plan


def parse_message(body: str) -> tuple[str, str]:
    """``(tenant_id, collection_id)`` of a schedule message. Raises ``ValueError`` otherwise."""
    payload = json.loads(body)
    tenant_id = payload.get("tenant_id") if isinstance(payload, dict) else None
    collection_id = payload.get("collection_id") if isinstance(payload, dict) else None
    if not isinstance(tenant_id, str) or not isinstance(collection_id, str):
        raise ValueError("a purge message names a tenant_id and a collection_id")
    if not tenant_id or not collection_id:
        raise ValueError("a purge message names a tenant_id and a collection_id")
    return tenant_id, collection_id


def _record(result: PurgeResult) -> None:
    count = MetricUnit.Count
    metrics.add_metric(name="CollectionsPurged", unit=count, value=result.collections)
    metrics.add_metric(name="RulesRemoved", unit=count, value=result.rules)
    metrics.add_metric(name="RowsRemoved", unit=count, value=result.rows)
    metrics.add_metric(name="FavoritesRemoved", unit=count, value=result.favorites)
    metrics.add_metric(name="CoversReclaimed", unit=count, value=result.covers)
    metrics.add_metric(name="UnindexedFound", unit=count, value=result.unindexed)
    skipped = result.outcome in (
        PurgeOutcome.GONE,
        PurgeOutcome.NOT_DELETED,
        PurgeOutcome.NOT_DUE,
    )
    metrics.add_metric(name="PurgeSkipped", unit=count, value=int(skipped))
    metrics.add_metric(
        name="PurgeIncomplete", unit=count, value=int(result.outcome is PurgeOutcome.INCOMPLETE)
    )


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Purge the roots of a batch of schedule messages. Returns ``batchItemFailures``."""

    def has_time() -> bool:
        return context.get_remaining_time_in_millis() > TIME_MARGIN_MS

    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            tenant_id, collection_id = parse_message(record.get("body") or "")
        except ValueError:
            logger.exception("Unreadable purge message", extra={"message_id": message_id})
            metrics.add_metric(name="PurgeFailures", unit=MetricUnit.Count, value=1)
            if message_id:
                failures.append({"itemIdentifier": message_id})
            continue
        try:
            result = plan_factory(tenant_id, has_time).run(tenant_id, collection_id)
        except Exception:  # noqa: BLE001 - per-record isolation: the record is retried
            logger.exception("Purge failed", extra={"collection_id": collection_id})
            metrics.add_metric(name="PurgeFailures", unit=MetricUnit.Count, value=1)
            if message_id:
                failures.append({"itemIdentifier": message_id})
            continue
        _record(result)
        logger.info(
            "Purge run finished",
            extra={"collection_id": collection_id, "outcome": result.outcome.value},
        )
        if result.outcome is PurgeOutcome.INCOMPLETE and message_id:
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
