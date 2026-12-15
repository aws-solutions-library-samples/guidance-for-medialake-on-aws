"""Templates deprovision worker — the subscriber to the tenant cascade-erasure contract.

When a tenant cascade delete is approved, the tenants domain erases its own partition
and publishes ``media-lake.tenants`` / ``TenantDeletionRequested``. This
EventBridge-triggered worker erases the TEMPLATES domain's tenant-scoped data:
every item under ``TENANT#{tenant_id}`` in the imports table —
installations, installed-resource records and leases, import jobs, lineage,
imported-entry aggregates and the import-control row — then publishes
``TenantDataErased`` (domain=templates) so the audit domain's verification can
confirm completion against the contract version.

Found on a dev account: a deleted QA tenant left 19 rows here (two jobs, one
installed resource, fifteen lineage items and the control row). Nothing else
addresses them: the destinations' own deletes do not know about this table, and a
job's TTL is a retention window for a tenant that still exists.

The published catalog (``TEMPLATES_TABLE_NAME``) is deliberately untouched: shipped
releases are platform content, and a tenant-authored release would be the tenant's
own publish — a question for the catalog's owner, not a side effect of a membership
cascade. The runtime resources themselves (pipelines, prompts, schemas…) are each
destination's own tenant-scoped data and are that destination's erasure to perform.

Cross-domain is EventBridge-only. The rule carries retry + a DLQ. The ``default``
tenant is never erased.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import TenantDataErased
from infra.imports_repository import ImportsRepository

from shared_utilities import background_middleware, tenant_erasure
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler"]

#: The default tenant cannot be deleted (tenant-deletion guard); never erase it even if a
#: malformed event names it.
DEFAULT_TENANT_ID = "default"


def _imports_repo() -> ImportsRepository:
    return ImportsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """EventBridge handler: erase the templates domain's data for a deleted tenant."""
    detail = event.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    contract_version = str(detail.get("erasure_contract_version") or "1")

    if not tenant_id:
        logger.warning("TenantDeletionRequested without a tenant_id; nothing to erase")
        metrics.add_metric(name="TenantErasureSkipped", unit=MetricUnit.Count, value=1)
        return {"erased": False, "reason": "missing_tenant_id"}
    if tenant_id == DEFAULT_TENANT_ID:
        logger.error("Refusing to erase the default tenant's templates data")
        metrics.add_metric(name="TenantErasureRefused", unit=MetricUnit.Count, value=1)
        return {"erased": False, "reason": "default_tenant"}

    deleted = _imports_repo().erase_tenant(tenant_id)
    metrics.add_metric(name="TenantTemplatesItemsErased", unit=MetricUnit.Count, value=deleted)
    logger.info(
        "Erased the templates partition for a deleted tenant",
        extra={"tenant_id": tenant_id, "items_deleted": deleted},
    )
    tenant_erasure.publish_ack(
        TenantDataErased(
            tenant_id=tenant_id,
            items_deleted=deleted,
            erasure_contract_version=contract_version,
        ),
        publish=publish_event,
    )
    return {"erased": True, "tenant_id": tenant_id, "items_deleted": deleted}
