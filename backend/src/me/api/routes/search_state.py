"""Per-user search state — history and saved searches.

Two self-service surfaces, all scoped to the caller's own partition:

* ``/me/search/history`` — what they actually ran. Newest-first from the sort key
  (the favorites pattern), and TTL'd server-side so query text is not kept
  forever.
* ``/me/saved-searches`` — named, re-runnable searches: create, list, delete.
  Personal only in V1.

Every route derives the user from ``get_current_context()`` and never accepts a
user id from the request, so one caller cannot read or mutate another's search
state even by guessing an id.

"""

import os

from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit
from handler import app, tracer
from repository import MeRepository

from models import (
    CreateSavedSearchRequest,
    RecordSearchHistoryRequest,
)
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.request_context import require_tenant_id

_TABLE_NAME = os.environ.get("ME_TABLE_NAME", "")

_repository = MeRepository(_TABLE_NAME)


# ---------------------------------------------------------------------------
# Preferences
# ---------------------------------------------------------------------------


@app.get("/me/search/history")
@tracer.capture_method
def get_search_history(
    page_size: int = Query(
        default=25, ge=1, le=100, alias="pageSize", description="Items per page"
    ),
    cursor: str | None = Query(default=None, description="Pagination cursor"),
):
    """The caller's search history, newest first."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="GetSearchHistory", unit=MetricUnit.Count, value=1)
    entries, next_cursor = _repository.get_search_history(
        require_tenant_id(ctx), ctx.user_id, limit=page_size, cursor=cursor
    )
    return paginated_response(
        items=entries,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )


@app.post("/me/search/history")
@tracer.capture_method
def record_search_history():
    """Record an executed search."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="RecordSearchHistory", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, RecordSearchHistoryRequest)
    entry = _repository.record_search_history(
        require_tenant_id(ctx),
        ctx.user_id,
        query=request.query,
        profile_id=request.profileId,
        result_count=request.resultCount,
        filters=request.filters,
    )
    return json_response(entry, status_code=201)


@app.delete("/me/search/history")
@tracer.capture_method
def clear_search_history():
    """Clear the caller's entire search history."""
    ctx = get_current_context()
    from handler import logger, metrics

    metrics.add_metric(name="ClearSearchHistory", unit=MetricUnit.Count, value=1)
    removed = _repository.clear_search_history(require_tenant_id(ctx), ctx.user_id)
    logger.info("Cleared search history", extra={"user_id": ctx.user_id, "removed": removed})
    return no_content_response()


@app.delete("/me/search/history/<history_id>")
@tracer.capture_method
def delete_search_history_entry(history_id: str):
    """Delete one history entry."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="DeleteSearchHistoryEntry", unit=MetricUnit.Count, value=1)
    deleted = _repository.delete_search_history_entry(
        require_tenant_id(ctx), ctx.user_id, history_id
    )
    if not deleted:
        return error_response(404, "NOT_FOUND", "That search history entry does not exist.")
    return no_content_response()


# ---------------------------------------------------------------------------
# Saved searches
# ---------------------------------------------------------------------------


@app.get("/me/saved-searches")
@tracer.capture_method
def list_saved_searches(
    page_size: int = Query(
        default=50, ge=1, le=100, alias="pageSize", description="Items per page"
    ),
    cursor: str | None = Query(default=None, description="Pagination cursor"),
):
    """The caller's saved searches."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="ListSavedSearches", unit=MetricUnit.Count, value=1)
    searches, next_cursor = _repository.list_saved_searches(
        require_tenant_id(ctx), ctx.user_id, limit=page_size, cursor=cursor
    )
    return paginated_response(
        items=searches,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )


@app.post("/me/saved-searches")
@tracer.capture_method
def create_saved_search():
    """Create a saved search."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="CreateSavedSearch", unit=MetricUnit.Count, value=1)
    request = parse_request_body(app, CreateSavedSearchRequest)
    saved = _repository.create_saved_search(
        require_tenant_id(ctx),
        ctx.user_id,
        name=request.name,
        query=request.query,
        profile_id=request.profileId,
        filters=request.filters,
    )
    return json_response(saved, status_code=201)


@app.delete("/me/saved-searches/<saved_search_id>")
@tracer.capture_method
def delete_saved_search(saved_search_id: str):
    """Delete a saved search."""
    ctx = get_current_context()
    from handler import metrics

    metrics.add_metric(name="DeleteSavedSearch", unit=MetricUnit.Count, value=1)
    if not _repository.delete_saved_search(require_tenant_id(ctx), ctx.user_id, saved_search_id):
        return error_response(404, "NOT_FOUND", "That saved search does not exist.")
    return no_content_response()
