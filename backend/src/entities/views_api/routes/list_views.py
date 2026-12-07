"""GET /entity-views — list the tenant's View Definition rows (management list).

One tenant-partition Query (``SK begins_with VIEW#``), cursor-paginated via
the shared helpers. Only the DRAFT and ACTIVE row kinds surface — VERSION,
FLAGS, and WIZARD rows are internal shapes, excluded server-side by the
repository's ``row_kind`` filter (pages no longer thin client-side).
Bodies are omitted (summaries); ``GET /entity-views/{entityTypeId}`` carries
the full definition.
"""

import rbac
from handler import app, tracer
from infra.views_repository import ViewsRepository

from models import ViewSummaryResponse
from shared_utilities import paginated_response, validate_pagination_params
from shared_utilities.dynamo_utils import strip_dynamo_keys

_repository = ViewsRepository()

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100


@app.get("/entity-views")
@tracer.capture_method
def list_views():
    """List the caller's tenant view rows, camelCase, cursor-paginated."""
    ctx = rbac.require_any_permission(*rbac.READ_PERMISSIONS)
    params = app.current_event.query_string_parameters or {}

    try:
        requested = int(params.get("pageSize", _DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        requested = _DEFAULT_PAGE_SIZE
    page_size, cursor = validate_pagination_params(
        limit=requested,
        cursor=params.get("cursor"),
        max_limit=_MAX_PAGE_SIZE,
        default_limit=_DEFAULT_PAGE_SIZE,
    )

    items, next_cursor = _repository.list_views_for_tenant(
        ctx.tenant_id, limit=page_size, cursor=cursor
    )
    mapped = [
        ViewSummaryResponse.from_row(strip_dynamo_keys(item)).model_dump(
            by_alias=True, exclude_none=True
        )
        for item in items
    ]
    return paginated_response(
        mapped, next_cursor=next_cursor, page_size=page_size, convert_case=False
    )
