"""POST /assets/<asset_id>/playback-link — a player link for an assistant to hand to a user.

The ``get_playback`` MCP tool. An assistant cannot know this deployment's UI host, and a
link it composed itself would be a guess, so the server builds it: the asset detail route
with the existing deep-link parameters (``?t=<seconds>&te=<seconds>``; see
``frontend/src/routes/_layout/assets/$assetId.tsx``). The link carries no media access.
The player re-authenticates the viewer and obtains its own short-lived media delivery.

Readiness is reported honestly from the asset's representations: ``ready`` when a playable
proxy exists, ``not_ready`` when one is still being produced, ``unavailable`` otherwise. A
link is returned in every case, because the asset page is useful even before the proxy
exists, but the assistant is told which it is and that playback has not started.

``clip_enforced`` is ``false``: the player seeks to ``t`` and highlights the span to ``te``;
it does not stop at ``te``.

Body (all optional): ``startMs``, ``endMs``. Both must be non-negative integers inside the
asset duration when it is known, and ``endMs`` must follow ``startMs``.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.playback_embed import (
    TRANSCRIPT_MAX_ROWS,
    build_embed,
    transcript_lane,
    transcript_rows,
)
from domain.playback_link import PlaybackLinkRequest, build_playback_link, readiness
from domain.segment_service import resolve_asset_duration_seconds
from embed_signing import get_embed_signing
from handler import app, logger, tracer
from infra.lane_repository import LaneRepository
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.config_utils import resolve_env_or_ssm
from shared_utilities.exceptions import ValidationError

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: A transcript is read forward from the lane floor in windows of this many chunks,
#: until ``TRANSCRIPT_MAX_ROWS`` rows: a live source can be weeks long.
_TRANSCRIPT_WINDOW_CHUNKS = 10

#: The UI's public URL (custom domain when configured, else the CloudFront domain).
UI_URL_ENV = "UI_URL"
UI_URL_SSM_ENV = "UI_URL_SSM_PARAM"


def _ui_url() -> str:
    url = resolve_env_or_ssm(UI_URL_ENV, UI_URL_SSM_ENV).strip()
    if not url:
        raise RuntimeError("UI URL is not configured (UI_URL / UI_URL_SSM_PARAM)")
    return url.rstrip("/")


def _mcp_client_family() -> str:
    """The MCP client family the Gateway interceptor stamped (``X-MCP-Client``).

    Through the Gateway the interceptor overwrites this header on every call, so a client
    cannot choose it there. A caller hitting the API directly can set it, but only gets
    embed URLs for an asset it can already read, the same bytes ``POST /media/sign-url``
    signs for it. "" for the interface agent and the browser.
    """
    headers = app.current_event.headers or {}
    for name, value in headers.items():
        if name.lower() == "x-mcp-client":
            return str(value or "").strip()
    return ""


def _embed(ctx, asset_id: str, representations: list[dict[str, Any]], duration_s) -> dict | None:
    """The embed, or ``None``. Never raises: the player is an extra, and any failure in
    loading the key, reading rows or signing must leave the caller with the plain link
    rather than a 500."""
    try:
        return _build(ctx, asset_id, representations, duration_s)
    except Exception:  # noqa: BLE001 - degrade to the link; the reason is logged, never a URL
        logger.warning("playback embed unavailable", exc_info=True, extra={"asset_id": asset_id})
        return None


def _transcript(ctx, asset_id: str) -> list[dict[str, Any]]:
    """The asset's transcript lane for the player, bounded; [] when there is none.

    The same rows ``GET /assets/{id}/segments`` returns (``assets:read``, which this
    route already requires), in the asset's relative milliseconds. Read forward from the
    lane's floor a window of chunks at a time, so a long live lane costs only the rows
    the player can take. Failure costs the transcript, never the video or the link.
    """
    try:
        states = _lanes.list_lane_states(ctx.tenant_id, asset_id)
        # The alias-map shape ``transcript_lane`` reads: production = the lane's latest
        # version once anything is in production.
        aliases = [
            {
                "namespace": s.get("namespace"),
                "production": s.get("latest") if int(s.get("production_count") or 0) else None,
            }
            for s in states
            if not s.get("purged_at")
        ]
        lane = transcript_lane(aliases)
        if lane is None:
            return []
        namespace, _version = lane
        state = _lanes.get_state(ctx.tenant_id, asset_id, namespace)
        if state is None or state.purged_at:
            return []
        floor = 0 if state.origin_ns is None else int(state.origin_ns) // 1_000_000
        end = max(state.head_ms, floor + 1)
        step = (state.chunk_ms or (end - floor)) * _TRANSCRIPT_WINDOW_CHUNKS
        rows: list[dict[str, Any]] = []
        start = floor
        while start < end and len(rows) < TRANSCRIPT_MAX_ROWS:
            stop = min(end, start + step)
            window = _lanes.read_range(ctx.tenant_id, asset_id, namespace, start, stop).rows
            # A row reaching in from the previous window was already taken there.
            rows.extend(
                {**r, "start_ms": int(r["start_ms"]) - floor, "end_ms": int(r["end_ms"]) - floor}
                for r in window
                if start == floor or int(r["start_ms"]) >= start
            )
            start = stop
        return transcript_rows(rows)
    except Exception:  # noqa: BLE001 - the transcript is an extra
        logger.warning(
            "playback transcript unavailable", exc_info=True, extra={"asset_id": asset_id}
        )
        return []


def _build(ctx, asset_id: str, representations: list[dict[str, Any]], duration_s) -> dict | None:
    signing = get_embed_signing()
    if signing is None:
        return None
    from shared_utilities.cloudfront_signer import signed_url

    return build_embed(
        tenant_id=ctx.tenant_id,
        representations=representations,
        subtree=lambda rep_id: _repository.get_representation_subtree(
            ctx.tenant_id, asset_id, rep_id
        ),
        media_domain=signing.media_domain,
        duration_seconds=duration_s,
        now_epoch=int(time.time()),
        sign=lambda url, exp: signed_url(
            url=url,
            expires_epoch=exp,
            key_pair_id=signing.key_pair_id,
            private_key_pem=signing.private_key,
        ),
    )


@app.post("/assets/<asset_id>/playback-link")
# Never record the response in X-Ray: for MCP clients it carries signed media URLs. The
# handler-level capture is off for this function too (POWERTOOLS_TRACER_CAPTURE_RESPONSE).
@tracer.capture_method(capture_response=False)
def create_playback_link(asset_id: str):
    ctx = get_current_context()
    body = (
        parse_request_body(app, PlaybackLinkRequest)
        if app.current_event.body
        else PlaybackLinkRequest()
    )

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    representations: list[dict[str, Any]] = _repository.list_representations(
        ctx.tenant_id, asset_id
    )
    duration_s = resolve_asset_duration_seconds(core, representations)

    try:
        link = build_playback_link(
            ui_url=_ui_url(),
            asset_id=asset_id,
            start_ms=body.startMs,
            end_ms=body.endMs,
            duration_seconds=duration_s,
            status=readiness(representations),
            title=core.get("title") or core.get("name"),
        )
    except ValueError as e:
        # The project envelope ({"error": {"code", "message"}}): the Gateway interceptor
        # forwards a 400's message to the assistant, so INVALID_TIME_RANGE reaches it.
        raise ValidationError(str(e)) from e

    family = _mcp_client_family()
    if family and link["status"] == "ready":
        embed = _embed(ctx, asset_id, representations, duration_s)
        if embed is not None:
            transcript = _transcript(ctx, asset_id)
            if transcript:
                embed["transcript"] = transcript
            link["embed"] = embed
            # One line per issued embed: who, what, for how long. The URLs themselves
            # are bearer credentials and are never logged.
            logger.info(
                "playback embed issued",
                extra={
                    "user_id": ctx.user_id,
                    "tenant_id": ctx.tenant_id,
                    "asset_id": asset_id,
                    "mcp_client": family,
                    "expires_at": embed["expiresAt"],
                    "poster": "posterUrl" in embed,
                    "transcript_rows": len(embed.get("transcript") or []),
                },
            )
    return json_response(data=link)


__all__ = ["create_playback_link"]
