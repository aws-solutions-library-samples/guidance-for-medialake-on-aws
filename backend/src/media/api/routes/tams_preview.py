"""Preview a TAMS store Source before a connector exists.

```
GET /media/tams/preview/{integrationId}/sources?label=&limit=&page=      the wizard's list
GET /media/tams/preview/{integrationId}/{sourceRef}/window               what the preview plays
GET /media/tams/preview/{integrationId}/{sourceRef}/sources/{sourceRef}
GET /media/tams/preview/{integrationId}/{sourceRef}/flows?source_id={sourceRef}
GET /media/tams/preview/{integrationId}/{sourceRef}/flows/{flowId}[?include_timerange=true]
GET /media/tams/preview/{integrationId}/{sourceRef}/flows/{flowId}/segments?timerange=…
```

The Omakase player is given ``media/tams/preview/{integrationId}/{sourceRef}`` as the
store's endpoint and makes the calls it makes on the per-asset surface; the last four
routes answer them with the per-asset narrowing (:mod:`routes.tams_playback`) over a
:class:`_Preview` scope: the **preview window** instead of an asset's range.

**Who may.** Anyone allowed to create a connector (``connectors:create``): creating a
TAMS connector already lets them pick any TAMS integration of the tenant and so read its
store. The authorizer checks the capability at the edge and the Cedar ``create`` on
``Connector::"*"``; each handler checks it again, takes the tenant from the authorizer's
context, and resolves the integration in that tenant only (the integrations service
answers another tenant's id as not found). An integration that is absent, another
tenant's, inactive, not ``tams`` or not ``storage_connector`` is one non-disclosing 404
``PREVIEW_INTEGRATION_UNAVAILABLE``; a failure that may pass is 503 with ``Retry-After``.

**What plays** (:func:`_find_window`, at most 5 store reads, cached 2 s live and 60 s
once stopped): a live Source its last ``TAMS_PREVIEW_WINDOW_SECONDS`` back from the live
edge, a stopped one whole when no longer than that, else its last window. Every
player-facing segments query is a closed range clipped to the window, ``limit`` ≤ 300 and
at most 4 store pages; window discovery reads at most two segments with ``limit=1``.

**A muxed flow that describes no media** (``multi``, ``video/mp2t``, no codec, no
``essence_parameters``, no member flows; another tool's by-reference recordings) gives
Omakase no frame rate, and it cannot build a player. The preview reads the first
:data:`PROBE_BYTES` of the window's first segment through its presigned URL (one ranged
GET, :data:`PROBE_TIMEOUT_SECONDS`), parses them (:mod:`domain.ts_probe`) and describes the
flow itself: a video and an audio member (``medialake.preview_synthesized: "true"``, ids
derived from the root's), with no segments of their own, so the player builds its stream
from the root's muxed segments. Nothing is guessed: a value the bytes do not hold is left
out, and when there is no video frame rate the window says ``unplayable``
(``PREVIEW_MEDIA_UNDESCRIBED``) instead. The result is cached per flow for
:data:`PROBE_TTL_SECONDS` in the container. Only this surface does it; the per-asset
playback and the renditions snapshot are unchanged.

**No side effects.** No asset, no connector row, no timeline, no event; nothing is
written to the store. Responses are ``private, no-store``; nothing logs a URL, a body,
a secret or a token.
"""

from __future__ import annotations

import functools
import os
import re
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse

import source_reads
import tams_store
from domain import ts_probe
from domain.tams_scope import (
    ScopeError,
    TimeRange,
    allowed_flow,
    check_sources_label,
    check_sources_limit,
    decode_sources_page,
    encode_page,
    order_flows,
    parse_timerange,
    preview_window,
)
from handler import app, logger  # noqa: E402  (Lambda bundle root)
from routes.tams_playback import (
    _ID,
    SYNTHESIZED_TAG,
    PlaybackScope,
    _edge,
    _error,
    _json,
    flow_answer,
    flows_answer,
    segments_answer,
    source_answer,
)

from shared_utilities import get_current_context
from shared_utilities.live_sources.metrics import head_lag_seconds, store_age_seconds
from shared_utilities.request_context import require_tenant_id

