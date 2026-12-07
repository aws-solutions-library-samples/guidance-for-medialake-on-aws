"""Bulk placement worker: decides a chunk of a bulk's items.

Each SQS message names a bulk and a slice of its item indexes. Every item goes through
``infra.tiering_executor.decide_bulk_item``, the same decision and execution the single
``/tier`` route runs, so guards and outcomes are identical; the item row records the
outcome (``queued`` with its placement request ids, ``already_in_class``, ``refused``
with the reason). Terminal completion of ``queued`` items is the storage-tier sweep's job.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain import tier_bulk
from domain.tiering_service import Outcome, TierMapping
from infra import tiering_executor
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _target_for(tenant_id: str, meta: dict, item: dict) -> str:
    if meta.get("storage_class"):
        return str(meta["storage_class"]).upper()
    locations = [
        loc
        for loc in _repository.list_locations(tenant_id, item["asset_id"])
        if loc.get("storage_status") != "superseded"
    ]
    _root_id, root = tiering_executor.source_root_for(
        tenant_id, locations, _repository.list_representations(tenant_id, item["asset_id"])
    )
    return TierMapping.from_root(root).class_for(str(meta.get("tier") or "offline"))


@tracer.capture_method
def process_item(tenant_id: str, bulk_id: str, meta: dict, row: dict, *, user_id: str) -> str:
    """Decide one item and record its outcome on its row; returns the status written."""
    if row.get("status") != tier_bulk.PENDING:
        return str(row.get("status"))
    now = utc_iso()
    ctx = SimpleNamespace(tenant_id=tenant_id, user_id=user_id)
    target = _target_for(tenant_id, meta, row)
    decisions = tiering_executor.decide_bulk_item(
        ctx,
        item=row,
        target=target,
        include_derived=bool(meta.get("include_derived")),
        now=now,
        bulk_id=bulk_id,
        dry_run=False,
    )
    queued = [d for d in decisions if d.outcome is Outcome.QUEUED]
    refused = [d for d in decisions if d.outcome is Outcome.REFUSED]
    if queued:
        status = tier_bulk.QUEUED
    elif refused:
        status = tier_bulk.REFUSED
    elif decisions:
        status = tier_bulk.ALREADY_IN_CLASS
    else:
        status = tier_bulk.REFUSED
    updates: dict[str, Any] = {
        "status": status,
        "target_storage_class": target,
        "updated_at": now,
        "representation_ids": [d.representation_id for d in decisions] or None,
        "request_ids": [d.in_flight.request_id for d in queued if d.in_flight] or None,
        "reason": refused[0].reason if (refused and not queued) else None,
        "message": refused[0].message if (refused and not queued) else None,
    }
    if not decisions:
        updates["reason"] = "NO_REPRESENTATIONS"
        updates["message"] = "the asset has no representation to move"
    _repository.update_tier_bulk_item(tenant_id, bulk_id, int(row["index"]), updates)
    return status


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    counts: dict[str, int] = {}
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body") or "{}")
            tenant_id = str(body["tenant_id"])
            bulk_id = str(body["bulk_id"])
            user_id = str(body.get("user_id") or "")
            meta = _repository.get_tier_bulk(tenant_id, bulk_id)
            if meta is None:
                logger.warning("bulk not found", extra={"bulk_id": bulk_id})
                continue
            rows = {
                int(r["index"]): r
                for r in _repository.iter_tier_bulk_items(tenant_id, bulk_id)
                if int(r["index"]) in set(body.get("indexes") or [])
            }
            for index in body.get("indexes") or []:
                row = rows.get(int(index))
                if row is None:
                    continue
                status = process_item(tenant_id, bulk_id, meta, row, user_id=user_id)
                counts[status] = counts.get(status, 0) + 1
        except Exception:
            logger.exception("bulk chunk failed", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    for name, value in counts.items():
        metrics.add_metric(name=f"TierBulkItems{name.title()}", unit=MetricUnit.Count, value=value)
    return {"batchItemFailures": failures}
