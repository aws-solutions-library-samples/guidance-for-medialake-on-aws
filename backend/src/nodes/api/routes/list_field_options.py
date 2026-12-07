"""GET /nodes/field-options — resolve dynamic field option sources.

Backs node field descriptors that declare
``options_source: "api:/nodes/field-options?source=<x>"``. Every source is
resolved via a service-to-service (SigV4) call to the OWNING service, so a
pipeline editor holding only ``nodes:read`` never needs that resource's own
permissions — the property that lets ``sfn_targets`` offer a picker while
registering a target stays admin-gated.

``/nodes/field-options`` is a static route, so Powertools resolves it before
the dynamic ``/nodes/<node_id>`` route (static routes are matched first).
"""

from app import app, tracer
from connectors_client import list_connector_options
from directory_client import list_queue_options, list_team_options, list_user_options
from sfn_targets_client import list_sfn_target_options

from shared_utilities import error_response, get_current_context, paginated_response

# source name -> resolver taking (tenant_id) -> [{id, name}]
_SOURCES = {
    "connectors": list_connector_options,
    "queues": list_queue_options,
    "sfn_targets": list_sfn_target_options,
    "teams": list_team_options,
    "users": list_user_options,
}


@app.get("/nodes/field-options")
@tracer.capture_method
def list_field_options():
    """Return ``[{id, name}]`` options for a supported field options source."""
    source = (app.current_event.get_query_string_value("source") or "").strip()

    resolver = _SOURCES.get(source)
    if resolver is not None:
        ctx = get_current_context()
        options = resolver(ctx.tenant_id)
        return paginated_response(items=options, page_size=len(options), convert_case=False)

    return error_response(
        status_code=400,
        code="NODE_006_INVALID_OPTIONS_SOURCE",
        message=f"Unsupported field options source: '{source}'",
    )
