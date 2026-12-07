"""``/indexes/vector-indexes`` — the vector index registry (L2) API.

Every route is gated on ``platform.indexes:read`` or ``platform.indexes:manage``.
The split is by verb, not by a second namespace: configuration authority is
``manage``, and a pipeline role holding only ``platform.indexes:write`` (the data
plane, in ``vector_routes.py``) can land vectors while being unable to declare,
revise, repoint or retire anything.

Two refusals here are the substance of the module:

* **Geometry is not patchable.** Every geometry field is creation-time-only in
  OpenSearch, so ``PATCH`` cannot reach it and a change goes through
  ``POST /revisions``, which mints a new concrete index.
* **A system record cannot be deleted, at the route AND in the worker.**
  Undeletability enforced only in an HTTP handler is bypassable by anything that
  reaches the record another way.
"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger
from domain.taxonomy import slug_is_valid, space_type_for
from domain.vector_index import IndexStatus, VectorIndex
from handler import app, tracer
from infra.vector_index_repository import VectorIndexRepository
from infra.vector_mappings import index_placement
from infra.vector_route_repository import VectorRouteRepository
from vector_models import (
    DeclareVectorIndexRequest,
    MintRevisionRequest,
    UpdateVectorIndexRequest,
    VectorIndexResponse,
)

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ConflictError, ForbiddenError, ValidationError
from shared_utilities.id_utils import new_id
from shared_utilities.pagination import parse_page_size

logger = Logger(child=True)

_repository = VectorIndexRepository(os.environ.get("CONFIG_TABLE_NAME", ""))
_routes = VectorRouteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))

_READ = "platform.indexes:read"
_MANAGE = "platform.indexes:manage"

#: Statuses from which an index may be retired through the API.
#:
#: ``provisioning`` is excluded deliberately: the provisioner is mid-flight, and
#: retiring underneath it would leave a physical index nothing references.
_RETIRABLE = frozenset({IndexStatus.ACTIVE.value, IndexStatus.DRAINING.value})


def _require(permission: str) -> None:
    """Gate a route, naming the permission the caller lacks."""
    ctx = get_current_context()
    if not ctx.has_permission(permission):
        raise ForbiddenError(f"Requires {permission} permission")


def _bucket_name() -> str:
    return os.environ.get("S3_VECTOR_BUCKET_NAME", "")


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


@app.get("/indexes/vector-indexes")
@tracer.capture_method
def list_vector_indexes():
    """List the tenant's vector indexes.

    Query parameters:
        status: optional; served from GSI1 rather than filtered.
        backend: optional; a filter, since it is in no key.
        limit / cursor: pagination.
    """
    _require(_READ)
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    records, cursor = _repository.list_indexes(
        ctx.tenant_id,
        status=(params.get("status") or "").strip() or None,
        backend=(params.get("backend") or "").strip() or None,
        limit=parse_page_size(params, "limit", default=50, maximum=100),
        cursor=params.get("cursor") or None,
    )

    return json_response(
        data={
            "items": [
                VectorIndexResponse.from_domain(r).model_dump(mode="json", by_alias=True)
                for r in records
            ],
            "pagination": {
                "nextCursor": cursor,
                "hasMore": cursor is not None,
                "pageSize": len(records),
            },
        }
    )


@app.get("/indexes/vector-indexes/<index_id>")
@tracer.capture_method
def get_vector_index(index_id: str):
    """Fetch one vector index record."""
    _require(_READ)
    ctx = get_current_context()
    record = _repository.get_index(ctx.tenant_id, index_id)
    return json_response(
        data=VectorIndexResponse.from_domain(record).model_dump(mode="json", by_alias=True)
    )


# ---------------------------------------------------------------------------
# Declare
# ---------------------------------------------------------------------------


@app.post("/indexes/vector-indexes")
@tracer.capture_method
def declare_vector_index():
    """Declare a new vector index.

    The record lands as ``declared``, **not** ``active``: the physical index does
    not exist until the provisioner creates it, and a record claiming ``active``
    first is a resolvable row pointing at nothing — precisely the
    ``default-sys-vector-text`` defect this plane replaces.

    The ordinal is allocated server-side from a monotonic, never-reused counter.
    A caller-chosen ordinal would let two indexes claim one physical address.

    Raises:
        ForbiddenError: Caller lacks ``platform.indexes:manage``.
        ValidationError: The slug disagrees with its taxonomy, or the metric is not
            supported by the requested backend.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    body = parse_request_body(app, DeclareVectorIndexRequest)

    if not slug_is_valid(body.slug, body.modality, body.representation, body.granularity):
        raise ValidationError(
            f"slug '{body.slug}' does not match its taxonomy. A slug must start with "
            f"'{body.modality}-{body.representation}-{body.granularity}' (a duplicate "
            "leading segment collapses), optionally followed by a discriminator — so a "
            "route named for one vector space cannot point at another.",
            field="slug",
        )

    # Resolve the metric NOW rather than at provision time. `space_type_for` raises
    # for a metric OpenSearch cannot express, and `s3_distance_for` for one S3
    # Vectors cannot — a declaration that can never be provisioned should fail here,
    # not in a Custom Resource an hour later.
    _assert_metric_supported(body.geometry.similarityMetric, body.backend)

    ordinal = _repository.allocate_ordinal(ctx.tenant_id)
    declaration = {
        "index_id": f"vidx-{new_id()}",
        "ordinal": ordinal,
        "slug": body.slug,
        "name": body.name,
        "description": body.description,
        "modality": body.modality.value,
        "representation": body.representation.value,
        "granularity": body.granularity.value,
        "embedding_space": body.embeddingSpace,
        "geometry": {
            "dimension": body.geometry.dimension,
            "similarity_metric": body.geometry.similarityMetric.value,
            "engine": body.geometry.engine,
            "method": body.geometry.method,
            "parameters": body.geometry.parameters,
        },
        "backend": body.backend,
        "revision": 1,
        "shards": body.shards,
        "replicas": body.replicas,
    }
    record = VectorIndex.model_validate(
        {
            **{k: v for k, v in declaration.items() if k not in {"shards", "replicas"}},
            **index_placement(declaration, bucket_name=_bucket_name()),
            "status": IndexStatus.DECLARED.value,
            "is_system": False,
            "provisioning_mode": "admin",
            "created_by": ctx.user_id,
        }
    )

    created = _repository.put_index(record, tenant_id=ctx.tenant_id)
    logger.info(
        "Declared vector index",
        extra={"index_id": created.index_id, "ordinal": ordinal, "slug": created.slug},
    )
    return json_response(
        data=VectorIndexResponse.from_domain(created).model_dump(mode="json", by_alias=True),
        status_code=201,
    )


