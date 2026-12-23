"""Tenant CRUD and lifecycle routes."""

import os

from handler import app, tracer
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from models import (
    CreateTenantRequest,
    DeleteTenantRequest,
    TenantResponse,
    TenantSummary,
    UpdateTenantBrandingRequest,
    UpdateTenantSettingsRequest,
    UpdateTenantLimitsRequest,
    UpdateTenantRequest,
)
from domain.events import (
    TenantDataErased,
    TenantCreated,
    TenantDeactivated,
    TenantDeleted,
    TenantDeletionRequested,
    TenantReactivated,
    TenantSuspended,
    TenantUpdated,
)
from domain.delegation import DelegationDenied
from domain.models import Tenant, TenantStatus
from domain.services import (
    can_deactivate_tenant,
    can_reactivate_tenant,
    can_suspend_tenant,
)
from domain.validation import validate_tenant_status_transition
from infra.repository import TenantRepository
from services.delegation_gate import enforce_capability_change
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.id_utils import new_prefixed_id

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")
repository = TenantRepository(TABLE_NAME)


def _get_tenant_or_404(tenant_id: str) -> Tenant:
    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")
    return tenant


@app.get("/tenants")
@tracer.capture_method
def list_tenants(
    status: str | None = Query(default=None, description="Filter by status"),
):
    """List all tenants."""
    metrics.add_metric(name="ListTenants", unit=MetricUnit.Count, value=1)
    tenants = repository.list_tenants(status_filter=status)
    items = [TenantSummary.from_domain(t).model_dump(mode="json", by_alias=True) for t in tenants]
    return paginated_response(
        items=items,
        has_more=False,
        page_size=len(tenants),
    )


@app.post("/tenants")
@tracer.capture_method
def create_tenant():
    """Create a new tenant."""
    metrics.add_metric(name="CreateTenant", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, CreateTenantRequest)

    # The tenant id is auto-generated as a short prefixed UID (``tnt_<hex>``) —
    # callers never supply an id. Generated server-side so it is unique and
    # self-describing in logs/DynamoDB.
    tenant_id = new_prefixed_id("tnt")

    # The first-admin identity is provisioned asynchronously off TenantCreated
    # — it is NOT part of the tenant CONFIG record, so exclude it
    # from the repository write and thread it onto the event instead.
    tenant_data = request.model_dump(exclude={"firstAdmin"})
    tenant_data["tenant_id"] = tenant_id
    # Who created it: the record carried ``createdBy: null`` for every tenant, so the
    # audit trail of the platform's most consequential write named no one.
    tenant_data["created_by"] = get_current_context().user_id or None
    tenant = repository.create_tenant(tenant_data)
    publish_event(
        TenantCreated(
            tenant_id=tenant_id,
            name=request.name,
            first_admin_email=request.firstAdmin.email,
            first_admin_given_name=request.firstAdmin.givenName or "",
            first_admin_family_name=request.firstAdmin.familyName or "",
        )
    )
    return json_response(
        TenantResponse.from_domain(tenant).model_dump(mode="json", by_alias=True),
        status_code=201,
    )


@app.get("/tenants/<tenant_id>")
@tracer.capture_method
def get_tenant(tenant_id: str):
    """Get tenant configuration."""
    metrics.add_metric(name="GetTenant", unit=MetricUnit.Count, value=1)
    tenant = _get_tenant_or_404(tenant_id)
    return json_response(TenantResponse.from_domain(tenant).model_dump(mode="json", by_alias=True))


@app.patch("/tenants/<tenant_id>")
@tracer.capture_method
def update_tenant(tenant_id: str):
    """Update tenant name."""
    metrics.add_metric(name="UpdateTenant", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, UpdateTenantRequest)

    updates = request.model_dump(exclude_unset=True, by_alias=True)
    if not updates:
        raise BadRequestError("At least one field must be provided")

    updated = repository.update_tenant_name(tenant_id, request.name)
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantUpdated(tenant_id=tenant_id, updated_fields=["name"]))
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))


