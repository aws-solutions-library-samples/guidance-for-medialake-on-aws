"""Downloads API Lambda handler (``/v1/downloads`` — asset-downloads plan).

Its own API-profile Lambda per one-Lambda-per-root-resource; shares the assets domain
layer (``domain/`` + ``infra/``). ``POST /downloads`` is the ONE entry point for every
download — one asset or many: one readable file comes straight back as a presigned
URL, anything else becomes a job. The other routes are the user's handle on a job:
list ("my downloads" on the profile page), read, mint URLs, confirm a restore, cancel
or remove.

Downloads have a root resource of their own (rather than ``/assets/{id}/download``)
because these responses carry presigned URLs, and API Gateway's body logging can only
be switched off per resource path: under the ``/assets/{proxy+}`` proxy that would have
meant losing it for every assets route.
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
    dynamo_table_check,
    register_health_route,
)

# Registered before the route modules so the literal "/downloads/health" path is
# declared ahead of the dynamic "/downloads/<job_id>" matcher.
register_health_route(
    app,
    domain="downloads",
    checks=(dynamo_table_check("download-jobs-table", table_env="DOWNLOAD_JOBS_TABLE_NAME"),),
)

from routes import jobs  # noqa: E402, F401


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Downloads API."""
    return app.resolve(event, context)
