"""``/indexes/vector-routes`` — the logical routing layer (L1) API.

This is the surface writers actually use: a producer addresses a **logical alias**
and never a physical index, so a rebuild, a re-shard or a backend swap is an edit to
a route's targets rather than a change to every caller.

Route registration order is significant. ``/indexes/vector-routes/resolve`` is a
static path and MUST be imported before ``/indexes/vector-routes/<route_id>``, or
``resolve`` binds as a route id and the resolve endpoint 404s looking for a route
called "resolve". ``api/handler.py`` pins the order and a test pins that.
"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger
from domain.taxonomy import Granularity, Modality, Representation
from domain.vector_route import VectorRoute, validate_route_against_indexes
from handler import app, tracer
from infra.vector_index_repository import VectorIndexRepository
from infra.vector_route_repository import VectorRouteRepository
from vector_models import (
    ReplaceTargetsRequest,
    VectorRouteRequest,
    VectorRouteResponse,
)

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, ValidationError
from shared_utilities.id_utils import new_id
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)

_routes = VectorRouteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))
_indexes = VectorIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

_READ = "platform.indexes:read"
_MANAGE = "platform.indexes:manage"


def _require(permission: str) -> None:
    ctx = get_current_context()
    if not ctx.has_permission(permission):
        raise ForbiddenError(f"Requires {permission} permission")


# ---------------------------------------------------------------------------
# Resolve — registered FIRST, see the module docstring
# ---------------------------------------------------------------------------


@app.get("/indexes/vector-routes/resolve")
@tracer.capture_method
def resolve_vector_route():
    """Resolve a selector to exactly one route.

    Query parameters, which must be supplied **left to right**:
        modality (required), representation, granularity, dimension.

    A gap — modality plus dimension with no representation — is a 400. The composite
    sort key this resolves against cannot express a gap, and faking it with a filter
    turns a key lookup into a partition scan whose cost arrives silently at whatever
    scale the tenant reaches.

    **Ambiguity is a 409, not a tie-break.** The behaviour this replaces sorted on
    ``(not is_default, not is_system, created_at)`` and took the first — resolving a
    registry mistake by *write order*, so nobody learned the registry was ambiguous
    until vectors were already in the wrong graph. The 409 lists every candidate with
    its dimension so the caller can retry precisely.

    Nothing is substituted for a near miss either: a broader selector would return a
    route into a different vector space, whose neighbours look entirely plausible.

    Raises:
        ValidationError: A gap in the selector, or an unknown taxonomy value.
        RouteNotFoundError: Nothing matched (404).
        RouteAmbiguousError: Several matched with no single default (409).
    """
    _require(_READ)
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    modality = (params.get("modality") or "").strip().lower()
    if not modality:
        raise ValidationError("modality query parameter is required", field="modality")

    representation = (params.get("representation") or "").strip().lower() or None
    granularity = (params.get("granularity") or "").strip().lower() or None
    raw_dimension = (params.get("dimension") or "").strip() or None
    embedding_space = (params.get("embeddingSpace") or "").strip().lower() or None

    _assert_known("modality", modality, {m.value for m in Modality})
    if representation:
        _assert_known("representation", representation, {r.value for r in Representation})
    if granularity:
        _assert_known("granularity", granularity, {g.value for g in Granularity})

    dimension: int | None = None
    if raw_dimension is not None:
        try:
            dimension = int(raw_dimension)
        except ValueError as exc:
            raise ValidationError(
                f"dimension must be an integer; received '{raw_dimension}'",
                field="dimension",
            ) from exc

    try:
        route = _routes.resolve(
            ctx.tenant_id,
            modality=modality,
            representation=representation,
            granularity=granularity,
            dimension=dimension,
            embedding_space=embedding_space,
        )
    except ValueError as exc:
        # `route_selector_prefix` raises a plain ValueError for a left-to-right gap.
        # Surfaced as a 400 naming the rule rather than a 500.
        if "left to right" in str(exc):
            raise ValidationError(str(exc)) from exc
        raise

    logger.info(
        "Resolved vector route",
        extra={"alias": route.alias, "dimension": route.dimension},
    )
    return json_response(
        data=VectorRouteResponse.from_domain(route).model_dump(mode="json", by_alias=True)
    )


def _assert_known(field: str, value: str, allowed: set[str]) -> None:
    """Reject a taxonomy value outside its closed vocabulary."""
    if value not in allowed:
        raise ValidationError(
            f"{field} must be one of {sorted(allowed)}; received '{value}'", field=field
        )


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


@app.get("/indexes/vector-routes")
@tracer.capture_method
def list_vector_routes():
    """List the tenant's routes."""
    _require(_READ)
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    records, cursor = _routes.list_routes(
        ctx.tenant_id,
        limit=parse_page_size(params, "limit", default=50, maximum=100),
        cursor=params.get("cursor") or None,
    )
    return json_response(
        data={
            "items": [
                VectorRouteResponse.from_domain(r).model_dump(mode="json", by_alias=True)
                for r in records
            ],
            "pagination": {
                "nextCursor": cursor,
                "hasMore": cursor is not None,
                "pageSize": len(records),
            },
        }
    )