#: The capability a preview needs (``POST /connectors`` requires the same).
PREVIEW_PERMISSION = "connectors:create"
#: The deploy setting's default and bounds (``infra/constants/_services/assets.py``).
DEFAULT_WINDOW_SECONDS = 3600
MIN_WINDOW_SECONDS = 300
MAX_WINDOW_SECONDS = 14_400
#: A Source is live while its newest segment is this recent (the growing rule at its
#: default: a wizard has no connector settings yet).
LIVE_WITHIN_SECONDS = 3600
#: The TAMS standard clock. A wizard has no connector yet, so no store-clock setting;
#: the clock here only decides "live within the hour" when the store gives no age.
PREVIEW_CLOCK = {"kind": "epoch_tai"}

#: How much of the window's first segment the probe reads (an SPS and an ADTS header sit
#: in its first access unit; 2 MiB is several seconds of 1080p).
PROBE_BYTES = 2 * 1024 * 1024
PROBE_TIMEOUT_SECONDS = 10
PROBE_TTL_SECONDS = 300
PROBE_CACHE_MAX_ENTRIES = 256
WINDOW_CACHE_MAX_ENTRIES = 256
#: The window's answer when the media cannot be described for the player.
MEDIA_UNDESCRIBED = "PREVIEW_MEDIA_UNDESCRIBED"
#: The namespace of a synthesized member's id (``uuid5`` of ``{root}:{essence}``).
_SYNTH_NAMESPACE = uuid.UUID("2f4b3c1e-6a7d-5e8f-9a0b-1c2d3e4f5a6b")
_FORMATS = {"video": "urn:x-nmos:format:video", "audio": "urn:x-nmos:format:audio"}
_MULTI = "urn:x-nmos:format:multi"

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_NANOS = 1_000_000_000


def window_seconds() -> int:
    """``TAMS_PREVIEW_WINDOW_SECONDS``, clamped to its bounds (default 1 hour)."""
    try:
        value = int(os.environ.get("TAMS_PREVIEW_WINDOW_SECONDS") or DEFAULT_WINDOW_SECONDS)
    except ValueError:
        value = DEFAULT_WINDOW_SECONDS
    return max(MIN_WINDOW_SECONDS, min(MAX_WINDOW_SECONDS, value))


def _authorized_tenant() -> str:
    """The request's tenant, after checking the preview capability again."""
    ctx = get_current_context()
    tenant_id = require_tenant_id(ctx)
    if not ctx.has_permission(PREVIEW_PERMISSION):
        raise ScopeError(403, "FORBIDDEN", "Previewing a store needs connectors:create")
    return tenant_id


def _integration(integration_id: str) -> str:
    if not _UUID.match(integration_id or ""):
        raise ScopeError(
            404, "PREVIEW_INTEGRATION_UNAVAILABLE", "The integration cannot be previewed"
        )
    return integration_id.lower()


def _source_ref(source_ref: str) -> str:
    if not _UUID.match(source_ref or ""):
        raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "No such source")
    return source_ref


class _Store:
    """The store of one integration of the request's tenant."""

    def __init__(self, integration_id: str) -> None:
        #: One deadline for the whole request's store reads (``tams_store``).
        self.deadline = tams_store.request_deadline()
        self.tenant_id = _authorized_tenant()
        self.integration_id = _integration(integration_id)

    def store_get(
        self, path: str, params: dict[str, str] | None = None, *, closed: bool
    ) -> tuple[Any, str | None]:
        return tams_store.get_for_integration(
            self.tenant_id, self.integration_id, path, params, closed=closed, deadline=self.deadline
        )


def _probe_get(url: str) -> bytes:
    """The first :data:`PROBE_BYTES` of a presigned segment URL (one ranged GET)."""
    request = urllib.request.Request(url, headers={"Range": f"bytes=0-{PROBE_BYTES - 1}"})
    with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
        if response.status not in (200, 206):
            raise OSError(f"segment read answered {response.status}")
        return response.read(PROBE_BYTES)


#: Test seam: replaced by a fake in the route tests.
probe_transport = _probe_get
_probes = source_reads.WindowCache(
    ttl_seconds=PROBE_TTL_SECONDS, max_entries=PROBE_CACHE_MAX_ENTRIES
)


def undescribed(flow: dict[str, Any]) -> bool:
    """A muxed MPEG-TS flow that says nothing of its media and collects no members."""
    return (
        flow.get("format") == _MULTI
        and str(flow.get("container") or "").casefold() == "video/mp2t"
        and not flow.get("codec")
        and not flow.get("essence_parameters")
        and not [m for m in flow.get("flow_collection") or [] if isinstance(m, dict)]
    )


