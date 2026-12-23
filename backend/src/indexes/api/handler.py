"""Index Service API Lambda handler."""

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
    domain="indexes",
    checks=(dynamo_table_check("config-table", table_env="CONFIG_TABLE_NAME"),),
)


# Import route files to register routes with the app.
#
# ORDER IS SIGNIFICANT — and deliberately NOT alphabetical, hence the `I001`
# suppression. Powertools keeps a static and a dynamic route table and consults the
# static one first, so a literal path beats a path-parameter path regardless of
# import order. That only holds while the literal path has NO path parameter of its
# own; the moment it gains one it moves to the dynamic table and import order
# decides. `vector_routes` is imported before the modules that declare
# `/indexes/vector-routes/<...>` so the ordering is right in either regime.
#
# `test_vector_resolve_does_not_collide_with_the_route_id_route` pins the current
# regime for the vector plane.
from routes import (  # noqa: E402, F401, I001
    activate_search_index,
    create_search_index,
    deactivate_search_index,
    delete_search_index,
    get_content_index_paths,
    get_search_index,
    list_search_indexes,
    update_search_index,
    vector_routes,
    vector_data,
    vector_indexes,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Lambda entry point for Index Service API."""
    return app.resolve(event, context)
