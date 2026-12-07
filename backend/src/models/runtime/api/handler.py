"""``modelctl-api`` Lambda entry point.

One Lambda for the runtime admin root ``/models/runtime*``, using
``APIGatewayRestResolver`` and the shared ``api_middleware``. mounts it at the
nested API Gateway resources ``/models/runtime`` and ``/models/runtime/{proxy+}``, which
API Gateway prefers over the TypeScript Models API's ``/models/{proxy+}``; the runtime
domain, its table adapter and the driver registry are Python and are not
duplicated in TypeScript (correction 148).

``app``/``tracer`` are defined here and imported by the route modules, which are
imported at the bottom (after ``app`` exists) so their handlers register on cold start.
The API Gateway stage (``/v1``) is stripped before the resolver, so routes are declared
under ``/models/runtime/*``.

The package uses relative imports only, so it runs from any bundle root that contains
the ``runtime`` package (a checkout's ``models.runtime`` or a Lambda's ``runtime``).
"""

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import api_middleware, register_exception_handlers
from shared_utilities.health_route import dynamo_table_check, register_health_route

from .deps import TABLE_ENV

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)

# Deep dependency self-test, registered before the route modules so the static path is
# declared ahead of any dynamic sibling. Mapped to ``platform.observability:read`` in
# ``route_permissions.py`` like every other domain health route.
register_health_route(
    app,
    domain="models-runtime",
    path="/models/runtime/health",
    checks=(dynamo_table_check("models-runtime-table", table_env=TABLE_ENV),),
)

# Route registration — imported AFTER ``app``/``tracer`` exist so each route module's
# ``from ..handler import app`` resolves during import. The resolver tries every static
# path (``drivers``, ``locations``, ``health``, ``placement-previews``, ``install``,
# ``preflights``, ``hub-token``, ``packages``) before
# any dynamic one, so ``/models/runtime/<installation_id>`` never shadows them.
from .routes import (  # noqa: E402,F401
    drivers,
    hub_catalog,
    installations,
    locations,
    package_catalog,
    preflights,
    previews,
)


@api_middleware(logger, tracer, metrics)
def _api(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Resolve the incoming API Gateway event for ``/models/runtime*``."""
    return app.resolve(event, context)


#: The platform-bus source of the location events that start a re-plan.
MODELS_EVENT_SOURCE = "media-lake.models"


def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """API Gateway requests, and the location events of the re-plan rule.

    A location change can move a ``followLocationSet`` selector's resolution; the rule sends
    those events here so the plan is evaluated with the same package and driver checks as a
    preview. Anything else from EventBridge is ignored.
    """
    if isinstance(event, dict) and event.get("action") == "ensure_platform_models":
        from . import platform_models, service  # noqa: PLC0415

        outcome = platform_models.ensure_platform_models(service.runtime())
        logger.info("platform models ensured", extra={"outcome": outcome})
        return {"outcome": outcome}
    if isinstance(event, dict) and "detail-type" in event and "source" in event:
        from . import service  # noqa: PLC0415

        detail_type = str(event.get("detail-type"))
        if event.get("source") != MODELS_EVENT_SOURCE or detail_type not in service.REPLAN_TRIGGERS:
            logger.info("ignored event", extra={"detail_type": detail_type})
            return {"plans": []}
        detail = event.get("detail") or {}
        location = detail.get("location_id") or detail.get("resource_id") or "?"
        plans = service.replan_following(
            service.runtime(), reason=f"{detail_type} ({location})", actor="models.replan"
        )
        logger.info("re-planned", extra={"detail_type": detail_type, "plans": plans})
        return {"plans": plans}
    return _api(event, context)
