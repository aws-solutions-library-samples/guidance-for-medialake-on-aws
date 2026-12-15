"""Asset→entity relationship route (rooted at /entities).

``POST /entities/assets/<asset_id>/relationships`` — create a typed link with
the ASSET as the source. Same contract enforcement as entity↔entity links
(SCHEMA-023/024), plus the asset-endpoint rule: the relationship type must
EXPLICITLY allow asset sources (``"asset" ∈ source_types`` — unconstrained
contracts admit any entity type, never the asset plane).

There is deliberately NO synchronous asset-existence check: cross-domain reads
are barred (EventBridge-only rule) and the UI links from the asset-detail
context, so the id exists by construction. A fabricated id yields a
tenant-scoped orphan row — harmless and cleanable.

The dual-item SoR skips the source count bump (assets have no entity item);
the emitted ``AssetRelationshipCreated`` lights up the GraphSyncWorker's
already-built ``Asset -[relationship_type]-> Entity`` MERGE.

RBAC: ``entities:link`` (custom authorizer).

"""

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.edge_metadata import validate_edge_metadata
from domain.events import (
    PROJECTION_GONE,
    PROJECTION_LIVE,
    PROJECTION_TRASHED,
    AssetRelationshipCreated,
    projection_state,
)
from domain.link_authority import authorize_link
from domain.relationship_identity import relationship_id_for
from domain.relationships import (
    ASSET_ENDPOINT_KIND,
    apply_pair_edge_values,
    source_is_constrained,
    target_is_constrained,
    validate_asset_source,
    validate_cardinality,
    validate_endpoints,
)
from handler import app, logger, tracer
from infra.repositories import EntityRepository
from routes._provenance import activity_context, stamp_for_create
from routes.relationship_linker import (
    _confidence_from_metadata,
    get_active_entity,
    get_entity_row,
    refresh_open_link,
    resolve_relationship_type,
)

