"""Prompt Service API Lambda handler.

Single Lambda per root resource (``/prompts/*``) using ``APIGatewayRestResolver``
and the shared ``api_middleware``. Routes register via import side-effects.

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
    domain="prompts",
    checks=(dynamo_table_check("prompts-table", table_env="PROMPTS_TABLE_NAME"),),
)


# Import route files to register routes with the app.
from routes import (  # noqa: E402, F401
    bindings,
    compile,
    draft,
    labels,
    prompts,
    transfer,
    update_availability,
    usage,
    versions,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Prompt Service API."""
    return app.resolve(event, context)
