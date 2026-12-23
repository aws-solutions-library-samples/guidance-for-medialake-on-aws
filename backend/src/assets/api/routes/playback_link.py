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

A **live-source asset** (a watched source, or a range cut from one) has no proxy file:
its media is the source store's segments, which the asset page plays as TAMS. Its
readiness is its media timeline (``ready`` once it has begun), and for an MCP client its
embed is one bounded window of those segments, read from the media service as the
caller (``infra.media_window``), which the viewer plays itself. Another part of the
asset is another call with another ``startMs``. The one exception follows the resolve's
own rule (while live the store's media wins, once complete a managed file does): a
COMPLETE live-source asset that does have a managed proxy gets the file embed.
"""

from __future__ import annotations

import os
import time
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.playback_embed import (
    TRANSCRIPT_MAX_ROWS,
    build_embed,
    is_live_source,
    live_complete,
    playback_readiness,
    rows_within,
    tams_embed,
    transcript_lane,
    transcript_rows,
    wall_origin_ms,
    window_start_ms,
)
from domain.playback_link import PlaybackLinkRequest, build_playback_link, readiness
from domain.segment_service import resolve_asset_duration_seconds
from domain.source_renditions import is_rendition
from embed_signing import get_embed_signing
from handler import app, logger, tracer
from infra import media_window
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


def _transcript(ctx, asset_id: str, span_ms: tuple[int, int] | None = None) -> list[dict[str, Any]]:
    """The asset's transcript lane for the player, bounded; [] when there is none.

    ``span_ms`` (the asset's own milliseconds) reads only that part: a segment window
    of a live-source asset shows the lines it plays, and a source can be weeks long.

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
        first = floor
        if span_ms is not None:
            first, end = floor + span_ms[0], min(end, floor + span_ms[1])
        start = first
        while start < end and len(rows) < TRANSCRIPT_MAX_ROWS:
            stop = min(end, start + step)
            window = _lanes.read_range(ctx.tenant_id, asset_id, namespace, start, stop).rows
            # A row reaching in from the previous window was already taken there.
            rows.extend(
                {**r, "start_ms": int(r["start_ms"]) - floor, "end_ms": int(r["end_ms"]) - floor}
                for r in window
                if start == first or int(r["start_ms"]) >= start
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


#: What the assistant is told about a live-source asset whose timeline has begun.
_LIVE_NOTE = (
    "Open the link to play. Playback has not started; the viewer signs in to Media Lake "
    "if needed. This asset plays from its source store; a client that shows the inline "
    "viewer plays about ten minutes from startMs, so pass startMs for another part."
)


def _live_embed(asset_id: str, start_ms: int | None) -> dict | None:
    """The segment-window embed of a live-source asset, or ``None``. Never raises."""
    try:
        window, why = media_window.fetch_playback_window(
            asset_id,
            caller=media_window.caller_headers(app.current_event.headers),
            start_ms=window_start_ms(start_ms),
        )
        embed = tams_embed(window)
        if embed is None:
            reason = why or (window or {}).get("reason") or "empty"
            logger.info(
                "playback window unavailable", extra={"asset_id": asset_id, "reason": reason}
            )
        return embed
    except Exception:  # noqa: BLE001 - degrade to the link; never a URL in the log
        logger.warning("playback window failed", exc_info=True, extra={"asset_id": asset_id})
        return None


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
    # A live-source asset's media is the store's, not a proxy file: its timeline says
    # whether there is any, and how long a complete one is.
    status, duration_s = playback_readiness(
        core, representations, resolve_asset_duration_seconds(core, representations)
    )
    live = is_live_source(core)

    try:
        link = build_playback_link(
            ui_url=_ui_url(),
            asset_id=asset_id,
            start_ms=body.startMs,
            end_ms=body.endMs,
            duration_seconds=duration_s,
            status=status,
            title=core.get("title") or core.get("name"),
        )
    except ValueError as e:
        # The project envelope ({"error": {"code", "message"}}): the Gateway interceptor
        # forwards a 400's message to the assistant, so INVALID_TIME_RANGE reaches it.
        raise ValidationError(str(e)) from e

    family = _mcp_client_family()
    file_embed = None
    if family and link["status"] == "ready":
        if not live:
            file_embed = _embed(ctx, asset_id, representations, duration_s)
        elif live_complete(core):
            # A complete live-source asset that has a managed proxy plays that file, as
            # the asset page does (the resolve: once complete, the managed file wins).
            # A source rendition is not such a file, and most live assets have none:
            # then nothing is read or signed here and the store's segments play.
            files = [r for r in representations if isinstance(r, dict) and not is_rendition(r)]
            if readiness(files) == "ready":
                file_embed = _embed(ctx, asset_id, files, duration_s)
    if live and link["status"] == "ready" and file_embed is None:
        link["note"] = _LIVE_NOTE
    if family and live and link["status"] == "ready" and file_embed is None:
        embed = _live_embed(asset_id, body.startMs)
        if embed is not None:
            window = embed["tams"]
            # The viewer shows local wall-clock time and when the frame was recorded.
            origin = wall_origin_ms(core)
            if origin is not None:
                window["wallOriginMs"] = origin
            span = (window["startMs"], window["endMs"])
            transcript = rows_within(_transcript(ctx, asset_id, span), *span)
            if transcript:
                embed["transcript"] = transcript
            link["embed"] = embed
            # One line per issued window: who, what part, how much. The segment URLs
            # are bearer credentials and are never logged.
            logger.info(
                "playback window issued",
                extra={
                    "user_id": ctx.user_id,
                    "tenant_id": ctx.tenant_id,
                    "asset_id": asset_id,
                    "mcp_client": family,
                    "start_ms": window["startMs"],
                    "end_ms": window["endMs"],
                    "segments": len(window["segments"]),
                    "expires_at": embed.get("expiresAt"),
                    "transcript_rows": len(transcript),
                },
            )
    elif file_embed is not None:
        transcript = _transcript(ctx, asset_id)
        if transcript:
            file_embed["transcript"] = transcript
        link["embed"] = file_embed
        # One line per issued embed: who, what, for how long. The URLs themselves
        # are bearer credentials and are never logged.
        logger.info(
            "playback embed issued",
            extra={
                "user_id": ctx.user_id,
                "tenant_id": ctx.tenant_id,
                "asset_id": asset_id,
                "mcp_client": family,
                "expires_at": file_embed["expiresAt"],
                "poster": "posterUrl" in file_embed,
                "transcript_rows": len(file_embed.get("transcript") or []),
            },
        )
    return json_response(data=link)


__all__ = ["create_playback_link"]
