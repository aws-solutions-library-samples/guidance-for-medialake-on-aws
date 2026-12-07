"""Schema API Lambda handler."""

from typing import Any

from app import app, logger, metrics, tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

# Import route files to register routes with the app (side-effect imports — each module
# registers its routes on `app` at import time; removing these breaks every /schemas endpoint
# with a blanket 404).
#
# **Declaration order no longer carries the retired wildcard constraint.** Every note that used to
# live here was about one route: `GET /schemas/<typedSchema>/<id>`, a two-segment DYNAMIC route
# that matched any two-segment `schemas` path. Powertools resolves in declaration order, so
# `namespaces`, `capabilities`, `fields` and `blocks` all had to be imported BEFORE
# `typed_schemas` or a read of one would be handled as a typed-collection read of a collection
# called "fields". That wildcard is gone with `typed_schemas`, and with it the ordering hazard
# that bit twice.
#
# One ordering rule remains, and it is inside `blocks` rather than here: the literal
# `/schemas/blocks/by-namespace/<namespace>` routes are declared before the dynamic
# `/schemas/blocks/<block_id>` ones in that module, or a namespace would be read as a block id.
from routes import (  # noqa: E402, F401
    block_versions,
    blocks,
    capabilities,
    compositions,
    fields,
    mappings,
    profiles,
)

from shared_utilities import api_middleware
from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered after the route imports because the
# resolver is created in the sibling ``app`` module; ``/{path}/health`` is a STATIC
# route and Powertools matches static routes ahead of dynamic ones, so declaration
# order does not affect which handler resolves it.
register_health_route(
    app,
    domain="schema",
    checks=(dynamo_table_check("schema-table", table_env="SCHEMA_TABLE_NAME"),),
    path="/schemas/health",
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Schema API."""
    return app.resolve(event, context)