@app.get("/indexes/vector-routes/<route_id>")
@tracer.capture_method
def get_vector_route(route_id: str):
    """Fetch one route record."""
    _require(_READ)
    ctx = get_current_context()
    route = _routes.get_route(ctx.tenant_id, route_id)
    return json_response(
        data=VectorRouteResponse.from_domain(route).model_dump(mode="json", by_alias=True)
    )


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


@app.post("/indexes/vector-routes")
@tracer.capture_method
def create_vector_route():
    """Create a logical route.

    Referential integrity is checked **before** the write: every target must name an
    existing index, and a ``single``-strategy route's targets must share the route's
    declared dimension. Catching that here rather than at the first write is the
    difference between a config error and a half-written batch.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    body = parse_request_body(app, VectorRouteRequest)

    route = VectorRoute.model_validate(
        {
            "route_id": f"vroute-{new_id()}",
            "alias": body.alias,
            "name": body.name or body.alias,
            "modality": body.modality.value,
            "representation": body.representation.value,
            "granularity": body.granularity.value,
            "dimension": body.dimension,
            "embedding_space": body.embeddingSpace,
            "is_default": body.isDefault,
            "targets": [
                {
                    "index_id": t.indexId,
                    "target_kind": t.targetKind.value,
                    "read_target": t.readTarget,
                    "write_target": t.writeTarget,
                    "role": t.role.value,
                    "weight": t.weight,
                }
                for t in body.targets
            ],
            "write_index_id": body.writeIndexId,
            "query_strategy": body.queryStrategy.value,
            "status": "active",
            "is_system": False,
            "created_by": ctx.user_id,
        }
    )

    _validate_targets_exist(ctx.tenant_id, route)
    _assert_no_conflicting_default(ctx.tenant_id, route)

    created = _routes.put_route(route, tenant_id=ctx.tenant_id)
    logger.info("Created vector route", extra={"alias": created.alias})
    return json_response(
        data=VectorRouteResponse.from_domain(created).model_dump(mode="json", by_alias=True),
        status_code=201,
    )


@app.put("/indexes/vector-routes/<route_id>/targets")
@tracer.capture_method
def replace_targets(route_id: str):
    """Repoint a route — the cutover primitive.

    ``targets``, ``writeIndexId`` and ``queryStrategy`` move in one write because they
    are one decision. Repointing targets in a separate call from ``writeIndexId``
    leaves a window in which the route names a write target that is no longer among
    its targets, and a writer arriving then has nowhere valid to go.

    A system route IS repointable: that is how an operator performs a rebuild on a
    seeded index. The seeder's version guard means the repoint survives the next
    deploy rather than being silently reverted.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    body = parse_request_body(app, ReplaceTargetsRequest)

    existing = _routes.get_route(ctx.tenant_id, route_id)
    targets = [
        {
            "index_id": t.indexId,
            "target_kind": t.targetKind.value,
            "read_target": t.readTarget,
            "write_target": t.writeTarget,
            "role": t.role.value,
            "weight": t.weight,
        }
        for t in body.targets
    ]

    # Validate the RESULT, not the request: a repoint that would break invariant 2
    # (a write target that cannot be written) or the single-strategy rule must fail
    # before the write, not on the read-back afterwards.
    candidate = VectorRoute.model_validate(
        {
            **existing.model_dump(),
            "targets": targets,
            "write_index_id": body.writeIndexId,
            "query_strategy": body.queryStrategy.value,
        }
    )
    _validate_targets_exist(ctx.tenant_id, candidate)

    updated = _routes.replace_targets(
        ctx.tenant_id,
        route_id,
        targets=targets,
        write_index_id=body.writeIndexId,
        query_strategy=body.queryStrategy.value,
        expected_version=body.version,
        updated_by=ctx.user_id,
    )
    logger.info(
        "Repointed vector route",
        extra={"alias": updated.alias, "write_index_id": updated.write_index_id},
    )
    return json_response(
        data=VectorRouteResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )


