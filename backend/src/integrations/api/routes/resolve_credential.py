"""POST /integrations/<integration_id>/resolve — Resolve a credential reference to its Secrets Manager ARN.

Standard, capability-gated route (``integrations.credentials:resolve``) that
replaces the former ``/integrations/internal/*`` surface. Service-to-service
callers authenticate with IAM SigV4 (resolved to a SERVICE principal by the
custom authorizer) and name the owning tenant via the signed ``X-Tenant-ID``
header; a human/JWT caller resolves against their own ``ctx.tenant_id``.

Returns the secret ARN, status, and auth method — never the secret value.
Reuses ``IntegrationService.get_credentials`` so the server-side active-status
rejection, credential cache, and access audit all still apply.
"""

from aws_lambda_powertools import Logger
from domain.services import IntegrationNotActiveError, IntegrationNotFoundError
from handler import app, integration_service, tracer
from pydantic import Field

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.models import BaseRequest

logger = Logger(child=True)


class ResolveByNameRequest(BaseRequest):
    """Request body for POST /integrations/resolve."""

    integration_name: str = Field(min_length=1, max_length=100)


def _consumer() -> str:
    """Name the caller for the credential-access audit record."""
    ctx = get_current_context()
    if ctx.is_service:
        return f"service:{ctx.principal_id or 'unknown'}"
    return ctx.user_id or "unknown"


def _resolve_tenant_id() -> str:
    """Resolve the owning tenant — always from the authorizer's context.

    Users carry ``ctx.tenant_id`` (JWT claim). A service principal's tenant is
    resolved by the authorizer too (signed service identity): a
    tenant-scoped role's own tenant from its tags, or the tenant a platform service
    named in its signed ``X-Tenant-ID`` — checked there, against the verified role.
    The raw header is never read here: that would let a request choose a tenant
    the authorizer did not admit.
    """
    return (get_current_context().tenant_id or "").strip()


@app.post("/integrations/<integration_id>/resolve")
@tracer.capture_method
def resolve_credential(integration_id: str):
    """Resolve an integration id → secret ARN for a consumer service."""
    tenant_id = _resolve_tenant_id()
    if not tenant_id:
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="Tenant context is required (X-Tenant-ID for service callers)",
        )

    try:
        result = integration_service.get_credentials(
            tenant_id=tenant_id,
            integration_id=integration_id,
            consumer=_consumer(),
        )
    except IntegrationNotFoundError:
        return error_response(
            status_code=404,
            code="INTEGRATION_NOT_FOUND",
            message=f"Integration not found: {integration_id}",
        )
    except IntegrationNotActiveError:
        return error_response(
            status_code=400,
            code="INTEGRATION_NOT_ACTIVE",
            message="Integration is not in active status",
        )

    return json_response(data=result.model_dump(mode="json"))


@app.post("/integrations/resolve")
@tracer.capture_method
def resolve_credential_by_name():
    """Resolve an integration *name* → secret ARN.

    The name-keyed counterpart of the id route above (replaces the former
    ``POST /integrations/internal/resolve``). Registered as a distinct
    two-segment path, so it never collides with ``/integrations/{id}/resolve``.
    """
    tenant_id = _resolve_tenant_id()
    if not tenant_id:
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="Tenant context is required (X-Tenant-ID for service callers)",
        )

    body = parse_request_body(app, ResolveByNameRequest)

    try:
        result = integration_service.resolve_by_name(
            tenant_id=tenant_id,
            integration_name=body.integration_name,
            consumer=_consumer(),
        )
    except IntegrationNotFoundError:
        return error_response(
            status_code=404,
            code="INTEGRATION_NOT_FOUND",
            message=f"Integration not found: {body.integration_name}",
        )
    except IntegrationNotActiveError:
        return error_response(
            status_code=400,
            code="INTEGRATION_NOT_ACTIVE",
            message="Integration is not in active status",
        )

    return json_response(data=result.model_dump(mode="json"))
