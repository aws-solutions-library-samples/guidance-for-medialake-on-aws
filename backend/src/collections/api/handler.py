"""Collections API Lambda handler.

Owns ``/collections`` and ``/collection-types`` on the shared REST API behind the
single custom authorizer (JWT / IAM / API key). ``route_permissions.py`` maps
``collections:*`` / ``collections.members:*`` / ``collections.items:*``.

Resource split (authoritative):

* ``/collections/{id}/items``   — **item** membership: assets and asset segments (``collections.items:*``)
* ``/collections/{id}/members`` — **people** access: a user or team plus a
  permission level, stored in the core row's ``shared_with_users`` /
  ``shared_with_teams`` maps that the custom authorizer resolves. There is no
  separate ``/shares`` resource.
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

# Deep dependency self-test. Registered before the route modules so the static
# health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="collections",
    checks=(dynamo_table_check("collections-table", table_env="COLLECTIONS_TABLE_NAME"),),
)

# Import route modules to register their routes. Order matters: modules
# declaring literal paths that could be shadowed by a dynamic sibling
# (``/collections/favorites`` vs ``/collections/<id>``) handle that internally by
# declaring the literal first.
from routes import (  # noqa: E402, F401
    cover_art,  # literal /collections/art-credits — before <collection_id>
    manage_collections,
    manage_hierarchy,
    manage_items,
    manage_members,
    manage_rules_and_types,
    shareable_principals,  # literal /collections/shareable-principals — before <id>
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Collections API."""
    return app.resolve(event, context)
