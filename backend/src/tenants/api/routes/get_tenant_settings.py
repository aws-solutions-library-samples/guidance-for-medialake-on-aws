"""Tenant settings route: the per-domain settings other services obey, and nothing else.

Exists so another domain never reads this domain's table. Collections needs two values from
the tenant's config row: ``collections.tenant_wide_grants_enabled`` and
``collections.max_per_tenant``. ``GET /tenants/{id}`` would answer, but it is gated on
``platform.tenants:read`` and returns status, limits and delegation posture too, so this route
has its own capability (``tenants.settings:read``), granted to ``collections-service`` only.

The response is built field by field: a ``model_dump()`` would start serving any attribute
the tenant gains later to every holder of the capability.
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from infra.repository import TenantRepository
from shared_utilities import json_response

logger = Logger(child=True)
metrics = Metrics()

repository = TenantRepository(os.environ.get("TENANTS_TABLE_NAME", ""))


@app.get("/tenants/<tenant_id>/settings")
@tracer.capture_method
def get_tenant_settings(tenant_id: str):
    """The tenant's per-domain settings. No return annotation, as the sibling routes."""
    metrics.add_metric(name="GetTenantSettings", unit=MetricUnit.Count, value=1)
    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")
    features = tenant.features
    return json_response(
        {
            "tenantId": tenant.tenant_id,
            "collections": {
                "tenantWideGrantsEnabled": features.collections_tenant_wide_grants_enabled,
                "maxPerTenant": features.collections_max_per_tenant,
            },
        }
    )
