"""Nodes API Lambda handler."""

from typing import Any

import routes.blocks  # noqa: E402, F401

# Import route files to register routes with the app.
# NOTE: /nodes/field-options is a STATIC route; Powertools matches static
# routes before the dynamic /nodes/<node_id> route, so import order here does
# not affect which handler resolves GET /nodes/field-options.
import routes.check_updates  # noqa: E402, F401
import routes.create_node  # noqa: E402, F401
import routes.create_node_version  # noqa: E402, F401
import routes.get_node  # noqa: E402, F401
import routes.get_node_version  # noqa: E402, F401
import routes.list_field_options  # noqa: E402, F401
import routes.list_node_versions  # noqa: E402, F401
import routes.list_nodes  # noqa: E402, F401
import routes.presets  # noqa: E402, F401
import routes.update_availability  # noqa: E402, F401
import routes.update_node  # noqa: E402, F401
import routes.validate_node_config  # noqa: E402, F401
from app import app, logger, metrics, tracer  # noqa: F401
from aws_lambda_powertools.utilities.typing import LambdaContext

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
    domain="nodes",
    checks=(dynamo_table_check("nodes-table", table_env="NODES_TABLE_NAME"),),
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Nodes API."""
    return app.resolve(event, context)
