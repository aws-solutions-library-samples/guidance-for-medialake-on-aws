"""Permissions Service API Lambda handler."""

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
    domain="permissions",
    checks=(dynamo_table_check("permissions-table", table_env="PERMISSIONS_TABLE_NAME"),),
)


# Import route files to register routes with the app.
# IMPORTANT: get_registry and list_tenant_admins MUST be imported BEFORE
# get_permission_set so the static /permissions/registry and
# /permissions/tenant-admins paths are registered before the
# /permissions/<ps_id> wildcard path.
import routes.get_registry  # noqa: E402, F401, I001
import routes.list_tenant_admins  # noqa: E402, F401
import routes.create_permission_set  # noqa: E402, F401
import routes.list_permission_sets  # noqa: E402, F401
import routes.get_permission_set  # noqa: E402, F401
import routes.update_permission_set  # noqa: E402, F401
import routes.delete_permission_set  # noqa: E402, F401
import routes.restore_permission_set  # noqa: E402, F401
import routes.assign_team  # noqa: E402, F401
import routes.unassign_team  # noqa: E402, F401
import routes.list_ps_teams  # noqa: E402, F401
import routes.assign_user  # noqa: E402, F401
import routes.unassign_user  # noqa: E402, F401
import routes.list_ps_users  # noqa: E402, F401
import routes.list_team_sets  # noqa: E402, F401
import routes.get_effective_permissions  # noqa: E402, F401


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Permissions API."""
    return app.resolve(event, context)
