"""Cross-asset relationships — replaces the legacy references route.

POST   /assets/<asset_id>/relationships
GET    /assets/<asset_id>/relationships          (?direction=outgoing|incoming, ?type=)
DELETE /assets/<asset_id>/relationships/<target_asset_id>   (?type=)
"""

import os

from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    NotFoundError,
)
from domain.events import AssetRelationshipAdded, AssetRelationshipRemoved
from domain.models import CreateRelationshipRequest
from domain.relationship_service import RelationshipAlreadyExists, add_relationship
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.post("/assets/<asset_id>/relationships")
@tracer.capture_method
def add_asset_relationship(asset_id: str):
    """Create a typed cross-asset relationship edge."""
    ctx = get_current_context()
    body = parse_request_body(app, CreateRelationshipRequest)

    try:
        rel = add_relationship(
            _repository,
            tenant_id=ctx.tenant_id,
            source_asset_id=asset_id,
            target_asset_id=body.target_asset_id,
            edge_type=body.type.value,
            metadata=body.metadata,
            user_id=ctx.user_id,
        )
    except RelationshipAlreadyExists as exc:
        # 409, not 400: the caller asked for something legal that already exists,
        # which is idempotently satisfiable by reading the existing edge. A 400
        # would tell them the request was malformed, which it was not.
        raise ConflictError(str(exc)) from exc
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    publish_event(
        AssetRelationshipAdded(
            source_asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            target_asset_id=body.target_asset_id,
            type=body.type.value,
            relationship_id=rel["relationship_id"],
            metadata=body.metadata,
            created_by=ctx.user_id,
        )
    )

    return json_response(
        data={
            # The minted identity, returned because it is what a caller needs to
            # revoke *this* edge later: with a multi_instance type,
            # (type, target) no longer names one edge.
            "relationshipId": rel["relationship_id"],
            "sourceAssetId": asset_id,
            "targetAssetId": body.target_asset_id,
            "type": body.type.value,
            "uniqueness": rel["uniqueness"],
            "metadata": body.metadata,
        },
        status_code=201,
    )


#: Incoming-edge page size: the default and the most a caller may ask for.
INCOMING_PAGE_DEFAULT = 100
INCOMING_PAGE_MAX = 500


