"""Agents Service API Lambda entry point.

Single Lambda per root resource (``/agents/*``) using APIGatewayRestResolver and
the shared ``api_middleware``. Routes are registered under ``routes/``.

"""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import api_middleware, register_exception_handlers

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)

from aws_lambda_powertools.event_handler import content_types  # noqa: E402
from aws_lambda_powertools.event_handler.api_gateway import Response  # noqa: E402
from domain.errors import FabricError  # noqa: E402


@app.exception_handler(FabricError)
def _handle_fabric_error(exc: FabricError) -> Response:
    """Map every agents-domain refusal to the API's ``Error`` envelope (one handler).

    ``FabricError`` carries ``code``, ``http_status``, ``details`` and
    ``retryable`` (domain/errors.py); this renders the single ``Error`` shape
    — ``{error: {code, message, details?}, meta}`` — and sets ``Retry-After`` on a
    retryable error so callers (the adapter) retry with the same key. The
    message is already safe for display: it never carries a token, ARN
    or stack trace.
    """
    import json as _json

    code = exc.code.value if hasattr(exc.code, "value") else str(exc.code)
    error: dict[str, Any] = {"code": code, "message": str(exc) or code}
    if getattr(exc, "details", None):
        error["details"] = exc.details
    headers: dict[str, str] = {}
    if getattr(exc, "retryable", False) and exc.http_status in (429, 503):
        headers["Retry-After"] = "1"
    return Response(
        status_code=exc.http_status,
        content_type=content_types.APPLICATION_JSON,
        body=_json.dumps({"error": error, "meta": {"requestId": "", "timestamp": ""}}),
        headers=headers or None,
    )


from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="agents",
    checks=(dynamo_table_check("agents-table", table_env="AGENTS_TABLE_NAME"),),
)


# Route registration — one module per route group (phase 1). The legacy
# invoke/task-prepare/task-completion/invocation seams were removed; their routes are replaced by the run contract
# (runs, service_routes) and the message/version routes below.
# Invocation reads register first: "/agents/invocations/recent" must win over
# every "/agents/<agent_id>/..." route (the resolver takes the first match).
from routes import invocations  # noqa: E402, F401, I001
from routes import (  # noqa: E402, F401
    chat_capabilities,
    cost,
    delegations,
    deployments,
    interrupts_actions,
    mcp_servers,
    oauth,
    policy,
    registry,
    runs,
    service_routes,
    sessions,
    skills,
    update_availability,
)


@api_middleware(logger, tracer, metrics, log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Resolve the incoming API Gateway event."""
    # RunId, traceId and tenantId on every line of this request.
    from infra.log_keys import bind, run_id_from, trace_id_from

    from shared_utilities import get_current_context

    headers = event.get("headers") or {}
    bind(
        logger,
        runId=run_id_from(str(event.get("path") or ""), headers),
        traceId=trace_id_from(headers),
        tenantId=getattr(get_current_context(), "tenant_id", "") or None,
    )
    return app.resolve(event, context)
