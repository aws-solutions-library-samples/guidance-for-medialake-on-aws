"""Storage-tier sweep — scheduled every 15 minutes.

Re-reads every open placement or retrieval request. Requests the Worker's Location PATCHes
already settled are taken off the open index (and a completion that never announced
itself is announced). A retrieval past its estimated wait is checked against S3 itself:
``HeadObject`` says whether the copy is readable (recorded as ``restore_completed`` with
its expiry, exactly as the ``ObjectRestore:Completed`` event would have), whether the
object was never archived (``available``), or whether nothing is restoring (the request
is marked failed). Bulk rows that are still open are re-evaluated from their items.

Only ``HeadObject`` is needed here: this service never writes to connector buckets.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain import placement_requests, tier_bulk
from domain.events import EffectiveStorageClassChanged, StorageTierBulkCompleted
from domain.models import PatchLocationRequest
from domain.placement_requests import current_locations
from domain.storage_service import location_updates_for_change, recompute_effective_storage
from domain.storage_tier import classify_head
from domain.tier_sweep import Action, Decision, decide, decide_from_head
from domain.tiering_followups import followups_for
from infra.download_storage import S3DownloadStorage, StorageError
from infra.repositories import AssetRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_TABLE = os.environ.get("ASSETS_TABLE_NAME", "")
_repository = AssetRepository(_TABLE)
_roots = RootDirectory(StorageRootRepository(_TABLE))
_storage = S3DownloadStorage()


def _rep_locations(tenant_id: str, asset_id: str, rep_id: str) -> list[dict]:
    return current_locations(rep_id, _repository.list_locations(tenant_id, asset_id))


def _head(tenant_id: str, request: dict, loc: dict):
    root = _roots.get(tenant_id, str(loc.get("root_id") or request.get("connector_id") or ""))
    if root is None:
        return None
    head = _storage.head(
        root.locator.bucket,
        str(loc.get("key") or request.get("key") or ""),
        version_id=loc.get("object_version_id") or None,
    )
    return classify_head(
        head.get("storage_class"),
        restore_header=head.get("restore"),
        archive_status=head.get("archive_status"),
    )


def _record(tenant_id: str, asset_id: str, loc: dict, body: dict, request: dict) -> None:
    """Apply a storage-status change the way the Worker's PATCH would, follow-ups included."""
    req = PatchLocationRequest.model_validate({"change": "storage-status", **body})
    rep_id = loc["representation_id"]
    _repository.update_location(
        tenant_id,
        asset_id,
        rep_id,
        loc["component_id"],
        loc["location_id"],
        location_updates_for_change(req),
    )
    rollup = recompute_effective_storage(_repository, tenant_id=tenant_id, asset_id=asset_id)
    publish_event(
        EffectiveStorageClassChanged(
            asset_id=asset_id,
            tenant_id=tenant_id,
            representation_id=rep_id,
            asset_effective_storage_class=rollup["asset_class"],
            asset_effective_storage_status=rollup["asset_status"],
            representation_effective_storage_class=rollup["rep_effective"].get(rep_id),
            triggering_location_id=loc["location_id"],
        )
    )
    plan = followups_for(
        request,
        tenant_id=tenant_id,
        asset_id=asset_id,
        rep_id=rep_id,
        rep_locations=_rep_locations(tenant_id, asset_id, rep_id),
        change="storage-status",
        status=str(body.get("status")),
        now_iso=utc_iso(),
    )
    _apply(tenant_id, asset_id, rep_id, request, plan.events, plan.settle, plan.close)


def _apply(tenant_id, asset_id, rep_id, request, events, settle, close) -> None:
    for event in events:
        publish_event(event)
    request_id = str(request.get("request_id") or "")
    if settle:
        _repository.settle_placement_request(
            tenant_id, asset_id, rep_id, request_id=request_id, updates=settle
        )
    if close:
        _repository.close_placement_request(tenant_id, asset_id, rep_id, request_id=request_id)