def synthesized_id(root_id: str, essence: str) -> str:
    return str(uuid.uuid5(_SYNTH_NAMESPACE, f"{root_id.lower()}:{essence}"))


def members_from(root: dict[str, Any], probe: ts_probe.Probe) -> list[dict[str, Any]] | None:
    """The member descriptions of ``root`` from ``probe``, or ``None`` when the player
    still could not play it (a video stream without a readable frame rate, or nothing)."""
    video, audio = probe.first("video"), probe.first("audio")
    if video is not None and not video.frame_rate:
        return None
    if video is None and audio is None:
        return None
    out = []
    for stream in (video, audio):
        if stream is None:
            continue
        doc: dict[str, Any] = {
            "id": synthesized_id(str(root["id"]), stream.essence),
            "source_id": root.get("source_id"),
            "format": _FORMATS[stream.essence],
            "codec": stream.codec,
            "essence_parameters": stream.essence_parameters(),
            "tags": {SYNTHESIZED_TAG: "true"},
        }
        for key in ("label", "timerange", "created"):
            if root.get(key) is not None:
                doc[key] = root[key]
        out.append(doc)
    return out


class _Preview(_Store, PlaybackScope):
    """One store Source, narrowed to its preview window."""

    def __init__(self, integration_id: str, source_ref: str) -> None:
        _Store.__init__(self, integration_id)
        self.source_ref = _source_ref(source_ref)
        self.window = _cached_window(self)
        self.open = self.window.live
        self.closed = not self.window.live
        # No media: nothing may play (every range clips to empty).
        self.scope = self.window.timerange or TimeRange(0, 0)

    # -------------------------------------------------- undescribed muxed flows

    def _own_flows(self) -> list[dict[str, Any]]:
        flows, _ = self.store_get(
            "/flows", {"source_id": self.source_ref, "include_timerange": "true"}, closed=False
        )
        return [
            f for f in flows or [] if isinstance(f, dict) and f.get("source_id") == self.source_ref
        ]

    def _members(self, root: dict[str, Any]) -> list[dict[str, Any]] | None:
        """``root``'s synthesized members (cached per flow), or ``None``."""
        root_id = str(root.get("id") or "")
        if not _ID.match(root_id) or self.window.timerange is None:
            return None
        key = (self.tenant_id, self.integration_id, root_id.lower())
        cached = _probes.get(key)
        if cached is not None:
            return cached or None
        members = None
        try:
            page, _ = self.store_get(
                f"/flows/{quote(root_id, safe='')}/segments",
                {"timerange": self.window.timerange.tams(), "limit": "1", "presigned": "true"},
                closed=False,
            )
            first = page[0] if isinstance(page, list) and page else {}
            urls = [
                str(u.get("url") or "")
                for u in (first.get("get_urls") or [] if isinstance(first, dict) else [])
                if isinstance(u, dict)
            ]
            url = next((u for u in urls if urlparse(u).scheme == "https"), None)
            if url is not None:
                members = members_from(root, ts_probe.probe(probe_transport(url)))
        except (source_reads.UpstreamError, urllib.error.URLError, TimeoutError, OSError):
            members = None
        # Never the URL: it is a credential.
        logger.info(
            "TAMS preview probed an undescribed flow",
            extra={"flow_id": root_id, "described": members is not None},
        )
        _probes.put(key, members or [])
        return members

    def described(self, flow: dict[str, Any]) -> dict[str, Any]:
        if not undescribed(flow):
            return flow
        members = self._members(flow)
        if not members:
            return flow
        out = dict(flow)
        out["flow_collection"] = [
            {"id": m["id"], "role": m["format"].rsplit(":", 1)[-1]} for m in members
        ]
        return out

    def synthetic(self, flow_id: str) -> dict[str, Any] | None:
        wanted = flow_id.lower()
        for root in self._own_flows():
            root_id = str(root.get("id") or "")
            if not undescribed(root) or not _ID.match(root_id):
                continue
            if wanted not in (synthesized_id(root_id, e) for e in _FORMATS):
                continue
            return next((m for m in self._members(root) or [] if m["id"] == wanted), None)
        return None

    def unplayable(self) -> dict[str, str] | None:
        """Why the player cannot play the window's flow, or ``None``."""
        if self.window.timerange is None:
            return None
        ordered = order_flows(self._own_flows(), self.scope)
        root = dict(ordered[0]) if ordered else None
        if root is None or not undescribed(root) or self._members(root):
            return None
        return {
            "code": MEDIA_UNDESCRIBED,
            "message": "The store does not describe this source's media",
        }


