"""Face-index provisioning worker — eager default indexes.

Before this worker a tenant's face collection was created lazily, on the first
``POST /entities/{id}/faces``. That coupled provisioning to a human naming somebody,
which was the wrong coupling: the deployment flags (``faces.enabled``,
``faces.enrollment_enabled``) are where storage is *decided*, and once they say yes a
tenant with no collection is not a consent posture, it is an incomplete deployment.

Three triggers, one handler, one implementation (``infra.face_index_provisioner``):

1. **Tenant lifecycle events** on the platform bus (``media-lake.tenants``). Every
   event updates this service's own ``TENANTLIFECYCLE#`` projection; ``TenantCreated``
   and ``TenantReactivated`` additionally provision the default index. The projection
   exists so the sweep can enumerate tenants without reading the tenants table —
   cross-domain stays EventBridge-only, and ``get_tenant_display.py`` documents why
   nobody else may read that table.
2. **The deploy-time seed** (``{"tenantId": ..., "seed": true}`` per tenant, plus an
   optional ``lifecycle`` batch to bootstrap the projection) — invoked synchronously
   by the CloudFormation custom resource so a failure fails the deploy.
3. **The scheduled sweep** (``{"sweep": true}``) — reconciles every active tenant:
   missing default → create; active row → re-register for teardown (registration is
   best-effort at create time); stale ``provisioning`` claim → take over. Publishes
   ``FaceIndexSeedGaps`` so a tenant that keeps needing repair is visible.

**Guards, in order.** Both flags on (otherwise an info log and nothing else — the
worker is still deployed so the projection keeps being maintained); the tenant is
``active`` in the projection (a suspended tenant does not get a new index; a deleted
one never gets one back from a late-delivered ``TenantCreated``).

Failure is loud: anything that cannot provision raises, EventBridge retries, and after
retries the event lands in the DLQ — a tenant is never SILENTLY left without an index.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra import face_index_provisioner as provisioner
from infra.identity_repository import IdentityRepository

from shared_utilities import (
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    background_middleware,
    feature_enabled,
)

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_identity = IdentityRepository()

#: Detail types this worker subscribes to and what each means for the projection.
#: ``TenantDeletionRequested`` is deliberately NOT here: it is the erasure worker's
#: event, and the projection flips to ``deleted`` on ``TenantDeleted``.
_STATUS_BY_DETAIL_TYPE: dict[str, str] = {
    "TenantCreated": "active",
    "TenantReactivated": "active",
    "TenantDeactivated": "inactive",
    "TenantSuspended": "suspended",
    "TenantDeleted": "deleted",
}

_PROVISIONING_DETAIL_TYPES = frozenset({"TenantCreated", "TenantReactivated"})

SEED_GAP_METRIC = "FaceIndexSeedGaps"
REREGISTERED_METRIC = "FaceIndexReregistered"
TAKEN_OVER_METRIC = "FaceIndexClaimsTakenOver"

_SYSTEM_ACTOR = {"principal": "system", "principal_type": "system"}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Dispatch on the trigger shape. Returns a small result dict for the seed's log."""
    if event.get("sweep"):
        return _sweep()
    if event.get("lifecycle") is not None:
        return _bootstrap_lifecycle(event["lifecycle"])
    if event.get("seed"):
        return _seed_one(str(event.get("tenantId") or ""))
    if "detail-type" in event:
        return _on_tenant_event(str(event.get("detail-type") or ""), event.get("detail") or {})
    logger.warning("Unrecognised invocation shape — nothing to do", extra={"keys": sorted(event)})
    return {"action": "ignored"}


# ---------------------------------------------------------------------------
# Triggers
# ---------------------------------------------------------------------------


def _on_tenant_event(detail_type: str, detail: dict[str, Any]) -> dict[str, Any]:
    tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "")
    if not tenant_id:
        logger.warning("Tenant event without a tenant_id — nothing to project")
        return {"action": "ignored", "reason": "no tenant_id"}

    status = _STATUS_BY_DETAIL_TYPE.get(detail_type)
    if status is None:
        return {"action": "ignored", "reason": f"unhandled detail-type {detail_type}"}

    # Project FIRST, then provision. The projection is what the sweep reads, so a
    # tenant whose provisioning fails here is still known to exist and gets retried
    # by the sweep even if the DLQ is never drained.
    _identity.put_tenant_lifecycle(
        tenant_id, status, observed_at=str(detail.get("occurred_at") or "") or None
    )

    if detail_type not in _PROVISIONING_DETAIL_TYPES:
        return {"action": "projected", "tenant_id": tenant_id, "status": status}

    return _provision_default(tenant_id, trigger=detail_type)


def _seed_one(tenant_id: str) -> dict[str, Any]:
    if not tenant_id:
        raise ValueError("seed requires tenantId")
    return _provision_default(tenant_id, trigger="seed")


