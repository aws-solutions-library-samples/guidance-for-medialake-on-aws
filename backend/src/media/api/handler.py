"""Media Service API Lambda handler.

Hosts the media-session signer endpoint ``POST /media/access-session`` which
mints the tenant-scoped CloudFront signed cookies the SPA uses to view/stream
managed media. The signing logic is pure (``media.domain``); this Lambda is the
thin shell that reads config + the private key (Secrets Manager) and sets the
cookies on the response.

It also serves the native TAMS read surface the Omakase player loads a live-source asset
from, ``GET /media/tams/{assetId}/...`` (``routes/tams_playback.py``): viewer check
through the assets API with the viewer's token, then the store's own JSON, read with the
asset's connector's integration and narrowed to what the asset may play.

Beside it, ``GET /media/tams/preview/{integrationId}/...`` (``routes/tams_preview.py``)
plays a store Source before any connector exists, for a holder of ``connectors:create``,
narrowed to a preview window.

``GET /media/tams/{assetId}/window`` (``routes/tams_window.py``) answers one bounded part
of a live-source asset as a flat segment list, for the MCP Apps viewer, which cannot
speak TAMS: the assets service's ``get_playback`` route reads it for an MCP client.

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
    register_health_route,
    ssm_parameter_check,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="media",
    checks=(
        ssm_parameter_check(
            "cloudfront-domain-parameter",
            parameter_env="MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM",
        ),
    ),
)


# Import route files to register routes with the app.
from routes import (  # noqa: E402, F401
    access_session,
    sign_url,
    tams_playback,
    tams_preview,
    tams_window,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Media Service API."""
    return app.resolve(event, context)