def _assert_metric_supported(metric, backend: str) -> None:
    """Reject a metric the requested backend cannot express.

    Raises:
        ValidationError: The pairing is impossible.
    """
    from domain.taxonomy import TaxonomyError, s3_distance_for

    try:
        if backend == "s3_vector":
            s3_distance_for(metric)
        else:
            space_type_for(metric)
    except TaxonomyError as exc:
        raise ValidationError(str(exc), field="geometry.similarityMetric") from exc


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


@app.patch("/indexes/vector-indexes/<index_id>")
@tracer.capture_method
def update_vector_index(index_id: str):
    """Update an index's name, description or replica count.

    **Geometry is unreachable from here by construction** — the request model has no
    geometry field. Accepting one would record a geometry the physical index does not
    have, and every later reader would trust the record over the cluster.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    body = parse_request_body(app, UpdateVectorIndexRequest)

    if body.name is None and body.description is None and body.replicas is None:
        raise ValidationError(
            "supply at least one of name, description or replicas; an empty update "
            "would consume the caller's version token with nothing to show for it"
        )

    updated = _repository.update_metadata(
        ctx.tenant_id,
        index_id,
        expected_version=body.version,
        name=body.name,
        description=body.description,
        replicas=body.replicas,
        updated_by=ctx.user_id,
    )
    return json_response(
        data=VectorIndexResponse.from_domain(updated).model_dump(mode="json", by_alias=True)
    )


@app.post("/indexes/vector-indexes/<index_id>/revisions")
@tracer.capture_method
def mint_revision(index_id: str):
    """Mint the next revision of an index — the only path to a geometry change.

    Creates a new concrete index name at ``revision + 1`` and moves the record back
    to ``declared`` so the provisioner builds it. The route still points at the old
    revision until it is repointed, which is what makes the cutover observable
    rather than instantaneous.

    Raises:
        ValidationError: The index is not on a backend that has revisions.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    body = parse_request_body(app, MintRevisionRequest)

    existing = _repository.get_index(ctx.tenant_id, index_id)
    if existing.backend != "opensearch":
        raise ValidationError(
            f"index '{index_id}' is on the {existing.backend!r} backend, which has no "
            "alias to repoint and therefore no revisions. A geometry change there is a "
            "new index with a new ordinal."
        )

    geometry = (
        {
            "dimension": body.geometry.dimension,
            "similarity_metric": body.geometry.similarityMetric.value,
            "engine": body.geometry.engine,
            "method": body.geometry.method,
            "parameters": body.geometry.parameters,
        }
        if body.geometry
        else existing.geometry.model_dump()
    )
    if body.geometry:
        _assert_metric_supported(body.geometry.similarityMetric, existing.backend)

    revision = existing.revision + 1
    placement = index_placement(
        {
            "ordinal": existing.ordinal,
            "backend": existing.backend,
            "revision": revision,
            "shards": existing.opensearch.shards if existing.opensearch else 1,
            "replicas": existing.opensearch.replicas if existing.opensearch else 1,
        },
        bucket_name=_bucket_name(),
    )

    updated = _repository.update_status(
        ctx.tenant_id,
        index_id,
        IndexStatus.DECLARED.value,
        expected_version=body.version,
        # Not validated against the state machine: minting a revision is legal from
        # `active` (the normal cutover) and from `failed` (a retry with corrected
        # geometry), and both land on `declared` — which the machine does not model
        # as a move because it is a re-declaration, not a lifecycle step.
        extra_updates={
            "revision": revision,
            "geometry": geometry,
            "opensearch": placement["opensearch"],
            "provisioned_at": None,
            "error_message": None,
        },
        updated_by=ctx.user_id,
    )

    logger.info(
        "Minted vector index revision",
        extra={"index_id": index_id, "revision": revision},
    )
    return json_response(
        data=VectorIndexResponse.from_domain(updated).model_dump(mode="json", by_alias=True),
        status_code=202,
    )