@app.get("/assets/<asset_id>/relationships")
@tracer.capture_method
def list_asset_relationships(asset_id: str):
    """List outgoing (default) or incoming cross-asset relationships.

    Incoming edges are paged (``limit`` ≤ 500, ``cursor`` to continue; ``nextCursor``
    in the answer) and ``type`` narrows them by key prefix: a live source gains one
    incoming DERIVED_FROM per derived asset for as long as it is watched, so reading
    them all is unbounded (R1). Outgoing edges live on the asset's own partition and
    are bounded by what the asset declares.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    direction = params.get("direction", "outgoing")
    type_filter = params.get("type")
    next_cursor: str | None = None

    if direction == "incoming":
        try:
            limit = int(params.get("limit") or INCOMING_PAGE_DEFAULT)
        except ValueError:
            raise BadRequestError("limit must be an integer") from None
        if not 1 <= limit <= INCOMING_PAGE_MAX:
            raise BadRequestError(f"limit must be between 1 and {INCOMING_PAGE_MAX}")
        try:
            rows, next_cursor = _repository.find_relationships_to_page(
                ctx.tenant_id,
                asset_id,
                edge_type=type_filter,
                limit=limit,
                cursor=params.get("cursor") or None,
            )
        except (ValueError, TypeError):
            raise BadRequestError("cursor is not a page cursor from this route") from None
        rels = [
            _wire(r, source_asset_id=r.get("source_asset_id"), target_asset_id=asset_id)
            for r in rows
        ]
        _name_counterparts(ctx.tenant_id, rels, side="sourceAssetId")
        return json_response(data={"relationships": rels, "nextCursor": next_cursor})
    else:
        rows = _repository.list_relationships(ctx.tenant_id, asset_id)
        rels = [
            _wire(r, source_asset_id=asset_id, target_asset_id=r.get("target_asset_id"))
            for r in rows
        ]

    if type_filter:
        rels = [r for r in rels if r["type"] == type_filter]

    _name_counterparts(ctx.tenant_id, rels, side="targetAssetId")
    return json_response(data={"relationships": rels})


def _name_counterparts(tenant_id: str, rels: list[dict], *, side: str) -> None:
    """Stamp ``counterpartName`` — the title of the asset at the other end — on each edge.

    Edge metadata names only what its producer wrote, and an EDL's clip name names the
    SOURCE: on the source's own page that is the wrong end, so a reader that labelled rows
    from metadata showed a cut under its clip's name, and every unlabelled edge as a bare id
    (seen live on an imported cut). The title is read from the asset itself, in one batched
    read, so it is never stale; a counterpart that no longer exists gets no name rather than
    one it no longer has.
    """
    if not rels:
        return
    cores = _repository.find_meta_cores(tenant_id, [str(r.get(side) or "") for r in rels])
    for rel in rels:
        title = (cores.get(str(rel.get(side) or "")) or {}).get("title")
        if isinstance(title, str) and title:
            rel["counterpartName"] = title


def _wire(row: dict, *, source_asset_id: str | None, target_asset_id: str | None) -> dict:
    """One edge on the wire. ``producer`` names the document that owns an edge of a
    producer-owned set (``edl:{asset id}``) — absent on a hand-made edge — so a reader can
    tell the two apart, and ``relationshipId`` is the identity the events carry."""
    rel = {
        "relationshipId": row.get("relationship_id"),
        "sourceAssetId": source_asset_id,
        "targetAssetId": target_asset_id,
        "type": row.get("edge_type"),
        "metadata": row.get("metadata", {}),
    }
    if row.get("producer"):
        rel["producer"] = row["producer"]
    return rel


@app.delete("/assets/<asset_id>/relationships/<target_asset_id>")
@tracer.capture_method
def remove_asset_relationship(asset_id: str, target_asset_id: str):
    """Remove a cross-asset relationship (``?type=`` selects the edge type).

    ``?relationshipId=`` selects **which** edge when the type is
    ``multi_instance``. Without it, a delete against a type
    that legitimately has several edges to one target would remove an arbitrary
    one — so this route **refuses** rather than choosing, and names the candidates.
    A ``single_instance`` type has exactly one by construction, so the parameter
    stays optional and today's callers are unaffected.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    edge_type = params.get("type")
    if not edge_type:
        raise BadRequestError("Missing required query parameter: type")
    requested_id = params.get("relationshipId")

    rels = _repository.list_relationships(ctx.tenant_id, asset_id)
    matches = [
        r
        for r in rels
        if r.get("edge_type") == edge_type and r.get("target_asset_id") == target_asset_id
    ]
    if not matches:
        raise NotFoundError(f"Relationship {edge_type} -> {target_asset_id} not found")

    if requested_id:
        matches = [r for r in matches if r.get("relationship_id") == requested_id]
        if not matches:
            raise NotFoundError(f"Relationship {requested_id} not found")
    elif len(matches) > 1:
        candidates = sorted(r.get("relationship_id", "") for r in matches)
        raise BadRequestError(
            f"{len(matches)} {edge_type} edges run to {target_asset_id}; pass "
            f"?relationshipId= to choose one of {candidates}. Deleting an arbitrary "
            "edge would revoke the wrong contract."
        )

    relationship_id = matches[0].get("relationship_id", "")
    _repository.delete_relationship(ctx.tenant_id, asset_id, relationship_id)
    publish_event(
        AssetRelationshipRemoved(
            source_asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            target_asset_id=target_asset_id,
            type=edge_type,
            relationship_id=relationship_id,
            removed_by=ctx.user_id,
        )
    )
    return json_response(
        data={
            "sourceAssetId": asset_id,
            "targetAssetId": target_asset_id,
            "type": edge_type,
            "relationshipId": relationship_id,
        }
    )
