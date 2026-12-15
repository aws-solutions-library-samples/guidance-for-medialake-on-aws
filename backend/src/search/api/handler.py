"""Search API Lambda handler."""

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
    opensearch_index_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="search",
    # The index check, not the cluster check: this role holds index-level FGAC
    # permissions and no ``cluster:monitor/health``, so the cluster probe answered 403
    # and reported search as failing against a perfectly healthy cluster.
    checks=(opensearch_index_check(index_env="SEARCH_INDEX_NAME"),),
)


# Import route files to register routes with the app.
#
# Profile ADMINISTRATION lives in the Config service under
# `/config/settings/search/profiles` — config owns tenant settings. Search only
# READS profiles, from a local projection fed by Config's events, so no
# cross-domain call sits on the query path.
#
# ONE search resource. `POST /search` spans assets, timeline moments and entities
# across the per-kind projections, fusing their results in RANK space (RRF) so no
# score magnitude has to be comparable across kinds — the guarantee the former
# unified `content-search` index bought by sharing term statistics. The former
# `GET /search`, `POST /search/query` and `POST /search/segments` are gone rather
# than deprecated — nothing is in production, and leaving the per-kind paths
# registered would let a caller order one kind's `_score` against another's, which is
# the arbitrary ranking this route exists to avoid.
from routes import (  # noqa: E402, F401
    content_search,
    graph_search,
    list_profiles,
    providers,
    rule_fields,
    saved_matches,
)


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for the Search API."""
    return app.resolve(event, context)