class Window:
    """What a preview plays: ``timerange`` (``None`` with no media), ``live``, ``span``."""

    def __init__(self, timerange: TimeRange | None, live: bool, span_ns: int | None) -> None:
        self.timerange = timerange
        self.live = live
        self.span_ns = span_ns

    def wire(self) -> dict[str, Any]:
        tr = self.timerange
        bounded = tr is not None and tr.start is not None and tr.end is not None
        duration = (tr.end - tr.start) / _NANOS if bounded else None
        return {
            "live": self.live,
            "timerange": tr.tams() if tr else None,
            "durationSeconds": duration,
            "spanSeconds": self.span_ns / _NANOS if self.span_ns is not None else None,
        }


def _has_media(flow: dict[str, Any]) -> bool:
    if flow.get("segments_updated"):
        return True
    raw = flow.get("timerange")
    if raw in (None, ""):
        return False
    try:
        return not parse_timerange(str(raw)).empty
    except ScopeError:
        return False


def _window_flow(preview: _Preview) -> dict[str, Any] | None:
    """The flow whose media gives the window: the first listed when it carries media,
    else (a split collector holding no segments) its video-role member, which must be
    allowed for the Source. ``None`` when there is none."""
    flows, _ = preview.store_get(
        "/flows", {"source_id": preview.source_ref, "include_timerange": "true"}, closed=False
    )
    own = [
        f for f in flows or [] if isinstance(f, dict) and f.get("source_id") == preview.source_ref
    ]
    ordered = order_flows(own, TimeRange(None, None))
    if not ordered:
        return None
    first = dict(ordered[0])
    if _has_media(first):
        return first
    collection = [m for m in first.get("flow_collection") or [] if isinstance(m, dict)]
    if not collection:
        return None
    member = next(
        (m for m in collection if "video" in str(m.get("role") or "").casefold()), collection[0]
    )
    member_id = str(member.get("id") or "")
    if not _ID.match(member_id):
        return None
    doc, _ = preview.store_get(f"/flows/{member_id}", {"include_timerange": "true"}, closed=False)
    if not isinstance(doc, dict) or not allowed_flow(doc, preview.source_ref, preview.members()):
        return None
    return doc


def _segments_age(flow: dict[str, Any]) -> float | None:
    return store_age_seconds(flow.get("segments_updated"), now=datetime.now(UTC))


_open_windows = source_reads.WindowCache(
    ttl_seconds=tams_store.OPEN_TTL_SECONDS, max_entries=WINDOW_CACHE_MAX_ENTRIES
)
_closed_windows = source_reads.WindowCache(
    ttl_seconds=tams_store.CLOSED_TTL_SECONDS, max_entries=WINDOW_CACHE_MAX_ENTRIES
)


def clear_caches() -> None:
    """Test seam."""
    _open_windows.clear()
    _closed_windows.clear()
    _probes.clear()


def _cached_window(preview: _Preview) -> Window:
    """:func:`_find_window`, remembered 2 s while live and 60 s once stopped."""
    key = (preview.tenant_id, preview.integration_id, preview.source_ref.lower())
    for cache in (_open_windows, _closed_windows):
        cached = cache.get(key)
        if cached is not None:
            return cached
    window = _find_window(preview)
    # Not found or empty is cached as closed too (404-like answers need no store re-read).
    (_open_windows if window.live else _closed_windows).put(key, window)
    return window


def _find_window(preview: _Preview) -> Window:
    """The preview window (steps 1-3): at most 5 store reads."""
    flow = _window_flow(preview)
    if flow is None:
        return Window(None, False, None)
    age = _segments_age(flow)
    first_start: int | None = None
    edge: int | None = None
    raw = flow.get("timerange")
    if raw not in (None, ""):
        try:
            span = parse_timerange(str(raw))
            if not span.empty:
                first_start, edge = span.start, span.end
        except ScopeError:
            pass
    if first_start is None or edge is None:
        flow_id = str(flow.get("id") or "")
        if not _ID.match(flow_id):
            return Window(None, False, None)
        # Cached as closed only when the store says the flow stopped changing long ago.
        closed = age is not None and age > LIVE_WITHIN_SECONDS
        first = _edge(preview, flow_id, reverse=False, closed=closed)
        last = _edge(preview, flow_id, reverse=True, closed=closed)
        if first is None or last is None or first.start is None or last.end is None:
            return Window(None, False, None)
        first_start, edge = first.start, last.end
    if age is not None:
        live = age <= LIVE_WITHIN_SECONDS
    else:
        lag = head_lag_seconds(edge, clock=PREVIEW_CLOCK, now=datetime.now(UTC))
        live = lag is not None and lag <= LIVE_WITHIN_SECONDS
    timerange = preview_window(first_start, edge, live=live, window_ns=window_seconds() * _NANOS)
    return Window(timerange, live, edge - first_start)


