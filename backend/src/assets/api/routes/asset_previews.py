"""POST /assets/previews: a few assets as cards, for the show_assets MCP tool.

Search answers in text. ``show_assets`` turns the hits an assistant chose into a grid in
an MCP Apps host (Claude Desktop, claude.ai): poster, title, duration, and a click that
plays the asset in the same inline player ``get_playback`` uses. The assistant passes the
asset ids it already has, so there is no second search here.

Every asset is read in the caller's tenant; an id that does not resolve is listed under
``missing`` rather than failing the call, since a grid of eleven is still a grid. The
route needs ``assets:read``, like reading each asset alone.

Posters: for calls carrying ``X-MCP-Client``
only, each card's poster is a CloudFront signed URL for that one still, under the same
object rules as the player embed (managed, the caller's tenant prefix, a safe key),
expiring after 15 minutes. They travel as ``data.embed.posters`` (``[{assetId, url}]``); the Gateway
interceptor moves them out of the text the model reads. No video URL is issued here:
playing a card is a ``get_playback`` call.
"""

from __future__ import annotations

import os
import time
from typing import Any

from domain.playback_embed import (
    GRID_MAX_ASSETS,
    POSTER_TTL_SECONDS,
    has_live_media,
    is_live_source,
    live_complete,
    playback_readiness,
    poster_url,
)
from domain.segment_service import resolve_asset_duration_seconds
from embed_signing import get_embed_signing
from handler import app, logger, tracer
from infra.repositories import AssetRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


class AssetPreviewsRequest(BaseRequest):
    assetIds: list[str] = Field(  # noqa: N815 - wire name
        ..., min_length=1, max_length=GRID_MAX_ASSETS, description="Asset ids to show, in order."
    )
    #: A heading for the grid, such as the collection the assets come from. Echoed back
    #: and shown as text; it is never used to look anything up.
    title: str | None = Field(default=None, max_length=200)


def _mcp_client_family() -> str:
    for name, value in (app.current_event.headers or {}).items():
        if name.lower() == "x-mcp-client":
            return str(value or "").strip()
    return ""


def _signer():
    """``sign(url, expires)`` for the media plane, or ``None`` when it is not set up."""
    try:
        signing = get_embed_signing()
    except Exception:  # noqa: BLE001 - posters are an extra; cards still render
        logger.warning("preview posters unavailable", exc_info=True)
        return None, ""
    if signing is None:
        return None, ""
    from shared_utilities.cloudfront_signer import signed_url

    return (
        lambda url, exp: signed_url(
            url=url,
            expires_epoch=exp,
            key_pair_id=signing.key_pair_id,
            private_key_pem=signing.private_key,
        ),
        signing.media_domain,
    )


@app.post("/assets/previews")
# Never record the response in traces: for MCP clients it carries signed poster URLs.
@tracer.capture_method(capture_response=False)
def create_asset_previews():
    ctx = get_current_context()
    body = parse_request_body(app, AssetPreviewsRequest)
    ids = list(dict.fromkeys(i.strip() for i in body.assetIds if i and i.strip()))

    family = _mcp_client_family()
    sign, media_domain = _signer() if family else (None, "")
    expires = int(time.time()) + POSTER_TTL_SECONDS

    items: list[dict[str, Any]] = []
    # A list, not a map keyed by asset id: the API envelope camel-cases dict keys, which
    # turned "01a1_6646" into "01a16646" (seen in a test deployment).
    posters: list[dict[str, str]] = []
    missing: list[str] = []
    for asset_id in ids:
        core = _repository.find_meta_core(ctx.tenant_id, asset_id)
        if core is None:
            missing.append(asset_id)
            continue
        reps = _repository.list_representations(ctx.tenant_id, asset_id)
        # The same rule get_playback uses: a live-source asset plays from its store once
        # its timeline has begun, with no proxy file of its own. Without it the card of a
        # live hour said "No playable version" while get_playback played it.
        status, duration = playback_readiness(
            core, reps, resolve_asset_duration_seconds(core, reps)
        )
        items.append(
            {
                "assetId": asset_id,
                "title": core.get("title") or core.get("name") or asset_id,
                "assetType": core.get("asset_type") or core.get("assetType"),
                "durationMs": int(duration * 1000) if duration else None,
                "status": status,
                # Still growing: the card says LIVE. A complete hour is a recording.
                "live": is_live_source(core) and has_live_media(core) and not live_complete(core),
            }
        )
        if sign is not None:
            try:
                url = poster_url(
                    tenant_id=ctx.tenant_id,
                    representations=reps,
                    subtree=lambda rep_id, a=asset_id: _repository.get_representation_subtree(
                        ctx.tenant_id, a, rep_id
                    ),
                    media_domain=media_domain,
                    expires_epoch=expires,
                    sign=sign,
                )
            except Exception:  # noqa: BLE001 - one card without a poster, not a failed grid
                logger.warning("preview poster failed", exc_info=True, extra={"asset_id": asset_id})
                url = None
            if url:
                posters.append({"assetId": asset_id, "url": url})

    data: dict[str, Any] = {"items": items, "missing": missing}
    if body.title and body.title.strip():
        data["title"] = body.title.strip()
    if posters:
        data["embed"] = {"posters": posters, "expiresAt": expires}
        logger.info(
            "preview posters issued",
            extra={
                "user_id": ctx.user_id,
                "tenant_id": ctx.tenant_id,
                "mcp_client": family,
                "count": len(posters),
                "expires_at": expires,
            },
        )
    return json_response(data=data)
