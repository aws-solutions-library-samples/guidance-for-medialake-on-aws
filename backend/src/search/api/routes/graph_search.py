"""POST /search/graph — multi-hop graph search over entities, assets and segments.

The body is a plan (see ``domain.graph_plan``): find entities by name, follow
relationships, keep the assets and the segments where the sets co-occur, and group by
an entity type. The response explains each step and each result (see
``domain.graph_executor``). Read-only.

A different question from ``POST /search``, which ranks content by relevance: this one
answers a structural question exactly, so it has no profile, no scoring and no fusion.

Errors: 400 ``GRAPH_PLAN_INVALID`` names the offending field; 503
``GRAPH_SEARCH_UNAVAILABLE`` when a read plane cannot be read (never an empty 200).
"""

from domain.graph_executor import execute
from domain.graph_plan import PlanError, parse_plan
from handler import app, logger, tracer
from infra.graph_gateway import GraphReadUnavailable, OpenSearchGraphGateway

from shared_utilities import error_response, get_current_context, json_response

_gateway = OpenSearchGraphGateway()


@app.post("/search/graph")
@tracer.capture_method
def graph_search():
    """Run a graph search plan for the caller's tenant."""
    ctx = get_current_context()
    try:
        plan = parse_plan(app.current_event.json_body)
    except PlanError as exc:
        return error_response(
            status_code=400, code="GRAPH_PLAN_INVALID", message=str(exc), field=exc.field
        )
    except ValueError:
        return error_response(
            status_code=400, code="GRAPH_PLAN_INVALID", message="body must be JSON", field="$"
        )

    try:
        result = execute(plan, ctx.tenant_id, _gateway)
    except GraphReadUnavailable as exc:
        logger.warning("graph search read failed", extra={"error": str(exc)})
        return error_response(
            status_code=503,
            code="GRAPH_SEARCH_UNAVAILABLE",
            message="The graph could not be read just now. Try again shortly.",
        )

    logger.info(
        "Graph search",
        extra={
            "status": result["status"],
            "sets": len(result["sets"]),
            "assets": result["totals"]["assets"],
            "segments": result["totals"]["segments"],
        },
    )
    response = json_response(data=result)
    response.headers["Cache-Control"] = "private"
    return response
