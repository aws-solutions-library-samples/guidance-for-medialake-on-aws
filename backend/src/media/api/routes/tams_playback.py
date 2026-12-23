"""Native TAMS playback for one live-source asset (design ``live-source-tams-playback``).

```
GET /media/tams/{assetId}/sources/{sourceRef}
GET /media/tams/{assetId}/flows?source_id={sourceRef}
GET /media/tams/{assetId}/flows/{flowId}[?include_timerange=true]
GET /media/tams/{assetId}/flows/{flowId}/segments?timerange=…[&limit=][&page=]
```

The Omakase player loads ``media/tams/{assetId}/sources/{sourceRef}`` as
``MainMediaType.TAMS`` and takes ``media/tams/{assetId}`` as the store's API endpoint;
these are the calls it makes on it (``@byomakase/omakase-player@1.2.1``): the source,
its flows (it plays the first listed, so the list leads with the flow that covers the
asset), each flow and its collected flows, and their segments. The asset names its
source (``sourceRef``) but never a flow: which flow holds an hour is the store's fact,
read here. Each request:

1. reads the asset with the VIEWER's own token (``source_reads.fetch_viewer_asset``):
   401/403/404 pass through, an asset without ``sourceRef`` + ``connectorId`` is 404;
2. checks the flow belongs to the asset's source (or to a source it collects);
3. bounds time by the asset (``domain.tams_scope.asset_scope``): a segments range
   outside it is an empty list (as TAMS answers a range with no segments), an
   overlapping one is answered for the overlap;
4. reads the store directly with the connector's integration (``tams_store``).

Responses are the store's JSON, narrowed: the flow's ``timerange`` is its intersection
with the asset, ``flow_collection`` keeps the flows the asset may play, segments keep
presigned ``get_urls`` only, and the next page is a ``Link`` back to this route with an
opaque ``page`` token (re-clipped when it returns). ``Cache-Control: private,
no-store`` — the bodies carry presigned URLs — except a flow description (no URL in it,
``private, max-age=10``) and a closed scope's complete segment list, which the browser
may keep while every URL in it can still play the whole range
(:func:`segments_cache_control`). Every 200 says ``Vary: Authorization``, so a
browser never hands one user's kept answer to another (the token is never a cookie).
Store reads one request needs at once (a long range's
sub-ranges, sized from the flow's ``segment_duration``; the flow check beside a short
read; a flow's member checks) run concurrently (:func:`_parallel`); a long range of a flow
whose own timerange is empty is answered ``[]`` without a segment read. Nothing logs a
URL or a body, and the
X-Ray trace carries only the middleware's redacted, size-capped summary
(``shared_utilities.trace_capture``), never the body itself.

The narrowing is written once over a :class:`PlaybackScope` (what may play, whether it
is still growing, and how to read the store). :class:`_Asset` is the per-asset scope;
the connector-creation preview (``routes/tams_preview.py``) implements the same four
calls over a preview window with its own scope.
"""

from __future__ import annotations

import functools
import json
import math
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import source_reads
import tams_store
from aws_lambda_powertools.event_handler import Response, content_types
from domain.tams_scope import (
    ScopeError,
    TimeRange,
    allowed_flow,
    asset_scope,
    clip,
    decode_page,
    encode_page,
    order_flows,
    parse_timerange,
    project_flow,
    project_segments,
    scoped_page_target,
)

from shared_utilities import error_response, get_current_context
from shared_utilities.request_context import require_tenant_id