@app.delete("/tenants/<tenant_id>")
@tracer.capture_method
def delete_tenant(tenant_id: str):
    """Guarded cascade tenant deletion.

    Guards (all required before any erasure):
      * platform authority — the edge maps this route to ``platform.tenants:delete``
        (a tenant ``*:*`` never satisfies it);
      * the default tenant can never be deleted (always-a-tenant);
      * the tenant must be **inactive** first (deactivate before delete);
      * **triple confirmation** — ``confirm`` + ``confirmTenantId`` matching the
        path + ``confirmErasure`` (irreversibility gate).

    Erasure: the tenants domain erases the delegation-related data it owns directly
    (delegation postures + the tenant CONFIG row), then publishes the standardized
    ``TenantDeletionRequested`` erasure-contract event so every other domain
    (memberships/teams 5.8/6.1, owned resources 7.1, audit 8.5) erases its own
    ``TENANT#{tenant_id}#…`` partition. ``TenantDeleted`` is also emitted for
    existing consumers. Cross-domain erasure verification is the audit domain's job.
    """
    metrics.add_metric(name="DeleteTenant", unit=MetricUnit.Count, value=1)

    tenant = _get_tenant_or_404(tenant_id)

    if tenant.is_default:
        return error_response(
            409, "CANNOT_DELETE_DEFAULT_TENANT", "Cannot delete the default tenant"
        )

    if tenant.status != "inactive":
        return error_response(
            409, "TENANT_NOT_INACTIVE", "Tenant must be deactivated before deletion"
        )

    request = parse_request_body(app, DeleteTenantRequest)
    # Triple confirmation — all three must be satisfied.
    if not request.confirm or not request.confirmErasure:
        return error_response(
            400,
            "DELETE_CONFIRMATION_REQUIRED",
            "Cascade delete requires confirm: true and confirmErasure: true",
        )
    if request.confirmTenantId != tenant_id:
        return error_response(
            400,
            "DELETE_CONFIRMATION_MISMATCH",
            "confirmTenantId must exactly match the tenant being deleted",
        )

    ctx = get_current_context()
    requested_by = ctx.user_id or "platform"

    # Erase delegation-related data directly (delegation postures, then the CONFIG row).
    deleted_postures = repository.delete_all_delegations(tenant_id)
    deleted = repository.delete_tenant(tenant_id)
    if not deleted:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    # Publish the standardized cross-domain erasure contract + the legacy event.
    publish_event(TenantDeletionRequested(tenant_id=tenant_id, requested_by=requested_by))
    publish_event(TenantDeleted(tenant_id=tenant_id, deleted_by=requested_by))
    # This service has already erased its own data, so it acknowledges for Audit's verification.
    publish_event(TenantDataErased(tenant_id=tenant_id, postures_deleted=deleted_postures))
    logger.info(
        "Tenant cascade delete initiated",
        extra={"tenant_id": tenant_id, "deleted_postures": deleted_postures},
    )

    return json_response(
        {
            "tenantId": tenant_id,
            "status": "deleted",
            "message": f"Tenant '{tenant_id}' has been permanently deleted; "
            "cross-domain erasure dispatched.",
        }
    )


