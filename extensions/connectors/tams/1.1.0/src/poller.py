"""The poller's store reads for one watched source (live-source).

Poll mode runs it on every tick; webhook mode runs the same reads as the missed-segment
sweep. Per source: ``GET /flows?source_id=W`` (one request), then the latest and the first
segment of each **playing flow** (``playing_flow_ids`` on ``SOURCESTATE#``: the playing
rendition's video carrier and first audio carrier, at most two): 1 + 2 × playing flows,
so 3 requests for a muxed source and 5 for a split one. A split collector carries no
segments, so no read goes to it.

Across the playing flows ``head`` is the latest end and the available start the latest
first start (the earliest instant every playing flow still has media from), clamped to
the head. ``segments_updated`` is the newest of the playing flows the flow list names (a
split source's playing flows sit on member Sources, so its list names none and the value
comes from the deliveries' timestamps instead).

``roots`` (poll mode's catalogue check) are the flow list's top-level flows (collected by
no flow of the list) with their class: ``growing`` when ``segments_updated`` is within
``completeAfterSeconds``, else ``stopped``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

GROWING = "growing"
STOPPED = "stopped"


@dataclass(frozen=True)
class MediaRead:
    """What one poll or sweep read."""

    head: int | None
    head_flow_id: str | None
    available_start: int | None
    available_flow_id: str | None
    segments_updated: datetime | None
    #: The playing flows that hold segments (in ``playing_flow_ids`` order).
    flows_with_media: tuple[str, ...] = ()
    roots: dict[str, str] = field(default_factory=dict)
    #: The flow list's ids (every flow on the watched Source).
    listed: tuple[str, ...] = ()


def _ns(segment: Any, edge: str) -> int:
    return getattr(segment.timerange, edge).total_nanoseconds


def read_media(
    client: Any,
    source_ref: str,
    playing_flow_ids: Sequence[str],
    *,
    now: datetime,
    complete_after_seconds: int,
) -> MediaRead:
    """The poller's reads (raises the store's own errors; the caller records them)."""
    listed = tuple(client.list_flows(source_id=source_ref))
    collected = {member for flow in listed for member in _members(flow)}
    roots: dict[str, str] = {}
    for flow in listed:
        if flow.id in collected:
            continue
        updated = flow.segments_updated
        growing = updated is not None and (now - updated).total_seconds() <= complete_after_seconds
        roots[str(flow.id)] = GROWING if growing else STOPPED
    head = head_flow = available = available_flow = None
    with_media: list[str] = []
    for flow_id in playing_flow_ids:
        latest = client.get_latest_segment(flow_id)
        first = client.get_first_segment(flow_id)
        if latest is None or first is None:
            continue
        with_media.append(flow_id)
        end = _ns(latest, "end")
        start = _ns(first, "start")
        if head is None or end > head:
            head, head_flow = end, flow_id
        if available is None or start > available:
            available, available_flow = start, flow_id
    if head is not None and available is not None:
        available = min(available, head)
    playing = set(playing_flow_ids)
    stamps = [f.segments_updated for f in listed if f.id in playing and f.segments_updated]
    return MediaRead(
        head=head,
        head_flow_id=head_flow,
        available_start=available,
        available_flow_id=available_flow,
        segments_updated=max(stamps) if stamps else None,
        flows_with_media=tuple(with_media),
        roots=roots,
        listed=tuple(str(f.id) for f in listed),
    )


def _members(flow: Any) -> list[str]:
    out: list[str] = []
    for member in getattr(flow, "flow_collection", None) or ():
        member_id = member.get("id") if isinstance(member, dict) else getattr(member, "id", None)
        if member_id:
            out.append(str(member_id))
    return out
