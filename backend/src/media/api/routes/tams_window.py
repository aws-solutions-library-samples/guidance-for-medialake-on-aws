"""One playback window of a live-source asset, for a player that cannot speak TAMS.

```
GET /media/tams/{assetId}/window[?startMs=][&spanSeconds=]
```

The Omakase player reads the per-asset TAMS surface (``routes/tams_playback.py``) flow
by flow and page by page with the viewer's token. The MCP Apps viewer
(``ui://media-lake/player.html``, rendered inside an MCP host such as Claude Desktop)
holds no token and makes no API request, so the assets service's ``get_playback`` route
asks this route for it and hands the answer to the viewer in the tool result's
``_meta``: the segments of ONE flow over a bounded part of the asset, each with the
store's presigned URL (``domain.tams_window``). The viewer plays them itself; nothing
is copied or rendered here.

The same checks as the TAMS surface, through the same :class:`_Asset` scope: the asset
is read with the caller's own identity (401/403/404 pass through), the flow is one of
the asset's source, and the window never leaves the asset's range. The answer carries
the same presigned URLs a segments read on that surface does, so it is
``Cache-Control: private, no-store`` and nothing logs a URL.

Which flow: the source's flows ordered as the TAMS surface orders them, but over the
WINDOW (a source can hold a stopped run and the one ingesting now), and the first one
that holds media in it.

**Video and audio in separate flows.** When no flow of the source carries segments in
the window itself, the flows it collects are read (``flow_collection``; each is checked
against the asset's source like any flow on the TAMS surface). One video flow and one
audio flow that hold media there are answered together: ``segments`` is the video
flow's and ``audio`` carries the audio flow's. Both lists stop at the first gap in
either (``domain.tams_window.paired``), and ``hasLater`` then says there is more. A
source that is muxed never takes this path, so it costs it no store read.

``data``: ``{assetId, flowId, startMs, endMs, segments: [{url, s, d}], audio, hasEarlier,
hasLater, growing, expiresAt, reason}``. Times are the asset's own milliseconds.
``audio`` is ``null``, or ``{flowId, language, segments}`` for a source whose audio is a
separate flow. ``expiresAt`` (epoch seconds) is when the first segment URL stops
working, when the URLs say. ``reason`` is set only when ``segments`` is empty:
``outside`` (nothing of the asset in the window), ``no_media`` (no flow holds media
there) or ``container`` (the flow's segments are not MPEG-TS).
"""

from __future__ import annotations

import functools
from typing import Any
from urllib.parse import quote, urlencode

from domain.tams_scope import (
    ScopeError,
    TimeRange,
    order_flows,
    parse_timerange,
    project_segments,
    scoped_page_target,
)
from domain.tams_window import (
    MAX_COLLECTORS,
    MAX_SEGMENTS,
    flow_language,
    has_earlier,
    has_later,
    member_ids,
    paired,
    parse_span_seconds,
    parse_start_ms,
    pick_audio,
    pick_video,
    playable_container,
    window_range,
    window_segments,
)
from handler import app, logger  # noqa: E402  (Lambda bundle root)
from routes.tams_playback import (
    _CACHE_CONTROL,
    _ID,
    MAX_LIMIT,
    MAX_STORE_PAGES,
    PlaybackScope,
    _Asset,
    _distinct,
    _earliest_expiry,
    _filled,
    _guarded,
    _parallel,
    _read,
    _with_timerange,
)

from shared_utilities import json_response

_NANOS_PER_MS = 1_000_000

REASON_OUTSIDE = "outside"
REASON_NO_MEDIA = "no_media"
REASON_CONTAINER = "container"


def _holds_media_in(flow: dict[str, Any], window: TimeRange) -> bool:
    value = flow.get("timerange")
    if not isinstance(value, str):
        return False
    try:
        return not parse_timerange(value).intersect(window).empty
    except ScopeError:
        return False


def source_flows(asset: PlaybackScope) -> list[dict[str, Any]]:
    """The flows of the scope's own source, each with its ``timerange`` when it has one."""
    flows, _ = asset.store_get(
        "/flows", {"source_id": asset.source_ref, "include_timerange": "true"}, closed=False
    )
    if not isinstance(flows, list):
        raise ScopeError(502, "PLAYBACK_SOURCE_INVALID", "The store answered no flow list")
    own = [
        f
        for f in flows
        if isinstance(f, dict)
        and f.get("source_id") == asset.source_ref
        and _ID.match(str(f.get("id") or ""))
    ]
    # A store may leave ``timerange`` out of a list answer (see ``flows_answer``).
    return [f if f.get("timerange") is not None else _with_timerange(asset, f) for f in own]


def window_flow(flows: list[dict[str, Any]], window: TimeRange) -> dict[str, Any] | None:
    """The first of ``flows`` (the source's own) that holds media in ``window``."""
    for flow in order_flows(flows, window):
        if _holds_media_in(dict(flow), window):
            return dict(flow)
    return None


def _member(asset: PlaybackScope, flow_id: str, window: TimeRange) -> dict[str, Any] | None:
    """A collected flow the scope may play that holds media in ``window``, or ``None``."""
    try:
        flow = _filled(asset, asset.flow(flow_id))
    except ScopeError:
        # A flow of another source reads as absent, as on the TAMS surface.
        return None
    return flow if _holds_media_in(flow, window) else None