@app.post("/tenants/<tenant_id>/erasure/redrive")
@tracer.capture_method
def redrive_tenant_erasure(tenant_id: str):
    """Re-run the cascade erasure of a tenant that was deleted but never verified.

    ``DELETE /tenants/{id}`` removes the tenant row and publishes
    ``TenantDeletionRequested`` once. A domain whose worker failed, or whose queue was
    wired wrongly at the time, never acknowledges, and nothing publishes the request
    again. This route publishes it again. Every domain's erasure is idempotent (it deletes
    what is left and acknowledges again), so a repeat is safe, and the audit domain
    verifies as soon as the last missing acknowledgement arrives.

    Guards: platform authority (the edge maps this route to ``platform.tenants:delete``);
    the default tenant is refused; a tenant that still has its row is refused (delete it
    first, with the confirmations that route needs). The request is audited: the event
    carries ``requested_by`` and the audit domain records every bus event.
    """
    metrics.add_metric(name="RedriveTenantErasure", unit=MetricUnit.Count, value=1)

    if not tenant_id or "#" in tenant_id:
        raise BadRequestError("Invalid tenant id")
    if tenant_id == "default":
        return error_response(
            409, "CANNOT_DELETE_DEFAULT_TENANT", "The default tenant is never erased"
        )
    if repository.get_tenant(tenant_id):
        return error_response(
            409,
            "TENANT_NOT_DELETED",
            "The tenant still exists; delete it first. Only a deleted tenant's erasure is re-run.",
        )

    ctx = get_current_context()
    requested_by = ctx.user_id or "platform"
    if (
        publish_event(TenantDeletionRequested(tenant_id=tenant_id, requested_by=requested_by))
        is None
    ):
        return error_response(
            503, "ERASURE_REDRIVE_NOT_PUBLISHED", "The event bus did not accept the request"
        )
    logger.info(
        "Tenant erasure re-driven", extra={"tenant_id": tenant_id, "requested_by": requested_by}
    )
    return json_response({"tenantId": tenant_id, "status": "erasure-redriven"}, status_code=202)


@app.patch("/tenants/<tenant_id>/limits")
@tracer.capture_method
def update_tenant_limits(tenant_id: str):
    """Update tenant limits."""
    metrics.add_metric(name="UpdateTenantLimits", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, UpdateTenantLimitsRequest)

    updates = request.model_dump(exclude_unset=True, by_alias=True)
    if not updates:
        raise BadRequestError("At least one limit field must be provided")

    # Delegation gate: a tenant admin may change limits only when the
    # 'limits' capability is delegated; reserved/forced → 403 at the platform gate.
    try:
        enforce_capability_change(repository, get_current_context(), tenant_id, "limits")
    except DelegationDenied as denied:
        return error_response(403, "DELEGATION_DENIED", str(denied))

    updated = repository.update_tenant_limits(tenant_id, updates)
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantUpdated(tenant_id=tenant_id, updated_fields=list(updates.keys())))
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))


@app.patch("/tenants/<tenant_id>/settings")
@tracer.capture_method
def update_tenant_settings(tenant_id: str):
    """Update tenant settings."""
    metrics.add_metric(name="UpdateTenantSettings", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, UpdateTenantSettingsRequest)

    updates = request.model_dump(exclude_unset=True, by_alias=True)
    if not updates:
        raise BadRequestError("At least one tenant setting must be provided")

    # Delegation gate: setting changes are delegated by default, but the platform can reserve
    # them or force an individual setting — reserved/forced denies a tenant admin's change at
    # the platform gate (403). The capability keeps its stored name ``features``: renaming it
    # would orphan every stored delegation posture, and it has its own screen.
    try:
        enforce_capability_change(repository, get_current_context(), tenant_id, "features")
    except DelegationDenied as denied:
        return error_response(403, "DELEGATION_DENIED", str(denied))

    updated = repository.update_tenant_settings(tenant_id, updates)
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantUpdated(tenant_id=tenant_id, updated_fields=list(updates.keys())))
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))


@app.patch("/tenants/<tenant_id>/branding")
@tracer.capture_method
def update_tenant_branding(tenant_id: str):
    """Update tenant branding."""
    metrics.add_metric(name="UpdateTenantBranding", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, UpdateTenantBrandingRequest)

    updates = request.model_dump(exclude_unset=True, by_alias=True)
    if not updates:
        raise BadRequestError("At least one branding field must be provided")

    # Delegation gate: branding is delegated by default; reserved → 403.
    try:
        enforce_capability_change(repository, get_current_context(), tenant_id, "branding")
    except DelegationDenied as denied:
        return error_response(403, "DELEGATION_DENIED", str(denied))

    updated = repository.update_tenant_branding(tenant_id, updates)
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantUpdated(tenant_id=tenant_id, updated_fields=list(updates.keys())))
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))


