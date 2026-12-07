"""Correlation view routes (news-persona decomposition, E-4 / E-5).

- ``GET /pipelines/executions/correlations/{correlationId}`` — the graph
- ``GET /pipelines/executions/correlations/{correlationId}/cost`` — the cost
- ``GET /pipelines/executions/by-asset/{assetId}/correlations`` — the stories one
  asset took part in, summarised per correlation for the asset page

Two reads over the same set (every execution carrying the correlation id):

- the GRAPH: nodes, explicit cause/spawn edges and a completeness verdict
  (``domain.correlation.build_correlation_graph``). Reads the search index, like
  the executions list, so it sees exactly the rows that list would show.
- the COST: the two authorities summed once each across the set
  (``domain.correlation.aggregate_correlation_cost``). Reads the executions table
  per execution — the same rows and helpers the per-execution cost route uses —
  so a correlation's figure is the sum of figures a reader can open one by one.

PATH ORDER. ``correlations`` and ``by-asset`` are literal segments under
``/pipelines/executions``, so all three routes MUST be registered before
``/pipelines/executions/<executionId>`` — otherwise the literal resolves as an
execution id. The authorizer table maps
both arities explicitly for the same reason (``route_permissions.py``).

PERMISSIONS. The graph is an executions-list read (``pipelines.executions:list``,
enforced at the edge like the list itself). The cost read is its own capability
(``pipelines.costs:read``), checked here as the per-execution route does; spend is
commercially sensitive in a way run status is not.
"""

from __future__ import annotations

import os
from dataclasses import asdict
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.correlation import (
    CORRELATION_MAX_NODES,
    aggregate_correlation_cost,
    build_correlation_graph,
    summarize_asset_correlations,
)
from domain.model_cost import MODEL_LEDGER_SERVICES, aggregate_model_costs
from domain.price_book import PRICE_BOOK_REGION, PRICE_BOOK_VERSION
from infra.search_client import (
    ExecutionFilters,
    PipelineSearchClient,
    SearchUnavailableError,
)

from shared_utilities import get_current_context, json_response
from shared_utilities.time_utils import utc_iso

from .execution_cost import (
    aggregate_costs,
    build_step_cost,
    combine_rollups,
    unpriced_services,
)
from .list_executions import _SEARCH_UNAVAILABLE_BODY

logger = Logger(child=True)
tracer = Tracer()

#: Search page size while collecting a correlation's executions.
_PAGE = 200

_exec_repository: Any = None


def _get_exec_repository() -> Any:
    global _exec_repository  # noqa: PLW0603
    if _exec_repository is None:
        from infra.repositories import ExecutionRepository

        _exec_repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _exec_repository


def collect_correlation(
    search_client: Any, correlation_id: str, *, include_test: bool
) -> tuple[list[dict[str, Any]], bool]:
    """Every execution summary carrying ``correlation_id``, as dicts, up to the cap.

    Returns ``(executions, truncated)``. Pages the search client with a stable sort
    so a correlation larger than one page is still read whole; stops at
    ``CORRELATION_MAX_NODES`` and reports it rather than silently dropping rows.
    """
    return _collect(
        search_client,
        filters=ExecutionFilters(correlation_id=correlation_id),
        asset_lens_ids=None,
        include_test=include_test,
    )


def collect_asset_executions(
    search_client: Any, asset_id: str, *, include_test: bool
) -> tuple[list[dict[str, Any]], bool]:
    """Every execution the asset was involved in (the asset lens), up to the cap."""
    return _collect(
        search_client,
        filters=ExecutionFilters(),
        asset_lens_ids={asset_id},
        include_test=include_test,
    )


def _collect(
    search_client: Any,
    *,
    filters: ExecutionFilters,
    asset_lens_ids: set[str] | None,
    include_test: bool,
) -> tuple[list[dict[str, Any]], bool]:
    executions: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        items, cursor = search_client.search_executions(
            filters=filters,
            cursor=cursor,
            limit=_PAGE,
            sort_by="start_time",
            sort_order="asc",
            asset_lens_ids=asset_lens_ids,
            include_test=include_test,
        )
        executions.extend(asdict(item) for item in items)
        if len(executions) >= CORRELATION_MAX_NODES:
            truncated = cursor is not None or len(executions) > CORRELATION_MAX_NODES
            return executions[:CORRELATION_MAX_NODES], truncated
        if not cursor:
            return executions, False


def execution_cost_entry(repo: Any, tenant_id: str, summary: dict[str, Any]) -> dict[str, Any]:
    """The per-execution figure the correlation sums — the SAME computation the
    per-execution cost route performs, so the two agree to the cent."""
    execution_id = str(summary["execution_id"])
    steps = repo.list_step_executions(tenant_id, execution_id)
    step_costs = [build_step_cost(step) for step in steps]
    model_costs = repo.list_model_costs(tenant_id, execution_id)
    rollup = combine_rollups(aggregate_costs(step_costs), aggregate_model_costs(model_costs))
    has_ledger_meters = any(
        meter.get("ledger") or meter.get("service") in MODEL_LEDGER_SERVICES
        for step in step_costs
        for meter in step["meters"]
    )
    return {
        "execution_id": execution_id,
        "pipeline_id": summary.get("pipeline_id"),
        "pipeline_name": summary.get("pipeline_name"),
        "status": summary.get("status"),
        **rollup,
        "unpriced_services": unpriced_services(step_costs),
        "has_ledger_service_meters": has_ledger_meters,
    }


