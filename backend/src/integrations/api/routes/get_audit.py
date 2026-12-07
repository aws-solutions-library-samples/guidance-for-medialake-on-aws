"""GET /integrations/<integration_id>/audit — Integration-specific audit logs.
GET /integrations/audit — Tenant-wide audit logs.

"""

from aws_lambda_powertools import Logger
from handler import app, integration_service, tracer

from shared_utilities import get_current_context, paginated_response
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)


@app.get("/integrations/<integration_id>/audit")
@tracer.capture_method
def get_integration_audit(integration_id: str):
    """Query audit logs for a specific integration."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    limit = parse_page_size(params, "limit", default=50, maximum=100)
    cursor = params.get("cursor")

    items, next_cursor = integration_service.repository.list_audit_records(
        tenant_id=ctx.tenant_id,
        integration_id=integration_id,
        limit=limit,
        cursor=cursor,
    )

    return paginated_response(
        items=items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=limit,
    )


@app.get("/integrations/audit")
@tracer.capture_method
def get_tenant_audit():
    """Query all audit logs for the tenant."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    limit = parse_page_size(params, "limit", default=50, maximum=100)
    cursor = params.get("cursor")

    items, next_cursor = integration_service.repository.list_audit_records(
        tenant_id=ctx.tenant_id,
        integration_id=None,
        limit=limit,
        cursor=cursor,
    )

    return paginated_response(
        items=items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=limit,
    )
