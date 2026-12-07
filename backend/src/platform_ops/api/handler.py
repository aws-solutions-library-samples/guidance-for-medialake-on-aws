"""Platform operations API Lambda handler — the whole ``/platform`` surface.

Two planes share this function, gated by two different scopes on purpose:

* **Observability** (``platform.observability``) — the band timeline, per-domain
  health, queue inventory, the failed-message inbox and operator-triggered
  self-tests.
* **Console** (``platform.console``) — curated read-only preset diagnostics and two
  free-form consoles (OpenSearch REST / Dev Tools and Neptune openCypher).

The split matters: gating both on the console scope would mean nobody could be
given a failed-message inbox without also being given a shell for arbitrary
OpenSearch and Neptune queries. See ``auth.require_observability_access`` and
``auth.require_platform_admin``.

Console mutations are additionally disabled by default — see
``services.command_guard`` and ``PLATFORM_CONSOLE_ALLOW_MUTATIONS``. Observability
replay/discard are deliberately not behind that flag; they are the inbox's purpose
and are gated by their own separately-grantable scopes.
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

# Import route modules to register their @app routes with the resolver.
from routes import (  # noqa: E402, F401
    cost,
    dlq,
    neptune,
    observability,
    opensearch,
    s3vectors,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Lambda entry point for the platform operations API."""
    return app.resolve(event, context)
