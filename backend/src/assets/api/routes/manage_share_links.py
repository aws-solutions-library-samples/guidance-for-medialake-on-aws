"""POST/GET/DELETE /assets/<asset_id>/share-links — share link management."""

import os
import time

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.lifecycle import is_active
from domain.models import CreateShareLinkRequest
from handler import app, tracer
from infra.repositories import AssetRepository, WriteConflict

from models import ShareLinkResponse
from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.exceptions import MediaLakeError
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


def _is_service(ctx) -> bool:
    return getattr(ctx, "is_service", False) is True


def _write_links(ctx, asset_id: str, change):
    """Read the core, let ``change`` build the new list, write it only if unchanged.

    ``change(core)`` returns ``(links_to_write, result)``; ``links_to_write`` ``None``
    means nothing to write. A lost race (``WriteConflict``) re-reads and runs ``change``
    again once; a second loss is 409 ``CONFLICT``. Other ``ValueError``s propagate.
    """
    for attempt in range(2):
        core = _repository.find_meta_core(ctx.tenant_id, asset_id)
        if core is None:
            raise NotFoundError(f"Asset {asset_id} not found")
        links, result = change(core)
        if links is None:
            return result
        try:
            _repository.update_meta_core(
                ctx.tenant_id,
                asset_id,
                {"share_links": links, "updated_by": ctx.user_id, "updated_at": utc_iso()},
                expected_updated_at=core.get("updated_at"),
            )
        except WriteConflict:
            if attempt == 0:
                continue
            raise MediaLakeError(
                "Asset was modified by another request",
                error_code="CONFLICT",
                status_code=409,
            ) from None
        return result
    raise AssertionError("unreachable")


def _link_response(link: dict, status_code: int):
    return json_response(
        data=ShareLinkResponse.model_validate(link).model_dump(mode="json", by_alias=True),
        status_code=status_code,
        preserve_keys=_PRESERVE,
    )


@app.post("/assets/<asset_id>/share-links")
@tracer.capture_method
def create_share_link(asset_id: str):
    """Create a share link for an asset.

    ``idempotencyKey`` makes a retry safe: the same key on this asset returns the first
    link with 200 (a new link is 201). A service caller must send ``expiresInHours``
    and is the only caller that may send ``pipelineId``.
    """
    ctx = get_current_context()
    body = parse_request_body(app, CreateShareLinkRequest)
    service = _is_service(ctx)
    if body.pipeline_id is not None and not service:
        raise MediaLakeError(
            "pipelineId is set only by a pipeline (service caller)",
            error_code="PIPELINE_ID_SERVICE_ONLY",
            status_code=400,
            field="pipelineId",
        )
    if service and not body.expires_in_hours:
        raise MediaLakeError(
            "A service caller must send expiresInHours",
            error_code="SHARE_LINK_EXPIRY_REQUIRED",
            status_code=400,
            field="expiresInHours",
        )

    def change(core: dict):
        if not is_active(core):
            raise BadRequestError(
                f"Cannot create share link for asset in {core.get('status')} status"
            )
        links = list(core.get("share_links", []) or [])
        if body.idempotency_key is not None:
            for existing in links:
                if existing.get("idempotency_key") == body.idempotency_key:
                    return None, (existing, 200)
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
            "idempotency_key": body.idempotency_key,
            "pipeline_id": body.pipeline_id,
        }
        return [*links, link], (link, 201)

    link, status_code = _write_links(ctx, asset_id, change)
    return _link_response(link, status_code)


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

    def change(core: dict):
        links = core.get("share_links", []) or []
        if not any(link.get("link_id") == link_id for link in links):
            raise NotFoundError(f"Share link {link_id} not found")
        updated = [
            {**link, "active": False} if link.get("link_id") == link_id else link for link in links
        ]
        return updated, None

    _write_links(ctx, asset_id, change)
    return json_response(data={"message": "Share link revoked", "linkId": link_id})
