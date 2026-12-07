"""GET /permissions — List permission sets with pagination."""

from aws_lambda_powertools import Tracer
from handler import app
from infra.repositories import PermissionsRepository
from serializers import serialize_permission_set

from shared_utilities import get_current_context, paginated_response
from shared_utilities.pagination import parse_page_size

tracer = Tracer()


@app.get("/permissions")
@tracer.capture_method
def list_permission_sets():
    """List permission sets with cursor-based pagination.

    Query params:
        cursor: opaque pagination cursor
        pageSize: items per page (default 20)
        includeArchived: include archived sets (default false)
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    cursor = params.get("cursor")
    page_size = parse_page_size(params, "pageSize", default=20, maximum=100)
    include_archived = params.get("includeArchived", "false").lower() == "true"

    repo = PermissionsRepository()
    items, next_cursor = repo.list_permission_sets(
        tenant_id=ctx.tenant_id,
        include_archived=include_archived,
        cursor=cursor,
        page_size=page_size,
    )

    serialized = [serialize_permission_set(ps) for ps in items]

    return paginated_response(
        items=serialized,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )
