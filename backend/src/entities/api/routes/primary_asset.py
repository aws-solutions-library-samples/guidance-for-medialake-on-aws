"""PUT /entities/<entity_id>/primary-asset — human override of the primary asset.

The automatic lifecycle (``domain/primary_asset.py``: first link wins, oldest
remaining link promoted on unlink) covers entities nobody curated. This route
is the override: a person picks which linked asset represents the entity, and
the automatic paths never overwrite it — auto-assign fires only into an ABSENT
primary, and the unlink re-point is conditional on the primary still naming
the asset that was just removed.

``assetId`` must be an asset currently linked to the entity (**400** otherwise): a
primary pointing outside the entity's own links is a pointer nothing can
resolve, and nothing would ever clean it up.

Writes through :meth:`EntityRepository.update` (stamping updated_at/updated_by
— a human decision is an entity edit) and emits ``EntityUpdated`` so the
entities-0001 search document re-indexes with the new ``primary_asset_id``.

RBAC: ``entities:update`` (custom authorizer) — the same capability that gates
the "Change key art" metadata write, because both curate the entity's
presentation.

"""

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.events import entity_updated
from domain.primary_asset import linked_asset_ids
from handler import app, tracer
from infra.repositories import EntityRepository
from routes._provenance import activity_context
from routes.thumbnail_resolution import resolve_entity_art

from models import EntityDetailResponse, SetPrimaryAssetRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import NotFoundError

_repository = EntityRepository()


@app.put("/entities/<entity_id>/primary-asset")
@tracer.capture_method
def set_primary_asset(entity_id: str):
    """Designate one of the entity's linked assets as its primary.

    Raises:
        NotFoundError: 404 when no entity with this id exists for the tenant.
        BadRequestError: 400 when the asset is not linked to the entity.
    """
    ctx = get_current_context()
    req = parse_request_body(app, SetPrimaryAssetRequest)
    updated = apply_set_primary_asset(ctx, entity_id, req)
    response = EntityDetailResponse.from_item(updated)
    art = resolve_entity_art(_repository, ctx.tenant_id, [updated]).get(response.entity_id)
    if art:
        response.thumbnail = art.thumbnail
        response.thumbnail_asset_type = art.asset_type
    return json_response(response)


def apply_set_primary_asset(ctx, entity_id: str, req: SetPrimaryAssetRequest) -> dict:
    """``PUT /entities/{id}/primary-asset`` minus HTTP; the updated entity.

    The committed ``EntityUpdated`` re-indexes the search doc (it carries
    ``primary_asset_id``) and re-MERGEs the graph vertex.
    """
    # Inline rather than `relationship_linker.get_active_entity`, which is semantically
    # IDENTICAL (it checks `status == "deleted"` and nothing else). Calling it would read
    # through that module's own `_repository`, giving this route path two repository
    # instances and two test seams — and the tests here patch `_repository`, so the reuse
    # silently sent live GetItem calls. Reuse it only if it and this module come to share
    # one instance.
    entity = _repository.get(ctx.tenant_id, entity_id)
    if entity is None or entity.get("status") == "deleted":
        raise NotFoundError(f"Entity '{entity_id}' not found")

    linked = linked_asset_ids(_repository.list_relationships(ctx.tenant_id, entity_id))
    if req.asset_id not in linked:
        raise BadRequestError(
            f"Asset '{req.asset_id}' is not linked to entity '{entity_id}' — "
            "the primary asset must be one of the entity's own asset links"
        )

    updated = _repository.update(
        ctx.tenant_id,
        entity_id,
        {"primary_asset_id": req.asset_id},
        ctx=activity_context(ctx),
        expected_version=req.expected_version,
        kind="entity.primary_asset_changed",
        event_for=lambda after: entity_updated(ctx.tenant_id, after, ctx.user_id),
    )
    if updated is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    return updated
