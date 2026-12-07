"""GET /audit — List audit events with optional filters.

Module-level imports MUST remain side-effect-free: no AWS SDK client is
constructed at import time (correctness property P3). Event publishing goes
through ``shared_utilities.events.publish_event``, which creates its client
lazily on first use.
"""

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]
import search_gateway
from aws_lambda_powertools import Logger
from domain.events import FgacDenial
from domain.exceptions import FgacDenialError

from models import AuditQueryRequest
from shared_utilities import error_response, get_current_context, paginated_response
from shared_utilities.events import publish_event
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)


@app.get("/audit")
@tracer.capture_method
def list_events():
    """List audit events with optional filters (FGAC-scoped)."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id

    params = app.current_event.query_string_parameters or {}

    # FGAC scope (AC #1): a platform admin (platform.audit authority) may query
    # cross-tenant ("platform scope"), optionally narrowed to one requested
    # tenant. A tenant admin is HARD-scoped to their own context tenant — a
    # client-supplied tenant param is ignored so they can never see another
    # tenant's records.
    is_platform = ctx.has_permission("platform.audit:list") or ctx.has_permission(
        "platform.audit:read"
    )
    requested_tenant = params.get("tenant_id") or params.get("tenantId")
    platform_flag = str(params.get("platform_scope") or params.get("platformScope") or "").lower()
    wants_platform = is_platform and (
        platform_flag in ("1", "true", "yes") or bool(requested_tenant)
    )

    if wants_platform:
        scope_tenant = requested_tenant or None  # None → cross-tenant
        platform_scope = scope_tenant is None
    else:
        scope_tenant = tenant_id  # tenant admin: locked to own tenant
        platform_scope = False

    query = AuditQueryRequest(
        tenant_id=scope_tenant,
        platform_scope=platform_scope,
        event_type=params.get("event_type") or params.get("eventType"),
        actor=params.get("actor") or params.get("performed_by") or params.get("performedBy"),
        severity=params.get("severity"),
        created_after=params.get("created_after") or params.get("createdAfter"),
        created_before=params.get("created_before") or params.get("createdBefore"),
        cursor=params.get("cursor"),
        page_size=parse_page_size(params, "page_size", "pageSize", default=20, maximum=100),
    )

    try:
        result = search_gateway.search_audit_events(query)
    except FgacDenialError:
        denial = FgacDenial(
            tenant_id=scope_tenant or tenant_id or "platform",
            domain="audit",
            action="search",
            resource_scope="audit-events",
        )
        # Shared publisher: envelope + rejected-entry check.
        publish_event(denial)
        return error_response(
            status_code=403,
            code="FORBIDDEN",
            message="You are not authorized to perform this operation.",
        )

    return paginated_response(
        result["items"],
        next_cursor=result.get("next_cursor"),
    )
