"""GET /indexes/search-indexes — List search indexes with pagination.

The first page also carries the caller's per-tenant content indexes (at most one per
family), read from the reconciler's ``CONTENTINDEX`` rows. They are not registry records,
so they never sit on a later page and the registry cursor is unaffected.
"""

import os

from aws_lambda_powertools import Logger
from handler import app, tracer
from infra.content_index_listing import list_content_indexes
from infra.repositories import SearchIndexRepository

from models import SearchIndexSummary
from shared_utilities import get_current_context, paginated_response
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)
_TABLE = os.environ.get("CONFIG_TABLE_NAME", "")
_repository = SearchIndexRepository(_TABLE)


@app.get("/indexes/search-indexes")
@tracer.capture_method
def list_search_indexes():
    """List search indexes with optional filters and cursor pagination."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    index_type = params.get("indexType")
    status = params.get("status")
    storage_backend = params.get("storageBackend")
    limit = parse_page_size(params, "limit", default=50, maximum=100)
    cursor = params.get("cursor")

    items, next_cursor = _repository.list_indexes(
        tenant_id=ctx.tenant_id,
        index_type=index_type,
        status=status,
        storage_backend=storage_backend,
        limit=limit,
        cursor=cursor,
    )

    if cursor is None:
        content = [
            index
            for index in list_content_indexes(_TABLE, ctx.tenant_id)
            if (index_type is None or index.index_type == index_type)
            and (status is None or index.status == status)
            and (storage_backend is None or index.storage_backend == storage_backend)
        ]
        items = [*content, *items]

    serialized_items = [
        SearchIndexSummary.from_domain(item).model_dump(mode="json", by_alias=True)
        for item in items
    ]

    return paginated_response(
        items=serialized_items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=limit,
    )