@app.post("/tenants/<tenant_id>/deactivate")
@tracer.capture_method
def deactivate_tenant(tenant_id: str):
    """Deactivate a tenant."""
    metrics.add_metric(name="DeactivateTenant", unit=MetricUnit.Count, value=1)

    tenant = _get_tenant_or_404(tenant_id)

    # Default-tenant invariant: the default tenant can never be
    # deactivated (always-a-tenant). Checked first so it returns its own
    # error code.
    if tenant.is_default:
        return error_response(
            409, "CANNOT_DELETE_DEFAULT_TENANT", "Cannot deactivate the default tenant"
        )

    # State-machine gate: active → inactive must be a valid edge.
    # can_deactivate_tenant enforces "must be active + not default"; the
    # transition validator makes VALID_STATUS_TRANSITIONS load-bearing.
    if not can_deactivate_tenant(tenant) or not validate_tenant_status_transition(
        tenant.status, TenantStatus.INACTIVE
    ):
        return error_response(
            409,
            "INVALID_TENANT_STATE_TRANSITION",
            f"Cannot deactivate a tenant in status '{tenant.status}'",
        )

    updated = repository.set_tenant_status(tenant_id, "inactive")
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantDeactivated(tenant_id=tenant_id))
    logger.info("Tenant deactivated", extra={"tenant_id": tenant_id})
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))


@app.post("/tenants/<tenant_id>/suspend")
@tracer.capture_method
def suspend_tenant(tenant_id: str):
    """Suspend a tenant.

    A distinct, explicit admin action that transitions active → suspended. Like
    deactivation it revokes members' access on their next token refresh
    (``pre_token_gen`` treats ``suspended`` as revoking), but it is a separate,
    more-severe state and is reversible via reactivate. The default tenant can
    never be suspended.
    """
    metrics.add_metric(name="SuspendTenant", unit=MetricUnit.Count, value=1)

    tenant = _get_tenant_or_404(tenant_id)

    if tenant.is_default:
        return error_response(
            409, "CANNOT_DELETE_DEFAULT_TENANT", "Cannot suspend the default tenant"
        )

    # State-machine gate: active → suspended must be a valid edge.
    if not can_suspend_tenant(tenant) or not validate_tenant_status_transition(
        tenant.status, TenantStatus.SUSPENDED
    ):
        return error_response(
            409,
            "INVALID_TENANT_STATE_TRANSITION",
            f"Cannot suspend a tenant in status '{tenant.status}'",
        )

    updated = repository.set_tenant_status(tenant_id, "suspended")
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantSuspended(tenant_id=tenant_id))
    logger.info("Tenant suspended", extra={"tenant_id": tenant_id})
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))


@app.post("/tenants/<tenant_id>/reactivate")
@tracer.capture_method
def reactivate_tenant(tenant_id: str):
    """Reactivate a tenant (from inactive OR suspended → active)."""
    metrics.add_metric(name="ReactivateTenant", unit=MetricUnit.Count, value=1)

    tenant = _get_tenant_or_404(tenant_id)

    if tenant.is_default:
        return error_response(
            409, "CANNOT_DELETE_DEFAULT_TENANT", "Cannot modify the default tenant"
        )

    # State-machine gate: only an inactive or suspended tenant has a
    # valid → active edge. can_reactivate_tenant enforces that; the transition
    # validator makes VALID_STATUS_TRANSITIONS load-bearing and rejects e.g.
    # deleted → active before any write.
    if not can_reactivate_tenant(tenant) or not validate_tenant_status_transition(
        tenant.status, TenantStatus.ACTIVE
    ):
        return error_response(
            409,
            "INVALID_TENANT_STATE_TRANSITION",
            f"Cannot reactivate a tenant in status '{tenant.status}'",
        )

    updated = repository.set_tenant_status(tenant_id, "active")
    if not updated:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    publish_event(TenantReactivated(tenant_id=tenant_id))
    logger.info("Tenant reactivated", extra={"tenant_id": tenant_id})
    return json_response(TenantResponse.from_domain(updated).model_dump(mode="json", by_alias=True))
