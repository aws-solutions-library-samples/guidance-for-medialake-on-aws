"""Teams API Lambda handler."""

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
    domain="teams",
    checks=(dynamo_table_check("teams-table", table_env="TEAMS_TABLE_NAME"),),
)


# Import route files to register routes with the app
from routes import (  # noqa: E402, F401
    agents_team_keys,
    available_users,
    create_team,
    delete_team,
    get_team,
    list_teams,
    manage_members,
    manage_team_admins,
    restore_team,
    update_permission_sets,
    update_team,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Teams API."""
    return app.resolve(event, context)