_CACHE_CONTROL = "private, no-store"
#: A flow description: no URL in it, and the player reads each one twice.
FLOW_CACHE_CONTROL = "private, max-age=10"
#: The longest a closed scope's complete segment list may be kept by the browser, and
#: the shortest worth saying (below it: ``no-store``).
CLOSED_SEGMENTS_MAX_AGE = 300
MIN_SEGMENTS_MAX_AGE = 30
#: The tag on a flow description the preview made from the media itself.
SYNTHESIZED_TAG = "medialake.preview_synthesized"
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
MAX_LIMIT = 300
#: Store pages one segments request follows before answering a ``Link`` (2 h of 6 s).
MAX_STORE_PAGES = 4
#: A first segments request over a bounded range longer than this may be read as
#: concurrent sub-ranges instead of page after page.
SPLIT_MIN_SECONDS = 600
#: The most sub-ranges one request is read as, and the count used when the flow declares
#: no ``segment_duration``.
SPLIT_PARTS = 4
#: Headroom on the segment count a flow's ``segment_duration`` predicts: a store may
#: declare more than the real spacing (7 s declared for segments 6.006 s apart on a test deployment)
#: or less, and a sub-range that pages wastes the whole split.
SEGMENT_COUNT_MARGIN = 1.25
_NANOS = 1_000_000_000

#: Store reads one request makes at once (a split segments range and its flow check, a
#: flow's member checks). The store client's connection pool is 50.
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="tams")


def _parallel(calls: list[Callable[[], Any]]) -> list[Any]:
    """Run ``calls`` concurrently; their results in input order.

    Every call finishes before this returns. When any raised, the first exception in
    input order is raised, so an answer is the one a sequential run would give."""
    if len(calls) <= 1:
        return [call() for call in calls]
    futures = [_pool.submit(call) for call in calls]
    outcomes: list[tuple[Any, BaseException | None]] = []
    for future in futures:
        try:
            outcomes.append((future.result(), None))
        except Exception as exc:  # noqa: BLE001 — re-raised below, in input order
            outcomes.append((None, exc))
    for _, error in outcomes:
        if error is not None:
            raise error
    return [value for value, _ in outcomes]


def _error(status: int, code: str, message: str, retry_after: float | None = None) -> Response:
    response = error_response(status_code=status, code=code, message=message)
    response.headers["Cache-Control"] = _CACHE_CONTROL
    if retry_after:
        response.headers["Retry-After"] = str(int(retry_after))
    return response


def _json(body: Any, link: str | None = None, *, cache_control: str = _CACHE_CONTROL) -> Response:
    # Not ``json_response``: a 200 is the store's own TAMS JSON, which the player reads as
    # TAMS — a ``{"data": …}`` envelope (and camelCased keys) would not be TAMS any more.
    # ``Vary: Authorization`` on every 200: a flow description and a closed segment list
    # may be kept by the browser, and the answer depends on whose token asked, so a second
    # user on the same browser profile must never be handed the first user's copy. No
    # ``Cookie`` variance: the token only ever travels in the Authorization header (the
    # authorizer reads nothing else); the only cookies are the CloudFront media cookies,
    # scoped to ``Path=/media``, which a ``/v1/...`` request never carries.
    headers = {"Cache-Control": cache_control, "Vary": "Authorization"}
    if link:
        headers["Link"] = f'<{link}>; rel="next"'
        headers["Access-Control-Expose-Headers"] = "Link"
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, separators=(",", ":")),
        headers=headers,
    )


def _nanos(value: Any) -> int | None:
    """A timeline time (decimal-string nanoseconds) as an int, or ``None``."""
    try:
        return None if value in (None, "") else int(str(value))
    except ValueError:
        return None


def _viewer() -> str:
    headers = app.current_event.headers or {}
    return next((str(v) for k, v in headers.items() if k.lower() == "authorization" and v), "")


