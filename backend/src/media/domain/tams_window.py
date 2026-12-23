"""One playback window of a live-source asset, as a flat segment list (pure).

The Omakase player speaks TAMS to the per-asset read surface (``routes.tams_playback``)
and pages through a flow itself. The MCP Apps viewer (``ui://media-lake/player.html``,
rendered by an MCP host such as Claude Desktop) cannot: it holds no token and makes no
API request. It is handed one **window** instead: the segments of one flow over a
bounded part of the asset, each with the store's presigned URL, its start in the
asset's own milliseconds and its length. The viewer writes an HLS media playlist from
that list in memory and plays it with Media Source Extensions; another part of the
asset is another window. A source whose video and audio are separate flows gives two
lists, one of each (see "a source with video and audio in separate flows" below).

* **Asset time.** A window is asked for and answered in the asset's own milliseconds:
  0 is the scope's start (a cut's range start, a source's timeline start), the same
  origin segments, moments and the transcript count from.
* **Which part.** ``start_ms`` names where the window begins. Without one, a complete
  asset plays from its start and a growing one plays the most recent span before its
  head ("recent", not a live edge: the window does not grow).
* **Bounded.** A window is at most :data:`MAX_SPAN_SECONDS` long and
  :data:`MAX_SEGMENTS` segments, whatever is asked: every segment is a presigned URL of
  about a kilobyte, and the list travels in one tool result.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from domain.tams_scope import ScopeError, TimeRange

from shared_utilities.tams.models import TamsTimeRange

#: The span a window covers when the caller names none.
DEFAULT_SPAN_SECONDS = 600
MIN_SPAN_SECONDS = 30
MAX_SPAN_SECONDS = 1800
#: The most segments one window carries (30 minutes of 3 s segments).
MAX_SEGMENTS = 600
#: The container the viewer can play (hls.js transmuxes MPEG-TS; a TAMS flow carries no
#: initialisation segment, so fragmented MP4 cannot be played from a segment list).
PLAYABLE_CONTAINERS = frozenset({"video/mp2t"})

_NANOS = 1_000_000_000
_NANOS_PER_MS = 1_000_000


def parse_span_seconds(value: str | None) -> int:
    """``spanSeconds`` clamped to the allowed span; the default when absent."""
    if value in (None, ""):
        return DEFAULT_SPAN_SECONDS
    try:
        seconds = int(str(value))
    except ValueError:
        raise ScopeError(400, "PLAYBACK_WINDOW_INVALID", "spanSeconds must be a number") from None
    return max(MIN_SPAN_SECONDS, min(MAX_SPAN_SECONDS, seconds))


def parse_start_ms(value: str | None) -> int | None:
    """``startMs`` as a non-negative integer, or ``None`` when absent."""
    if value in (None, ""):
        return None
    try:
        start = int(str(value))
    except ValueError:
        raise ScopeError(400, "PLAYBACK_WINDOW_INVALID", "startMs must be a number") from None
    if start < 0:
        raise ScopeError(400, "PLAYBACK_WINDOW_INVALID", "startMs must not be negative")
    return start


def window_range(
    scope: TimeRange,
    *,
    start_ms: int | None,
    span_seconds: int,
    growing: bool,
    head: int | None,
) -> TimeRange | None:
    """The part of ``scope`` one window covers, or ``None`` when nothing of it is inside.

    ``scope.start`` is the asset's time 0. ``head`` is how far the asset's media reaches
    (its timeline head); nothing past it exists yet, so a window never runs past it.
    """
    if scope.start is None:
        return None
    span = span_seconds * _NANOS
    edge = _edge(scope, head)
    if start_ms is not None:
        start = scope.start + start_ms * _NANOS_PER_MS
    elif growing and edge is not None:
        start = max(scope.start, edge - span)
    else:
        start = scope.start
    window = TimeRange(start, start + span).intersect(TimeRange(scope.start, edge))
    return None if window.empty else window


def _edge(scope: TimeRange, head: int | None) -> int | None:
    """Where the asset's playable media ends: its range end, or its head if earlier."""
    ends = [value for value in (scope.end, head) if value is not None]
    return min(ends) if ends else None


def has_earlier(scope: TimeRange, window: TimeRange) -> bool:
    return scope.start is not None and window.start is not None and window.start > scope.start


def has_later(scope: TimeRange, window: TimeRange, head: int | None) -> bool:
    """Whether media follows the window. An asset with no known end is asked again."""
    edge = _edge(scope, head)
    if window.end is None:
        return False
    return edge is None or window.end < edge


