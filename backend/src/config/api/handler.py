"""Configuration Service API Lambda handler."""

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
    domain="config",
    checks=(dynamo_table_check("config-table", table_env="CONFIG_TABLE_NAME"),),
)


# Import route files to register routes with the app
from routes import (  # noqa: E402, F401
    search_profiles,
    decommission_satellite,
    generate_template,
    get_region,
    get_registration,
    list_regions,
    onboarding,
    register_satellite,
    release_flags,
    satellite_health,
    sync_satellite,
    system_settings,
    tenant_policy,
    theme_policy,
    update_satellite,
    update_template,
    validate_trust,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Lambda entry point."""
    return app.resolve(event, context)
