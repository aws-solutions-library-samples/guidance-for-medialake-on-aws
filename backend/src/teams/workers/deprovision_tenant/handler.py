"""Teams deprovision worker — subscriber to the tenant-deletion
cascade-erasure contract (``media-lake.tenants`` / ``TenantDeletionRequested``).

Erases the TEAMS domain's tenant-scoped data on a tenant cascade delete:
all teams, their memberships, and per-team admin grants for the
deleted tenant, then publishes ``TenantDataErased`` (domain=teams) for the 8.5
verification. EventBridge-only; retry + DLQ on the target (mirrors 5.8). The
``default`` tenant is never erased.
"""

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.events import TenantDataErased

from shared_utilities import background_middleware, tenant_erasure
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

TEAMS_TABLE_NAME = os.environ.get("TEAMS_TABLE_NAME", "")
DEFAULT_TENANT_ID = "default"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """EventBridge handler: erase the teams domain's data for a deleted tenant."""
    detail = event.get("detail", {})
    tenant_id = detail.get("tenant_id", "")
    contract_version = str(detail.get("erasure_contract_version", "1"))

    if not tenant_id:
        logger.warning("Missing tenant_id in TenantDeletionRequested — nothing to erase")
        metrics.add_metric(name="TenantTeamErasureSkipped", unit=MetricUnit.Count, value=1)
        return

    if tenant_id == DEFAULT_TENANT_ID:
        logger.error("Refusing to erase the default tenant's teams", extra={"tenant_id": tenant_id})
        metrics.add_metric(name="TenantTeamErasureRefusedDefault", unit=MetricUnit.Count, value=1)
        return

    if not TEAMS_TABLE_NAME:
        # Fail loud so the EventBridge retry + DLQ engage.
        raise RuntimeError("TEAMS_TABLE_NAME not configured — cannot erase tenant teams")

    from infra.repositories import TeamsRepository

    repo = TeamsRepository(table_name=TEAMS_TABLE_NAME, tenant_id=tenant_id)
    result = repo.erase_tenant_teams()

    logger.info(
        "Erased teams-domain data for deleted tenant",
        extra={"tenant_id": tenant_id, **result},
    )
    metrics.add_metric(
        name="TenantTeamsErased", unit=MetricUnit.Count, value=result["teams_deleted"]
    )

    tenant_erasure.publish_ack(
        TenantDataErased(
            tenant_id=tenant_id,
            teams_deleted=result["teams_deleted"],
            members_deleted=result["members_deleted"],
            erasure_contract_version=contract_version,
        ),
        publish=publish_event,
    )
