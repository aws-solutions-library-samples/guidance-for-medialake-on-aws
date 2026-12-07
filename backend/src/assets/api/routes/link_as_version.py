"""POST /assets/<asset_id>/link-as-version — make this asset the next version of another.

The explicit link from the UI or API: the asset in
the path, already registered on its own, becomes the next version of
``targetAssetId``'s representation ``representationId``, and is then deleted.
The same operation the connector reaches through ``POST /assets`` when a
``medialake.version-of`` annotation or tag appears on an object that is already an
asset.

Requires ``assets:update`` on the target and ``assets:delete`` on the merged asset.
"""

from __future__ import annotations

import os

from domain.events import AssetPermanentlyDeleted, RepresentationSuperseded
from domain.link_service import (
    LinkNotAllowed,
    LinkRefused,
    link_as_version,
    source_representation_id,
)
from handler import app, tracer
from infra.repositories import AssetRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ForbiddenError, MediaLakeError, NotFoundError
from shared_utilities.models import BaseRequest

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


class LinkAsVersionRequest(BaseRequest):
    target_asset_id: str = Field(..., min_length=1)
    #: The target representation that gains the version. Omitted: the target's one
    #: source representation (refused when it has none or several).
    representation_id: str | None = Field(default=None, min_length=1)


@app.post("/assets/<asset_id>/link-as-version")
@tracer.capture_method
def link_asset_as_version(asset_id: str):
    ctx = get_current_context()
    body = parse_request_body(app, LinkAsVersionRequest)
    # The authorizer granted assets:update for the route; merging also deletes this
    # asset, which is its own capability.
    if not ctx.has_permission("assets:delete"):
        raise ForbiddenError("Linking an asset as a version deletes it; requires assets:delete")
    try:
        rep_id = body.representation_id or source_representation_id(
            _repository, ctx.tenant_id, body.target_asset_id
        )
        res = link_as_version(
            _repository,
            tenant_id=ctx.tenant_id,
            source_asset_id=asset_id,
            target_asset_id=body.target_asset_id,
            target_rep_id=rep_id,
            user_id=ctx.user_id,
        )
    except LinkNotAllowed as exc:
        raise MediaLakeError(
            str(exc),
            error_code="INVALID_STATE",
            status_code=409,
            details={"assetId": exc.asset_id, "state": exc.state},
        ) from exc
    except LinkRefused as exc:
        raise NotFoundError(str(exc)) from exc
    publish_event(
        RepresentationSuperseded(
            asset_id=body.target_asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            version_id=res["to_version_id"],
            previous_version_id=res["from_version_id"],
            content_hash=res.get("content_hash") or "",
            changelog=f"Linked from asset {asset_id}",
            purposes=res["purposes"],
            structure=res["structure"],
            size_bytes=res["size_bytes"],
            origin="link_as_version",
            created_by=ctx.user_id,
        )
    )
    publish_event(
        AssetPermanentlyDeleted(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            purge_type="merged",
            rows_purged=res["rows_purged"],
            merged_into=body.target_asset_id,
        )
    )
    return json_response(
        data={
            "assetId": body.target_asset_id,
            "representationId": rep_id,
            "versionId": res["to_version_id"],
            "previousVersionId": res["from_version_id"],
            "mergedAssetId": asset_id,
            "movedDerivatives": res["moved_derivatives"],
        }
    )