class PlaybackScope:
    """What one playback surface may play of one store Source, and how it reads the store.

    * ``scope`` — the time that may play; every answer is narrowed to it.
    * ``open`` — still growing: a flow the store gives no ``flow_status`` is told it is
      ``ingesting``, so the player plays it live.
    * ``closed`` — the scope has an end and is not growing: closed-range reads are
      cached as closed.
    """

    tenant_id: str
    source_ref: str
    scope: TimeRange
    open: bool
    closed: bool

    def store_get(
        self, path: str, params: dict[str, str] | None = None, *, closed: bool
    ) -> tuple[Any, str | None]:
        raise NotImplementedError

    def source(self) -> tuple[Any, str | None]:
        return self.store_get(f"/sources/{quote(self.source_ref, safe='')}", closed=True)

    def members(self) -> list[str]:
        """The sources this source collects (a multi source's video, audio).

        Read once per scope (a scope lives for one request), however many flows it checks."""
        cached = getattr(self, "_member_ids", None)
        if cached is None:
            source, _ = self.source()
            collection = source.get("source_collection") if isinstance(source, dict) else None
            cached = [
                str(m.get("id")) for m in collection or [] if isinstance(m, dict) and m.get("id")
            ]
            self._member_ids = cached
        return list(cached)

    def described(self, flow: dict[str, Any]) -> dict[str, Any]:
        """The flow as answered to the player. The per-asset surface answers the store's
        own document; the preview may describe an undescribed muxed flow."""
        return flow

    def synthetic(self, flow_id: str) -> dict[str, Any] | None:  # noqa: ARG002 — a hook
        """A flow this surface describes itself (never the per-asset surface)."""
        return None

    def flow(self, flow_id: str) -> dict[str, Any]:
        synthesized = self.synthetic(flow_id) if _ID.match(flow_id or "") else None
        if synthesized is not None:
            return synthesized
        if not _ID.match(flow_id or ""):
            raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "No such flow")
        flow, _ = self.store_get(
            f"/flows/{quote(flow_id, safe='')}", {"include_timerange": "true"}, closed=False
        )
        if not isinstance(flow, dict) or not allowed_flow(flow, self.source_ref, self.members()):
            # one non-disclosing answer: a flow of another source reads as absent
            raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "No such flow")
        return flow


class _Asset(PlaybackScope):
    """The viewer's asset and what it may play."""

    def __init__(self, asset_id: str) -> None:
        #: One deadline for the whole request: the viewer check and every store read.
        self.deadline = tams_store.request_deadline()
        if not _ID.match(asset_id or ""):
            raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "No such asset")
        authorization = _viewer()
        if not authorization.strip():
            raise ScopeError(401, "UNAUTHORIZED", "Playback needs the viewer's token")
        self.tenant_id = require_tenant_id(get_current_context())
        # A call through the agent gateway names its user by its run, not its token.
        run_id = source_reads.run_id_of(app.current_event.headers)
        asset = source_reads.fetch_viewer_asset(asset_id, authorization, run_id)
        self.asset_id = asset_id
        self.connector_id = str(asset.get("connectorId") or "")
        self.source_ref = str(asset.get("sourceRef") or "")
        if not self.connector_id or not self.source_ref:
            raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "The asset is not a live source")
        self.scope = asset_scope(asset)
        timeline = asset.get("mediaTimeline") or {}
        #: Still growing: its own timeline has no end. For a cut this is not the same
        #: as its range having an end — an hour on air has both a range end and no
        #: timeline end.
        self.open = timeline.get("end") is None
        self.closed = self.scope.end is not None and not self.open
        #: How far the asset's media reaches (ns), or ``None`` before the first report.
        self.head = _nanos(timeline.get("head"))

    def store_get(
        self, path: str, params: dict[str, str] | None = None, *, closed: bool
    ) -> tuple[Any, str | None]:
        return tams_store.get(
            self.tenant_id, self.connector_id, path, params, closed=closed, deadline=self.deadline
        )


def _guarded(fn):
    # ``wraps`` keeps the route's signature: the resolver validates path parameters
    # against it (``enable_validation``) and answers 422 for a bare ``*args`` wrapper.
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ScopeError as exc:
            return _error(exc.status, exc.code, str(exc))
        except tams_store.IntegrationUnfit as exc:
            # Today's answer for every unusable integration of an asset's connector.
            logger.info("TAMS playback integration unfit", extra={"reason": exc.reason})
            return _error(
                503,
                "PLAYBACK_SOURCE_UNAVAILABLE",
                "The connector's integration cannot serve playback",
                source_reads.RETRY_AFTER_SECONDS,
            )
        except source_reads.UpstreamError as exc:
            logger.info(
                "TAMS playback upstream refusal",
                extra={"status": exc.error.status, "code": exc.error.code},
            )
            return _error(
                exc.error.status, exc.error.code, exc.error.message, exc.error.retry_after
            )

    return wrapper


