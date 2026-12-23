"""What one asset may play of its TAMS source — the pure half of the playback surface.

The Omakase player loads a live-source asset as TAMS against
``media/tams/{assetId}/flows/{flowId}`` (design ``live-source-tams-playback``). Every
answer is the store's own JSON, narrowed to the asset:

* **Source** — the asset's own source; its flows are listed the one covering the asset
  first (:func:`order_flows`), because that is the one the player plays.
* **Flows** — the asset's source's flows and the flows of the sources it collects (a
  multi source's video and audio); nothing else in the store is reachable.
* **Time** — a source asset plays ``[timeline start, open)``; an asset cut from it
  plays its own range ``[start, end)``. A flow's ``timerange`` is reported as its
  intersection with that, so the player's default window lands on the asset. A
  segments request is answered for its overlap with it; one wholly outside is refused.
* **Segments** — only presigned ``get_urls`` survive: the other entries name the
  store's bucket with no credential, which no browser can use.

TAMS timestamps are ``"<seconds>:<nanoseconds>"``; ranges are ``[a_b)``, with either
end open (``[a_``, ``_b)``). Everything here works in integer nanoseconds and writes
half-open ``[a_b)`` back.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_NANOS = 1_000_000_000

_TIMESTAMP = re.compile(r"^(-?\d+)(?::(\d{1,9}))?$")
_RANGE = re.compile(r"^([\[(])?([^_\])]*)?(_)?([^_\])]*)?([\])])?$")


class ScopeError(ValueError):
    """A request the surface refuses: ``status`` and ``code`` are the answer."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class TimeRange:
    """Half-open ``[start, end)`` in nanoseconds; ``None`` is an open end."""

    start: int | None
    end: int | None

    @property
    def empty(self) -> bool:
        return self.start is not None and self.end is not None and self.end <= self.start

    def intersect(self, other: TimeRange) -> TimeRange:
        starts = [v for v in (self.start, other.start) if v is not None]
        ends = [v for v in (self.end, other.end) if v is not None]
        return TimeRange(max(starts) if starts else None, min(ends) if ends else None)

    def tams(self) -> str:
        start = format_timestamp(self.start) if self.start is not None else ""
        end = format_timestamp(self.end) if self.end is not None else ""
        if self.start is not None and self.end is not None:
            return f"[{start}_{end})"
        if self.start is not None:
            return f"[{start}_"
        if self.end is not None:
            return f"_{end})"
        return "_"


def parse_timestamp(value: str) -> int:
    """A TAMS timestamp, ``<seconds>:<nanoseconds>``, as nanoseconds.

    The part after the colon is a COUNT of nanoseconds, as TAMS defines it and as
    :func:`format_timestamp` and ``shared_utilities.tams.models.TamsTimestamp`` write
    it: ``"10:5"`` is 10 s and 5 ns, and ``"10:6000000"`` is 10.006 s. It used to be
    read as a decimal fraction (``"10:5"`` as 10.5 s), which agreed with the count only
    for nine digits, so a time whose nanoseconds are under a tenth of a second (every
    third boundary of 6.006 s segments) was read up to a second late. Leading zeros are
    accepted and change nothing (``"10:000000005"`` is also 5 ns).

    The sign is the text's, not the seconds' value: ``"-0:5"`` is 5 ns before zero.
    """
    text = value.strip()
    match = _TIMESTAMP.match(text)
    if match is None:
        raise ScopeError(400, "PLAYBACK_TIMERANGE_INVALID", f"not a TAMS timestamp: {value!r}")
    magnitude = abs(int(match.group(1))) * _NANOS + int(match.group(2) or "0")
    return -magnitude if text.startswith("-") else magnitude


def format_timestamp(ns: int) -> str:
    sign = "-" if ns < 0 else ""
    seconds, nanos = divmod(abs(ns), _NANOS)
    return f"{sign}{seconds}:{nanos}"


def parse_timerange(value: str | None) -> TimeRange:
    """A TAMS timerange as half-open nanoseconds; ``None``/``"_"`` is unbounded."""
    if value is None or value.strip() in ("", "_", "[_]", "(_)"):
        return TimeRange(None, None)
    text = value.strip()
    if text in ("()", "[)", "(]"):
        return TimeRange(0, 0)
    match = _RANGE.match(text)
    if match is None:
        raise ScopeError(400, "PLAYBACK_TIMERANGE_INVALID", f"not a TAMS timerange: {value!r}")
    opener, start_text, underscore, end_text, closer = match.groups()
    if underscore is None:
        # an instant: "[a]"
        instant = parse_timestamp(start_text or "")
        return TimeRange(instant, instant + 1)
    start = parse_timestamp(start_text) if start_text else None
    end = parse_timestamp(end_text) if end_text else None
    if start is not None and opener == "(":
        start += 1
    if end is not None and closer == "]":
        end += 1
    return TimeRange(start, end)


