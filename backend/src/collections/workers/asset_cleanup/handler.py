"""Asset-cleanup worker — removes collection membership when an asset dies.

**Two-stage deletion (decision 9.2).** Asset deletion is reversible until it is
purged, so:

* ``AssetPermanentlyDeleted`` (purge) and connector ``ObjectDeleted`` →
  **remove** the membership rows. This is the only path that mutates membership.
* ``AssetSoftDeletedToTrash`` (trash) → **no-op**. Membership is kept and the
  collection-contents view hides trashed assets at query time, so
  ``AssetRestoredFromTrash`` makes them reappear with no membership write and no
  re-add logic.

The reverse lookup uses **GSI4** (``GSI4PK=TENANT#{t}#ASSET#{id}``), which is why
that index is retained while all other listing moved to OpenSearch: an
eventually-consistent index could miss a collection and leave a dangling member.

Failures are raised so the EventBridge target retries and ultimately lands the
event on the DLQ.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import CollectionItemsRemoved
from infra.repositories import CollectionsRepository

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TABLE_NAME = os.environ["COLLECTIONS_TABLE_NAME"]

#: Detail-types that mean "this asset is gone for good".
_PURGE_EVENTS = frozenset({"AssetPermanentlyDeleted", "ObjectDeleted"})
#: Detail-types that are explicitly reversible and must NOT touch membership.
_REVERSIBLE_EVENTS = frozenset({"AssetSoftDeletedToTrash", "AssetRestoredFromTrash"})


def _publish(event: Any) -> None:
    """Best-effort event emission — never fail cleanup on a bus error."""
    try:
        from shared_utilities import publish_event

        publish_event(event)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to publish cleanup event")


@tracer.capture_method
def _cleanup_asset(tenant_id: str, asset_id: str) -> int:
    """Remove every item ``asset_id`` owns from every collection in ``tenant_id``.

    one asset can own many rows per collection (the whole asset
    and any number of its segments), so the reverse lookup yields ``(collection,
    item key)`` pairs; the worker deletes them all, adjusts each collection's count
    ONCE by the number actually removed, and emits one ``CollectionItemsRemoved``
    per collection. Returns the number of items removed.
    """
    repository = CollectionsRepository(TABLE_NAME, tenant_id)
    pairs = repository.find_items_for_asset(asset_id)
    if not pairs:
        return 0

    by_collection: dict[str, list[str]] = {}
    for collection_id, ref_key in pairs:
        by_collection.setdefault(collection_id, []).append(ref_key)

    removed_total = 0
    for collection_id, keys in by_collection.items():
        removed_keys = [key for key in keys if repository.remove_item(collection_id, key)]
        # A key already gone is legitimate — the reverse lookup can race with a
        # concurrent manual removal — and is simply not counted.
        if not removed_keys:
            continue
        removed_total += len(removed_keys)
        repository.adjust_counts(collection_id, asset_delta=-len(removed_keys))
        _publish(
            CollectionItemsRemoved(
                collection_id=collection_id,
                tenant_id=tenant_id,
                ref_keys=removed_keys,
                asset_ids=[asset_id],
                removed_by="system",
                removed_via="asset_deleted",
            )
        )
    logger.info(
        "Cleaned asset from collections",
        extra={
            "asset_id": asset_id,
            "collections_found": len(by_collection),
            "items_removed": removed_total,
        },
    )
    return removed_total


def _extract(detail: dict[str, Any]) -> tuple[str, str]:
    """Pull ``(tenant_id, asset_id)`` out of an event detail.

    Accepts the snake_case contract plus camelCase and the connector's
    ``inventory_id`` alias so one worker serves every producer.
    """
    tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "")
    asset_id = str(
        detail.get("asset_id")
        or detail.get("assetId")
        or detail.get("inventory_id")
        or detail.get("inventoryId")
        or ""
    )
    return tenant_id, asset_id


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Handle an asset-lifecycle event from EventBridge."""
    detail_type = str(event.get("detail-type") or "")
    detail = event.get("detail") or {}

    if detail_type in _REVERSIBLE_EVENTS:
        # Trash is reversible: keep membership, let the read path hide it.
        logger.info(
            "Reversible asset event — membership preserved",
            extra={"detail_type": detail_type},
        )
        metrics.add_metric(name="CleanupSkippedReversible", unit=MetricUnit.Count, value=1)
        return {"status": "skipped", "reason": "reversible", "removed": 0}

    if detail_type not in _PURGE_EVENTS:
        logger.warning("Unhandled detail-type", extra={"detail_type": detail_type})
        return {"status": "ignored", "removed": 0}

    tenant_id, asset_id = _extract(detail)
    if not tenant_id or not asset_id:
        # Unroutable: log and drop rather than retry forever.
        logger.error("Event missing tenant_id/asset_id", extra={"detail_type": detail_type})
        metrics.add_metric(name="CleanupMalformedEvent", unit=MetricUnit.Count, value=1)
        return {"status": "invalid", "removed": 0}

    removed = _cleanup_asset(tenant_id, asset_id)
    metrics.add_metric(name="CleanupEventsProcessed", unit=MetricUnit.Count, value=1)
    metrics.add_metric(name="CleanupMembershipsRemoved", unit=MetricUnit.Count, value=removed)
    return {"status": "ok", "removed": removed}