def split_flows(
    asset: PlaybackScope, flows: list[dict[str, Any]], window: TimeRange
) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    """``(video, audio)``: the video flow, and an audio flow when there is one, that a
    collecting flow of the source holds media in ``window`` through; ``None`` when no
    collecting flow has a video flow there.

    The source's collecting flows are tried in the order the window prefers them, at
    most :data:`MAX_COLLECTORS`; the members of one are read concurrently."""
    collectors = [dict(f) for f in order_flows(flows, window) if member_ids(f)]
    for collector in collectors[:MAX_COLLECTORS]:
        found = _parallel(
            [functools.partial(_member, asset, mid, window) for mid in member_ids(collector)]
        )
        members = [m for m in found if m is not None]
        video = pick_video(members)
        if video is not None:
            audio = pick_audio(members)
            return dict(video), None if audio is None else dict(audio)
    return None


def _window_items(asset: PlaybackScope, flow_id: str, window: TimeRange) -> list[dict[str, Any]]:
    """The flow's segments inside ``window``: store pages until it is covered or the
    window holds :data:`MAX_SEGMENTS`."""
    params = {"timerange": window.tams(), "limit": str(MAX_LIMIT), "presigned": "true"}
    target: str | None = f"/flows/{quote(flow_id, safe='')}/segments?{urlencode(params)}"
    items: list[dict[str, Any]] = []
    for _ in range(MAX_STORE_PAGES):
        if target is None or len(items) >= MAX_SEGMENTS:
            break
        page, next_target = _read(asset, target)
        items.extend(project_segments(page))
        # The next page stays inside the window, whatever the store's link says.
        target = scoped_page_target(next_target, window) if next_target else None
    return _distinct(items)


def _ms(value: int | None, origin: int) -> int | None:
    return None if value is None else (value - origin) // _NANOS_PER_MS


def window_answer(asset: _Asset):
    query = app.current_event.query_string_parameters or {}
    start_ms = parse_start_ms(query.get("startMs"))
    span = parse_span_seconds(query.get("spanSeconds"))
    origin = asset.scope.start
    window = (
        None
        if origin is None
        else window_range(
            asset.scope, start_ms=start_ms, span_seconds=span, growing=asset.open, head=asset.head
        )
    )
    data: dict[str, Any] = {
        "assetId": asset.asset_id,
        "flowId": None,
        "startMs": None,
        "endMs": None,
        "segments": [],
        "audio": None,
        "hasEarlier": False,
        "hasLater": False,
        "growing": asset.open,
        "expiresAt": None,
        "reason": None,
    }
    if window is None or origin is None:
        data["reason"] = REASON_OUTSIDE
        return _answer(data)
    data.update(
        startMs=_ms(window.start, origin),
        endMs=_ms(window.end, origin),
        hasEarlier=has_earlier(asset.scope, window),
        hasLater=has_later(asset.scope, window, asset.head),
    )
    flows = source_flows(asset)
    flow = window_flow(flows, window)
    if flow is not None:
        data["flowId"] = str(flow["id"])
        if not playable_container(flow):
            data["reason"] = REASON_CONTAINER
            return _answer(data)
        items = _window_items(asset, str(flow["id"]), window)
        segments = window_segments(items, origin)
        if segments:
            return _issued(asset, data, segments, items)
    # No flow of the source carries media here itself: its video and audio may be
    # separate flows it collects.
    split = split_flows(asset, flows, window)
    if split is None:
        data["reason"] = REASON_NO_MEDIA
        return _answer(data)
    video_flow, audio_flow = split
    data["flowId"] = str(video_flow["id"])
    reads = [functools.partial(_window_items, asset, str(video_flow["id"]), window)]
    if audio_flow is not None:
        reads.append(functools.partial(_window_items, asset, str(audio_flow["id"]), window))
    video_items, *rest = _parallel(reads)
    audio_items = rest[0] if rest else []
    video, audio, cut = paired(
        window_segments(video_items, origin), window_segments(audio_items, origin)
    )
    if not video:
        data["reason"] = REASON_NO_MEDIA
        return _answer(data)
    if cut:
        # What follows the gap is another window.
        data["hasLater"] = True
    if audio and audio_flow is not None:
        data["audio"] = {
            "flowId": str(audio_flow["id"]),
            "language": flow_language(audio_flow),
            "segments": audio,
        }
    return _issued(asset, data, video, video_items + audio_items)


def _issued(
    asset: _Asset, data: dict[str, Any], segments: list[dict[str, Any]], items: list[dict[str, Any]]
):
    """The answer for a window that holds media, and the one log line for it."""
    expiry = _earliest_expiry(items)
    data.update(segments=segments, expiresAt=None if expiry is None else int(expiry))
    audio = data.get("audio") or {}
    # One line per window: who is checked at the edge; here, what was handed out. A
    # segment URL is a bearer credential and is never logged.
    logger.info(
        "TAMS playback window issued",
        extra={
            "asset_id": asset.asset_id,
            "flow_id": data["flowId"],
            "segments": len(segments),
            "audio_flow_id": audio.get("flowId"),
            "audio_segments": len(audio.get("segments") or []),
            "start_ms": data["startMs"],
            "end_ms": data["endMs"],
        },
    )
    return _answer(data)


def _answer(data: dict[str, Any]):
    response = json_response(data=data)
    # The body carries presigned URLs, and depends on who asked.
    response.headers["Cache-Control"] = _CACHE_CONTROL
    response.headers["Vary"] = "Authorization"
    return response


@app.get("/media/tams/<asset_id>/window")
@_guarded
def get_tams_window(asset_id: str):
    """One bounded window of the asset as a flat, playable segment list."""
    return window_answer(_Asset(asset_id))


__all__ = ["get_tams_window", "source_flows", "split_flows", "window_answer", "window_flow"]