def source_answer(asset: PlaybackScope, source_id: str) -> Response:
    """The scope's own source; any other source reads as absent."""
    if source_id != asset.source_ref:
        raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "No such source")
    source, _ = asset.source()
    return _json(source)


def _with_timerange(asset: PlaybackScope, flow: dict[str, Any]) -> dict[str, Any]:
    if not _ID.match(str(flow.get("id") or "")):
        return flow
    full, _ = asset.store_get(
        f"/flows/{quote(str(flow['id']), safe='')}", {"include_timerange": "true"}, closed=False
    )
    full = full if isinstance(full, dict) and full.get("id") == flow.get("id") else flow
    return _filled(asset, full)


def _edge(
    asset: PlaybackScope, flow_id: str, *, reverse: bool, closed: bool = False
) -> TimeRange | None:
    """The first (or, reversed, the last) segment's timerange, or ``None``.

    One store page of ``limit=1`` and never a further one."""
    page, _ = asset.store_get(
        f"/flows/{quote(flow_id, safe='')}/segments",
        {"timerange": "_", "limit": "1", "reverse_order": "true" if reverse else "false"},
        closed=closed,
    )
    first = page[0] if isinstance(page, list) and page else None
    if not isinstance(first, dict) or not first.get("timerange"):
        return None
    try:
        return parse_timerange(str(first["timerange"]))
    except ScopeError:
        return None


def _filled(asset: PlaybackScope, flow: dict[str, Any]) -> dict[str, Any]:
    """The flow with what the player needs and a store may leave out.

    * ``timerange`` — Omakase refuses media whose flows report none ("Provided TAMS
      media has no timerange"), and the TAMS spec makes it optional: the synthetic
      store omits it even with ``include_timerange=true``. It is the span of the flow's
      segments, so it is read from the first and the last one.
    * ``tags.flow_status: ingesting`` — Omakase plays live only for an ingesting flow.
      Whether the asset is still growing is Media Lake's own fact (its timeline has no
      end); a store that says nothing about the flow's status is told by the asset.
    """
    out = dict(flow)
    flow_id = str(flow.get("id") or "")
    if out.get("timerange") is None and _ID.match(flow_id):
        first = _edge(asset, flow_id, reverse=False)
        last = _edge(asset, flow_id, reverse=True)
        if first is not None and last is not None and first.start is not None:
            out["timerange"] = TimeRange(first.start, last.end).tams()
    tags = out.get("tags") if isinstance(out.get("tags"), dict) else {}
    if asset.open and out.get("timerange") is not None and not tags.get("flow_status"):
        out["tags"] = {**tags, "flow_status": "ingesting"}
    return out


def flows_answer(asset: PlaybackScope) -> Response:
    """The flows of the scope's source, the one that covers the scope first.

    Only ``source_id`` = the scope's own source is answered (the player's only list
    call); any other filter is an empty list, never the store's whole catalogue.
    """
    query = app.current_event.query_string_parameters or {}
    if query.get("source_id") != asset.source_ref:
        return _json([])
    flows, _ = asset.store_get(
        "/flows", {"source_id": asset.source_ref, "include_timerange": "true"}, closed=False
    )
    if not isinstance(flows, list):
        raise ScopeError(502, "PLAYBACK_SOURCE_INVALID", "The store answered no flow list")
    own = [f for f in flows if isinstance(f, dict) and f.get("source_id") == asset.source_ref]
    # A store may leave ``timerange`` out of a list answer whatever ``include_timerange``
    # says (the AWS sample store does), and the order turns on it: read each such flow.
    own = [f if f.get("timerange") is not None else _with_timerange(asset, f) for f in own]
    ordered = order_flows(own, asset.scope)
    return _json([project_flow(asset.described(dict(flow)), asset.scope) for flow in ordered])


def _readable(asset: PlaybackScope, flow_id: str) -> bool:
    try:
        asset.flow(flow_id)
    except ScopeError:
        return False
    return True


