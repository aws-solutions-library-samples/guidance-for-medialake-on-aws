"""Tenant settings route: the per-domain settings other services obey, and nothing else.

Exists so another domain never reads this domain's table. Collections needs two values from
the tenant's config row: ``collections.tenant_wide_grants_enabled`` and
``collections.max_per_tenant``. ``GET /tenants/{id}`` would answer, but it is gated on
``platform.tenants:read`` and returns status, limits and delegation posture too, so this route
has its own capability (``tenants.settings:read``), granted to ``collections-service`` and the pipeline nodes.
The path tenant must be the caller's own tenant.

The response is built field by field: a ``model_dump()`` would start serving any attribute
the tenant gains later to every holder of the capability.
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from infra.repository import TenantRepository
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ForbiddenError

logger = Logger(child=True)
metrics = Metrics()

repository = TenantRepository(os.environ.get("TENANTS_TABLE_NAME", ""))


@app.get("/tenants/<tenant_id>/settings")
@tracer.capture_method
def get_tenant_settings(tenant_id: str):
    """The tenant's per-domain settings. No return annotation, as the sibling routes."""
    metrics.add_metric(name="GetTenantSettings", unit=MetricUnit.Count, value=1)
    # A caller reads its own tenant's settings only. Pipeline nodes hold this capability, so
    # the path id is compared with the tenant the authorizer put in the request context, and a
    # caller with no tenant is refused. Every caller sends one: the node layer and Collections
    # send X-Tenant-Id on their signed calls, and no frontend code reads this route.
    caller_tenant = get_current_context().tenant_id
    if not caller_tenant or caller_tenant != tenant_id:
        raise ForbiddenError("Tenant settings are readable for the caller's own tenant only")
    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")
    settings = tenant.settings
    return json_response(
        {
            "tenantId": tenant.tenant_id,
            "collections": {
                "tenantWideGrantsEnabled": settings.collections_tenant_wide_grants_enabled,
                "maxPerTenant": settings.collections_max_per_tenant,
            },
            "pipelines": {
                "maxItemsPerStateChange": settings.pipeline_max_items_per_state_change,
                "maxNotificationRecipients": settings.pipeline_max_notification_recipients,
                "shareLinksEnabled": settings.pipeline_share_links_enabled,
                "maxShareLinkHours": settings.pipeline_max_share_link_hours,
                "maxGenerationsPerRun": settings.pipeline_max_generations_per_run,
                "maxVisionItemsPerStep": settings.pipeline_max_vision_items_per_step,
            },
        }
    )
