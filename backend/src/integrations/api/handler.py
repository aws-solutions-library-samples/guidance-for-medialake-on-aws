"""Integrations API Lambda handler.

Single Lambda handling all public and internal REST API endpoints for
integration CRUD, credential rotation, connection testing, and credential
resolution.

"""

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.oauth_signin import OAuthSignInService
from domain.services import IntegrationService
from infra.oauth_client import HttpOAuthClient
from infra.oauth_state_store import OAuthStateStore
from infra.probes import build_registry
from infra.refresh_lock import RefreshLock
from infra.repositories import ConflictError, IntegrationRepository
from infra.secrets_gateway import SecretsGateway
from infra.web_app_origins import WebAppOrigins

from shared_utilities import api_middleware, publish_event, register_exception_handlers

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
    domain="integrations",
    checks=(dynamo_table_check("integrations-table", table_env="INTEGRATIONS_TABLE_NAME"),),
)


# --- Dependency wiring ---

_table_name = os.environ["INTEGRATIONS_TABLE_NAME"]

_repository = IntegrationRepository(table_name=_table_name)
_secrets_gateway = SecretsGateway()
_web_app_origins = WebAppOrigins()

integration_service = IntegrationService(
    repository=_repository,
    secrets_gateway=_secrets_gateway,
    event_publisher=publish_event,
    probes=build_registry(),
)

oauth_sign_in_service = OAuthSignInService(
    repository=_repository,
    secrets_gateway=_secrets_gateway,
    state_store=OAuthStateStore(table_name=_table_name),
    token_client=HttpOAuthClient(),
    event_publisher=publish_event,
    id_generator=integration_service._new_id,
    refresh_lock=RefreshLock(boto3.resource("dynamodb").Table(_table_name)),
    redirect_origins=_web_app_origins.origins,
    allow_localhost_redirect=_web_app_origins.allow_localhost,
    conflict_error=ConflictError,
)

# Import route files to register routes with the app
from routes import (  # noqa: E402, F401
    create_integration,
    delete_integration,
    get_audit,
    get_integration,
    list_integrations,
    oauth_sign_in,
    resolve_credential,
    reveal_credential,
    rotate_credentials,
    sfn_targets,
    test_connection,
    update_integration,
)


@api_middleware(logger, tracer, metrics, log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Integrations API.

    ``log_event=False`` is deliberate and load-bearing. Powertools' default logs the
    entire Lambda event, and for a REST proxy integration that includes the request
    BODY — so `POST /integrations` and `POST /{id}/rotate` would write the caller's
    plaintext API key, password or client secret straight into CloudWatch, where it
    would sit for the log group's whole retention with none of the masking this
    service applies everywhere else.

    NOTE: this only closes the Lambda's own logging. The shared API Gateway stage
    still sets ``data_trace_enabled=True`` (``infra/constructs/edge/rest_api.py``),
    which logs full request AND response payloads at the gateway for every domain.
    Until that is scoped to non-production, credential bodies and the
    ``/{id}/reveal`` response are still captured there.
    """
    return app.resolve(event, context)