def flow_answer(asset: PlaybackScope, flow_id: str) -> Response:
    """The flow, narrowed to the scope; its members are checked concurrently.

    Answered ``private, max-age=10`` (:data:`FLOW_CACHE_CONTROL`): Omakase reads the
    flow it was given and then reads it again as ``?include_timerange=true``, which is
    the URL the resolve hands it, so the browser answers the second read itself. A flow
    description holds no URL."""
    flow = _filled(asset, asset.described(asset.flow(flow_id)))
    ids = [
        str(member["id"])
        for member in flow.get("flow_collection") or []
        if isinstance(member, dict) and member.get("id")
    ]
    readable = _parallel([functools.partial(_readable, asset, member) for member in ids])
    member_flows = [member for member, ok in zip(ids, readable, strict=True) if ok]
    return _json(project_flow(flow, asset.scope, member_flows), cache_control=FLOW_CACHE_CONTROL)


def _first_target(asset: PlaybackScope, flow_id: str, query: dict[str, str]) -> str | None:
    """The first store target of a segments request, or ``None`` when nothing of it
    is inside the scope."""
    if query.get("page"):
        return scoped_page_target(decode_page(query["page"], flow_id), asset.scope)
    requested = clip(parse_timerange(query.get("timerange")), asset.scope)
    if requested is None:
        # Past the asset (a live poll beyond an hour's end): nothing, not an error.
        return None
    try:
        limit = max(1, min(MAX_LIMIT, int(query.get("limit") or MAX_LIMIT)))
    except ValueError:
        raise ScopeError(400, "PLAYBACK_LIMIT_INVALID", "limit must be a number") from None
    params = {"timerange": requested.tams(), "limit": str(limit), "presigned": "true"}
    if query.get("reverse_order") in ("true", "false"):
        params["reverse_order"] = query["reverse_order"]
    return f"/flows/{quote(flow_id, safe='')}/segments?{urlencode(params)}"


def _target_params(target: str) -> tuple[str, dict[str, str]]:
    path, _, raw = target.partition("?")
    return path, dict(parse_qsl(raw, keep_blank_values=True))


def _splittable(target: str) -> bool:
    """A first target (no ``page``, no ``reverse_order``) over a range with both ends
    longer than :data:`SPLIT_MIN_SECONDS`."""
    _, params = _target_params(target)
    if "page" in params or "reverse_order" in params:
        return False
    span = parse_timerange(params.get("timerange"))
    if span.start is None or span.end is None:
        return False
    return span.end - span.start > SPLIT_MIN_SECONDS * _NANOS


