"""Storage-root reconciler: repair the assets projection from the connectors API.

The projection (``workers/project_storage_roots``) follows the connector lifecycle
events. An event published before this domain's subscription existed (the managed intake
connector is seeded at deploy time, and stacks deploy in no fixed order) or one that was
lost leaves a root missing or behind. This worker walks every active tenant
(``GET /tenants``) and applies each connector's current snapshot
(``GET /connectors/storage-roots``) like the event: a missing root is created, an older
one is moved forward, a newer one is left alone.

Trigger: a daily schedule (reads repair a missing root on demand, see
``infra/root_directory.py``). One tenant failing does not
stop the others; the run raises at the end when any tenant failed, so the invocation shows
as an error (alarmed) and the schedule retries the next day.

Not handled here: a root the projection holds for a connector the connectors API no
longer lists at all. Connectors soft-deletes, so that would be drift on their side, and
removing a root would refuse reads of assets already registered against it; roots are one
partition each, so finding such a root would also need a table scan.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.storage_roots import RootEventRejected
from infra import connector_roots
from infra.root_projection import apply_lifecycle
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _count(name: str, value: int = 1) -> None:
    if value:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


@tracer.capture_method
def reconcile_tenant(tenant_id: str, snapshots=connector_roots) -> dict[str, int]:
    """Apply every snapshot of one tenant; returns outcome counts."""
    counts: dict[str, int] = {"repaired": 0, "current": 0, "rejected": 0}
    for snapshot in snapshots.list_snapshots(tenant_id):
        if str(snapshot.detail.get("tenant_id") or "") != tenant_id:
            logger.error("Snapshot for another tenant ignored", extra={"tenant_id": tenant_id})
            counts["rejected"] += 1
            continue
        try:
            applied = apply_lifecycle(_repository, snapshot.detail_type, snapshot.detail)
        except RootEventRejected as exc:
            logger.error(
                "Snapshot rejected",
                extra={
                    "tenant_id": tenant_id,
                    "connector_id": snapshot.detail.get("connector_id"),
                    "reason": str(exc),
                },
            )
            counts["rejected"] += 1
            continue
        # A connector without storage describes no root and counts as current.
        if not any(one.written for one in applied):
            counts["current"] += 1
            continue
        counts["repaired"] += 1
        for one in applied:
            if one.written:
                logger.info(
                    "Storage root repaired",
                    extra={
                        "tenant_id": tenant_id,
                        "root_id": one.root.root_id if one.root else None,
                        "outcome": one.outcome,
                    },
                )
    return counts


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    tenants = event.get("tenantIds") or connector_roots.list_tenant_ids()
    totals = {"tenants": 0, "repaired": 0, "current": 0, "rejected": 0}
    failed: list[str] = []
    for tenant_id in tenants:
        try:
            counts = reconcile_tenant(str(tenant_id))
        except Exception:
            logger.exception("Root reconcile failed for tenant", extra={"tenant_id": tenant_id})
            failed.append(str(tenant_id))
            continue
        totals["tenants"] += 1
        for key, value in counts.items():
            totals[key] += value
    _count("RootDriftRepaired", totals["repaired"])
    _count("RootSnapshotRejected", totals["rejected"])
    _count("RootReconcileTenantFailed", len(failed))
    logger.info("Storage-root reconcile finished", extra={**totals, "failed": failed})
    if failed:
        raise RuntimeError(f"root reconcile failed for {len(failed)} tenant(s): {failed[:10]}")
    return totals
