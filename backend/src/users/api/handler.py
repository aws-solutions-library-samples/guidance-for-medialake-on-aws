"""Users Service API Lambda handler."""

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


def _require_user_principal(app: APIGatewayRestResolver, next_middleware):  # noqa: ANN001
    """The /me routes act on the signed-in person, so the caller must be one.

    They key on ``ctx.user_id``. An API-key or service principal arrives with an
    empty user id; the edge's Cedar schema denies those principal types today, and
    this keeps the guarantee if that ever changes. The /users admin routes are not
    affected.

    One exception: ``GET /me/assistant-context`` is the ``get_context`` gateway tool.
    It arrives as the gateway client (a service principal whose ``acting_service``
    the custom authorizer set) acting for the run's user, and ``ctx.user_id`` is that
    user, so it is answered for them. No other /me route is open to it.
    """
    path = app.current_event.path
    if path == "/me" or path.startswith("/me/"):
        from shared_utilities import get_current_context
        from shared_utilities.exceptions import ForbiddenError

        ctx = get_current_context()
        has_user = bool((ctx.user_id or "").strip())
        gateway_for_user = (
            path == _GATEWAY_ME_ROUTE
            and ctx.principal_type == "service"
            and bool(getattr(ctx, "acting_service", ""))
            and has_user
        )
        if not gateway_for_user and (ctx.principal_type != "user" or not has_user):
            raise ForbiddenError("This endpoint is for signed-in users only")
    return next_middleware(app)


# The only /me route a gateway delegated call may reach (the get_context tool).
_GATEWAY_ME_ROUTE = "/me/assistant-context"


app.use(middlewares=[_require_user_principal])

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="users",
    checks=(dynamo_table_check("users-table", table_env="USERS_TABLE_NAME"),),
)


# Import route files to register routes with the app: the tenant-admin user
# operations (/users), and the signed-in user's own identity routes (/me profile,
# account, tenants and the assistant's who-am-I). The person's preferences
# (/me/settings, favorites, ...) are the Me service's.
from routes import (  # noqa: E402, F401
    admin_bulk,
    admin_users,
    me_account,
    me_assistant_context,
    me_profile,
    me_tenants,
)


# log_event=False: every request carries the caller's bearer token in
# ``headers.Authorization`` and identity data (emails, names) in the body.
# Powertools' default would write both to CloudWatch at INFO for anyone with
# log read access to replay or harvest. Same choice as integrations/webhooks.
@api_middleware(logger, tracer, metrics, log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Users Service API."""
    return app.resolve(event, context)