# ---------------------------------------------------------------------------
# Retire
# ---------------------------------------------------------------------------


@app.delete("/indexes/vector-indexes/<index_id>")
@tracer.capture_method
def retire_vector_index(index_id: str):
    """Retire an index — a soft delete with a TTL, never a hard one.

    A system record is refused. **The worker refuses it too**: undeletability
    enforced only here is bypassable by anything that reaches the record another way,
    which is exactly how the previous plane's single API-layer check could be
    sidestepped by a replayed event.

    Raises:
        ForbiddenError: The record is ``is_system``.
        ValidationError: The index is not in a retirable status.
    """
    _require(_MANAGE)
    ctx = get_current_context()
    existing = _repository.get_index(ctx.tenant_id, index_id)

    if existing.is_system:
        raise ForbiddenError(
            f"vector index '{index_id}' is a system index and cannot be retired. "
            "System declarations are re-seeded on every deploy, so a retirement here "
            "would be silently undone."
        )
    if existing.status not in _RETIRABLE:
        raise ValidationError(
            f"vector index '{index_id}' is {existing.status!r}; only "
            f"{sorted(_RETIRABLE)} can be retired. A 'provisioning' index is "
            "mid-flight, and retiring underneath the provisioner would leave a "
            "physical index nothing references."
        )

    # Reverse referential integrity: route create/repoint checks that its
    # targets exist, but nothing checked the other direction, so a live read/write
    # index could be retired out from under the routes still naming it. Refuse
    # with the referencing routes so the operator can repoint or disable first.
    referencing = _active_routes_referencing(ctx.tenant_id, index_id)
    if referencing:
        raise ConflictError(
            f"vector index '{index_id}' is still a target of active vector route(s) "
            f"{sorted(referencing)}; repoint or disable them before retiring the index"
        )

    retired = _repository.retire_index(
        ctx.tenant_id,
        index_id,
        expected_version=existing.version,
        current_status=existing.status,
        updated_by=ctx.user_id,
    )
    logger.info("Retired vector index", extra={"index_id": index_id})
    return json_response(
        data=VectorIndexResponse.from_domain(retired).model_dump(mode="json", by_alias=True),
        status_code=202,
    )


def _active_routes_referencing(tenant_id: str, index_id: str) -> list[str]:
    """Route ids of every ACTIVE route whose targets or ``write_index_id`` name the index.

    Routes are control-plane-sized (tens per tenant), so paging the partition is
    the bounded scan the repository already performs for alias resolution.
    """
    found: list[str] = []
    cursor: str | None = None
    while True:
        page, cursor = _routes.list_routes(tenant_id, limit=100, cursor=cursor)
        for route in page:
            if route.status != "active":
                continue
            if route.write_index_id == index_id or any(
                target.index_id == index_id for target in route.targets
            ):
                found.append(route.route_id)
        if not cursor:
            return found
