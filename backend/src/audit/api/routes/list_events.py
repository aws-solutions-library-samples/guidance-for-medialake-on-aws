"""GET /activity — list activity events with optional filters.

Module-level imports MUST remain side-effect-free: no AWS SDK client is
constructed at import time (correctness property P3). Event publishing goes
through ``shared_utilities.events.publish_event``, which creates its client
lazily on first use.
"""

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]
import scope as scope_module
import search_gateway
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.exceptions import FgacDenialError
from scope import fgac_denied_response

from models import ActivityQueryRequest
from shared_utilities import json_response, paginated_response
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)

_TRUTHY = ("1", "true", "yes")


def build_query(params: dict) -> ActivityQueryRequest:
    """One query object for the list and facet routes (identical filters/scope)."""
    scope_tenant, platform_scope = scope_module.resolve_scope(params)
    include_auth = str(
        params.get("include_auth_decisions") or params.get("includeAuthDecisions") or ""
    ).lower()
    return ActivityQueryRequest(
        tenant_id=scope_tenant,
        platform_scope=platform_scope,
        detail_type=params.get("detail_type")
        or params.get("eventType")
        or params.get("detailType"),
        source=params.get("source"),
        actor_id=params.get("actor_id") or params.get("actorId"),
        actor_type=params.get("actor_type") or params.get("actorType"),
        action_type=params.get("action_type") or params.get("actionType"),
        resource_type=params.get("resource_type") or params.get("resourceType"),
        resource_id=params.get("resource_id") or params.get("resourceId"),
        severity=params.get("severity"),
        q=params.get("q"),
        include_auth_decisions=include_auth in _TRUTHY,
        created_after=params.get("created_after") or params.get("createdAfter"),
        created_before=params.get("created_before") or params.get("createdBefore"),
        cursor=params.get("cursor"),
        page_size=parse_page_size(params, "page_size", "pageSize", default=20, maximum=100),
    )


@app.get("/activity")
@tracer.capture_method
def list_events():
    """List activity events with optional filters (FGAC-scoped)."""
    params = app.current_event.query_string_parameters or {}
    query = build_query(params)
    try:
        result = search_gateway.search_activity_events(query)
    except ValueError as e:
        raise BadRequestError(str(e)) from e
    except FgacDenialError:
        return fgac_denied_response(query.tenant_id, "search")
    return paginated_response(
        result["items"],
        next_cursor=result.get("next_cursor"),
    )


@app.get("/activity/facets")
@tracer.capture_method
def facet_events():
    """Facet buckets for the filter dropdowns, under the same scope and filters."""
    params = app.current_event.query_string_parameters or {}
    query = build_query(params)
    try:
        facets = search_gateway.facet_activity_events(query)
    except FgacDenialError:
        return fgac_denied_response(query.tenant_id, "facet")
    return json_response({"facets": facets})
