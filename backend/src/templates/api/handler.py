"""Templates Service API Lambda entry point.

Single Lambda per root resource (``/v1/templates/*``) using
``APIGatewayRestResolver`` and the shared ``api_middleware``. ``app``/``tracer``
are defined here and imported by the route modules; the route modules are
imported at the bottom (after ``app`` exists) so their handlers register on cold
start. The API Gateway stage (``/v1``) is stripped before the resolver, so routes
are declared under ``/templates/*``.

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

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="templates",
    checks=(dynamo_table_check("templates-table", table_env="TEMPLATES_TABLE_NAME"),),
)


# Route registration — imported AFTER ``app``/``tracer`` are defined so each
# route module's ``from handler import app, tracer`` resolves during import and
# its handlers attach to this ``app`` instance. ``publish``/``catalog``/
# ``availability`` (more specific static paths) are imported before ``authoring``
# (dynamic ``/templates/<template_id>`` paths) for defensive match ordering.
from routes import (  # noqa: E402,F401
    authoring,
    availability,
    catalog,
    hydration,
    imports,
    installations,
    lineage,
    publish,
    update_availability,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Resolve the incoming API Gateway event for ``/v1/templates/*``."""
    return app.resolve(event, context)