def register_correlation_routes(app: APIGatewayRestResolver) -> None:
    """Register the correlation graph and cost routes. See module docstring for
    the path-ordering constraint."""
    try:  # Lambda runtime — routes live at the code root next to auth.py
        from auth import check_permission
    except ImportError:  # pragma: no cover — package-context import for tests
        from pipelines.api.auth import check_permission

    @app.get("/pipelines/executions/correlations/<correlationId>")
    @tracer.capture_method
    def get_correlation(
        correlationId: str,
        include_test: bool = Query(default=False),
    ):
        """The executions sharing one correlation id, as an explicit-edge graph."""
        ctx = get_current_context()
        try:
            executions, truncated = collect_correlation(
                PipelineSearchClient(tenant_id=ctx.tenant_id),
                correlationId,
                include_test=include_test,
            )
        except SearchUnavailableError:
            return json_response(data=dict(_SEARCH_UNAVAILABLE_BODY), status_code=503)
        if not executions:
            raise NotFoundError(f"No executions carry correlation {correlationId}")

        graph = build_correlation_graph(correlationId, executions, truncated=truncated)
        logger.info(
            "Correlation graph served",
            extra={
                "correlation_id": correlationId,
                "executions": graph["counts"]["executions"],
                "edges": graph["counts"]["edges"],
                "unresolved_edges": graph["unresolved_edges"],
                "graph_complete": graph["graph_complete"],
                "truncated": truncated,
            },
        )
        return json_response(data=graph)

    @app.get("/pipelines/executions/by-asset/<assetId>/correlations")
    @tracer.capture_method
    def get_asset_correlations(
        assetId: str,
        include_test: bool = Query(default=False),
    ):
        """The stories one asset took part in — counts and completeness per
        correlation, computed server-side over every run the asset lens can see
        (not one 100-row page grouped in the browser)."""
        ctx = get_current_context()
        try:
            executions, truncated = collect_asset_executions(
                PipelineSearchClient(tenant_id=ctx.tenant_id),
                assetId,
                include_test=include_test,
            )
        except SearchUnavailableError:
            return json_response(data=dict(_SEARCH_UNAVAILABLE_BODY), status_code=503)
        summary = summarize_asset_correlations(assetId, executions, truncated=truncated)
        logger.info(
            "Asset correlations served",
            extra={
                "asset_id": assetId,
                "execution_count": summary["execution_count"],
                "correlation_count": summary["correlation_count"],
                "truncated": truncated,
            },
        )
        return json_response(data=summary)

    @app.get("/pipelines/executions/correlations/<correlationId>/cost")
    @check_permission("pipelines.costs:read")
    @tracer.capture_method
    def get_correlation_cost(
        correlationId: str,
        include_test: bool = Query(default=False),
    ):
        """What one story cost, summed once per authority across its executions."""
        ctx = get_current_context()
        try:
            executions, truncated = collect_correlation(
                PipelineSearchClient(tenant_id=ctx.tenant_id),
                correlationId,
                include_test=include_test,
            )
        except SearchUnavailableError:
            return json_response(data=dict(_SEARCH_UNAVAILABLE_BODY), status_code=503)
        if not executions:
            raise NotFoundError(f"No executions carry correlation {correlationId}")

        repo = _get_exec_repository()
        per_execution: list[dict[str, Any]] = []
        missing: list[str] = []
        for summary in executions:
            execution_id = str(summary["execution_id"])
            # The index can outlive the hot row (archival); a run whose rows are
            # gone is a MISSING figure, never a free one.
            if repo.get_execution(ctx.tenant_id, execution_id) is None:
                missing.append(execution_id)
                continue
            per_execution.append(execution_cost_entry(repo, ctx.tenant_id, summary))

        rollup = aggregate_correlation_cost(
            per_execution, missing_execution_ids=missing, truncated=truncated
        )
        logger.info(
            "Correlation cost served",
            extra={
                "correlation_id": correlationId,
                "execution_count": rollup["execution_count"],
                "missing_execution_count": rollup["missing_execution_count"],
                "complete": rollup["complete"],
                "model_coverage": rollup["model_coverage"],
            },
        )
        return json_response(
            data={
                "correlation_id": correlationId,
                "price_book_version": PRICE_BOOK_VERSION,
                "price_book_region": PRICE_BOOK_REGION,
                "currency": "USD",
                "as_of": utc_iso(),
                **rollup,
                "executions": [
                    {
                        "execution_id": entry["execution_id"],
                        "pipeline_id": entry["pipeline_id"],
                        "pipeline_name": entry["pipeline_name"],
                        "status": entry["status"],
                        "total_cost_usd": entry["total_cost_usd"],
                        "step_cost_usd": entry["step_cost_usd"],
                        "model_cost_usd": entry["model_cost_usd"],
                        "metered": entry["metered"],
                        "complete": entry["complete"],
                        "model_invocation_count": entry["model_invocation_count"],
                        "model_unpriced_count": entry["model_unpriced_count"],
                    }
                    for entry in per_execution
                ],
            }
        )