@app.delete("/indexes/vector-routes/<route_id>")
@tracer.capture_method
def disable_vector_route(route_id: str):
    """Disable a route — never a hard delete.

    A disabled route stops resolving but keeps its mapping readable, so "what did
    this used to point at?" stays answerable. A system route is refused, for the same
    reason a system index is: it is re-seeded on every deploy, so the deletion would
    be silently undone.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    existing = _routes.get_route(ctx.tenant_id, route_id)

    if existing.is_system:
        raise ForbiddenError(
            f"vector route '{route_id}' is a system route and cannot be deleted. "
            "System routes are re-seeded on every deploy, so a deletion here would be "
            "silently undone — disable it by repointing its targets instead."
        )

    disabled = _routes.set_status(
        ctx.tenant_id,
        route_id,
        "disabled",
        expected_version=existing.version,
        updated_by=ctx.user_id,
    )
    return json_response(
        data=VectorRouteResponse.from_domain(disabled).model_dump(mode="json", by_alias=True),
        status_code=202,
    )


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _validate_targets_exist(tenant_id: str, route: VectorRoute) -> None:
    """Invariants 1 and 5 — the two that need the index registry.

    Raises:
        ValidationError: A target names an unknown index, or a geometry disagrees.
    """
    from shared_utilities.exceptions import NotFoundError

    resolved: dict[str, object] = {}
    for target in route.targets:
        try:
            resolved[target.index_id] = _indexes.get_index(tenant_id, target.index_id)
        except NotFoundError as exc:
            raise ValidationError(
                f"route target '{target.index_id}' does not exist. A route resolving to "
                "a nonexistent index fails at the first write, long after the typo.",
                field="targets",
            ) from exc

    try:
        validate_route_against_indexes(route, resolved)
    except ValueError as exc:
        raise ValidationError(str(exc), field="targets") from exc


def _assert_no_conflicting_default(tenant_id: str, route: VectorRoute) -> None:
    """Invariant 3 — at most one default per 3-part selector.

    Enforced at create time because the alternative is discovering it at resolve
    time as a 409, by which point a producer is already blocked.

    Raises:
        ValidationError: Another active default already claims this 3-tuple.
    """
    if not route.is_default:
        return

    siblings = _routes.find_by_selector(
        tenant_id,
        modality=route.modality,
        representation=route.representation,
        granularity=route.granularity,
    )
    conflicting = [s for s in siblings if s.is_default and s.route_id != route.route_id]
    if conflicting:
        raise ValidationError(
            f"route '{conflicting[0].alias}' is already the default for "
            f"({route.modality}, {route.representation}, {route.granularity}). Two "
            "defaults on one selector would make an underspecified resolve ambiguous — "
            "clear the other one first, or create this route non-default and address it "
            "by dimension.",
            field="isDefault",
        )
