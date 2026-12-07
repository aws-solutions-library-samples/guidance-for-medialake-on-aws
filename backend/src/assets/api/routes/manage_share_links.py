"""POST/GET/DELETE /assets/<asset_id>/share-links — share link management."""

import os
import time

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.lifecycle import is_active
from domain.models import CreateShareLinkRequest
from handler import app, tracer
from infra.repositories import AssetRepository

from models import ShareLinkResponse
from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.refs import AssetRef, AssetSegmentRef, RefError, parse_ref, ref_key
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: A subject's extent is canonical-ref JSON (OTIO ``start_time``), never camel-cased.
_PRESERVE = frozenset({"timeRange"})


def _subject_for(asset_id: str, raw: dict | None) -> AssetRef | AssetSegmentRef:
    """The link's subject: this asset by default, or a segment of it.

    A link is created under one asset's route, so its subject must be that asset or a
    segment of it; anything else (another asset, an entity) is refused.
    """
    if raw is None:
        return AssetRef(kind="asset", assetId=asset_id)
    try:
        ref = parse_ref(raw)
    except RefError as exc:
        raise BadRequestError(f"Invalid subject: {exc}") from exc
    if not isinstance(ref, (AssetRef, AssetSegmentRef)) or ref.asset_id != asset_id:
        raise BadRequestError("A share link's subject must be this asset or a segment of it")
    return ref


@app.post("/assets/<asset_id>/share-links")
@tracer.capture_method
def create_share_link(asset_id: str):
    """Create a share link for an asset."""
    ctx = get_current_context()
    body = parse_request_body(app, CreateShareLinkRequest)

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    if not is_active(core):
        raise BadRequestError(f"Cannot create share link for asset in {core.get('status')} status")

    subject = _subject_for(asset_id, body.subject)
    now = int(time.time())
    link = {
        "link_id": new_id(),
        "asset_id": asset_id,
        "subject": subject.model_dump(mode="json", by_alias=True, exclude_none=True),
        "subject_key": ref_key(subject),
        "created_at": now,
        "created_by": ctx.user_id,
        "expires_at": now + body.expires_in_hours * 3600 if body.expires_in_hours else None,
        "allow_download": body.allow_download,
        "has_password": body.password is not None,
        "view_count": 0,
        "active": True,
    }

    links = list(core.get("share_links", []) or [])
    links.append(link)
    _repository.update_meta_core(
        ctx.tenant_id,
        asset_id,
        {"share_links": links, "updated_by": ctx.user_id, "updated_at": utc_iso()},
    )

    return json_response(
        data=ShareLinkResponse.model_validate(link).model_dump(mode="json", by_alias=True),
        status_code=201,
        preserve_keys=_PRESERVE,
    )


@app.get("/assets/<asset_id>/share-links")
@tracer.capture_method
def list_share_links(asset_id: str):
    """List active share links for an asset."""
    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    active = [link for link in (core.get("share_links", []) or []) if link.get("active")]
    serialized = [
        ShareLinkResponse.model_validate(link).model_dump(mode="json", by_alias=True)
        for link in active
    ]
    return json_response(data=serialized, preserve_keys=_PRESERVE)


@app.delete("/assets/<asset_id>/share-links/<link_id>")
@tracer.capture_method
def revoke_share_link(asset_id: str, link_id: str):
    """Revoke (deactivate) a share link."""
    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    links = core.get("share_links", []) or []
    if not any(link.get("link_id") == link_id for link in links):
        raise NotFoundError(f"Share link {link_id} not found")

    updated = [
        {**link, "active": False} if link.get("link_id") == link_id else link for link in links
    ]
    _repository.update_meta_core(
        ctx.tenant_id,
        asset_id,
        {"share_links": updated, "updated_by": ctx.user_id, "updated_at": utc_iso()},
    )
    return json_response(data={"message": "Share link revoked", "linkId": link_id})
