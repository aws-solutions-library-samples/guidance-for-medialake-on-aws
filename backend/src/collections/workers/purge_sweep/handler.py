"""Purge sweep — permanently deletes collections past their recovery window.

A soft-deleted collection is recoverable for 30 days; after that this scheduled
sweep hard-deletes the collection row and every item under its partition (asset
memberships, rules, exclusions).

**Assets are never touched** — deleting a collection removes grouping, not media.

**Cover art IS released here, and only here.** Curated cover art lives in the
Display bucket, whose lifecycle rule reclaims only objects TAGGED
``medialake-superseded``. Purging the row that referenced an object without
tagging it leaves an orphan nothing will ever reclaim — the object outlives the
deployment. Releasing at purge rather than at soft-delete is deliberate: a
soft-deleted collection can still be recovered, and a recovered collection must
still have its cover, so the tag belongs at the point of no return.

The sweep is tenant-scoped: it is invoked with an explicit ``tenant_id`` (or a
list) rather than scanning the whole table, so a single tenant's backlog cannot
starve the others.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.repositories import CollectionsRepository

from shared_utilities.display_art import mark_superseded

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TABLE_NAME = os.environ["COLLECTIONS_TABLE_NAME"]

#: Cap per invocation so one run cannot exceed the Lambda timeout.
_MAX_PER_RUN = int(os.environ.get("PURGE_BATCH_LIMIT", "100"))


def _release_cover_art(collection: Any) -> int:
    """Tag a purged collection's cover objects so the lifecycle rule reclaims them.

    Best-effort, and deliberately so: the purge is the important write, and failing
    it because a bookkeeping tag did not stick would leave the row behind and retry
    the whole collection. A missed tag costs one lingering object; a failed purge
    costs the sweep's forward progress.

    Returns the number of objects tagged, for the run's log line.
    """
    bucket = os.environ.get("DISPLAY_BUCKET", "").strip()
    cover_art = getattr(collection, "cover_art", None) or {}
    if not bucket or not cover_art:
        return 0
    released = 0
    for slot, record in cover_art.items():
        if not isinstance(record, dict):
            continue
        # The stored record carries both forms; either is accepted by the layer.
        key = str(record.get("objectKey") or record.get("mediaPath") or "")
        if not key:
            continue
        if mark_superseded(bucket=bucket, key=key):
            released += 1
        else:
            logger.warning(
                "Could not tag purged cover art; it may linger in the Display bucket",
                extra={"collection_id": getattr(collection, "collection_id", None), "slot": slot},
            )
    return released


@tracer.capture_method
def _purge_tenant(tenant_id: str) -> dict[str, int]:
    """Hard-delete every expired soft-deleted collection for one tenant."""
    repository = CollectionsRepository(TABLE_NAME, tenant_id)
    expired = repository.list_expired_soft_deleted(limit=_MAX_PER_RUN)

    purged = 0
    rows_deleted = 0
    art_released = 0
    for collection in expired:
        # Tag the cover objects BEFORE the row goes: once the row is deleted the
        # keys are unrecoverable, and an untagged object is one the lifecycle rule
        # will never reclaim.
        art_released += _release_cover_art(collection)
        rows = repository.hard_delete_collection(collection.collection_id)
        rows_deleted += rows
        purged += 1
        logger.info(
            "Purged expired collection",
            extra={
                "tenant_id": tenant_id,
                "collection_id": collection.collection_id,
                "rows_deleted": rows,
                "cover_art_released": art_released,
            },
        )
    return {"purged": purged, "rows_deleted": rows_deleted, "art_released": art_released}


def _tenant_ids(event: dict[str, Any]) -> list[str]:
    """Resolve the tenants to sweep from the invocation payload."""
    detail = event.get("detail") or {}
    raw = (
        event.get("tenant_ids")
        or event.get("tenantIds")
        or detail.get("tenant_ids")
        or detail.get("tenantIds")
    )
    if isinstance(raw, list):
        return [str(t) for t in raw if t]
    single = (
        event.get("tenant_id")
        or event.get("tenantId")
        or detail.get("tenant_id")
        or detail.get("tenantId")
    )
    return [str(single)] if single else []


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Sweep expired soft-deleted collections for the requested tenants."""
    tenants = _tenant_ids(event)
    if not tenants:
        # A bare EventBridge schedule carries no tenant, so this is the fan-out
        # path: enumerate the tenants that own collections and purge each inside
        # its OWN tenant scope. The tenant is read off each row, never from the
        # event — see ``infra/sweep.py`` for why this cannot leak to the API.
        from infra.sweep import CollectionsSweepScanner

        scanner = CollectionsSweepScanner(TABLE_NAME)
        tenants = sorted(set(scanner.iter_tenants()))
        logger.info("Purge sweep fan-out", extra={"tenants": len(tenants)})
        if not tenants:
            # No collections exist at all — genuinely nothing to do.
            return {"status": "ok", "purged": 0, "rows_deleted": 0, "art_released": 0, "tenants": 0}

    totals = {"purged": 0, "rows_deleted": 0, "art_released": 0}
    for tenant_id in tenants:
        result = _purge_tenant(tenant_id)
        totals["purged"] += result["purged"]
        totals["rows_deleted"] += result["rows_deleted"]
        totals["art_released"] += result["art_released"]

    metrics.add_metric(name="CollectionsPurged", unit=MetricUnit.Count, value=totals["purged"])
    logger.info("Purge sweep complete", extra={"tenants": len(tenants), **totals})
    return {"status": "ok", "tenants": len(tenants), **totals}
