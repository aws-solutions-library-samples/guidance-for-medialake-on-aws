"""Vector DATA plane — write and delete embeddings through a logical route alias.

    POST   /indexes/vector-routes/<alias>/vectors
    DELETE /indexes/vector-routes/<alias>/vectors?assetId=…[&keys=…]

Both gated on ``platform.indexes:write``. The verb is what separates data from
configuration in this namespace: a pipeline execution role holds ``write`` and can
land vectors while being unable to repoint a route out from under another writer
(``manage``).

**Callers address the alias, never a physical index.** That is the entire reason the
route layer exists, and it is what makes a rebuild, a re-shard or a backend swap an
edit to one route record rather than a change to every producer. The alias is also
the only semantic surface left in the plane now that physical names are generic
(``vec-osm-0001-r001``).

Validation is front-loaded: the route, the writable target, the target index's
status, and every vector's width and metadata size are all checked before a single
vector reaches a backend. A rejected batch therefore writes **nothing**, rather than
writing a partial batch that a later read cannot distinguish from a complete one.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

from aws_lambda_powertools import Logger
from domain.vector_index import IndexStatus
from domain.vector_route import RouteTarget, VectorRoute
from domain.vectors import (
    VectorMetadataTooLargeError,
    VectorValidationError,
    normalize_vector_records,
)
from handler import app, tracer
from infra.vector_index_repository import VectorIndexRepository
from infra.vector_route_repository import VectorRouteRepository
from infra.vector_store import (
    MAX_DELETE_KEYS,
    VectorStoreError,
    delete_asset_vectors,
    delete_vector_keys,
    put_vectors,
    query_vectors,
)

from models import PutVectorsRequest, QueryVectorsRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    UnprocessableEntityError,
    ValidationError,
)

logger = Logger(child=True)

_routes = VectorRouteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))
_indexes = VectorIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

_WRITE = "platform.indexes:write"
_READ = "platform.indexes:read"


def _require_write() -> None:
    ctx = get_current_context()
    if not ctx.has_permission(_WRITE):
        raise ForbiddenError(f"Requires {_WRITE} permission")


def _require_read() -> None:
    """A vector query is a READ. Gating it on ``:write`` would mean a search-only
    principal needed write standing to search, which is how a read surface ends up
    handing out write capability."""
    ctx = get_current_context()
    if not ctx.has_permission(_READ):
        raise ForbiddenError(f"Requires {_READ} permission")


def _write_target(route: VectorRoute) -> RouteTarget:
    """The one target a write goes to, taken from ``write_index_id``.

    EXPLICIT rather than "the target whose role permits writes". Deriving it is
    correct exactly until two targets do — which is the normal state during a
    cutover — at which point writes split silently across two graphs and neither is
    complete.
    """
    if not route.write_index_id:
        raise ConflictError(
            f"Vector route '{route.route_id}' has no write_index_id; it is a read-only "
            "query view and cannot accept writes"
        )

    matches = [t for t in route.targets if t.index_id == route.write_index_id]
    if not matches:
        raise ConflictError(
            f"Vector route '{route.route_id}' names write_index_id "
            f"'{route.write_index_id}' but has no target for it; repoint the route's "
            "targets before writing"
        )
    if len(matches) > 1:
        raise ConflictError(
            f"Vector route '{route.route_id}' has {len(matches)} targets for "
            f"write_index_id '{route.write_index_id}'; a write must have one destination"
        )
    return matches[0]


def _assert_target_index_active(tenant_id: str, target: RouteTarget) -> int:
    """Refuse the write unless the target's index record is ``active``.

    A non-active index either has no physical index yet (``declared`` /
    ``provisioning`` / ``failed``) or is on its way out (``retiring`` / ``retired``).
    The second case is the dangerous one: the physical index may still exist, so the
    write SUCCEEDS against something scheduled for deletion, and the vectors
    disappear later with no error anywhere.

    Returns:
        The index's declared dimension, for the width check.
    """
    record = _indexes.get_index(tenant_id, target.index_id)
    if record.status != IndexStatus.ACTIVE.value:
        raise ConflictError(
            f"Vector index '{target.index_id}' is '{record.status}', not 'active'; "
            "vectors can only be written to an active index"
        )
    return record.geometry.dimension


@app.post("/indexes/vector-routes/<alias>/vectors")
@tracer.capture_method
def put_route_vectors(alias: str):
    """Write embedding vectors through a route alias.

    Args:
        alias: The logical route alias (e.g. ``video-visual-segment``).

    Returns:
        ``{"data": {"alias", "routeId", "indexId", "writeTarget", "written"}}``.

    Raises:
        ForbiddenError: Caller lacks ``platform.indexes:write``.
        RouteNotFoundError: No active route carries this alias (404).
        ConflictError: The route has no single writable target, the target index is
            not active, or a backend rejected the write.
        UnprocessableEntityError: A vector or its metadata is unusable.
    """
    _require_write()
    body = parse_request_body(app, PutVectorsRequest)
    ctx = get_current_context()

    route = _routes.find_by_alias(ctx.tenant_id, alias)
    target = _write_target(route)
    expected_dimension = _assert_target_index_active(ctx.tenant_id, target)

    raw_vectors = [item.model_dump(by_alias=False) for item in body.vectors]
    try:
        records = normalize_vector_records(
            raw_vectors,
            # OpenSearch has no filterable-metadata budget, so applying the S3
            # Vectors 2 KB cap there would reject writes the backend accepts.
            enforce_filterable_limit=target.target_kind == "s3_vector_index",
        )
    except (VectorMetadataTooLargeError, VectorValidationError) as exc:
        raise UnprocessableEntityError(str(exc)) from exc

    offenders = [r.key for r in records if len(r.vector) != expected_dimension]
    if offenders:
        sample = ", ".join(offenders[:3])
        more = f" and {len(offenders) - 3} more" if len(offenders) > 3 else ""
        raise UnprocessableEntityError(
            f"{len(offenders)} of {len(records)} vectors do not match index "
            f"'{target.index_id}' dimension {expected_dimension}: {sample}{more}"
        )

    # Stamp ingestion time server-side so provenance cannot be backdated by a caller
    # and is present even when a producer omits it.
    ingested_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    for record in records:
        record.non_filterable_metadata.setdefault("embedded_at", ingested_at)

    try:
        written = put_vectors(target=target, records=records)
    except VectorStoreError as exc:
        raise ConflictError(str(exc)) from exc

    logger.info(
        "Vectors written",
        extra={
            "alias": alias,
            "route_id": route.route_id,
            "index_id": target.index_id,
            "written": written,
        },
    )

    return json_response(
        data={
            "alias": route.alias,
            "routeId": route.route_id,
            "indexId": target.index_id,
            "writeTarget": target.write_target,
            "written": written,
        }
    )


@app.delete("/indexes/vector-routes/<alias>/vectors")
@tracer.capture_method
def delete_route_vectors(alias: str):
    """Delete every vector belonging to one asset, or chosen keys of it, through a route alias.

    ``assetId`` is **required**. An absent ``assetId`` with a permissive default is a
    whole-index wipe, so it is a 400 rather than a broad delete — carried over from
    the retired implementation, which got this right.

    ``keys`` (comma-separated, at most ``MAX_DELETE_KEYS``) narrows the delete to those
    vectors of the asset, and only those carrying the caller's tenant: a writer that
    stored some of an asset's vectors can take back exactly those. Every key must be
    the asset id or start with ``{assetId}#``.

    Args:
        alias: The logical route alias.

    Returns:
        ``{"data": {"alias", "routeId", "indexId", "assetId", "deleted"}}``, plus
        ``keys`` (how many were named) for a keyed delete.

    Raises:
        ForbiddenError: Caller lacks ``platform.indexes:write``.
        ValidationError: ``assetId`` was not supplied, or a key is not the asset's.
        RouteNotFoundError: No active route carries this alias (404).
        ConflictError: The route has no single writable target, the target index is
            not active, or a backend rejected the delete.
    """
    _require_write()
    ctx = get_current_context()

    params = app.current_event.query_string_parameters or {}
    asset_id = str(params.get("assetId") or "").strip()
    if not asset_id:
        raise ValidationError(
            "assetId is required; deleting without it would remove every vector in the index",
            field="assetId",
        )
    keyed = "keys" in params
    keys = [k.strip() for k in str(params.get("keys") or "").split(",") if k.strip()]
    if keyed:
        if not keys:
            raise ValidationError("keys is present but names no key", field="keys")
        if len(keys) > MAX_DELETE_KEYS:
            raise ValidationError(f"at most {MAX_DELETE_KEYS} keys per delete", field="keys")
        stray = [k for k in keys if k != asset_id and not k.startswith(f"{asset_id}#")]
        if stray:
            raise ValidationError(
                f"key {stray[0]!r} is not a vector of asset {asset_id!r}", field="keys"
            )

    route = _routes.find_by_alias(ctx.tenant_id, alias)
    target = _write_target(route)
    # Deleting requires the same standing as writing — it is the replace half of a
    # re-embed — so the same active-index gate applies.
    _assert_target_index_active(ctx.tenant_id, target)

    try:
        if keyed:
            deleted = delete_vector_keys(
                target=target, asset_id=asset_id, keys=keys, tenant_id=ctx.tenant_id
            )
        else:
            deleted = delete_asset_vectors(target=target, asset_id=asset_id)
    except VectorStoreError as exc:
        raise ConflictError(str(exc)) from exc

    logger.info(
        "Vectors deleted",
        extra={
            "alias": alias,
            "route_id": route.route_id,
            "index_id": target.index_id,
            "asset_id": asset_id,
            "keys": len(keys) if keyed else None,
            "deleted": deleted,
        },
    )

    data = {
        "alias": route.alias,
        "routeId": route.route_id,
        "indexId": target.index_id,
        "assetId": asset_id,
        "deleted": deleted,
    }
    if keyed:
        data["keys"] = len(keys)
    return json_response(data=data)


@app.post("/indexes/vector-routes/<alias>/query")
@tracer.capture_method
def query_route_vectors(alias: str):
    """Nearest neighbours for a query vector, through a route alias.

    A POST rather than a GET because the body carries a 512-float vector: that does
    not fit a query string at any realistic dimension, and a GET whose semantics
    depend on a body is worse than a POST that admits it. It is nonetheless a READ
    — gated on ``platform.indexes:read``, never ``:write``.

    Reads address each target's ``read_target``, which is what makes a revision
    cutover invisible here: the route is repointed and the same call reaches the new
    index.

    The route's ``query_strategy`` decides fan-out. ``single`` queries the write-side
    target only; a fan-out merges every target on MAX score, which for this
    platform's sibling indexes is exact rather than approximate — they share one
    joint cosine space, so their scores are directly comparable (see
    :func:`infra.vector_store.query_vectors`).

    The dimension is checked against the target index's DECLARED geometry before the
    backend is touched. Without that, a width mismatch reaches OpenSearch as a
    perfectly well-formed k-NN query that simply matches nothing — the failure mode
    that looks like "semantic search returns no results" and has no error anywhere.

    Args:
        alias: The logical route alias (e.g. ``video-visual-segment``).

    Returns:
        ``{"data": {"alias", "routeId", "strategy", "dimension", "hits": [...]}}``
        with hits ordered by descending score.

    Raises:
        ForbiddenError: Caller lacks ``platform.indexes:read``.
        RouteNotFoundError: No active route carries this alias (404).
        UnprocessableEntityError: The query vector's width does not match the index.
        ConflictError: The route has no addressable target, or a backend rejected
            the query.
    """
    _require_read()
    ctx = get_current_context()
    body = parse_request_body(app, QueryVectorsRequest)

    route = _routes.find_by_alias(ctx.tenant_id, alias)
    if not route.targets:
        raise ConflictError(
            f"Vector route '{route.route_id}' has no targets; its index has not "
            "finished provisioning"
        )

    # Compare against the route's own declared width. Every target behind one route
    # shares it — that invariant is enforced when the route is authored — so the
    # route is the right place to read it from, and it costs no index lookup.
    if route.dimension and len(body.vector) != route.dimension:
        raise UnprocessableEntityError(
            f"Query vector has {len(body.vector)} dimensions but route "
            f"'{route.alias}' addresses {route.dimension}-dimensional indexes. A "
            "mismatched width does not error inside OpenSearch — it matches nothing "
            "— so it is refused here. Embed the query with the model the index was "
            "built with."
        )

    try:
        hits = query_vectors(
            targets=list(route.targets),
            vector=list(body.vector),
            k=body.k,
            tenant_id=ctx.tenant_id,
            asset_ids=list(body.asset_ids) or None,
            strategy=route.query_strategy,
        )
    except VectorStoreError as exc:
        raise ConflictError(str(exc)) from exc

    logger.info(
        "Vector query served",
        extra={
            "alias": route.alias,
            "route_id": route.route_id,
            "strategy": route.query_strategy,
            "k": body.k,
            "hits": len(hits),
        },
    )

    return json_response(
        data={
            "alias": route.alias,
            "routeId": route.route_id,
            "strategy": route.query_strategy,
            "dimension": route.dimension,
            "hits": [
                {
                    "key": hit.key,
                    "score": hit.score,
                    "assetId": hit.asset_id,
                    "segmentId": hit.segment_id,
                    "representationId": hit.representation_id,
                    "startMs": hit.start_ms,
                    "endMs": hit.end_ms,
                    "startSeconds": hit.start_seconds,
                    "endSeconds": hit.end_seconds,
                    "representation": hit.representation,
                    "modality": hit.modality,
                    "granularity": hit.granularity,
                    "indexId": hit.index_id,
                }
                for hit in hits
            ],
        }
    )