def _guarded(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ScopeError as exc:
            return _error(exc.status, exc.code, str(exc))
        except tams_store.IntegrationUnfit as exc:
            # One answer for absent, another tenant's, inactive, not TAMS, not storage.
            logger.info("TAMS preview integration unfit", extra={"reason": exc.reason})
            return _error(
                404, "PREVIEW_INTEGRATION_UNAVAILABLE", "The integration cannot be previewed"
            )
        except source_reads.UpstreamError as exc:
            logger.info(
                "TAMS preview upstream refusal",
                extra={"status": exc.error.status, "code": exc.error.code},
            )
            return _error(
                exc.error.status, exc.error.code, exc.error.message, exc.error.retry_after
            )

    return wrapper


@app.get("/media/tams/preview/<integration_id>/sources")
@_guarded
def list_preview_sources(integration_id: str):
    """The store's Sources, ≤ 50 a page, optionally filtered by ``label``."""
    store = _Store(integration_id)
    query = app.current_event.query_string_parameters or {}
    if query.get("page"):
        params = decode_sources_page(query["page"])
        params.setdefault("limit", str(check_sources_limit(None)))
    else:
        params = {"limit": str(check_sources_limit(query.get("limit")))}
        label = check_sources_label(query.get("label"))
        if label is not None:
            params["label"] = label
    sources, next_target = store.store_get("/sources", params, closed=False)
    if not isinstance(sources, list):
        raise ScopeError(502, "PLAYBACK_SOURCE_INVALID", "The store answered no source list")
    items = [s for s in sources if isinstance(s, dict) and _UUID.match(str(s.get("id") or ""))]
    link = None
    if next_target:
        path, _, raw = next_target.partition("?")
        kept = {
            k: v
            for k, v in parse_qsl(raw, keep_blank_values=True)
            if k in ("page", "label", "limit")
        }
        token = encode_page(f"{path}?{urlencode(kept)}")
        own = app.current_event.request_context.path or app.current_event.path
        link = f"{own}?{urlencode({'page': token})}"
    return _json(items, link)


@app.get("/media/tams/preview/<integration_id>/<source_ref>/window")
@_guarded
def get_preview_window(integration_id: str, source_ref: str):
    """What the preview plays: ``{live, timerange, durationSeconds, spanSeconds}``."""
    preview = _Preview(integration_id, source_ref)
    return _json({**preview.window.wire(), "unplayable": preview.unplayable()})


@app.get("/media/tams/preview/<integration_id>/<source_ref>/sources/<source_id>")
@_guarded
def get_preview_source(integration_id: str, source_ref: str, source_id: str):
    """The previewed Source itself; any other Source reads as absent."""
    return source_answer(_Preview(integration_id, source_ref), source_id)


@app.get("/media/tams/preview/<integration_id>/<source_ref>/flows")
@_guarded
def list_preview_flows(integration_id: str, source_ref: str):
    """The previewed Source's flows, narrowed to the window."""
    return flows_answer(_Preview(integration_id, source_ref))


@app.get("/media/tams/preview/<integration_id>/<source_ref>/flows/<flow_id>")
@_guarded
def get_preview_flow(integration_id: str, source_ref: str, flow_id: str):
    """One flow of the previewed Source (or of a Source it collects), narrowed."""
    return flow_answer(_Preview(integration_id, source_ref), flow_id)


@app.get("/media/tams/preview/<integration_id>/<source_ref>/flows/<flow_id>/segments")
@_guarded
def get_preview_segments(integration_id: str, source_ref: str, flow_id: str):
    """The flow's segments within the window."""
    return segments_answer(_Preview(integration_id, source_ref), flow_id)


__all__ = [
    "Window",
    "get_preview_flow",
    "get_preview_segments",
    "get_preview_source",
    "get_preview_window",
    "list_preview_flows",
    "list_preview_sources",
    "members_from",
    "undescribed",
    "window_seconds",
]
