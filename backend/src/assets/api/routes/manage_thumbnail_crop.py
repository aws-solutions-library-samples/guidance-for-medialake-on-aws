"""PUT/DELETE /assets/<asset_id>/thumbnail-crop — thumbnail art direction.

Stores the master-px crop rect as a
presentation attribute on the asset core and publishes
``AssetThumbnailCropChanged`` so a pipeline (EventBridge trigger →
``image-proxy`` with a future ``thumbnail_crop`` input; the ladder producer
since the ``image-proxy-thumbnail`` node was retired) regenerates the
thumbnail ladder under the new crop-revision-addressed keys. NOT a version
event — clearing the crop returns the ladder to the ``auto`` revision.

Authorization (spec A-2): both layers — the custom authorizer maps this
route to the ``assets:edit`` scope, and the handler re-checks
``ctx.has_permission("assets:edit")``.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.events import AssetThumbnailCropChanged
from domain.thumbnail_crop import AUTO_REVISION, ThumbnailCropRect, crop_revision
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

_EDIT_SCOPE = "assets:edit"


def _require_edit_scope():
    ctx = get_current_context()
    if not ctx.has_permission(_EDIT_SCOPE):
        raise ForbiddenError("Editing asset presentation requires the assets:edit permission")
    return ctx


def _load_core(tenant_id: str, asset_id: str) -> dict:
    core = _repository.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    return core


@app.put("/assets/<asset_id>/thumbnail-crop")
@tracer.capture_method
def set_thumbnail_crop(asset_id: str):
    """Set the thumbnail crop rect (master px) and trigger regeneration."""
    ctx = _require_edit_scope()
    rect = parse_request_body(app, ThumbnailCropRect)
    _load_core(ctx.tenant_id, asset_id)

    crop = rect.model_dump()
    revision = crop_revision(rect)

    _repository.update_meta_core(
        ctx.tenant_id,
        asset_id,
        {"thumbnail_crop": crop, "updated_by": ctx.user_id, "updated_at": utc_iso()},
    )

    publish_event(
        AssetThumbnailCropChanged(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            thumbnail_crop=crop,
            crop_revision=revision,
            performed_by=ctx.user_id,
        )
    )

    return json_response(
        data={"assetId": asset_id, "thumbnailCrop": crop, "cropRevision": revision}
    )


@app.delete("/assets/<asset_id>/thumbnail-crop")
@tracer.capture_method
def clear_thumbnail_crop(asset_id: str):
    """Clear the crop — the ladder regenerates under the 'auto' revision."""
    ctx = _require_edit_scope()
    core = _load_core(ctx.tenant_id, asset_id)

    # Idempotent: clearing an uncropped asset changes nothing and emits nothing.
    if core.get("thumbnail_crop") is None:
        return json_response(
            data={"assetId": asset_id, "thumbnailCrop": None, "cropRevision": AUTO_REVISION}
        )

    # None-valued update = REMOVE (the repository's generic update contract).
    _repository.update_meta_core(
        ctx.tenant_id,
        asset_id,
        {"thumbnail_crop": None, "updated_by": ctx.user_id, "updated_at": utc_iso()},
    )

    publish_event(
        AssetThumbnailCropChanged(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            thumbnail_crop=None,
            crop_revision=AUTO_REVISION,
            performed_by=ctx.user_id,
        )
    )

    return json_response(
        data={"assetId": asset_id, "thumbnailCrop": None, "cropRevision": AUTO_REVISION}
    )
