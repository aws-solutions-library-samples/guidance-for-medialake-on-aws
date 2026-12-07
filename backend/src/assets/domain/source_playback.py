"""The TAMS playback descriptor ``POST /assets/{id}/resolve`` answers for a live-source asset.

``{kind: "tams", url, live, origin?, timerange?, windowSeconds?}`` (design
``live-source-tams-playback``). The Omakase player loads ``url`` as TAMS: it is the
asset's source on the media Lambda's per-asset read surface,
``media/tams/{assetId}/sources/{sourceRef}``, which answers the store's own JSON
narrowed to what this asset may play (its source's flows, its time range).

* A **source asset** still growing plays a sliding live window of
  :data:`LIVE_WINDOW_SECONDS` (``live: true, windowSeconds``); once complete, the last
  :data:`LIVE_WINDOW_SECONDS` of it on demand (all of it when shorter).
* An asset **cut from a source** plays its own range: ``[start_end)`` once complete,
  ``[start_`` (start-over live) while its hour is still on air.

Either plays its playing rendition's flow (``media/tams/{assetId}/flows/{playbackRef}``,
:func:`flow_url`) instead of its Source while the renditions gate holds.

``url`` is **API-base-relative** (no leading slash), like the route paths the SPA calls
through its configured API base: every request must carry the viewer's token, so it is
an API route, never the cookie-authorized ``/media/*`` CloudFront behaviour.

``origin`` is the TAMS timestamp the asset's own time 0 sits at (a cut's start, a
source's timeline start): everything the platform records on the asset — segments, a
moment's ``startMs`` — counts from it, so a player maps asset time to flow time with it.

TAMS timestamps are ``"<seconds>:<nanoseconds>"``; the asset's times are integer
nanoseconds.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import quote

MEDIA_TAMS_PREFIX = "media/tams"
KIND_TAMS = "tams"
#: ``location.delivery`` of a source Location in a resolve answer.
DELIVERY_TAMS = "tams"
#: The live window a growing source asset plays. Other ranges are for later; the
#: read surface already answers any range inside the asset.
LIVE_WINDOW_SECONDS = 3600
_NANOS = 1_000_000_000


def source_url(asset_id: str, source_ref: str) -> str:
    return f"{MEDIA_TAMS_PREFIX}/{quote(asset_id, safe='')}/sources/{quote(source_ref, safe='')}"


#: Omakase reads the flow it is given, then reads it again as
#: ``/flows/{id}?include_timerange=true``; naming that URL here makes the two reads one
#: URL, which the media surface lets the browser reuse (``private, max-age=10``).
FLOW_QUERY = "include_timerange=true"


def flow_url(asset_id: str, playback_ref: str) -> str:
    """The playing rendition's flow on the per-asset read surface.

    ``playback_ref`` is the rendition's own (the root flow it plays; a ladder rung's
    differs from its external id). The media surface checks the flow belongs to the
    asset's Source.
    """
    asset, flow = quote(asset_id, safe=""), quote(playback_ref, safe="")
    return f"{MEDIA_TAMS_PREFIX}/{asset}/flows/{flow}?{FLOW_QUERY}"


def tams_timestamp(ns: int) -> str:
    seconds, nanos = divmod(ns, _NANOS)
    return f"{seconds}:{nanos}"


def _ns(value: object) -> int | None:
    if value in (None, ""):
        return None
    return int(str(value))


def playback_descriptor(
    asset_id: str,
    source_ref: str,
    timeline: Mapping | None,
    derivation: Mapping | None = None,
    *,
    playback_ref: str | None = None,
) -> dict:
    """The descriptor for ``asset_id`` playing ``source_ref``.

    ``derivation`` is the core's stored record (``domain.derivation.Derivation.record``:
    ``start``/``end`` in ns); without one the asset is the source itself and plays its
    timeline. ``playback_ref`` (the asset's playing rendition, when the renditions gate
    holds: a source asset's, or a cut's own Source's) names the flow to load instead of
    the Source, so the player and the resolve agree on which rendition plays and the
    player skips reading the Source and its flow list. A cut keeps its ``origin`` and
    range either way.
    """
    record = derivation if isinstance(derivation, Mapping) else {}
    timeline = timeline or {}
    url = flow_url(asset_id, playback_ref) if playback_ref else source_url(asset_id, source_ref)
    descriptor: dict = {"kind": KIND_TAMS, "url": url}
    start = _ns(record.get("start"))
    if start is not None:
        descriptor["origin"] = tams_timestamp(start)
        end = _ns(record.get("end"))
        # The cut is on air until its own timeline closes, whatever its range says.
        on_air = timeline.get("end") is None
        if on_air or end is None:
            descriptor.update(live=True, timerange=f"[{tams_timestamp(start)}_")
        else:
            descriptor.update(
                live=False, timerange=f"[{tams_timestamp(start)}_{tams_timestamp(end)})"
            )
        return descriptor
    end = _ns(timeline.get("end"))
    start = _ns(timeline.get("start"))
    if start is not None:
        descriptor["origin"] = tams_timestamp(start)
    if end is None or start is None:
        # Growing (or registered, not yet observed): the sliding live window.
        descriptor.update(live=True, windowSeconds=LIVE_WINDOW_SECONDS)
        return descriptor
    # Complete: the same window, on demand. A source can be weeks long (the store's
    # first hour, and every one since), and Omakase lists every segment of the range it
    # loads before it plays: the whole timeline would be hundreds of thousands of
    # segments, where the cut assets already carry each hour.
    begin = max(start, end - LIVE_WINDOW_SECONDS * _NANOS)
    descriptor.update(live=False, timerange=f"[{tams_timestamp(begin)}_{tams_timestamp(end)})")
    return descriptor
