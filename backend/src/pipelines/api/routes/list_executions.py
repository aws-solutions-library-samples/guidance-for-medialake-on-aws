"""GET /pipelines/executions — List executions via OpenSearch with filters and pagination.

Also owns ``GET /pipelines/executions/facets``, the companion that enumerates what is
selectable on each filter axis. The two live in ONE module deliberately: a facet list
is only useful if it describes the same result set the list returns, so both routes
build their ``ExecutionFilters`` through the same ``_filters_from_query`` helper and
declare the same query params. Split across two files, the first filter added to one
and not the other would produce an option that yields an empty page.

"""

from __future__ import annotations

import os
from dataclasses import asdict

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.produced_ref import refs_to_wire
from infra.search_client import (
    ExecutionFilters,
    PipelineSearchClient,
    SearchUnavailableError,
)

from shared_utilities import get_current_context, json_response, paginated_response

#: Subjects are canonical platform refs: their OTIO ``timeRange`` children
#: (``start_time``) are never camel-cased at the API edge.
_REF_PRESERVE = frozenset({"timeRange"})

logger = Logger(child=True)
tracer = Tracer()

#: The 503 body both routes answer with when OpenSearch is unreachable. Shared so the
#: client has one degraded shape to recognise rather than two.
_SEARCH_UNAVAILABLE_BODY = {
    "error": "SEARCH_UNAVAILABLE",
    "message": "Search service is temporarily unavailable. Please retry.",
    "retryable": True,
}

# Lazy repository for include=produced hydration — OpenSearch list
# docs stay lean; produced refs are point-read from the execution rows.
_repository = None


def _get_repository():
    global _repository  # noqa: PLW0603
    if _repository is None:
        from infra.repositories import ExecutionRepository

        _repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _repository


#: Maximum values accepted on a single multi-value filter axis.
#:
#: Aligned with the facet endpoint's bucket cap, so every selection the UI can actually
#: present is accepted and only a hand-built request can exceed it. The bound exists
#: because each axis becomes a `terms` clause: nothing downstream caps the list, so
#: without this the query grows with whatever the caller sends. API Gateway's
#: query-string limit is the only other bound, which is an accident of transport rather
#: than a decision.
_MAX_FILTER_VALUES = 200


def _clean(values: list[str] | None, *, param: str) -> list[str] | None:
    """Normalise a multi-value query param into a list, or ``None`` for "no filter".

    Splits on commas, trims, and drops empty segments, so ``status=failed,timed_out``
    and a repeated ``?status=failed&status=timed_out`` both arrive as two values.

    The comma split is done HERE even though Powertools already splits a
    comma-separated value on the way in (measured: it splits for every param). Relying
    on that alone made this function's correctness a fact about a dependency's request
    parsing rather than about the function: read on its own,
    ``_clean(["failed,timed_out"])`` looked like it returned one value. Splitting
    again is a no-op when the framework already did it, and the whole behaviour is
    now visible in one place.

    ``None`` means "no filter". An empty list would read as "match nothing"
    downstream — ``{"terms": {...: []}}`` matches no documents — so a cleared filter
    collapses back to ``None`` and widens to "all".

    Past ``_MAX_FILTER_VALUES`` this REJECTS rather than truncating. Truncating would
    silently answer a different question than the one asked and the caller would have
    no way to tell — the page would look like a valid result for their whole selection.
    ``param`` names the offending axis in the error, since a request can carry four of
    them and "too many values" alone would not say which to shorten.
    """
    if values is None:
        return None
    cleaned = [
        part.strip() for value in values if value for part in value.split(",") if part.strip()
    ]
    if len(cleaned) > _MAX_FILTER_VALUES:
        raise BadRequestError(
            f"Too many values for '{param}': {len(cleaned)} (maximum {_MAX_FILTER_VALUES})."
        )
    return cleaned or None


