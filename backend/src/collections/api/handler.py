"""Collections API Lambda handler.

Owns ``/collections`` and ``/collection-types`` on the shared REST API behind the
single custom authorizer (JWT / IAM / API key).

Registers the health route, the CRUD and hierarchy routes (``routes/crud.py``), the item routes
and the grants routes (``routes/grants.py``), the rule routes (``routes/rules.py``) and the type routes
(``routes/collection_types.py``). The rest is added by later tickets.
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

# Deep dependency self-test. Declared first so the static health path
# stays ahead of any dynamic sibling route added later.
register_health_route(
    app,
    domain="collections",
    checks=(dynamo_table_check("collections-table", table_env="COLLECTIONS_TABLE_NAME"),),
)

from routes import (  # noqa: E402, F401  (crud registers on import)
    actions,
    admin,
    by_item,
    collection_types,
    cover,
    crud,
    favorites,
    grants,
    manage_items,
    rules,
)

# Literal paths (``by-item``, ``favorites``, ``orphaned``, ...) are registered before any
# ``/collections/<id>`` route.
app.include_router(by_item.router)
app.include_router(admin.router)
app.include_router(favorites.router)
app.include_router(cover.router)
app.include_router(manage_items.router)
app.include_router(grants.router)
app.include_router(rules.router)
app.include_router(actions.router)
app.include_router(collection_types.router)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Collections API."""
    return app.resolve(event, context)
