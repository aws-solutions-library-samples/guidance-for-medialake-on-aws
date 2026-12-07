"""Notifications API Lambda handler."""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities import api_middleware, register_exception_handlers
from shared_utilities.exceptions import ForbiddenError

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)


def require_end_user(ctx: Any) -> None:
    """Reject any non-user principal on a self-service notification route.

    The per-recipient routes (list / unread-count / summary / preferences /
    mark-read / read-all / dismiss) are permission-less at the edge: they carry
    no coarse capability because a user acting on their OWN inbox needs none.
    That makes the principal TYPE the only thing standing between a caller and
    another user's inbox, so it is enforced here at the domain boundary rather
    than relying solely on the shared authorizer.

    A notification is delivered only to its recipient and every handler
    self-scopes to ``ctx.user_id``; a SERVICE principal has no inbox of its own
    and no business reading, mutating or clearing one. ``POST /notifications/send``
    is not a self-service route: it writes into ANOTHER member's inbox, is open
    to any principal type, and is gated on ``notifications:send`` in its own
    handler. This guard is defense in depth against a caller that reaches the
    Lambda as a service principal — fail-closed, never a no-op.
    """
    # Any NON-user principal. Checking only ``is_service`` would let an
    # ``api_key`` principal through: the guard's contract is "a real end
    # user", so test the principal type, not one named exception.
    if getattr(ctx, "principal_type", "user") != "user":
        raise ForbiddenError("notifications self-service is restricted to the recipient")


# Import route files to register routes with the app
from api.routes import (  # noqa: E402, F401
    dismiss_notification,
    list_notifications,
    manage_preferences,
    manage_subscriptions,
    mark_read,
    send_notification,
    unread_count,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Notifications API."""
    return app.resolve(event, context)