def _filters_from_query(
    *,
    status: list[str] | None,
    pipeline_id: list[str] | None,
    pipeline: list[str] | None,
    trigger_source: list[str] | None,
    environment: list[str] | None,
    start_time_after: str | None,
    start_time_before: str | None,
    run_group_id: str | None,
    correlation_id: str | None = None,
    cause_execution_id: str | None = None,
    root_execution_id: str | None = None,
    fan_out_group_id: str | None = None,
) -> ExecutionFilters:
    """Build the filter object both the list and its facets narrow by.

    ONE function, called by both routes, so "which filters exist" is a single fact.
    The facet counts have to be computed under the same predicates as the rows or the
    options lie about what selecting them will do.
    """
    return ExecutionFilters(
        status=_clean(status, param="status"),
        pipeline_id=_clean(pipeline_id, param="pipeline_id"),
        # Pipelines by lineage: the axis the pipeline filter offers and sends.
        pipeline=_clean(pipeline, param="pipeline"),
        trigger_source=_clean(trigger_source, param="trigger_source"),
        environment_slug=_clean(environment, param="environment"),
        start_time_from=start_time_after,
        start_time_to=start_time_before,
        # A bin launch's group stays discoverable from the
        # executions list regardless of client-local state.
        run_group_id=run_group_id,
        # Correlation view: one story's runs, one run's direct children, one
        # root's whole tree. Single-valued for the same reason as run_group_id.
        correlation_id=correlation_id or None,
        cause_execution_id=cause_execution_id or None,
        root_execution_id=root_execution_id or None,
        # One Publish Event per Item step's announcement (fan-out-events).
        fan_out_group_id=fan_out_group_id or None,
    )