@tracer.capture_method
def sweep_request(request: dict, *, now_iso: str) -> str:
    """One open request; returns the action taken (for the metrics)."""
    tenant_id = str(request.get("tenant_id") or "")
    asset_id = str(request.get("asset_id") or "")
    rep_id = str(request.get("representation_id") or "")
    locations = _rep_locations(tenant_id, asset_id, rep_id)
    decision: Decision = decide(request, locations, now_iso=now_iso)

    if decision.action is Action.CLOSE:
        # A completion the Worker's PATCH recorded but whose announcement was lost (or
        # that completed between two sweeps) is announced here; stalled/failed just close.
        plan = followups_for(
            request,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            rep_locations=locations,
            change="storage-class"
            if (decision.view and decision.view.kind == "tier")
            else "storage-status",
            status="restore_completed",
            now_iso=now_iso,
        )
        _apply(tenant_id, asset_id, rep_id, request, plan.events, plan.settle, True)
        return Action.CLOSE.value

    if decision.action is Action.HEAD and locations:
        loc = locations[0]
        try:
            info = _head(tenant_id, request, loc)
        except StorageError as exc:
            logger.warning(
                "retrieval sweep HEAD failed",
                extra={"asset_id": asset_id, "representation_id": rep_id, "error": str(exc)},
            )
            return Action.WAIT.value
        if info is None:
            return Action.WAIT.value
        decision = decide_from_head(decision.view, info)
        if decision.action is Action.RECORD_RESTORED:
            _record(
                tenant_id,
                asset_id,
                loc,
                {"status": "restore_completed", "restoreExpiry": decision.restore_expiry},
                request,
            )
        elif decision.action is Action.RECORD_AVAILABLE:
            _record(tenant_id, asset_id, loc, {"status": "available"}, request)
            _repository.close_placement_request(
                tenant_id, asset_id, rep_id, request_id=str(request.get("request_id") or "")
            )
        elif decision.action is Action.FAIL:
            placement_requests.mark_failed(
                _repository,
                tenant_id=tenant_id,
                asset_id=asset_id,
                rep_id=rep_id,
                request_id=str(request.get("request_id") or ""),
                error=decision.error or "UNKNOWN",
                now_iso=now_iso,
            )
            _repository.close_placement_request(
                tenant_id, asset_id, rep_id, request_id=str(request.get("request_id") or "")
            )
        return decision.action.value

    return decision.action.value


@tracer.capture_method
def sweep_bulk(meta: dict, *, now_iso: str) -> str:
    """Settle a bulk's ``queued`` items from their placement requests; complete the bulk
    (and announce it once) when every item is terminal."""
    tenant_id = str(meta.get("tenant_id") or "")
    bulk_id = str(meta.get("bulk_id") or "")
    items = list(_repository.iter_tier_bulk_items(tenant_id, bulk_id))
    for row in items:
        if row.get("status") != tier_bulk.QUEUED:
            continue
        asset_id = str(row.get("asset_id") or "")
        statuses = []
        for rep_id in row.get("representation_ids") or []:
            request = _repository.get_placement_request(tenant_id, asset_id, str(rep_id))
            view = placement_requests.request_view(
                request, _rep_locations(tenant_id, asset_id, str(rep_id)), now_iso=now_iso
            )
            statuses.append(
                tier_bulk.item_status_from_request(view.status if view else "completed")
            )
        if statuses and all(statuses):
            # The worst outcome names the item: a stalled or failed rep is the news.
            rank = {tier_bulk.FAILED: 0, tier_bulk.STALLED: 1, tier_bulk.COMPLETED: 2}
            status = min(statuses, key=lambda x: rank[x])
            _repository.update_tier_bulk_item(
                tenant_id, bulk_id, int(row["index"]), {"status": status, "updated_at": now_iso}
            )
            row["status"] = status
    summary = tier_bulk.summarise(items)
    if not summary.completed:
        return "open"
    _repository.update_tier_bulk(
        tenant_id, bulk_id, {"status": "completed", "completed_at": now_iso, **summary.as_dict()}
    )
    publish_event(
        StorageTierBulkCompleted(
            tenant_id=tenant_id,
            bulk_id=bulk_id,
            target_storage_class=str(meta.get("target_storage_class") or ""),
            total=summary.total,
            completed=summary.counts.get(tier_bulk.COMPLETED, 0),
            already_in_class=summary.counts.get(tier_bulk.ALREADY_IN_CLASS, 0),
            refused=summary.counts.get(tier_bulk.REFUSED, 0),
            failed=summary.counts.get(tier_bulk.FAILED, 0),
            stalled=summary.counts.get(tier_bulk.STALLED, 0),
            requested_by=str(meta.get("requested_by") or ""),
        )
    )
    _repository.close_tier_bulk(tenant_id, bulk_id)
    return "bulk_completed"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    now = utc_iso()
    counts: dict[str, int] = {}
    for meta in _repository.list_open_tier_bulks():
        try:
            action = sweep_bulk(meta, now_iso=now)
        except Exception:
            logger.exception(
                "storage-tier sweep failed for a bulk", extra={"bulk_id": meta.get("bulk_id")}
            )
            action = "error"
        counts[action] = counts.get(action, 0) + 1
    for request in _repository.list_open_placement_requests():
        try:
            action = sweep_request(request, now_iso=now)
        except Exception:
            logger.exception(
                "storage-tier sweep failed for a request",
                extra={"request_id": request.get("request_id")},
            )
            action = "error"
        counts[action] = counts.get(action, 0) + 1
    for name, value in counts.items():
        metrics.add_metric(
            name=f"StorageTierSweep{name.title()}", unit=MetricUnit.Count, value=value
        )
    logger.info("storage-tier sweep finished", extra=counts)
    return counts
