"""System-setup onboarding state routes (platform-level).

Tracks whether platform administrators have completed the one-time system-setup
walkthrough for the whole deployment (distinct from the per-user product tour,
which lives in the ``me/settings`` ``onboarding`` namespace).

Reads are open to any authenticated user (the client uses the state to decide
whether to surface the admin walkthrough); writes require a platform operator:
a platform-plane scope (``platform.onboarding:update``, satisfied by the
``platform-operators`` set's ``platform.*:*``). A tenant admin's ``*:*`` does
not reach it.

    GET   /config/onboarding          read the system-setup state
    PATCH /config/onboarding          update status / steps / version (admin)
    POST  /config/onboarding/reset    reset to pending (admin re-trigger)

Tenant policy (per tenant, owned by the tenant's own administrators):

    GET   /config/onboarding/tenant   this tenant's policy (any authenticated user)
    PUT   /config/onboarding/tenant   set it (``config:update`` at the edge)
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from repository import ConfigRepository

from models import (
    SystemOnboardingResponse,
    TenantOnboardingPolicyResponse,
    UpdateSystemOnboardingRequest,
    UpdateTenantOnboardingPolicyRequest,
)
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import require_tenant_id

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
repository = ConfigRepository(TABLE_NAME)


def _require_platform_admin():
    """Return the request context if the caller is a platform operator, else 403.

    ``ctx.is_admin`` (a tenant's ``*:*``) is deliberately not enough: this record
    is shared by the whole deployment.
    """
    ctx = get_current_context()
    if not ctx.has_permission("platform.onboarding:update"):
        raise ForbiddenError("platform operator privileges required")
    return ctx


def _serialize(state) -> dict:
    return SystemOnboardingResponse.from_domain(state).model_dump(mode="json", by_alias=True)


@app.get("/config/onboarding")
@tracer.capture_method
def get_system_onboarding():
    """Return the platform system-setup onboarding state (any authenticated user)."""
    metrics.add_metric(name="GetSystemOnboarding", unit=MetricUnit.Count, value=1)
    state = repository.get_system_onboarding()
    return json_response(_serialize(state))


@app.patch("/config/onboarding")
@tracer.capture_method
def update_system_onboarding():
    """Update the system-setup onboarding state (platform admin only)."""
    ctx = _require_platform_admin()
    body = parse_request_body(app, UpdateSystemOnboardingRequest)

    changes: dict = {}
    if body.status is not None:
        changes["status"] = body.status
    if body.completedSteps is not None:
        changes["completed_steps"] = body.completedSteps
    if body.version is not None:
        changes["version"] = body.version
    if body.enabled is not None:
        changes["enabled"] = body.enabled

    state = repository.update_system_onboarding(changes, actor=ctx.user_id)
    metrics.add_metric(name="UpdateSystemOnboarding", unit=MetricUnit.Count, value=1)
    return json_response(_serialize(state))


@app.get("/config/onboarding/tenant")
@tracer.capture_method
def get_tenant_onboarding_policy():
    """This tenant's onboarding policy (any authenticated user — the shell gates on it)."""
    ctx = get_current_context()
    metrics.add_metric(name="GetTenantOnboardingPolicy", unit=MetricUnit.Count, value=1)
    policy = repository.get_tenant_onboarding_policy(require_tenant_id(ctx))
    return json_response(
        TenantOnboardingPolicyResponse.from_domain(policy).model_dump(mode="json", by_alias=True)
    )


@app.put("/config/onboarding/tenant")
@tracer.capture_method
def update_tenant_onboarding_policy():
    """Set this tenant's onboarding policy.

    Scoped to the CALLER's tenant, never a tenant named in the request: a tenant
    admin's ``config:update`` (checked by the authorizer) is authority over their
    own tenant only. Platform admins who have switched tenants write the tenant
    they are in, which is what the Settings page shows them.
    """
    ctx = get_current_context()
    body = parse_request_body(app, UpdateTenantOnboardingPolicyRequest)
    policy = repository.set_tenant_onboarding_policy(
        require_tenant_id(ctx), enabled=body.enabled, actor=ctx.user_id
    )
    metrics.add_metric(name="UpdateTenantOnboardingPolicy", unit=MetricUnit.Count, value=1)
    logger.info(
        "Tenant onboarding policy updated",
        extra={"tenant_id": ctx.tenant_id, "enabled": body.enabled, "actor": ctx.user_id},
    )
    return json_response(
        TenantOnboardingPolicyResponse.from_domain(policy).model_dump(mode="json", by_alias=True)
    )


@app.post("/config/onboarding/reset")
@tracer.capture_method
def reset_system_onboarding():
    """Reset the system-setup onboarding state to pending (platform admin only)."""
    _require_platform_admin()
    state = repository.reset_system_onboarding()
    metrics.add_metric(name="ResetSystemOnboarding", unit=MetricUnit.Count, value=1)
    return json_response(_serialize(state))