def _split(target: str, parts: int) -> list[str]:
    """``parts`` contiguous store targets covering a splittable target's range."""
    path, params = _target_params(target)
    span = parse_timerange(params.get("timerange"))
    if span.start is None or span.end is None:
        return [target]
    length = span.end - span.start
    edges = [span.start + length * i // parts for i in range(parts)] + [span.end]
    return [
        f"{path}?{urlencode({**params, 'timerange': TimeRange(a, b).tams()})}"
        for a, b in zip(edges, edges[1:], strict=False)
    ]


def _segment_seconds(flow: dict[str, Any]) -> float | None:
    """The flow's declared ``segment_duration`` in seconds, or ``None`` when it has none."""
    duration = flow.get("segment_duration")
    if not isinstance(duration, dict):
        return None
    numerator, denominator = duration.get("numerator"), duration.get("denominator", 1)
    if (
        not isinstance(numerator, int)
        or not isinstance(denominator, int)
        or isinstance(numerator, bool)
        or isinstance(denominator, bool)
        or numerator <= 0
        or denominator <= 0
    ):
        return None
    return numerator / denominator


def _split_count(target: str, flow: dict[str, Any]) -> int:
    """How many sub-ranges to read a splittable target as: enough that each fits one
    store page (``limit``), at most :data:`SPLIT_PARTS`.

    One read when the range fits one page, and one read (followed page after page) when
    even :data:`SPLIT_PARTS` pages would not hold it, which is where a wasted split fell
    back to anyway. :data:`SPLIT_PARTS` when the flow declares no duration."""
    seconds = _segment_seconds(flow)
    if seconds is None:
        return SPLIT_PARTS
    _, params = _target_params(target)
    span = parse_timerange(params.get("timerange"))
    if span.start is None or span.end is None:
        return 1
    limit = max(1, int(params.get("limit") or MAX_LIMIT))
    expected = math.ceil((span.end - span.start) / _NANOS / seconds * SEGMENT_COUNT_MARGIN)
    parts = math.ceil(expected / limit)
    return parts if 2 <= parts <= SPLIT_PARTS else 1


def _holds_nothing(flow: dict[str, Any]) -> bool:
    """The flow's own ``timerange`` says it has no segments (``"()"``). A missing or
    unreadable timerange is not known to be empty."""
    value = flow.get("timerange")
    if not isinstance(value, str):
        return False
    try:
        return parse_timerange(value).empty
    except ScopeError:
        return False


def _read(asset: PlaybackScope, target: str) -> tuple[Any, str | None]:
    path, _, raw = target.partition("?")
    params = dict(parse_qsl(raw, keep_blank_values=True))
    span = parse_timerange(params.get("timerange"))
    closed = span.end is not None and asset.closed
    return asset.store_get(path, params, closed=closed)


def _span(target: str) -> TimeRange:
    return parse_timerange(dict(parse_qsl(target.partition("?")[2])).get("timerange"))


def _url_expiry(url: str) -> float | None:
    """When a presigned URL stops working (epoch seconds), or ``None`` when it does not say.

    SigV2 and CloudFront canned URLs carry ``Expires=<epoch>``; SigV4 carries
    ``X-Amz-Date`` and ``X-Amz-Expires`` (seconds)."""
    query = {k.lower(): v for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True)}
    try:
        if query.get("expires"):
            return float(int(query["expires"]))
        if query.get("x-amz-date") and query.get("x-amz-expires"):
            signed = datetime.strptime(query["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            return signed.timestamp() + int(query["x-amz-expires"])
    except ValueError:
        return None
    return None


def _earliest_expiry(items: list[dict[str, Any]]) -> float | None:
    """The first moment any segment URL stops working; ``None`` when there is no URL or
    any URL does not say when."""
    expiries = []
    for segment in items:
        for entry in segment.get("get_urls") or []:
            expiry = _url_expiry(str(entry.get("url") or "")) if isinstance(entry, dict) else None
            if expiry is None:
                return None
            expiries.append(expiry)
    return min(expiries) if expiries else None


def segments_cache_control(
    asset: PlaybackScope, items: list[dict[str, Any]], span: TimeRange, *, now: float
) -> str:
    """``private, max-age=N`` for a complete list of a closed scope, else ``no-store``.

    The browser may keep the list only while every URL in it still has the whole range
    left to play: ``N = min(CLOSED_SEGMENTS_MAX_AGE, earliest expiry - now - range)``,
    and only when ``N >= MIN_SEGMENTS_MAX_AGE``. A growing scope's list changes, and a
    URL that does not say when it expires is never cached."""
    if not asset.closed or span.start is None or span.end is None:
        return _CACHE_CONTROL
    expiry = _earliest_expiry(items)
    if expiry is None:
        return _CACHE_CONTROL
    max_age = int(min(CLOSED_SEGMENTS_MAX_AGE, expiry - now - (span.end - span.start) / _NANOS))
    return f"private, max-age={max_age}" if max_age >= MIN_SEGMENTS_MAX_AGE else _CACHE_CONTROL


def _complete(asset: PlaybackScope, items: list[dict[str, Any]], span: TimeRange) -> Response:
    return _json(items, cache_control=segments_cache_control(asset, items, span, now=time.time()))


def _distinct(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``items`` without a repeat of a segment that spans a sub-range boundary."""
    seen: set[tuple[str, str]] = set()
    out = []
    for item in items:
        key = (str(item.get("object_id")), str(item.get("timerange")))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def segments_answer(asset: PlaybackScope, flow_id: str) -> Response:
    """The flow's segments within the scope.

    The store pages at 300 segments (an hour of 6 s segments is two pages); this follows
    up to :data:`MAX_STORE_PAGES` of them itself, so a player normally gets one answer.
    Beyond that it answers a ``Link`` to its own route with an opaque ``page`` token.
    Every store request carries a range clipped to the scope and ``limit`` ≤ 300. A flow
    the surface describes itself has no segments of its own (its root carries them).

    The flow check runs alongside the first store read (its answer wins: a flow the
    scope may not play reads as absent, whatever the store said), except for a first
    request over a bounded range longer than :data:`SPLIT_MIN_SECONDS`: there the check
    runs first, because the flow says how to read the range. A flow whose own timerange
    is empty answers ``[]`` with no segment read; otherwise the range is read as as many
    concurrent sub-ranges as its ``segment_duration`` needs for each to fit one page
    (:func:`_split_count`, at most :data:`SPLIT_PARTS`), or as one read. When a
    sub-range pages, that answer is dropped and the range is read page after page as
    before, so ``Link`` and ``page`` mean what they did.
    """
    if _ID.match(flow_id or "") and asset.synthetic(flow_id) is not None:
        return _json([])
    query = app.current_event.query_string_parameters or {}
    try:
        target = _first_target(asset, flow_id, query)
    except ScopeError:
        asset.flow(flow_id)  # a flow the scope may not play reads as absent first
        raise
    if target is None:
        asset.flow(flow_id)
        return _json([])
    span = _span(target)
    first: tuple[Any, str | None] | None
    if _splittable(target):
        flow = asset.flow(flow_id)  # a flow the scope may not play reads as absent first
        if _holds_nothing(flow):
            return _complete(asset, [], span)
        count = _split_count(target, flow)
        if count >= 2:
            pages = _parallel([functools.partial(_read, asset, p) for p in _split(target, count)])
            if all(next_target is None for _, next_target in pages):
                items = _distinct([s for page, _ in pages for s in project_segments(page)])
                return _complete(asset, items, span)
            first = None  # a sub-range pages: read the range page after page instead
        else:
            first = _read(asset, target)
    else:
        check = functools.partial(asset.flow, flow_id)
        _, first = _parallel([check, functools.partial(_read, asset, target)])
    items: list[dict[str, Any]] = []
    for _ in range(MAX_STORE_PAGES):
        page, next_target = first if first is not None else _read(asset, target)
        first = None
        items.extend(project_segments(page))
        target = scoped_page_target(next_target, asset.scope) if next_target else None
        if target is None:
            return _complete(asset, items, span)
    own = app.current_event.request_context.path or app.current_event.path
    return _json(items, f"{own}?{urlencode({'page': encode_page(target)})}")


# The routes come after the narrowing above, so the preview module (which the handler
# imports next) can import that narrowing while this module is still being loaded.
from handler import app, logger  # noqa: E402  (Lambda bundle root)


@app.get("/media/tams/<asset_id>/sources/<source_id>")
@_guarded
def get_tams_source(asset_id: str, source_id: str):
    """The asset's own source; any other source reads as absent."""
    return source_answer(_Asset(asset_id), source_id)


@app.get("/media/tams/<asset_id>/flows")
@_guarded
def list_tams_flows(asset_id: str):
    """The flows of the asset's source, the one that covers the asset first."""
    return flows_answer(_Asset(asset_id))


@app.get("/media/tams/<asset_id>/flows/<flow_id>")
@_guarded
def get_tams_flow(asset_id: str, flow_id: str):
    """The flow, narrowed to the asset."""
    return flow_answer(_Asset(asset_id), flow_id)


@app.get("/media/tams/<asset_id>/flows/<flow_id>/segments")
@_guarded
def get_tams_segments(asset_id: str, flow_id: str):
    """The flow's segments within the asset."""
    return segments_answer(_Asset(asset_id), flow_id)


__all__ = [
    "CLOSED_SEGMENTS_MAX_AGE",
    "FLOW_CACHE_CONTROL",
    "MAX_LIMIT",
    "MAX_STORE_PAGES",
    "SEGMENT_COUNT_MARGIN",
    "SPLIT_MIN_SECONDS",
    "SPLIT_PARTS",
    "PlaybackScope",
    "flow_answer",
    "flows_answer",
    "get_tams_flow",
    "get_tams_segments",
    "get_tams_source",
    "list_tams_flows",
    "segments_answer",
    "segments_cache_control",
    "source_answer",
]
