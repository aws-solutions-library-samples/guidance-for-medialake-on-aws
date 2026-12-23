"""Tenant policy routes — the tenant's own feature policy, readable by every user.

    GET /config/policy   this tenant's effective policy (any authenticated user)
    PUT /config/policy   set it (``config:update`` at the edge; tenant admins)

Why this exists: a feature flag is meant for the
tenant's USERS, but the only per-tenant flags lived on the Tenants record, which
needs ``platform.tenants:read``. An ordinary user's read was a 403, the client
read the flag as off, and a flag a tenant admin turned on could never reach the
people it was for. Config answers the tenant's own policy to the caller's tenant,
with the reference-library flags resolved against the platform defaults
(``/config/system``) and the cost-confirmation setting.

Both routes are scoped to the CALLER's tenant, never a tenant named in the
request: a tenant admin's ``config:update`` is authority over their own tenant.
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from repository import ConfigRepository

from models import TenantPolicyResponse, UpdateTenantPolicyRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.request_context import require_tenant_id

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
repository = ConfigRepository(TABLE_NAME)


def _effective(tenant_id: str):
    policy = repository.get_tenant_policy(tenant_id)
    defaults = repository.read_system_settings("default").tenant_defaults
    return policy.effective(defaults)


def _serialize(effective) -> dict:
    return TenantPolicyResponse.from_domain(effective).model_dump(mode="json", by_alias=True)


@app.get("/config/policy")
@tracer.capture_method
def get_tenant_policy():
    """This tenant's effective policy (any authenticated user)."""
    ctx = get_current_context()
    metrics.add_metric(name="GetTenantPolicy", unit=MetricUnit.Count, value=1)
    return json_response(_serialize(_effective(require_tenant_id(ctx))))


@app.put("/config/policy")
@tracer.capture_method
def update_tenant_policy():
    """Set this tenant's policy (partial merge) and answer the effective result."""
    ctx = get_current_context()
    tenant_id = require_tenant_id(ctx)
    body = parse_request_body(app, UpdateTenantPolicyRequest)

    changes: dict = {}
    if body.featureFlags is not None:
        for wire, field in (
            ("voiceLibrary", "voice_library"),
            ("characterLibrary", "character_library"),
            ("styleLibrary", "style_library"),
        ):
            value = getattr(body.featureFlags, wire)
            if value is not None:
                changes[field] = value
    if body.costConfirmation is not None:
        changes["cost_confirmation"] = {
            "enabled": body.costConfirmation.enabled,
            "threshold_usd": body.costConfirmation.thresholdUsd,
        }

    repository.update_tenant_policy(tenant_id, changes, actor=ctx.user_id)
    metrics.add_metric(name="UpdateTenantPolicy", unit=MetricUnit.Count, value=1)
    logger.info(
        "Tenant policy updated",
        extra={"tenant_id": tenant_id, "changes": sorted(changes), "actor": ctx.user_id},
    )
    return json_response(_serialize(_effective(tenant_id)))