from models import CreateRelationshipRequest, RelationshipResponse
from shared_utilities import (
    decode_cursor,
    encode_cursor,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.exceptions import NotFoundError
from shared_utilities.pagination import parse_page_size

_repository = EntityRepository()

_MAX_PAGE_SIZE = 200
_DEFAULT_PAGE_SIZE = 50


@app.post("/entities/assets/<asset_id>/relationships")
@tracer.capture_method
def create_asset_relationship(asset_id: str):
    """Create a typed asset→entity link (the asset is the source).

    Returns 201 when the link is new, and 200 with the existing link when the same
    link already exists. The id is derived from the link's identity
    (``relationship_id_for``: type, target and time anchors) and the write is
    conditional, so replays and concurrent writers converge on one row instead of
    adding a row each. Before this every POST minted a fresh id, so each redrive of
    a per-interview materialiser added another asset->person row per person per
    interview.
    """
    ctx = get_current_context()
    req = parse_request_body(app, CreateRelationshipRequest)
    item, created = apply_create_asset_relationship(ctx, asset_id, req)
    return json_response(RelationshipResponse.from_item(item), status_code=201 if created else 200)


def apply_create_asset_relationship(
    ctx, asset_id: str, req: CreateRelationshipRequest
) -> tuple[dict, bool]:
    """``POST /entities/assets/{id}/relationships`` minus HTTP: ``(item, created)``.

    ``item["primary_asset_assigned"]`` is True when this link also filled the
    target's empty primary-asset slot (a second ``CORE`` change, which the batch API
    counts when threading versions).
    """

    # Link authority on the entity endpoint, before any read for this write.
    authorize_link(ctx.has_permission, (req.target_entity_id,), addressed=req.target_entity_id)
    rel_type = resolve_relationship_type(ctx.tenant_id, req.relationship_type)
    validate_asset_source(rel_type)

    relationship_id = relationship_id_for(
        tenant_id=ctx.tenant_id,
        relationship_type=rel_type.id,
        source_id=asset_id,
        target_id=req.target_entity_id,
        metadata=req.metadata,
    )
    # Replay: answer with the link rather than re-judging it. A constrained
    # cardinality counts the existing link itself, so re-validating would turn an
    # idempotent retry into SCHEMA-024.
    existing = _repository.get_asset_relationship(ctx.tenant_id, asset_id, relationship_id)
    if existing is not None:
        # An open-identity link has its end and liveness refreshed in
        # place; any other link answers as it is stored.
        existing, _updated = refresh_open_link(
            ctx.tenant_id, ctx.user_id, existing=existing, metadata=req.metadata
        )
        return existing, False

    target = get_active_entity(ctx.tenant_id, req.target_entity_id)
    if target is None:
        raise NotFoundError(f"Target entity '{req.target_entity_id}' not found")
    target_type = target.get("entity_type_id") or ""

    # Target-type half of the endpoint contract (source half is the asset rule).
    validate_endpoints(rel_type, ASSET_ENDPOINT_KIND, target_type)
    # Pair-determined edge values are stamped by the platform (and a contradicting
    # writer refused), exactly as on the entity↔entity path — and the stamped edge is
    # checked against the fields its contract declares, as there.
    metadata = apply_pair_edge_values(rel_type, ASSET_ENDPOINT_KIND, target_type, req.metadata)
    validate_edge_metadata(rel_type, metadata)

    source_existing = 0
    if source_is_constrained(rel_type.cardinality):
        source_existing = _repository.count_relationships_of_type(
            ctx.tenant_id, asset_id, rel_type.id, as_source=True
        )
    target_existing = 0
    if target_is_constrained(rel_type.cardinality):
        target_existing = _repository.count_relationships_of_type(
            ctx.tenant_id, req.target_entity_id, rel_type.id, as_source=False
        )
    validate_cardinality(rel_type, source_existing=source_existing, target_existing=target_existing)

    # The same ONE stamp an entity↔entity link gets: who linked, the verified
    # writer run, and every contribution that reached the linking node. Without
    # it an asset→entity edge was the one unstamped artefact a pipeline created.
    provenance = stamp_for_create(
        ctx,
        req.produced_by,
        derived_from=[
            {"kind": "asset", "id": asset_id},
            {"kind": "entity", "id": req.target_entity_id},
        ],
    )
    write_ctx = activity_context(ctx, req.produced_by, stamp=provenance)
    forward = _repository.create_relationship(
        ctx.tenant_id,
        relationship_id=relationship_id,
        relationship_type=rel_type.id,
        source_id=asset_id,
        source_type=ASSET_ENDPOINT_KIND,
        target_id=req.target_entity_id,
        target_type=target_type,
        metadata=metadata,
        ctx=write_ctx,
        provenance=provenance,
        if_absent=True,
        event_for=lambda _link: AssetRelationshipCreated(
            relationship_id=relationship_id,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            entity_id=req.target_entity_id,
            relationship_type=rel_type.id,
            confidence=_confidence_from_metadata(metadata),
            created_by=ctx.user_id,
            provenance=provenance,
        ),
    )
    if forward is None:
        # A concurrent writer created this exact link between our read and our
        # write. The conditional put cancelled our transaction, so the link exists
        # exactly once; answer with it.
        existing = _repository.get_asset_relationship(ctx.tenant_id, asset_id, relationship_id)
        if existing is None:  # pragma: no cover - lost the race, then lost the row
            raise NotFoundError(
                f"relationship {relationship_id} already exists but could not be read back"
            )
        logger.info(
            "Idempotent asset link converged on the existing relationship",
            extra={"relationship_id": relationship_id, "asset_id": asset_id},
        )
        # A concurrent writer of the same open link may have written an older end.
        existing, _updated = refresh_open_link(
            ctx.tenant_id, ctx.user_id, existing=existing, metadata=req.metadata
        )
        return existing, False

    # First asset link wins the primary slot (domain/primary_asset.py). The
    # conditional write never overwrites an existing primary, and a bookkeeping
    # failure must not fail the link the user just created — the next link or an
    # explicit PUT /entities/{id}/primary-asset can still fill the slot.
    assigned = False
    try:
        assigned = bool(
            _repository.set_primary_asset_if_absent(
                ctx.tenant_id, req.target_entity_id, asset_id, ctx=write_ctx.child(1)
            )
        )
    except Exception:  # noqa: BLE001 — best-effort bookkeeping, link already committed
        logger.warning(
            "primary-asset auto-assign failed after link create",
            extra={"entity_id": req.target_entity_id, "asset_id": asset_id},
            exc_info=True,
        )

    return {**forward, "primary_asset_assigned": assigned}, True


#: Endpoint states the Entities tab renders (same vocabulary as the read plane's
#: ``display.status``): a link to Trash reads "In trash", not like a purged endpoint.
_ENDPOINT_STATUS = {
    PROJECTION_LIVE: "active",
    PROJECTION_TRASHED: "trashed",
    PROJECTION_GONE: "gone",
}


def _link_summary(row: dict, target: dict | None, item: dict | None = None) -> dict:
    """One Entities-tab link row: edge truth + honestly-degraded target summary.

    ``target`` is the live entity (``None`` when trashed, purging or missing, so the
    summary degrades); ``item`` is the entity row in any state and decides
    ``entity_status`` (``active`` | ``trashed`` | ``gone``).
    """
    return {
        "relationship_id": row.get("relationship_id"),
        "entity_id": row.get("target_id"),
        "entity_type": (target or {}).get("entity_type_id"),
        "name": (target or {}).get("name"),
        "relationship_type": row.get("relationship_type"),
        "attributes": row.get("metadata") or {},
        "created_at": row.get("created_at"),
        "created_by": row.get("created_by"),
        "entity_status": _ENDPOINT_STATUS[projection_state(item)],
    }


@app.get("/entities/assets/<asset_id>/relationships")
@tracer.capture_method
def get_asset_entities(asset_id: str):
    """The asset's whole-asset entity relations, grouped by type.

    An asset with no links returns the structural empty shape (groups: []) —
    the UI's honest empty state renders from shape, never a 404. A link whose
    target entity is deleted/missing still lists (the edge is SoR truth) with
    a degraded summary.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    limit = parse_page_size(
        params, "limit", "pageSize", default=_DEFAULT_PAGE_SIZE, maximum=_MAX_PAGE_SIZE
    )
    cursor_param = params.get("cursor")
    offset = int((decode_cursor(cursor_param) or {}).get("o", 0)) if cursor_param else 0

    rows = _repository.list_asset_relationships(ctx.tenant_id, asset_id)
    # Deterministic order BEFORE slicing — cursor stability.
    rows.sort(
        key=lambda r: (
            str(r.get("relationship_type") or ""),
            str(r.get("created_at") or ""),
            str(r.get("relationship_id") or ""),
        )
    )
    page = rows[offset : offset + limit]
    next_offset = offset + limit
    next_cursor = encode_cursor({"o": next_offset}) if next_offset < len(rows) else None

    groups: list[dict] = []
    by_type: dict[str, dict] = {}
    for row in page:
        rel_type = str(row.get("relationship_type") or "")
        group = by_type.get(rel_type)
        if group is None:
            group = {"relationship_type": rel_type, "count": 0, "links": []}
            by_type[rel_type] = group
            groups.append(group)
        item = get_entity_row(ctx.tenant_id, str(row.get("target_id") or ""))
        target = None if item is None or item.get("status") == "deleted" else item
        group["links"].append(_link_summary(row, target, item))
        group["count"] += 1

    return json_response(
        data={
            "asset_id": asset_id,
            "groups": groups,
            "pagination": {
                "next_cursor": next_cursor,
                "has_more": next_cursor is not None,
                "page_size": limit,
            },
        },
        preserve_keys=frozenset({"attributes"}),
    )


# --- ⊞ relationship graph modal feed ---

_GRAPH_KINDS = ("asset", "entity", "segment")
_MIN_DEPTH = 1
_MAX_DEPTH = 2  # the modal is a 1-hop view; 2 is the escape hatch

_graph_gateway = None


def _get_graph_gateway():
    """Lazy gateway init (imports the Neptune client only when the route runs)."""
    global _graph_gateway
    if _graph_gateway is None:
        from infra.graph_gateway import EntityAnalyticsGateway

        _graph_gateway = EntityAnalyticsGateway()
    return _graph_gateway


def _node_kind(label: str) -> str | None:
    """Vertex label → modal kind; anything else (collections, runs) is dropped."""
    kind = (label or "").lower()
    return kind if kind in _GRAPH_KINDS else None


def _edge_time_anchor(properties: dict) -> tuple[bool, dict | None]:
    """(timeAnchored, range) from edge properties — the temporal-appearance shape."""
    rng = properties.get("range")
    if isinstance(rng, dict):
        return True, rng
    if properties.get("start") is not None and properties.get("end") is not None:
        return True, {"start": properties.get("start"), "end": properties.get("end")}
    return False, None


@app.get("/entities/assets/<asset_id>/graph")
@tracer.capture_method
def get_asset_graph(asset_id: str):
    """1-hop asset-centric neighborhood for the relationship graph modal.

    Query parameters:
        depth: hop distance (1-2, default 1).
        kinds: comma-separated subset of asset,entity,segment (default all).
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    try:
        depth = int(params.get("depth", str(_MIN_DEPTH)))
    except (TypeError, ValueError) as exc:
        raise BadRequestError(
            f"depth must be an integer between {_MIN_DEPTH} and {_MAX_DEPTH}"
        ) from exc
    if depth < _MIN_DEPTH or depth > _MAX_DEPTH:
        raise BadRequestError(f"depth must be between {_MIN_DEPTH} and {_MAX_DEPTH}, got {depth}")

    kinds_param = params.get("kinds", ",".join(_GRAPH_KINDS))
    kinds = {k.strip().lower() for k in kinds_param.split(",") if k.strip()}
    unknown = kinds - set(_GRAPH_KINDS)
    if unknown:
        raise BadRequestError(
            f"unknown kinds {sorted(unknown)} — allowed: {', '.join(_GRAPH_KINDS)}"
        )

    result = _get_graph_gateway().get_asset_graph(
        asset_id=asset_id, tenant_id=ctx.tenant_id, depth=depth
    )

    nodes: list[dict] = []
    kept_ids: set[str] = set()
    for node in result.nodes:
        kind = _node_kind(node.label)
        if kind is None or kind not in kinds:
            continue
        props = node.properties or {}
        nodes.append(
            {
                "id": node.id,
                "kind": kind,
                "name": props.get("name") or props.get("title"),
                "properties": props,
            }
        )
        kept_ids.add(node.id)

    edges: list[dict] = []
    for edge in result.edges:
        if edge.source not in kept_ids or edge.target not in kept_ids:
            continue  # never a dangling edge in the modal
        props = edge.properties or {}
        time_anchored, rng = _edge_time_anchor(props)
        shaped: dict = {
            "id": edge.id,
            "source": edge.source,
            "target": edge.target,
            "label": edge.label,
            "time_anchored": time_anchored,
            "properties": props,
        }
        if rng is not None:
            shaped["range"] = rng
        if props.get("confidence") is not None:
            shaped["confidence"] = float(props["confidence"])
        edges.append(shaped)

    return json_response(
        data={"asset_id": asset_id, "depth": depth, "nodes": nodes, "edges": edges},
        preserve_keys=frozenset({"properties", "range"}),
    )
