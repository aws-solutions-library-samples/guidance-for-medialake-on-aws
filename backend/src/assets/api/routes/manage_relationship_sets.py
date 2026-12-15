"""Producer-owned relationship sets.

PUT /assets/<asset_id>/relationship-sets   {type, producer, edges[]}

Makes the asset's edges of ``type`` from ``producer`` exactly ``edges``
(``domain/relationship_sets.py`` says how): an EDL's sources for a cut, re-derived on every
import, with nothing left behind by a re-cut and nothing announced twice by a redrive.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.events import AssetRelationshipAdded, AssetRelationshipRemoved
from domain.relationship_sets import PutRelationshipSetRequest, event_metadata, plan_set
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.put("/assets/<asset_id>/relationship-sets")
@tracer.capture_method
def put_relationship_set(asset_id: str):
    """Replace one producer's set of one edge type on the asset."""
    ctx = get_current_context()
    body = parse_request_body(app, PutRelationshipSetRequest)
    edge_type = body.type.value

    source = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if source is None or source.get("is_deleted"):
        raise NotFoundError(f"Asset '{asset_id}' not found")
    targets = {edge.target_asset_id for edge in body.edges}
    if asset_id in targets:
        raise BadRequestError("an asset cannot relate to itself")
    cores = _repository.find_meta_cores(ctx.tenant_id, sorted(targets))
    missing = sorted(t for t in targets if t not in cores or cores[t].get("is_deleted"))
    if missing:
        raise BadRequestError(
            f"{len(missing)} target asset(s) not found or in the trash: {missing[:10]}"
        )

    plan = plan_set(
        tenant_id=ctx.tenant_id,
        source_asset_id=asset_id,
        edge_type=edge_type,
        producer=body.producer,
        edges=body.edges,
        existing=_repository.list_relationship_set(
            ctx.tenant_id, asset_id, edge_type, body.producer
        ),
        user_id=ctx.user_id,
    )
    _repository.write_relationship_set(
        ctx.tenant_id, puts=[*plan.creates, *plan.updates], deletes=plan.removes
    )

    # After the writes, like the single-edge route: the graph projects exactly what landed.
    # A rewrite announces nothing — the projection keys on the id, and the id is unchanged.
    for rel in plan.creates:
        publish_event(
            AssetRelationshipAdded(
                source_asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                target_asset_id=rel["target_asset_id"],
                type=edge_type,
                relationship_id=rel["relationship_id"],
                # Bounded: a much-used source's events would overflow the entry limit.
                metadata=event_metadata(rel["metadata"]),
                created_by=ctx.user_id,
            )
        )
    for rel in plan.removes:
        publish_event(
            AssetRelationshipRemoved(
                source_asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                target_asset_id=str(rel.get("target_asset_id") or ""),
                type=edge_type,
                relationship_id=str(rel.get("relationship_id") or ""),
                removed_by=ctx.user_id,
            )
        )

    return json_response(
        data={
            "sourceAssetId": asset_id,
            "type": edge_type,
            "producer": body.producer,
            "created": len(plan.creates),
            "updated": len(plan.updates),
            "unchanged": len(plan.unchanged),
            "removed": len(plan.removes),
            "relationshipIds": sorted(
                str(rel.get("relationship_id"))
                for rel in (*plan.creates, *plan.updates, *plan.unchanged)
            ),
        }
    )
