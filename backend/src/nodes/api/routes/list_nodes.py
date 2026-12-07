"""GET /nodes — List nodes with pagination and filtering.

Module-level imports MUST remain side-effect-free. All AWS SDK
constructors live inside the _get_gateway() factory so Lambda cold
starts complete before any first-use network call is made. This
matches the pattern in backend/src/pipelines/api/routes/*.py and
satisfies correctness property P3.
"""

from app import app, tracer
from domain.models import NodeCategory
from infra.search_gateway import NodeSearchGateway

from models import NodeSummaryResponse
from shared_utilities import error_response, paginated_response
from shared_utilities.pagination import parse_page_size

_gateway: NodeSearchGateway | None = None


def _get_gateway() -> NodeSearchGateway:
    """Return the per-container NodeSearchGateway singleton.

    Precondition: the Lambda execution environment has the required
        IAM permissions (opensearch access) and the
        OPENSEARCH_ENDPOINT env var is set.
    Postcondition: returns a non-None NodeSearchGateway. On the first
        call, the gateway is constructed and cached; subsequent calls
        return the cached reference.
    """
    global _gateway
    if _gateway is None:
        _gateway = NodeSearchGateway()
    return _gateway


@app.get("/nodes")
@tracer.capture_method
def list_nodes():
    """List node definitions with optional category, search, and deprecated filters."""
    params = app.current_event.query_string_parameters or {}

    category = params.get("category")
    search = params.get("search")
    # Palette hiding: deprecated nodes are excluded by default.
    # ``include_deprecated`` is the canonical opt-in for admin surfaces;
    # ``deprecated`` is kept as a legacy alias.
    include_deprecated_raw = params.get("include_deprecated", params.get("deprecated", "false"))
    deprecated = str(include_deprecated_raw).lower() == "true"
    # `pageSize` / `cursor` are the API-wide names (the executions, users, teams,
    # agents, API-key and DLQ lists read them, and the shared
    # `useCursorInfiniteList` sends them). `page_size` / `next_cursor` are kept
    # as aliases for callers that learned the old spelling: a client paging with
    # `cursor=` used to get page one back on every request, forever.
    page_size = parse_page_size(params, "pageSize", "page_size", default=50, maximum=100)
    next_cursor = params.get("cursor") or params.get("next_cursor")

    # Validate category against NodeCategory enum if provided
    if category:
        valid_categories = {c.value for c in NodeCategory}
        if category not in valid_categories:
            return error_response(
                status_code=400,
                code="NODE_005_INVALID_CATEGORY",
                message=f"Invalid category '{category}'. Must be one of: {', '.join(sorted(valid_categories))}",
            )

    gateway = _get_gateway()
    nodes, cursor = gateway.search_nodes(
        category=category,
        search=search,
        deprecated=deprecated,
        page_size=page_size,
        next_cursor=next_cursor,
    )

    serialized = [
        NodeSummaryResponse.from_domain(n).model_dump(mode="json", by_alias=True) for n in nodes
    ]

    return paginated_response(
        items=serialized,
        next_cursor=cursor,
        has_more=cursor is not None,
        page_size=page_size,
        # Keys are locales and manifest text paths: kept verbatim.
        preserve_keys=frozenset({"summaryTranslations"}),
    )
