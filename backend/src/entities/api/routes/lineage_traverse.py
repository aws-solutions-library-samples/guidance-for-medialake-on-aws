"""GET /entities/lineage/traverse — derivation-tree traversal.

The explorer's bounded walk over the run-graph, in both directions, with
per-vertex access honesty. The non-recursive provenance read
(``routes/provenance.py``) is untouched — this route owns traversal.

Query parameters:
    representationId: seed representation (required).
    direction: ``upstream`` | ``downstream`` | ``both`` (default upstream).
    depth: hops from the seed (default 3, server-capped at 5 → 400 on exceed).
    pageSize: vertex budget per request (default 100, capped at 200 → 400).
    includeTest: "true" to include is_test runs (excluded by default).

Guardrails: depth/page caps live in ``infra/constants.py`` and
are enforced server-side with 400 responses; within-cap traversals that hit
the vertex budget degrade to honest truncation (``truncated: true``), never
a timeout or error. BFS is cycle-safe (visited set). Every vertex carries
its event-derived timestamps verbatim (fidelity — the tree never tells a
prettier story than the events).

Access honesty: representations are checked with
asset-read; run vertices with pipeline view; unreadable vertices return as
``{redacted: true}`` stubs with their edges intact — cardinality always
honest, never omissions, never a whole-query 403 past the seed gate.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.asset_access import can_read_asset, can_view_run
from domain.lineage_traversal import NeighborRecord, traverse
from handler import app, tracer
from infra.constants import (
    TRAVERSAL_DEFAULT_DEPTH,
    TRAVERSAL_DEFAULT_PAGE_SIZE,
    TRAVERSAL_MAX_DEPTH,
    TRAVERSAL_MAX_PAGE_SIZE,
)
from infra.lineage_traversal_gateway import LineageTraversalGateway

from shared_utilities import get_current_context, json_response
from shared_utilities.api_helpers import error_response

_gateway = LineageTraversalGateway()

_VALID_DIRECTIONS = ("upstream", "downstream", "both")


def _parse_bounded_int(raw: str | None, default: int, cap: int, name: str) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise BadRequestError(f"{name} must be an integer") from None
    if value < 1:
        raise BadRequestError(f"{name} must be >= 1")
    if value > cap:
        # Cap exceedance is an explicit 400, not a silent clamp.
        raise BadRequestError(f"{name} exceeds the server cap of {cap}")
    return value


def _is_readable(ctx):
    """Per-vertex access check: asset-read for representations, pipeline
    view for run vertices (access honesty)."""

    def _check(vertex_label: str, props: dict) -> bool:
        if vertex_label == "Representation":
            return can_read_asset(ctx, props.get("asset_id", ""))
        # NodeRun / PipelineRun — pipeline view. NodeRun vertices don't
        # carry pipeline_id directly in all projections; fall back to the
        # run's own pipeline attribution and fail closed when absent.
        return can_view_run(ctx, props.get("pipeline_id", "") or props.get("node_run_id", ""))

    return _check


@app.get("/entities/lineage/traverse")
@tracer.capture_method
def traverse_lineage():
    """Bounded derivation-tree traversal from one representation."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    representation_id = params.get("representationId", "")
    if not representation_id:
        raise BadRequestError("representationId is required")

    direction = params.get("direction", "upstream")
    if direction not in _VALID_DIRECTIONS:
        raise BadRequestError(f"direction must be one of: {', '.join(_VALID_DIRECTIONS)}")

    max_depth = _parse_bounded_int(
        params.get("depth"), TRAVERSAL_DEFAULT_DEPTH, TRAVERSAL_MAX_DEPTH, "depth"
    )
    page_size = _parse_bounded_int(
        params.get("pageSize"),
        TRAVERSAL_DEFAULT_PAGE_SIZE,
        TRAVERSAL_MAX_PAGE_SIZE,
        "pageSize",
    )
    include_test = str(params.get("includeTest", "")).lower() == "true"

    seed_props = _gateway.get_seed(representation_id, tenant_id=ctx.tenant_id)
    if seed_props is None:
        raise NotFoundError(f"Representation {representation_id} not found")

    # Whole-query gate mirrors the provenance read: asset-read on the seed.
    if not can_read_asset(ctx, seed_props.get("asset_id", "")):
        return error_response(
            403, "FORBIDDEN", "Not authorized to read this representation's asset"
        )

    seed_id = seed_props.get("id") or representation_id
    is_readable = _is_readable(ctx)

    directions = ["upstream", "downstream"] if direction == "both" else [direction]

    vertices_by_id: dict[str, dict] = {}
    edges: list[dict] = []
    seen_edges: set[tuple[str, str, str]] = set()
    truncated = False
    max_depth_reached = 0

    for d in directions:

        def _neighbor_fn(frontier_ids: list[str], _d=d) -> list[NeighborRecord]:
            return _gateway.neighbors(frontier_ids, tenant_id=ctx.tenant_id, direction=_d)

        result = traverse(
            seed_id,
            _neighbor_fn,
            max_depth=max_depth,
            vertex_budget=page_size,
            is_readable=is_readable,
            include_test=include_test,
            seed_label="Representation",
            seed_props=seed_props,
        )
        truncated = truncated or result.truncated
        max_depth_reached = max(max_depth_reached, result.max_depth_reached)
        for vertex in result.vertices:
            record = vertex.to_dict()
            if d == "downstream" and vertex.depth > 0:
                record["depth"] = vertex.depth  # depths are positive per direction
                record["direction"] = "downstream"
            elif vertex.depth > 0:
                record["direction"] = "upstream"
            existing = vertices_by_id.get(vertex.vertex_id)
            # Keep the first (BFS-shallowest) record per vertex; the seed
            # appears once at depth 0.
            if existing is None:
                vertices_by_id[vertex.vertex_id] = record
        for edge in result.edges:
            key = (edge.from_id, edge.to_id, edge.label)
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append(edge.to_dict())

    return json_response(
        data={
            "seed_representation_id": representation_id,
            "direction": direction,
            "depth": max_depth,
            "max_depth_reached": max_depth_reached,
            "truncated": truncated,
            "vertices": list(vertices_by_id.values()),
            "edges": edges,
        }
    )
