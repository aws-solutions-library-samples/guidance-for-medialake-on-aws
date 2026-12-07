"""Auth management API Lambda handler (API keys).

First REST Lambda in the ``auth`` domain. Follows the permissions-service
four-layer template: ``@api_middleware`` stack, ``APIGatewayRestResolver`` with
validation, ``register_exception_handlers``, and route modules imported for
side-effect registration.

Route registration order matters: the static ``GET /auth/api-keys`` MUST be
imported before the wildcard ``GET /auth/api-keys/<key_id>`` so the collection
route is not shadowed by the item route.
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

# Import route files to register routes with the app.
# Static collection routes BEFORE wildcard item routes.
import routes.list_api_keys  # noqa: E402, F401, I001
import routes.create_api_key  # noqa: E402, F401
import routes.get_api_key  # noqa: E402, F401
import routes.revoke_api_key  # noqa: E402, F401
import routes.rotate_api_key  # noqa: E402, F401


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Auth API-key management API."""
    return app.resolve(event, context)
