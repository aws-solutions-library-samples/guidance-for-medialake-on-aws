"""Lifecycle consumer — item cleanup, owner rehoming and grant cleanup.

Triggered through its SQS queue by ``AssetPermanentlyDeleted``, ``ObjectDeleted``,
``EntityDeleted``, ``EntityMerged``, ``MemberRemoved``, ``UserDeleted`` and ``TeamDeleted``.
What each does is in ``domain/lifecycle_service.py``. The handler only parses the envelope,
builds the tenant's service and reports each failed record, so a batch retries (and then
reaches the dead-letter queue) only for the records that did not finish. Every action is a
replay-safe set of conditional row writes: the relay publishes the resulting events.

Metrics: ``LifecycleEventsHandled``, ``LifecycleEventsFailed``, and one count per kind of row
changed (``ItemsRemoved``, ``ItemsRepointed``, ``OwnersChanged``, ``GrantsRemoved``,
``CoversReset``).
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from domain import lifecycle
from domain.lifecycle_service import LifecycleService

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Stop starting work when this little time is left; the record then retries and skips what is done.
SAFETY_MARGIN_MS = 30_000

_cache: dict[str, Any] = {}

_METRIC_NAMES = {
    "items_removed": "ItemsRemoved",
    "items_repointed": "ItemsRepointed",
    "owners_changed": "OwnersChanged",
    "grants_removed": "GrantsRemoved",
    "covers_reset": "CoversReset",
    "favorites_removed": "FavoritesRemoved",
}


def build_service(tenant_id: str, should_stop) -> LifecycleService:
    """The tenant's service over the real repositories. Tests replace this."""
    from infra.aux_repositories import FavoriteRepository
    from infra.item_repository import ItemRepository
    from infra.lifecycle_adapters import ConditionalCoverFallback
    from infra.repositories import CollectionRepository

    if "dynamodb" not in _cache:
        import boto3

        _cache["dynamodb"] = boto3.resource("dynamodb")
    table = os.environ["COLLECTIONS_TABLE_NAME"]
    resource = _cache["dynamodb"]
    collections = CollectionRepository(table, tenant_id, dynamodb=resource)
    return LifecycleService(
        tenant_id,
        items=ItemRepository(table, tenant_id, dynamodb=resource),
        collections=collections,
        covers=ConditionalCoverFallback(collections),
        favorites=FavoriteRepository(table, tenant_id, dynamodb=resource),
        should_stop=should_stop,
    )


service_factory = build_service


def _process(record: dict[str, Any], should_stop) -> dict[str, int] | None:
    """Run one record. Returns the row counts, or ``None`` for an event nobody here handles."""
    command = lifecycle.parse(json.loads(record["body"]))
    if command is None:
        return None
    summary = service_factory(command.tenant_id, should_stop).handle(command)
    return dict(summary.counts)


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Handle a batch of lifecycle events. Returns ``batchItemFailures``."""

    def should_stop() -> bool:
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        return bool(remaining and remaining() < SAFETY_MARGIN_MS)

    failures: list[dict[str, str]] = []
    handled = 0
    totals: dict[str, int] = {}
    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            counts = _process(record, should_stop)
        except Exception:  # noqa: BLE001 - the record retries, then reaches the DLQ
            logger.exception("Lifecycle event failed", extra={"message_id": message_id})
            if message_id:
                failures.append({"itemIdentifier": message_id})
            continue
        if counts is None:
            logger.info("Event ignored", extra={"message_id": message_id})
            continue
        handled += 1
        for name, n in counts.items():
            totals[name] = totals.get(name, 0) + n

    metrics.add_metric(name="LifecycleEventsHandled", unit=MetricUnit.Count, value=handled)
    metrics.add_metric(name="LifecycleEventsFailed", unit=MetricUnit.Count, value=len(failures))
    for name, metric in _METRIC_NAMES.items():
        metrics.add_metric(name=metric, unit=MetricUnit.Count, value=totals.get(name, 0))
    logger.info("Lifecycle batch complete", extra={"handled": handled, "failed": len(failures)})
    return {"batchItemFailures": failures}
