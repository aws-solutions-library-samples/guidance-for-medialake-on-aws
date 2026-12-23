"""Member settings route: the on/off settings a signed-in member's own screens need.

``GET /tenants/member-settings`` answers for the caller's ACTIVE tenant and takes no tenant id.
The tenant comes from the request context the authorizer built
(``get_current_context().tenant_id``), never from the path, a query string, a body or a header
the client sets, so a member cannot read another tenant's settings through it.

Why a route of its own. ``GET /tenants/{id}`` is gated on ``platform.tenants:read`` and returns
the whole record (status, limits, delegation). A member's screens only need to know whether a
feature is switched on for their tenant (today: whether API keys are on, so the screen can hide
the entry points). The edge permission is ``None``: every signed-in member may call it, and the
only thing it can return is about the caller's own tenant.

The response is built field by field: a ``model_dump()`` would start serving any attribute the
tenant gains later to every member.
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from infra.repository import TenantRepository
from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
metrics = Metrics()

repository = TenantRepository(os.environ.get("TENANTS_TABLE_NAME", ""))


@app.get("/tenants/member-settings")
@tracer.capture_method
def get_member_settings():
    """The caller's tenant's on/off settings. No return annotation, as the sibling routes.

    Registration order does not matter: ``tenants/member-settings`` is an exact key in the
    authorizer's route table and in the resolver's static routes, and both try exact matches
    before the dynamic ``tenants/<tenant_id>`` pattern (``GET /tenants/displays`` is the
    precedent).
    """
    metrics.add_metric(name="GetMemberSettings", unit=MetricUnit.Count, value=1)
    tenant_id = (get_current_context().tenant_id or "").strip()
    if not tenant_id:
        raise NotFoundError("No active tenant")
    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError("Tenant not found")
    return json_response(
        {
            "tenantId": tenant.tenant_id,
            "apiKeysEnabled": tenant.settings.api_keys_enabled,
        }
    )