def _hydrate_produced(tenant_id: str, items: list[dict]) -> None:
    """Attach produced_assets to each list item via bounded DynamoDB point reads.

    Asset-lens pages are <= 100 items (pageSize cap); each read is a point GET
    on the EXEC# row. Missing rows (e.g. archived cold executions) degrade to
    an empty list rather than failing the page.

    The hydrated field has the SAME name and shape as on the execution detail
    read. ``include=produced`` stays a cost control — it says whether to pay for
    the point reads — not a different contract; a reader should not have to know
    which surface it came from.
    """
    repo = _get_repository()
    for item in items:
        execution = repo.get_execution(tenant_id, item.get("execution_id", ""))
        item["produced_assets"] = refs_to_wire(execution.produced_assets if execution else [])


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_list_executions_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/executions route on the given resolver."""

    @app.get("/pipelines/executions")
    @tracer.capture_method
    def list_executions(
        q: str | None = Query(default=None),
        status: list[str] | None = Query(default=None),
        pipeline_id: list[str] | None = Query(default=None),
        pipeline: list[str] | None = Query(default=None),
        trigger_source: list[str] | None = Query(default=None),
        environment: list[str] | None = Query(default=None),
        start_time_after: str | None = Query(default=None, alias="startTimeAfter"),
        start_time_before: str | None = Query(default=None, alias="startTimeBefore"),
        asset_id: str | None = Query(default=None, alias="assetId"),
        run_group_id: str | None = Query(default=None, alias="runGroupId"),
        correlation_id: str | None = Query(default=None, alias="correlationId"),
        cause_execution_id: str | None = Query(default=None, alias="causeExecutionId"),
        root_execution_id: str | None = Query(default=None, alias="rootExecutionId"),
        fan_out_group_id: str | None = Query(default=None, alias="fanOutGroupId"),
        include_test: bool = Query(default=False),
        include: str | None = Query(default=None),
        cursor: str | None = Query(default=None),
        page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
        sort_by: str = Query(default="start_time"),
        sort_order: str = Query(default="desc"),
        sort_nulls: str | None = Query(default=None),
        secondary_sort_by: str | None = Query(default=None),
        secondary_sort_order: str = Query(default="desc"),
    ):
        """List executions with OpenSearch-powered search, filtering, and pagination.

        Mandatory tenant_id filter is enforced by PipelineSearchClient at
        construction time. ``assetId`` narrows to runs that touched a specific
        asset (the per-asset Pipelines history lens) via the mandatory
        ``involved_assets`` predicate. ``is_test`` runs are excluded unless
        ``include_test``. ``include=produced`` (asset-lens only)
        attaches each item's produced[] deep-link refs via bounded DynamoDB point
        reads.

        MULTI-VALUE (comma-separated, OR-matched — ``status=failed,timed_out``):
        ``status``, ``pipeline_id``, and the facets ``trigger_source`` and
        ``environment``. ``_clean`` does the splitting and collapses an empty selection
        back to ``None`` so a cleared filter widens to "all" rather than matching
        nothing.

        TWO pipeline filters, which mean different things. ``pipeline`` takes pipeline
        LINEAGE ids and is the axis the Executions Hub's multi-select offers and
        sends: a default pipeline that was installed again has a new id and the same
        lineage, so it stays one option. ``pipeline_id`` is one exact incarnation, the
        filter a pipeline's own canvas uses; nothing offers a list of those.

        SINGLE-VALUE, deliberately: ``runGroupId`` names ONE bin launch's group by
        construction, so there is no multi-select in front of it to drop selections
        from. ``correlationId`` (every run in one story), ``causeExecutionId`` (the runs
        one execution directly started) and ``rootExecutionId`` (a root's whole tree)
        are single for the same reason — they are how the correlation view reads.
        ``fanOutGroupId`` (the runs one Publish Event per Item step started) is single too. ``startTimeAfter``/``startTimeBefore`` are range bounds, not a set. See
        ``ExecutionFilters`` for the same list stated against the filter fields.

        SORTING: ``sort_by``/``sort_order`` plus two refinements the data grid sends.
        ``sort_nulls`` (``first``|``last``) places rows with no value for ``sort_by``,
        which only the nullable fields need — sorting by ``end_time`` ascending would
        otherwise lead with every still-running run. ``secondary_sort_by``/
        ``secondary_sort_order`` order ties in a low-cardinality primary. All five are
        clamped to allowlists in ``PipelineSearchClient`` and fall back rather than
        400, so an unknown value degrades to the default order instead of failing the
        page. Cursor stability does NOT depend on any of them: the search client
        always appends ``execution_id`` as a unique final sort clause.
        """
        ctx = get_current_context()
        includes = {part.strip() for part in (include or "").split(",") if part.strip()}
        if includes - {"produced"}:
            raise BadRequestError(
                f"Unknown include value(s): {', '.join(sorted(includes - {'produced'}))}. "
                "Allowed: produced"
            )
        if "produced" in includes and not asset_id:
            raise BadRequestError("include=produced requires assetId (asset-lens list)")

        filters = _filters_from_query(
            status=status,
            pipeline_id=pipeline_id,
            pipeline=pipeline,
            trigger_source=trigger_source,
            environment=environment,
            start_time_after=start_time_after,
            start_time_before=start_time_before,
            run_group_id=run_group_id,
            correlation_id=correlation_id,
            cause_execution_id=cause_execution_id,
            root_execution_id=root_execution_id,
            fan_out_group_id=fan_out_group_id,
        )

        try:
            search_client = PipelineSearchClient(tenant_id=ctx.tenant_id)
            items, next_cursor = search_client.search_executions(
                query=q,
                filters=filters,
                cursor=cursor,
                limit=page_size,
                sort_by=sort_by,
                sort_order=sort_order,
                sort_nulls=sort_nulls,
                secondary_sort_by=secondary_sort_by,
                secondary_sort_order=secondary_sort_order,
                asset_lens_ids={asset_id} if asset_id else None,
                include_test=include_test,
            )
        except SearchUnavailableError:
            return json_response(
                data=dict(_SEARCH_UNAVAILABLE_BODY), status_code=503, preserve_keys=_REF_PRESERVE
            )

        item_dicts = [asdict(item) for item in items]
        if "produced" in includes:
            _hydrate_produced(ctx.tenant_id, item_dicts)

        return paginated_response(
            items=item_dicts,
            next_cursor=next_cursor,
            has_more=next_cursor is not None,
            page_size=page_size,
        )


def register_execution_facets_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/executions/facets route on the given resolver.

    MUST be registered before ``/pipelines/executions/<executionId>`` — a literal
    path segment loses to a preceding wildcard route, and ``facets`` would be read as
    an execution id.
    """

    @app.get("/pipelines/executions/facets")
    @tracer.capture_method
    def execution_facets(
        q: str | None = Query(default=None),
        status: list[str] | None = Query(default=None),
        pipeline_id: list[str] | None = Query(default=None),
        pipeline: list[str] | None = Query(default=None),
        trigger_source: list[str] | None = Query(default=None),
        environment: list[str] | None = Query(default=None),
        start_time_after: str | None = Query(default=None, alias="startTimeAfter"),
        start_time_before: str | None = Query(default=None, alias="startTimeBefore"),
        asset_id: str | None = Query(default=None, alias="assetId"),
        run_group_id: str | None = Query(default=None, alias="runGroupId"),
        correlation_id: str | None = Query(default=None, alias="correlationId"),
        cause_execution_id: str | None = Query(default=None, alias="causeExecutionId"),
        root_execution_id: str | None = Query(default=None, alias="rootExecutionId"),
        fan_out_group_id: str | None = Query(default=None, alias="fanOutGroupId"),
        include_test: bool = Query(default=False),
    ):
        """List the distinct values available on each execution filter axis.

        This is what populates the Executions Hub's filter controls. It replaces
        deriving options from whichever rows happened to be loaded, which could only
        offer what had scrolled past and gave no counts — so a pipeline that ran once
        last week was undiscoverable, and the trigger/environment controls were
        free-text boxes that required knowing the exact stored token.

        ACCEPTS THE SAME FILTER PARAMS AS THE LIST, and they mean the same thing: the
        options describe the runs the caller would actually get. One exception, and it
        is the point of the endpoint — each axis is counted as if ITS OWN selection
        were not applied. Under the full filter set, an option the user has not picked
        always counts zero, so every sibling would read as unavailable and a
        multi-select could never grow past its first value.

        Tenant isolation, the ``assetId`` lens predicate and the ``is_test`` exclusion
        all apply exactly as they do on the list. An option list is a read: a value
        leaked into it would disclose that a pipeline exists just as surely as
        returning its rows would.

        Returns ``{"facets": [{"axis", "values": [{"value", "count", "label"}],
        "truncated"}]}``. The axis rides as a FIELD, not as a dict key, because the
        response boundary camelCases keys and would answer a ``?trigger_source=``
        query with a ``triggerSource`` group. ``label`` is present only where the
        value is not its own label — a pipeline's id carries its name — and
        ``truncated`` admits the bucket cap was hit rather than passing a partial list
        off as the whole set.
        """
        ctx = get_current_context()

        filters = _filters_from_query(
            status=status,
            pipeline_id=pipeline_id,
            pipeline=pipeline,
            trigger_source=trigger_source,
            environment=environment,
            start_time_after=start_time_after,
            start_time_before=start_time_before,
            run_group_id=run_group_id,
            correlation_id=correlation_id,
            cause_execution_id=cause_execution_id,
            root_execution_id=root_execution_id,
            fan_out_group_id=fan_out_group_id,
        )

        try:
            search_client = PipelineSearchClient(tenant_id=ctx.tenant_id)
            facets = search_client.facet_executions(
                query=q,
                filters=filters,
                asset_lens_ids={asset_id} if asset_id else None,
                include_test=include_test,
            )
        except SearchUnavailableError:
            return json_response(
                data=dict(_SEARCH_UNAVAILABLE_BODY), status_code=503, preserve_keys=_REF_PRESERVE
            )

        return json_response(
            data={
                "facets": [
                    {
                        "axis": facet.axis,
                        "values": [
                            # `label` is omitted rather than sent as null when the
                            # value is its own label, so the client's "no label" test
                            # is the field's absence in both cases.
                            {"value": v.value, "count": v.count}
                            if v.label is None
                            else {"value": v.value, "count": v.count, "label": v.label}
                            for v in facet.values
                        ],
                        "truncated": facet.truncated,
                    }
                    for facet in facets
                ]
            },
            preserve_keys=_REF_PRESERVE,
        )
