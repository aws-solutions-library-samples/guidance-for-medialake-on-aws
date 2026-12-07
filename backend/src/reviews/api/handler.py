"""Reviews Service API Lambda entry point.

Single Lambda per root resource (``/reviews/*``) using ``APIGatewayRestResolver``
and the shared ``api_middleware``. Route modules register their handlers on the
shared ``app`` at import time (audit/assets precedent).
"""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import api_middleware, register_exception_handlers

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=False)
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
    domain="reviews",
    checks=(
        dynamo_table_check("reviews-table", table_env="REVIEWS_TABLE_NAME"),
        # The index check, not the cluster check: this role holds index-level FGAC
        # permissions and no ``cluster:monitor/health``, so the cluster probe answered
        # 403 and reported reviews as failing against a healthy cluster.
        opensearch_index_check(index_env="REVIEWS_INDEX"),
    ),
)

# Import route modules to register their routes on ``app`` (order-independent).
from routes import (  # noqa: E402, F401
    annotations,
    comments,
    decisions,
    directory,
    filters,
    identity,
    queues,
    reviews,
    types,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Resolve the incoming API Gateway event."""
    return app.resolve(event, context)