def _segment_url(item: Mapping[str, Any]) -> str | None:
    """The first presigned ``https`` URL of a segment, or ``None``."""
    for entry in item.get("get_urls") or []:
        if not isinstance(entry, Mapping) or entry.get("presigned") is not True:
            continue
        url = entry.get("url")
        if isinstance(url, str) and url.startswith("https://"):
            return url
    return None


def _segment_bounds(value: Any) -> tuple[int, int] | None:
    """A segment's ``[start, end)`` in nanoseconds, or ``None`` when it has no bounded,
    non-empty range.

    Read with the shared TAMS model rather than ``tams_scope.parse_timerange``: it is
    the store's own document, so its inclusivity is applied as written and a malformed
    range is left out instead of refusing the request. Both read the part after the
    colon as a count of nanoseconds (``"10:5"`` is 10 s and 5 ns); the viewer maps
    playback time to asset time from these values.
    """
    try:
        span = TamsTimeRange.parse(str(value or ""))
    except ValueError:
        return None
    if span.empty or span.start is None or span.end is None:
        return None
    start = span.start.total_nanoseconds + (0 if span.include_start else 1)
    end = span.end.total_nanoseconds + (1 if span.include_end else 0)
    return (start, end) if end > start else None


def window_segments(items: Iterable[Any], origin: int) -> list[dict[str, Any]]:
    """Segments as ``{url, s, d}``: start and length in the asset's milliseconds.

    A segment without a bounded timerange or a presigned ``https`` URL cannot be played
    and is left out. The list is in time order, without overlap (a segment starting
    before the one before it ends is dropped: a store listing one object under two
    flows' ranges), and at most :data:`MAX_SEGMENTS` long.
    """
    rows: list[tuple[int, int, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        url = _segment_url(item)
        if url is None:
            continue
        bounds = _segment_bounds(item.get("timerange"))
        if bounds is None:
            continue
        rows.append((*bounds, url))
    rows.sort(key=lambda row: row[0])
    out: list[dict[str, Any]] = []
    last_end: int | None = None
    for start, end, url in rows:
        if last_end is not None and start < last_end:
            continue
        last_end = end
        out.append(
            {
                "url": url,
                "s": (start - origin) // _NANOS_PER_MS,
                "d": max(1, round((end - start) / _NANOS_PER_MS)),
            }
        )
        if len(out) >= MAX_SEGMENTS:
            break
    return out


def playable_container(
    flow: Mapping[str, Any], containers: frozenset[str] = PLAYABLE_CONTAINERS
) -> bool:
    """Whether the viewer can play the flow's segments.

    A flow that names no container is taken as playable rather than refused on a
    missing optional field; a wrong guess fails in the viewer, which then shows the
    link into Media Lake's own player."""
    container = flow.get("container")
    if container in (None, ""):
        return True
    return str(container).strip().lower() in containers


# --- a source with video and audio in separate flows ---------------------------------
#
# A source's root flow may carry no segments of its own and collect the flows that do
# (``flow_collection``): one or more video flows and one or more audio flows. The window
# then carries two lists, the video flow's segments and one audio flow's, and the viewer
# plays them together (an HLS master playlist with an audio rendition).

VIDEO_FORMAT = "urn:x-nmos:format:video"
AUDIO_FORMAT = "urn:x-nmos:format:audio"
#: What an audio-only flow's segments may be: MPEG-TS, or raw AAC (ADTS), which hls.js
#: plays without an initialisation segment too.
PLAYABLE_AUDIO_CONTAINERS = frozenset({"video/mp2t", "audio/aac"})
#: The video flow played when a collector holds several sizes, in preference order
#: (the connector's own, ``shared_utilities.tams.topology``); any other size after them,
#: as listed.
PREFERRED_VIDEO_HEIGHTS = (1080, 720, 2160)
#: The most collecting flows of one source whose members are read for one window, and
#: the most members read of each (``TOPOLOGY_MAX_COLLECTION_MEMBERS``).
MAX_COLLECTORS = 4
MAX_COLLECTION_MEMBERS = 24
#: Two segments further apart than this are not contiguous.
GAP_MS = 500
_LANGUAGE = re.compile(r"[A-Za-z0-9]{1,8}(-[A-Za-z0-9]{1,8}){0,4}")


def member_ids(flow: Mapping[str, Any]) -> list[str]:
    """The ids of the flows ``flow`` collects, as listed, distinct and bounded."""
    out: list[str] = []
    for member in flow.get("flow_collection") or []:
        member_id = str(member.get("id") or "") if isinstance(member, Mapping) else ""
        if member_id and member_id not in out:
            out.append(member_id)
        if len(out) >= MAX_COLLECTION_MEMBERS:
            break
    return out


def flow_height(flow: Mapping[str, Any]) -> int | None:
    params = flow.get("essence_parameters")
    if not isinstance(params, Mapping):
        return None
    for key in ("height", "frame_height", "frameHeight"):
        value = params.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str) and value.isdigit() and int(value) > 0:
            return int(value)
    return None


def pick_video(flows: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The video flow to play: a preferred size first, else the first listed."""

    def rank(flow: Mapping[str, Any]) -> int:
        height = flow_height(flow)
        if height in PREFERRED_VIDEO_HEIGHTS:
            return PREFERRED_VIDEO_HEIGHTS.index(height)
        return len(PREFERRED_VIDEO_HEIGHTS)

    candidates = [f for f in flows if f.get("format") == VIDEO_FORMAT and playable_container(f)]
    return min(candidates, key=rank) if candidates else None  # ``min`` keeps the first of equals


def pick_audio(flows: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The audio flow to play: the first listed (choosing a language is for later)."""
    for flow in flows:
        if flow.get("format") == AUDIO_FORMAT and playable_container(
            flow, PLAYABLE_AUDIO_CONTAINERS
        ):
            return flow
    return None


def flow_language(flow: Mapping[str, Any]) -> str | None:
    """The flow's language tag when it names a well-formed one, else ``None``.

    Read where the connector reads it (``tags``, then ``essence_parameters``). The viewer
    writes it into a playlist attribute, so anything that is not a plain language tag is
    left out here."""
    tags = flow.get("tags") if isinstance(flow.get("tags"), Mapping) else {}
    params = (
        flow.get("essence_parameters")
        if isinstance(flow.get("essence_parameters"), Mapping)
        else {}
    )
    candidates = [tags.get(k) for k in ("hls_language", "language", "lang")]
    candidates += [params.get(k) for k in ("language", "lang")]
    for value in candidates:
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if isinstance(value, str) and _LANGUAGE.fullmatch(value.strip()):
            return value.strip().casefold()
    return None


def _first_gap(segments: list[dict[str, Any]]) -> int | None:
    """Where the first gap in a time-ordered list begins (ms), or ``None``."""
    for before, after in zip(segments, segments[1:], strict=False):
        end = before["s"] + before["d"]
        if after["s"] - end > GAP_MS:
            return end
    return None


def paired(
    video: list[dict[str, Any]], audio: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """A video and an audio segment list the viewer can play together, and whether
    they were cut short.

    * Audio that ends before the video begins is dropped: the video's first segment is
      where playback time 0 is.
    * Both lists stop at the first gap in either (media the store no longer holds).
      One list can say "the timeline breaks here"; two lists whose breaks fall at
      different places cannot be played together across them. What follows the gap is
      the next window (the caller reports ``hasLater``).
    """
    if not video:
        return [], [], False
    origin = video[0]["s"]
    audio = [seg for seg in audio if seg["s"] + seg["d"] > origin]
    gaps = [gap for gap in (_first_gap(video), _first_gap(audio)) if gap is not None]
    if not gaps:
        return video, audio, False
    cut = min(gaps)
    return (
        [seg for seg in video if seg["s"] < cut],
        [seg for seg in audio if seg["s"] < cut],
        True,
    )


__all__ = [
    "AUDIO_FORMAT",
    "DEFAULT_SPAN_SECONDS",
    "GAP_MS",
    "MAX_COLLECTION_MEMBERS",
    "MAX_COLLECTORS",
    "MAX_SEGMENTS",
    "MAX_SPAN_SECONDS",
    "MIN_SPAN_SECONDS",
    "PLAYABLE_AUDIO_CONTAINERS",
    "PLAYABLE_CONTAINERS",
    "PREFERRED_VIDEO_HEIGHTS",
    "VIDEO_FORMAT",
    "flow_height",
    "flow_language",
    "has_earlier",
    "has_later",
    "member_ids",
    "paired",
    "parse_span_seconds",
    "parse_start_ms",
    "pick_audio",
    "pick_video",
    "playable_container",
    "window_range",
    "window_segments",
]
