"""Audit API Lambda handler."""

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

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    opensearch_index_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="audit",
    # The API mounts on /activity (the user-facing name); "audit" stays the
    # internal domain id, so the path is overridden rather than derived.
    path="/activity/health",
    checks=(
        dynamo_table_check("audit-table", table_env="AUDIT_TABLE_NAME"),
        # The index check, not the cluster check: this role holds index-level FGAC
        # permissions and no ``cluster:monitor/health``, so the cluster probe answered
        # 403 and reported audit as failing against a healthy cluster. The default
        # mirrors ``search_gateway.ACTIVITY_EVENTS_READ_ALIAS`` so the probe reads the
        # same alias the query path does.
        opensearch_index_check(
            index_env="ACTIVITY_EVENTS_READ_ALIAS", default_index="activity-events-read"
        ),
    ),
)


# Import route files to register routes with the app. The static paths
# (/activity/facets, /activity/export) are safe beside get_event's dynamic
# /activity/<event_id>: Powertools resolves static routes before dynamic ones,
# regardless of registration order.
from routes import (  # noqa: E402, F401
    export,
    get_event,
    list_events,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Audit API."""
    return app.resolve(event, context)
