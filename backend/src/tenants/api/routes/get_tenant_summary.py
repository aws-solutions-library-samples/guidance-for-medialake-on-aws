"""Tenant summary route — lightweight aggregation for the platform admin dashboard."""

import os

from handler import app, tracer
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from infra.repository import MemberRepository, TenantRepository, TeamsCountRepository
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ForbiddenError

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")
USERS_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
TEAMS_TABLE_NAME = os.environ.get("TEAMS_TABLE_NAME", "")

repository = TenantRepository(TABLE_NAME)
member_repository = MemberRepository(USERS_TABLE_NAME) if USERS_TABLE_NAME else None
teams_count_repository = TeamsCountRepository(TEAMS_TABLE_NAME) if TEAMS_TABLE_NAME else None


@app.get("/tenants/<tenant_id>/summary")
@tracer.capture_method
def get_tenant_summary(tenant_id: str):
    """Get a lightweight summary of a tenant for the admin dashboard.

    Returns tenant metadata along with user and team counts.
    Requires ``platform.tenants:read`` (platform operators), the same scope the
    edge checks. A tenant admin's ``*:*`` never grants it, and a platform
    operator need not be admin of the tenant they have selected.

    No return annotation: the resolver runs with ``enable_validation=True``, so an
    annotation makes Powertools validate the response against it — and this returns
    ``json_response(...)``, a ``Response`` whose body is a JSON *string*. Annotated
    ``-> dict[str, Any]``, as this was, the route did all its work and then answered
    ``422 {"detail": [{"loc": ["response"], "type": "dict_type"}]}``. Every sibling
    route in this module is unannotated for the same reason.
    """
    metrics.add_metric(name="GetTenantSummary", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    if not ctx.has_permission("platform.tenants:read"):
        raise ForbiddenError("Platform admin access required")

    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    user_count = member_repository.count_members(tenant_id) if member_repository else 0
    team_count = teams_count_repository.count_teams(tenant_id) if teams_count_repository else 0

    logger.info(
        "Tenant summary retrieved",
        extra={
            "tenant_id": tenant_id,
            "user_count": user_count,
            "team_count": team_count,
        },
    )

    return json_response(
        {
            "tenantId": tenant_id,
            "name": tenant.name,
            "status": str(tenant.status),
            "userCount": user_count,
            "teamCount": team_count,
        }
    )
