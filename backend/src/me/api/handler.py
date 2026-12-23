"""Me (preferences) service API Lambda handler."""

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

#: The one route here a non-user principal may call (platform health probes).
_HEALTH_PATH = "/me/health"


def _require_user_principal(app: APIGatewayRestResolver, next_middleware):  # noqa: ANN001
    """Every /me route acts on the signed-in person's own data, so the caller must be one.

    Repositories key on ``ctx.user_id``. An API-key or self-acting service principal
    arrives with an empty user id, so all such callers in a tenant would read and
    write one shared ``TENANT#{t}#USER#`` partition. The edge's Cedar schema denies
    those principal types today; this keeps the guarantee if that ever changes.
    """
    from shared_utilities import get_current_context
    from shared_utilities.exceptions import ForbiddenError

    if app.current_event.path != _HEALTH_PATH:
        ctx = get_current_context()
        if ctx.principal_type != "user" or not (ctx.user_id or "").strip():
            raise ForbiddenError("This endpoint is for signed-in users only")
    return next_middleware(app)


app.use(middlewares=[_require_user_principal])

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="me",
    checks=(dynamo_table_check("me-table", table_env="ME_TABLE_NAME"),),
)


# Import route files to register routes with the app
# Preferences only. The /me profile, account and tenant routes are served by the
# Users Lambda (backend/src/users/api/routes/me_*.py).
from routes import (  # noqa: E402, F401
    favorites,
    recent_assets,
    search_state,
    settings,
    space_preferences,
)


# log_event=False: every request carries the caller's bearer token in
# ``headers.Authorization`` and identity data (emails, names) in the body.
# Powertools' default would write both to CloudWatch at INFO for anyone with
# log read access to replay or harvest. Same choice as integrations/webhooks.
@api_middleware(logger, tracer, metrics, log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Me Service API."""
    return app.resolve(event, context)
