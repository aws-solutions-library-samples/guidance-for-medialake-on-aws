"""Entity Views API Lambda handler (``/v1/entity-views``).

Its own API-profile Lambda per one-Lambda-per-root-resource; shares the
entities domain layer (``domain/`` + ``infra/``). It registers the
validated draft CRUD routes, the lifecycle verbs
(publish/archive/rollback), the consumer resolution ladder
(``GET /entity-views/resolve``) and the wizard routes.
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

# Deep dependency self-test. Registered before the route modules so the
# literal "/entity-views/health" path is declared ahead of the dynamic
# "/entity-views/<entity_type_id>" matcher (first registered wins).
register_health_route(
    app,
    domain="entity-views",
    checks=(
        dynamo_table_check("entity-views-table", table_env="ENTITY_VIEWS_TABLE_NAME"),
        dynamo_table_check("entities-data-table", table_env="ENTITIES_DATA_TABLE_NAME"),
        dynamo_table_check("entities-control-table", table_env="ENTITIES_CONTROL_TABLE_NAME"),
    ),
)


# Import route files to register routes with the app. Import order is NOT
# load-bearing for the "/entity-views/resolve" and "/entity-views/overview"
# collisions: Powertools buckets static routes ahead of dynamic ones at resolve
# time, so a literal path always out-ranks get_view's dynamic
# "/entity-views/<entity_type_id>" matcher regardless of registration order. The
# real guard is that static-before-dynamic matching plus the TestRouteCollision
# behavior pins; the isort split below merely keeps the intent visible.
#
# `wizard` sits in the static block although it registers BOTH shapes
# ("/entity-views/wizard/plan" and "/entity-views/<entity_type_id>/wizard"): its
# static paths are the ones that could be shadowed, and Powertools' own bucketing
# is what actually resolves them.
from routes import list_overview, resolve_view, wizard  # noqa: E402, F401

# isort: split

from routes import (  # noqa: E402, F401
    archive_view,
    create_view,
    delete_draft,
    get_view,
    list_versions,
    list_views,
    publish_view,
    rebuild,
    rollback_view,
    template_diff,
    update_draft,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Entity Views API."""
    return app.resolve(event, context)
