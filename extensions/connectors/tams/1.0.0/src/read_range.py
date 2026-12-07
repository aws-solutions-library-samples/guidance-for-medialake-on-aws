"""``read_range`` — a window of one source's media as playable tracks.

Two windows:

* ``{"kind": "live", "maxSegments": n}`` — the newest ``n`` segments of the primary track,
  ending at the store edge (the newest segment's end; read from the store, never a
  clock), and every other track over the span those segments cover.
* ``{"kind": "range", "start": "<ns>", "end": "<ns>"}`` — the segments covering
  ``[start, end)`` on the source's absolute clock, for every track.

A muxed source is one track (``trackId: main``, ``role: muxed``); a split source is a
``video`` and an ``audio`` track. The primary track is the first one served (the muxed
track, else video), and ``frame`` is the span its segments cover. Each segment carries
the store's presigned URL — the shared client accepts only ``presigned: true`` get_urls —
and no URL is ever logged.

A range is read only from the source's "available from": the latest of the
required flows' first segment starts, read from the store, the earliest instant from
which every track still has media. A range that ends at or before it answers
``410 MEDIA_NO_LONGER_IN_STORE`` (the store has deleted that media; the asset and its
analysis are kept); a range that starts earlier starts there.

One read answers at most :data:`MAX_SEGMENTS_PER_TRACK` segments per track, which keeps
a split read inside Lambda's 6 MB response. A range holding more is answered from its
start, with ``frame.end`` where it stopped and the warning ``RANGE_TRUNCATED``: the
caller reads on from ``frame.end``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from config import Settings
from errors import WorkerError, invalid
from media import NANOS, is_quiet, newest_update, presigned_expiry, profile, segment_duration_ns
from shared_utilities.tams import TamsTimeRange, TamsTimestamp, TopologyType

DEFAULT_LIVE_SEGMENTS = 900
MAX_SEGMENTS_PER_TRACK = 1500
TRACK_KINDS = ("video", "audio")

WARN_RANGE_TRUNCATED = "RANGE_TRUNCATED"
WARN_TRACK_PARTIAL = "TRACK_PARTIAL"


@dataclass(frozen=True)
class Track:
    track_id: str
    role: str
    flow: Any  # ResolvedFlow
    definition: Any  # TamsFlowDefinition | None
    members: tuple[Any, ...]

    @property
    def flow_id(self) -> str:
        return self.flow.flow_id


@dataclass(frozen=True)
class Segment:
    object_id: str
    start: int
    end: int
    offset: str
    url: str
    init_url: str | None

    @property
    def key(self) -> tuple[str, int, int]:
        return self.object_id, self.start, self.end


def _range(start: int, end: int) -> TamsTimeRange:
    return TamsTimeRange(start=TamsTimestamp(start), end=TamsTimestamp(end))


def _ns(value: Any, name: str) -> int:
    if not isinstance(value, str) or not value.lstrip("-").isdigit():
        raise invalid(f"window.{name} must be nanoseconds as a decimal string")
    return int(value)


def _wanted(tracks: Any) -> tuple[str, ...]:
    if tracks is None:
        return TRACK_KINDS
    if not isinstance(tracks, list) or not tracks:
        raise invalid("tracks must be a non-empty list of 'video' and 'audio'")
    unknown = [t for t in tracks if t not in TRACK_KINDS]
    if unknown:
        raise invalid(f"unknown tracks {unknown!r}; known: {list(TRACK_KINDS)}")
    return tuple(t for t in TRACK_KINDS if t in tracks)


def plan_tracks(client: Any, topology: Any, wanted: Sequence[str]) -> list[Track]:
    """The tracks to serve, primary first, each with the Flows that describe it."""
    flows = topology.required_flows
    if topology.topology_type == TopologyType.MUXED:
        flow = flows[0]
        definition = client.get_flow(flow.flow_id)
        member_ids = (
            definition.collected_flow_ids if definition is not None else ()
        ) or client.get_flow_collection(flow.flow_id)
        # A muxed Flow carries no essence parameters of its own: its collection members
        # (the descriptive video and audio Flows) do.
        members = tuple(m for m in (client.get_flow(i) for i in member_ids) if m is not None)
        return [Track("main", "muxed", flow, definition, members or _self(definition))]
    by_role = {getattr(f.role, "value", str(f.role)): f for f in flows}
    tracks = []
    for kind, role in (("video", "primary_video"), ("audio", "default_audio")):
        if kind in wanted and role in by_role:
            flow = by_role[role]
            definition = client.get_flow(flow.flow_id)
            tracks.append(Track(kind, kind, flow, definition, _self(definition)))
    return tracks


def _self(definition: Any) -> tuple[Any, ...]:
    return (definition,) if definition is not None else ()


def _segments(raw: Iterable[Any], *, start: int | None = None, end: int | None = None):
    """Collapse repeated references, keep those overlapping ``[start, end)``, ascending.

    A repeat is the same reference (object, start, end), never merely the same object:
    a store may reference one object at several times, and each is media to play.
    """
    seen: set[tuple[str, int, int]] = set()
    out: list[Segment] = []
    for item in raw:
        bounds = item.timerange
        if bounds.start is None or bounds.end is None:
            continue
        segment = Segment(
            object_id=item.object_id,
            start=bounds.start.total_nanoseconds,
            end=bounds.end.total_nanoseconds,
            offset=str(item.ts_offset),
            url=item.media_url,
            init_url=item.init_media_url,
        )
        if segment.key in seen:
            continue
        if start is not None and segment.end <= start:
            continue
        if end is not None and segment.start >= end:
            continue
        if not segment.url:
            raise WorkerError(502, "SEGMENT_NOT_PRESIGNED", "a segment has no presigned URL")
        seen.add(segment.key)
        out.append(segment)
    out.sort(key=lambda s: (s.start, s.end))
    return out


def _duration(track: Track, segments: Sequence[Segment]) -> int | None:
    span = segments[-1].end - segments[-1].start if segments else None
    return segment_duration_ns(track.definition, fallback_span_ns=span)


def _track_payload(track: Track, segments: Sequence[Segment]) -> dict[str, Any]:
    duration = _duration(track, segments)
    return {
        "trackId": track.track_id,
        "role": track.role,
        "topologyId": track.flow_id,
        "container": track.flow.container
        or (track.definition.container if track.definition else None),
        **profile(track.definition, track.members),
        "segmentDuration": None if duration is None else duration / NANOS,
        "segments": [
            {
                "id": s.object_id,
                "start": str(s.start),
                "end": str(s.end),
                "offset": s.offset,
                "url": s.url,
                "initUrl": s.init_url,
                "expiresAt": presigned_expiry(s.url),
            }
            for s in segments
        ],
    }


def available_from(client: Any, topology: Any) -> int | None:
    """The latest first-segment start among the required flows (ns), or ``None`` when a
    flow has no segments (nothing to clamp to)."""
    starts = []
    for flow in topology.required_flows:
        first = client.get_first_segment(flow.flow_id)
        if first is None or first.timerange.start is None:
            return None
        starts.append(first.timerange.start.total_nanoseconds)
    return max(starts) if starts else None


def read_range(
    client: Any,
    topology: Any,
    *,
    window: Mapping[str, Any],
    tracks: Any,
    settings: Settings,
    now: datetime,
) -> dict[str, Any]:
    if not isinstance(window, Mapping):
        raise invalid("window is required")
    kind = window.get("kind")
    wanted = _wanted(tracks)
    planned = plan_tracks(client, topology, wanted)
    if not planned:
        raise WorkerError(404, "TRACK_UNAVAILABLE", "the source has none of the requested tracks")
    primary, others = planned[0], planned[1:]

    latest = client.get_latest_segment(primary.flow_id)
    if latest is None or latest.timerange.end is None:
        raise WorkerError(404, "MEDIA_UNAVAILABLE", "the source has no media yet")
    edge = latest.timerange.end.total_nanoseconds
    warnings: list[str] = []

    if kind == "live":
        count = window.get("maxSegments", DEFAULT_LIVE_SEGMENTS)
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise invalid("window.maxSegments must be a positive whole number")
        count = min(count, MAX_SEGMENTS_PER_TRACK)
        span = latest.timerange.end.total_nanoseconds - latest.timerange.start.total_nanoseconds
        duration = segment_duration_ns(primary.definition, fallback_span_ns=span) or span
        read_start = edge - (count + 1) * duration
        served = _segments(client.get_segments(primary.flow_id, timerange=_range(read_start, edge)))
        served = served[-count:]
    elif kind == "range":
        start, end = _ns(window.get("start"), "start"), _ns(window.get("end"), "end")
        if end <= start:
            raise invalid("window.end must be after window.start")
        available = available_from(client, topology)
        if available is not None:
            if end <= available:
                raise WorkerError(
                    410,
                    "MEDIA_NO_LONGER_IN_STORE",
                    "the store no longer holds media in the requested window",
                )
            start = max(start, available)
        served = _segments(
            client.get_segments(primary.flow_id, timerange=_range(start, end)), start=start, end=end
        )
        if len(served) > MAX_SEGMENTS_PER_TRACK:
            served = served[:MAX_SEGMENTS_PER_TRACK]
            warnings.append(WARN_RANGE_TRUNCATED)
    else:
        raise invalid("window.kind must be 'live' or 'range'")
    if not served:
        raise WorkerError(404, "MEDIA_UNAVAILABLE", "no media in the requested window")

    frame_start, frame_end = served[0].start, served[-1].end
    payloads = [_track_payload(primary, served)]
    for track in others:
        segments = _segments(
            client.get_segments(track.flow_id, timerange=_range(frame_start, frame_end)),
            start=frame_start,
            end=frame_end,
        )[:MAX_SEGMENTS_PER_TRACK]
        tolerance = _duration(track, segments) or 0
        if (
            not segments
            or segments[0].start - frame_start > tolerance
            or frame_end - segments[-1].end > tolerance
        ):
            warnings.append(f"{WARN_TRACK_PARTIAL}:{track.track_id}")
        payloads.append(_track_payload(track, segments))

    quiet = is_quiet(
        newest_update(topology.required_flows),
        now=now,
        after_seconds=settings.complete_after_seconds,
    )
    return {
        "window": kind,
        "sourceState": "complete" if quiet else "growing",
        "edge": str(edge),
        "frame": {"start": str(frame_start), "end": str(frame_end)},
        "tracks": payloads,
        "warnings": warnings,
    }