def _ns(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(str(value))


def asset_scope(asset: Mapping[str, Any]) -> TimeRange:
    """What ``asset`` (the viewer's core read) may play.

    An asset cut from a source plays its derivation range; a source asset plays its
    timeline from the start, open at the end while it grows and up to its end once
    complete.
    """
    derivation = asset.get("derivation") if isinstance(asset.get("derivation"), Mapping) else {}
    rng = derivation.get("range") if isinstance(derivation.get("range"), Mapping) else {}
    timeline = asset.get("mediaTimeline") if isinstance(asset.get("mediaTimeline"), Mapping) else {}
    if rng.get("start") is not None:
        return TimeRange(_ns(rng.get("start")), _ns(rng.get("end")))
    if timeline.get("start") is None:
        raise ScopeError(404, "REPRESENTATION_UNAVAILABLE", "The asset has no media yet")
    return TimeRange(_ns(timeline.get("start")), _ns(timeline.get("end")))


def clip(requested: TimeRange, scope: TimeRange) -> TimeRange | None:
    """``requested`` within ``scope``, or ``None`` when nothing of it is inside.

    Nothing inside is an empty answer, not a refusal: TAMS answers a range it holds no
    segments for with an empty list, and a player polling the live edge of an hour cut
    from a source keeps asking past the cut's end until the asset completes and it
    reloads. A 416 there failed every poll ("live segment poll failed") while the
    store, asked the same, would have said "nothing yet".
    """
    clipped = requested.intersect(scope)
    return None if clipped.empty else clipped


def allowed_flow(flow: Mapping[str, Any], source_ref: str, members: Iterable[str]) -> bool:
    """A flow of the asset's source, or of a source that source collects."""
    source_id = str(flow.get("source_id") or "")
    return source_id == source_ref or source_id in set(members)


def project_flow(
    flow: Mapping[str, Any], scope: TimeRange, allowed_flow_ids: Iterable[str] | None = None
) -> dict[str, Any]:
    """The flow as this asset sees it: its ``timerange`` within the asset, and its
    ``flow_collection`` narrowed to flows the asset may play (when known)."""
    out = dict(flow)
    if flow.get("timerange") is not None:
        narrowed = parse_timerange(str(flow["timerange"])).intersect(scope)
        out["timerange"] = "()" if narrowed.empty else narrowed.tams()
    if allowed_flow_ids is not None and isinstance(flow.get("flow_collection"), list):
        allowed = set(allowed_flow_ids)
        out["flow_collection"] = [
            member
            for member in flow["flow_collection"]
            if isinstance(member, Mapping) and str(member.get("id")) in allowed
        ]
    return out


def _ingesting(flow: Mapping[str, Any]) -> bool:
    tags = flow.get("tags") if isinstance(flow.get("tags"), Mapping) else {}
    return tags.get("flow_status") == "ingesting" or flow.get("status") == "ingesting"


def order_flows(flows: Iterable[Mapping[str, Any]], scope: TimeRange) -> list[Mapping[str, Any]]:
    """The source's flows, the one the asset should play first.

    The player plays the FIRST flow a ``/flows?source_id=`` answer lists. A source can
    have several (a stopped recording and the one ingesting now), and which one holds
    the asset's media depends on the asset's range, so the order is chosen here: flows
    whose timerange overlaps the asset come first, an ingesting flow before a stopped
    one, then the one reaching latest. A flow with no timerange holds no media yet and
    goes last. Stable otherwise.
    """

    def key(flow: Mapping[str, Any]) -> tuple[int, int, int]:
        if flow.get("timerange") is None:
            return (2, 1, 0)
        span = parse_timerange(str(flow["timerange"]))
        overlaps = not span.intersect(scope).empty
        reach = span.end if span.end is not None else 2**63
        return (0 if overlaps else 1, 0 if _ingesting(flow) else 1, -reach)

    return sorted((f for f in flows if isinstance(f, Mapping)), key=key)


def project_segments(items: Any) -> list[dict[str, Any]]:
    """Segments with presigned ``get_urls`` only."""
    if not isinstance(items, list):
        raise ScopeError(502, "PLAYBACK_SOURCE_INVALID", "The store answered no segment list")
    out = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        segment = dict(item)
        urls = item.get("get_urls")
        if isinstance(urls, list):
            segment["get_urls"] = [
                u for u in urls if isinstance(u, Mapping) and u.get("presigned") is True
            ]
        out.append(segment)
    return out


def encode_page(target: str) -> str:
    """The store's next-page target as an opaque ``page`` token."""
    return base64.urlsafe_b64encode(target.encode("utf-8")).decode("ascii").rstrip("=")


def decode_page(token: str, flow_id: str) -> str:
    """The store target a ``page`` token names; it must be this flow's segments."""
    try:
        padded = token + "=" * (-len(token) % 4)
        target = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ScopeError(400, "PLAYBACK_PAGE_INVALID", "Unreadable page token") from None
    path = target.split("?", 1)[0]
    if path != f"/flows/{flow_id}/segments":
        raise ScopeError(400, "PLAYBACK_PAGE_INVALID", "The page token names another resource")
    return target


#: What a segments page target may carry on to the store. Anything else in a store
#: link (or a token the browser altered) is dropped rather than forwarded.
PAGE_PARAMS = ("page", "reverse_order")
#: The most segments one store page may be asked for (the store's own default).
MAX_PAGE_LIMIT = 300


def scoped_page_target(target: str, scope: TimeRange) -> str | None:
    """A store next-page target, re-scoped: its ``timerange`` clipped to ``scope``.

    The token is the store's own link, but it comes back from the browser, so its
    query is not trusted. Whatever range it names is narrowed to the asset (a target
    with no range gets the asset's); only :data:`PAGE_PARAMS` are kept; ``limit`` is
    capped at :data:`MAX_PAGE_LIMIT`; and ``presigned=true`` is always asked for, since
    only presigned URLs survive :func:`project_segments` and a store link that drops it
    would answer a page of segments the browser cannot fetch. ``None`` when nothing of
    the range is inside the asset.
    """
    from urllib.parse import parse_qsl, urlencode

    path, _, query = target.partition("?")
    given = dict(parse_qsl(query, keep_blank_values=True))
    clipped = clip(parse_timerange(given.get("timerange")), scope)
    if clipped is None:
        return None
    params = [(k, given[k]) for k in PAGE_PARAMS if given.get(k)]
    try:
        limit = max(1, min(MAX_PAGE_LIMIT, int(given.get("limit") or MAX_PAGE_LIMIT)))
    except ValueError:
        limit = MAX_PAGE_LIMIT
    params += [("limit", str(limit)), ("presigned", "true"), ("timerange", clipped.tams())]
    return f"{path}?{urlencode(params)}"


# ---------------------------------------------------------------------------
# The connector-creation preview (live-source)
# ---------------------------------------------------------------------------

#: A Sources-list ``label`` filter: 1-256 printable characters, no control character
#: (the rule of the assets service's provider ids).
_LABEL = re.compile(r"^[^\x00-\x1f\x7f]{1,256}$")
#: The Sources list's page size bounds.
SOURCES_MAX_LIMIT = 50
#: What a Sources page target may carry on to the store.
SOURCES_PAGE_PARAMS = ("page", "label", "limit")


def check_sources_label(value: str | None) -> str | None:
    """The ``label`` filter, or ``None`` when absent; 400 ``PREVIEW_LABEL_INVALID``."""
    if value is None:
        return None
    if not _LABEL.match(value) or not value.isprintable():
        raise ScopeError(400, "PREVIEW_LABEL_INVALID", "label must be 1-256 printable characters")
    return value


def check_sources_limit(value: str | None) -> int:
    """The page size, 1-50 (default 50); 400 ``PREVIEW_LIMIT_INVALID`` otherwise."""
    if value is None:
        return SOURCES_MAX_LIMIT
    if not re.fullmatch(r"[0-9]{1,3}", value) or not 1 <= int(value) <= SOURCES_MAX_LIMIT:
        raise ScopeError(
            400, "PREVIEW_LIMIT_INVALID", f"limit must be a number from 1 to {SOURCES_MAX_LIMIT}"
        )
    return int(value)


def decode_sources_page(token: str) -> dict[str, str]:
    """The store query a Sources ``page`` token names: only ``page``, ``label`` and
    ``limit`` (each checked, ``limit`` capped at 50), for ``/sources`` only. Anything else
    the token carries is dropped; 400 ``PREVIEW_PAGE_INVALID`` for an unreadable token,
    another path or an invalid kept value."""
    from urllib.parse import parse_qsl

    try:
        padded = token + "=" * (-len(token) % 4)
        target = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ScopeError(400, "PREVIEW_PAGE_INVALID", "Unreadable page token") from None
    path, _, query = target.partition("?")
    if path != "/sources":
        raise ScopeError(400, "PREVIEW_PAGE_INVALID", "The page token names another resource")
    given = dict(parse_qsl(query, keep_blank_values=True))
    kept: dict[str, str] = {}
    try:
        if given.get("page"):
            kept["page"] = given["page"]
        label = check_sources_label(given.get("label"))
        if label is not None:
            kept["label"] = label
        if "limit" in given:
            kept["limit"] = str(min(check_sources_limit(given["limit"]), SOURCES_MAX_LIMIT))
    except ScopeError:
        raise ScopeError(
            400, "PREVIEW_PAGE_INVALID", "The page token carries an invalid value"
        ) from None
    return kept


def preview_window(
    first_start: int | None, edge: int | None, *, live: bool, window_ns: int
) -> TimeRange | None:
    """What a preview plays of a Source whose media spans ``[first_start, edge)``.

    Live: the last ``window_ns`` back from the live edge (it moves with the edge, since
    it is recomputed per request). Not live: the whole Source when it is no longer than
    the window, else its last ``window_ns``. ``None`` when the Source holds no media.
    Always closed at ``edge``, so every segments query of the preview has a bound.
    """
    if edge is None or first_start is None or edge <= first_start:
        return None
    if not live and edge - first_start <= window_ns:
        return TimeRange(first_start, edge)
    return TimeRange(max(first_start, edge - window_ns), edge)
