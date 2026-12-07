"""GET /integrations — List integrations with pagination."""

from aws_lambda_powertools import Logger
from handler import app, integration_service, tracer

from shared_utilities import get_current_context, paginated_response
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)


@app.get("/integrations")
@tracer.capture_method
def list_integrations():
    """List integrations with optional type filter and pagination."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    type_filter = params.get("type")
    status_filter = params.get("status")
    limit = parse_page_size(params, "limit", default=20, maximum=100)
    cursor = params.get("cursor")

    items, next_cursor = integration_service.repository.list_by_tenant(
        tenant_id=ctx.tenant_id,
        type_filter=type_filter,
        limit=limit,
        cursor=cursor,
    )

    # Filter out soft-deleted integrations, and apply the optional status filter.
    #
    # Both are applied AFTER the query because GSI1SK is keyed on type+name, not
    # status. That means a page can come back short (or empty) while later pages
    # still hold matches — the caller must follow `cursor` rather than treating an
    # empty page as "no results". Deleted records were already filtered this way;
    # status simply joins them instead of being silently ignored, which is what
    # happened before: the API accepted `status=` and did nothing with it.
    items = [item for item in items if item.get("status") != "deleted"]
    if status_filter:
        items = [item for item in items if item.get("status") == status_filter]

    # Ensure 'id' field for frontend compatibility
    for item in items:
        if "id" not in item:
            item["id"] = item.get("integration_id", "")

    return paginated_response(
        items=items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=limit,
    )