def _bootstrap_lifecycle(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Write a batch of ``{tenantId, status}`` rows — the deploy seed's projection bootstrap."""
    written = 0
    for row in rows:
        tenant_id = str(row.get("tenantId") or row.get("tenant_id") or "")
        status = str(row.get("status") or "")
        if not tenant_id or not status:
            continue
        _identity.put_tenant_lifecycle(tenant_id, status)
        written += 1
    logger.info("Bootstrapped the tenant lifecycle projection", extra={"written": written})
    return {"action": "bootstrapped", "written": written}


def _sweep() -> dict[str, Any]:
    """Reconcile every active tenant. Counts what it had to fix so drift is visible."""
    if not _flags_on():
        logger.info("Face-index sweep skipped: faces or enrollment is off for this deployment")
        metrics.add_metric(name=SEED_GAP_METRIC, unit=MetricUnit.Count, value=0)
        return {"action": "skipped", "reason": "flags off"}

    tenants = _identity.list_active_tenants()
    gaps = 0
    reregistered = 0
    taken_over = 0
    failures: list[str] = []

    for tenant_id in tenants:
        try:
            default_id = provisioner.default_collection_id(tenant_id)
        except provisioner.CollectionIdError:
            logger.warning(
                "Tenant id cannot be made into a collection id; skipping",
                extra={"tenant_id": tenant_id},
            )
            continue

        rows = {row["collection_id"]: row for row in _identity.list_collections(tenant_id)}
        default_row = rows.get(default_id)

        try:
            if default_row is None:
                gaps += 1
                provisioner.ensure_index(tenant_id, created_by=_SYSTEM_ACTOR)
            elif default_row.get("status") == provisioner.PROVISIONING:
                # ensure_index takes over a lapsed claim or polls a live one.
                before = default_row.get("claimed_at")
                result = provisioner.ensure_index(tenant_id, created_by=_SYSTEM_ACTOR)
                if result.get("claimed_at") != before:
                    taken_over += 1
        except Exception:  # noqa: BLE001 — one tenant must not stop the sweep
            logger.exception(
                "Sweep could not provision a default index", extra={"tenant_id": tenant_id}
            )
            failures.append(tenant_id)
            continue

        for row in rows.values():
            if row.get("status") == provisioner.ACTIVE and provisioner.reconcile_registration(
                tenant_id, row
            ):
                reregistered += 1

    metrics.add_metric(name=SEED_GAP_METRIC, unit=MetricUnit.Count, value=gaps)
    metrics.add_metric(name=REREGISTERED_METRIC, unit=MetricUnit.Count, value=reregistered)
    metrics.add_metric(name=TAKEN_OVER_METRIC, unit=MetricUnit.Count, value=taken_over)
    logger.info(
        "Face-index sweep complete",
        extra={
            "tenants": len(tenants),
            "gaps": gaps,
            "reregistered": reregistered,
            "taken_over": taken_over,
            "failures": failures,
        },
    )
    if failures:
        # Raise AFTER the metrics so the alarm sees the gap count, and so the
        # scheduler's retry re-runs the whole reconciliation.
        raise RuntimeError(
            f"face-index sweep could not provision {len(failures)} tenant(s): {failures}"
        )
    return {"action": "swept", "tenants": len(tenants), "gaps": gaps, "reregistered": reregistered}


# ---------------------------------------------------------------------------
# Shared
# ---------------------------------------------------------------------------


def _provision_default(tenant_id: str, *, trigger: str) -> dict[str, Any]:
    if not _flags_on():
        logger.info(
            "Face-index provisioning skipped: faces or enrollment is off for this deployment",
            extra={"tenant_id": tenant_id, "trigger": trigger},
        )
        return {"action": "skipped", "reason": "flags off", "tenant_id": tenant_id}

    lifecycle = _identity.get_tenant_lifecycle(tenant_id)
    if lifecycle is not None and str(lifecycle.get("status") or "") != "active":
        logger.info(
            "Face-index provisioning skipped: tenant is not active",
            extra={"tenant_id": tenant_id, "status": lifecycle.get("status"), "trigger": trigger},
        )
        return {"action": "skipped", "reason": "tenant not active", "tenant_id": tenant_id}

    row = provisioner.ensure_index(tenant_id, created_by=_SYSTEM_ACTOR)
    logger.info(
        "Default face index is active",
        extra={
            "tenant_id": tenant_id,
            "collection_id": row.get("collection_id"),
            "trigger": trigger,
        },
    )
    return {
        "action": "provisioned",
        "tenant_id": tenant_id,
        "collection_id": row.get("collection_id"),
    }


def _flags_on() -> bool:
    return feature_enabled(ENV_FACES_ENABLED) and feature_enabled(ENV_FACES_ENROLLMENT_ENABLED)


__all__ = ["handler", "SEED_GAP_METRIC"]
