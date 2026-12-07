"""A watched TAMS Source's renditions: the complete snapshot read and its mapping.

:func:`read_snapshot` reads one watched Source ``W`` (live-source): ``GET /sources/{W}`` and
``GET /flows?source_id=W``; every member Source of its
``source_collection`` breadth-first (depth <= 3) with its Flows; ``GET
/flows/{id}?include_timerange=true`` for each Flow with ``segments_updated``; and ``GET
/flows/{id}`` for a collection member outside the listed Sources. On the reference store
that is 12 requests.

It returns a :class:`Snapshot` only when every read returned and no limit was hit (the
complete-read rule): a writer that sends a partial snapshot would remove renditions the
read merely missed. Anything else is a :class:`SnapshotError` naming the reason, and the
caller sends nothing.

The mapping:

* **Roots.** A Flow on ``W``, or on a member Source when no read Flow collects it.
* **Walk.** From a root, ``flow_collection`` depth-first in declared order (depth <= 3); a
  reached ``multi`` Flow without media is walked through.
* **Ladder rule.** A root whose walk reaches two or more video essence Flows gives one
  rendition per video Flow, each listing the shared audio and text; otherwise the root is
  one rendition. Every rendition a root gives plays the root (``playback_ref``).
* **Components** are the media-bearing Flows that carry the rendition's media; entries
  come from the essence Flows' ``essence_parameters``.
* **The playing rendition** is chosen among the growing (or ``ingesting``-tagged)
  roots by ``(not growing, preferred height, newest segments_updated, latest end, id)``;
  inside a ladder by preferred height, then bit rate, then id.

The output is the renditions route's wire body (snake_case), so the refresh node sends it
as it is. Pure apart from the reads through ``client``; no URL, token or credential is read
or kept (Flow documents carry none).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from shared_utilities.http_exceptions import HttpClientError
from shared_utilities.media.declared_content import first_declared_content
from shared_utilities.tams.auth import TamsAuthenticationError
from shared_utilities.tams.http import TamsResponseError
from shared_utilities.tams.models import (
    TOPOLOGY_MAX_COLLECTION_MEMBERS,
    TOPOLOGY_MAX_FLOWS,
    TOPOLOGY_MAX_SOURCES,
    TamsFlowDefinition,
    TamsSource,
)

PROVIDER = "tams"
FLOW_SCHEMA = "tams.flow/1"

FORMAT_MULTI = "urn:x-nmos:format:multi"
FORMAT_VIDEO = "urn:x-nmos:format:video"
FORMAT_AUDIO = "urn:x-nmos:format:audio"
FORMAT_DATA = "urn:x-nmos:format:data"
#: Data Flows with these codecs are timed text (``subtitle`` components, ``text`` entries).
TEXT_CODECS = frozenset({"text/vtt", "application/ttml+xml"})

#: Preferred video heights for the playing rendition, best first (the connector's rule).
PREFERRED_VIDEO_HEIGHTS = (1080, 720, 2160)
#: A Flow whose ``segments_updated`` is this recent is growing (the connector's
#: ``completeAfterSeconds`` default).
DEFAULT_COMPLETE_AFTER_SECONDS = 3600
#: The store's ingest-status tag: shown, never trusted, except as a playing candidate.
TAG_FLOW_STATUS = "flow_status"
INGESTING = "ingesting"
MEDIALAKE_TAG_PREFIX = "medialake."

MAX_COLLECTION_DEPTH = 3
#: Rows a snapshot may write (1 META + 2 per component per rendition); 93 on the first
#: write, which also retires the intake representation's three rows.
MAX_SNAPSHOT_ROWS = 96
MAX_FIRST_SNAPSHOT_ROWS = 93
MAX_RENDITIONS = 32
MAX_COMPONENTS = 24

_CONTAINER_FORMATS = {"video/mp2t": "mpegts", "video/mp4": "mp4", "application/mxf": "mxf"}
_CODEC = re.compile(r"^[a-z0-9.+-]+/[a-z0-9.+-]{1,64}$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8}){0,4}$")
_MAX_TAGS = 16
_MAX_TAG_KEY = 64
_MAX_TAG_VALUE = 256
_MAX_TAG_LIST = 8
_NANOS = 1_000_000_000
#: TAMS states bit rates in kbit/s; a declared rate above 1 Gbit/s read as kbit/s is a store
#: writing bits per second (the AWS reference store does) and is taken at its word (the
#: rule of the connector's ``media.bits_per_second``).
MAX_PLAUSIBLE_KBPS = 1_000_000


def bits_per_second(declared: int | None) -> int | None:
    """A Flow's declared bit rate in bit/s."""
    if declared is None:
        return None
    value = int(declared)
    return value if value > MAX_PLAUSIBLE_KBPS else value * 1000


class SnapshotError(Exception):
    """The snapshot cannot be sent: a read failed or a limit was hit. Nothing is written."""

    LIMIT = "limit"
    INCOMPLETE = "incomplete"
    NOT_FOUND = "not_found"

    def __init__(self, kind: str, code: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SnapshotLimits:
    max_flows: int = TOPOLOGY_MAX_FLOWS
    max_sources: int = TOPOLOGY_MAX_SOURCES
    max_members: int = TOPOLOGY_MAX_COLLECTION_MEMBERS
    max_depth: int = MAX_COLLECTION_DEPTH
    max_rows: int = MAX_SNAPSHOT_ROWS


DEFAULT_LIMITS = SnapshotLimits()


@dataclass(frozen=True)
class Snapshot:
    """A complete snapshot: the route's ``renditions`` plus the scope the connector keeps."""

    source_id: str
    observed_at: datetime
    renditions: tuple[dict[str, Any], ...]
    playing_external_id: str | None
    #: The Flows the poller reads for the head: the playing rendition's video carrier and
    #: first audio carrier, at most two, video first.
    playing_flow_ids: tuple[str, ...]
    #: ``W`` and every member Source read.
    scope_source_ids: tuple[str, ...]
    #: Every Flow read (at most ``max_flows``), so the translator maps hints by ``flowId``.
    flow_ids: tuple[str, ...]
    row_count: int
    requests: int = 0

    def body(self, **route_fields: Any) -> dict[str, Any]:
        """The renditions route body; ``route_fields`` adds the caller's own fields
        (``provider``, ``source_ref``, ``store``, ``endpoint``, ``connector_id``, ...)."""
        return {
            "observed_at": self.observed_at.isoformat().replace("+00:00", "Z"),
            "complete": True,
            "playing_external_id": self.playing_external_id,
            "renditions": [dict(r) for r in self.renditions],
            **route_fields,
        }


# ----------------------------------------------------------------------------- reads


@dataclass
class _Read:
    """Everything one snapshot read gathered."""

    watched: TamsSource
    sources: dict[str, TamsSource] = field(default_factory=dict)
    flows: dict[str, TamsFlowDefinition] = field(default_factory=dict)
    scope: dict[str, str] = field(default_factory=dict)
    requests: int = 0


def _call(read: _Read, fn: Any, *args: Any, **kwargs: Any) -> Any:
    read.requests += 1
    try:
        return fn(*args, **kwargs)
    except (HttpClientError, TamsResponseError, TamsAuthenticationError) as exc:
        raise SnapshotError(
            SnapshotError.INCOMPLETE,
            "TAMS_READ_FAILED",
            f"A store read failed: {type(exc).__name__}",
        ) from exc


def _limit(name: str, value: int) -> SnapshotError:
    return SnapshotError(
        SnapshotError.LIMIT, "TAMS_TOPOLOGY_LIMIT_EXCEEDED", f"The source exceeds {name} ({value})"
    )


def _gather(client: Any, source_id: str, limits: SnapshotLimits) -> _Read:
    probe = _Read(watched=None)  # type: ignore[arg-type]
    watched = _call(probe, client.get_source, source_id)
    if watched is None:
        raise SnapshotError(
            SnapshotError.NOT_FOUND, "TAMS_SOURCE_NOT_FOUND", "The source is not in the store"
        )
    read = _Read(watched=watched, requests=probe.requests)
    read.sources[watched.id] = watched

    def add_flows(of_source: str, scope: str) -> None:
        for flow in _call(read, client.list_flow_definitions, source_id=of_source):
            read.flows.setdefault(flow.id, flow)
            read.scope.setdefault(flow.id, scope)
        if len(read.flows) > limits.max_flows:
            raise _limit("the flow limit", limits.max_flows)

    add_flows(watched.id, "source")
    frontier = [(member["id"], 1) for member in watched.source_collection]
    while frontier:
        member_id, depth = frontier.pop(0)
        if member_id in read.sources:
            continue
        if depth > limits.max_depth:
            raise _limit("the collection depth", limits.max_depth)
        if len(read.sources) >= limits.max_sources:
            raise _limit("the source limit", limits.max_sources)
        member = _call(read, client.get_source, member_id)
        if member is None:
            raise SnapshotError(
                SnapshotError.INCOMPLETE, "TAMS_MEMBER_MISSING", "A member Source could not be read"
            )
        read.sources[member.id] = member
        add_flows(member.id, "member")
        frontier.extend((child["id"], depth + 1) for child in member.source_collection)

    for flow in list(read.flows.values()):
        if len(flow.flow_collection) > limits.max_members:
            raise _limit("the collection member limit", limits.max_members)
        if flow.segments_updated is not None:
            timed = _call(read, client.get_flow, flow.id, include_timerange=True)
            if timed is None:
                raise SnapshotError(
                    SnapshotError.INCOMPLETE, "TAMS_FLOW_MISSING", "A Flow could not be read"
                )
            read.flows[flow.id] = timed
    for flow in list(read.flows.values()):
        for member in flow.flow_collection:
            if member["id"] in read.flows:
                continue
            outside = _call(read, client.get_flow, member["id"], include_timerange=True)
            if outside is None:
                continue  # a collection member the store no longer holds is not media
            read.flows[outside.id] = outside
            read.scope[outside.id] = "outside"
            if len(read.flows) > limits.max_flows:
                raise _limit("the flow limit", limits.max_flows)
    return read


# --------------------------------------------------------------------------- mapping


def _holds_media(flow: TamsFlowDefinition) -> bool:
    if flow.timerange is not None:
        return not flow.timerange.empty and flow.timerange.start is not None
    return False


def _growing(flow: TamsFlowDefinition, now: datetime, complete_after_seconds: int) -> bool:
    if not _holds_media(flow) or flow.segments_updated is None:
        return False
    return (now - flow.segments_updated).total_seconds() <= complete_after_seconds


def _is_text(flow: TamsFlowDefinition) -> bool:
    return flow.format == FORMAT_DATA and (flow.codec or "").lower() in TEXT_CODECS


def _essence(flow: TamsFlowDefinition) -> str | None:
    if flow.format == FORMAT_VIDEO:
        return "video"
    if flow.format == FORMAT_AUDIO:
        return "audio"
    if _is_text(flow):
        return "text"
    return None


def _kind(flow: TamsFlowDefinition) -> str:
    if flow.format in (FORMAT_VIDEO, FORMAT_MULTI):
        return "video"
    if flow.format == FORMAT_AUDIO:
        return "audio"
    return "subtitle" if _is_text(flow) else "data"


def _tag(flow: TamsFlowDefinition, name: str) -> str | None:
    value = flow.tags.get(name)
    if isinstance(value, tuple):
        value = value[0] if value else None
    return value if isinstance(value, str) and value else None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _tag_map(flow: TamsFlowDefinition, *, medialake: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in sorted(flow.tags.items()):
        if key.startswith(MEDIALAKE_TAG_PREFIX) != medialake or len(key) > _MAX_TAG_KEY:
            continue
        values = list(value) if isinstance(value, tuple) else [value]
        if len(values) > _MAX_TAG_LIST or any(len(v) > _MAX_TAG_VALUE for v in values):
            continue  # the connector drops longer entries
        out[key] = values if isinstance(value, tuple) else value
        if len(out) == _MAX_TAGS:
            break
    return out


@dataclass(frozen=True)
class _Node:
    flow: TamsFlowDefinition
    parent: str | None
    role: str | None
    depth: int


def _walk(
    root: TamsFlowDefinition, flows: Mapping[str, TamsFlowDefinition], max_depth: int
) -> list[_Node]:
    out = [_Node(root, None, None, 0)]
    seen = {root.id}

    def visit(flow: TamsFlowDefinition, depth: int) -> None:
        if depth >= max_depth:
            return
        for member in flow.flow_collection:
            child = flows.get(member["id"])
            if child is None or child.id in seen:
                continue
            seen.add(child.id)
            out.append(_Node(child, flow.id, member.get("role"), depth + 1))
            if child.format == FORMAT_MULTI:
                visit(child, depth + 1)

    visit(root, 0)
    return out


def _facts(node: _Node, scope: str, *, full: bool) -> dict[str, Any]:
    flow = node.flow
    data: dict[str, Any] = {"flow_id": flow.id, "source_id": flow.source_id}
    if not full:
        return {"provider": PROVIDER, "schema": FLOW_SCHEMA, "data": data}
    data.update(
        {
            "scope": scope,
            "format": flow.format,
            "generation": flow.generation,
            "metadata_version": flow.metadata_version,
            "segments_updated": _iso(flow.segments_updated),
            "metadata_updated": _iso(flow.metadata_updated),
            "read_only": flow.read_only,
            "store_status": (flow.status or _tag(flow, TAG_FLOW_STATUS) or None),
            "tags": _tag_map(flow, medialake=False) or None,
            "medialake_tags": _tag_map(flow, medialake=True) or None,
            "collection_role": node.role,
            "collected_by_flow_id": node.parent,
            "depth": node.depth,
        }
    )
    if data["store_status"] is not None:
        data["store_status"] = str(data["store_status"])[:64]
    return {
        "provider": PROVIDER,
        "schema": FLOW_SCHEMA,
        "data": {k: v for k, v in data.items() if v is not None},
    }


def _rate(value: Any) -> tuple[dict[str, int], float] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        numerator = int(value["numerator"])
        denominator = int(value.get("denominator", 1))
    except (KeyError, TypeError, ValueError):
        return None
    if numerator < 1 or denominator < 1:
        return None
    return {"numerator": numerator, "denominator": denominator}, round(numerator / denominator, 3)


def _seconds(value: Any) -> float | None:
    rate = _rate(value)
    return rate[1] if rate else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _codec(flow: TamsFlowDefinition) -> str | None:
    codec = (flow.codec or "").strip().lower()
    return codec if _CODEC.match(codec) else None


def _entry(
    node: _Node,
    *,
    scope: str,
    order: int,
    component: str,
) -> dict[str, Any]:
    flow = node.flow
    params = flow.essence_parameters
    entry: dict[str, Any] = {
        "codec": _codec(flow),
        "label": flow.label[:256] if flow.label else None,
        "track_id": flow.id,
        "stream_order": order,
        "component_external_id": component,
        "provider_facts": _facts(node, scope, full=True),
    }
    language = _tag(flow, "language")
    if language and _LANGUAGE.match(language):
        entry["language"] = language
    if _holds_media(flow):
        entry["bit_rate"] = bits_per_second(flow.avg_bit_rate)
        entry["max_bit_rate"] = bits_per_second(flow.max_bit_rate)
    essence = _essence(flow)
    if essence == "video":
        entry["width"] = _int(params.get("frame_width"))
        entry["height"] = _int(params.get("frame_height"))
        rate = _rate(params.get("frame_rate"))
        if rate:
            entry["frame_rate_rational"], entry["frame_rate"] = rate
        interlace = params.get("interlace_mode")
        entry["scan_type"] = str(interlace)[:32] if interlace else None
        colorspace = params.get("colorspace")
        entry["color_space"] = str(colorspace)[:32] if colorspace else None
        transfer = params.get("transfer_characteristic")
        entry["transfer_characteristics"] = str(transfer)[:32] if transfer else None
        entry["bit_depth"] = _int(params.get("component_depth"))
    elif essence == "audio":
        entry["sampling_rate"] = _int(params.get("sample_rate"))
        channels = _int(params.get("channels"))
        entry["channels"] = channels if channels and channels <= 64 else None
        declared = first_declared_content(
            [flow.label, flow.description, *(v for v in flow.tags.values() if isinstance(v, str))]
        )
        if declared is not None:
            label, content = declared
            entry["channels_detail"] = [
                {"index": i, "label": label[:64], "content": content, "content_source": "declared"}
                for i in range(entry["channels"] or 1)
            ]
    return {k: v for k, v in entry.items() if v is not None}


def _media_span(components: Iterable[TamsFlowDefinition]) -> dict[str, str] | None:
    starts, ends = [], []
    for flow in components:
        if _holds_media(flow):
            assert flow.timerange is not None
            if flow.timerange.start is not None:
                starts.append(flow.timerange.start.total_nanoseconds)
            if flow.timerange.end is not None:
                ends.append(flow.timerange.end.total_nanoseconds)
    if not starts:
        return None
    span: dict[str, str] = {"start": str(max(0, min(starts)))}
    if ends:
        span["end"] = str(max(0, max(ends)))
    return span


def _height_rank(height: int | None) -> int:
    return (
        PREFERRED_VIDEO_HEIGHTS.index(height)
        if height in PREFERRED_VIDEO_HEIGHTS
        else len(PREFERRED_VIDEO_HEIGHTS)
    )


@dataclass
class _Rendition:
    root: TamsFlowDefinition
    wire: dict[str, Any]
    growing: bool
    height: int | None
    bit_rate: int | None
    video_carrier: str | None
    audio_carrier: str | None


def _renditions_of(
    root: TamsFlowDefinition,
    read: _Read,
    *,
    now: datetime,
    complete_after_seconds: int,
    max_depth: int,
) -> list[_Rendition]:
    nodes = _walk(root, read.flows, max_depth)
    by_id = {node.flow.id: node for node in nodes}
    essence_nodes = [n for n in nodes if _essence(n.flow) is not None]
    order = {n.flow.id: i for i, n in enumerate(essence_nodes)}
    videos = [n for n in essence_nodes if _essence(n.flow) == "video"]
    audio = [n for n in essence_nodes if _essence(n.flow) == "audio"]
    text = [n for n in essence_nodes if _essence(n.flow) == "text"]
    media = [n for n in nodes if _holds_media(n.flow)]

    def carrier(node: _Node, components: set[str]) -> str:
        current: _Node | None = node
        while current is not None:
            if current.flow.id in components:
                return current.flow.id
            current = by_id.get(current.parent) if current.parent else None
        return root.id

    plans: list[tuple[str, _Node | None, list[_Node]]] = []
    if len(videos) >= 2:
        for video in videos:
            parts: list[_Node] = []
            holder = video if _holds_media(video.flow) else None
            if holder is None:
                current = by_id.get(video.parent) if video.parent else None
                while current is not None and not _holds_media(current.flow):
                    current = by_id.get(current.parent) if current.parent else None
                holder = current
            if holder is not None:
                parts.append(holder)
            parts.extend(n for n in (*audio, *text) if _holds_media(n.flow))
            plans.append((video.flow.id, video, list({p.flow.id: p for p in parts}.values())))
    else:
        plans.append((root.id, videos[0] if videos else None, media))

    scope = read.scope
    out: list[_Rendition] = []
    for external_id, video, parts in plans:
        if not parts:
            parts = [by_id[root.id]]
        component_ids = {p.flow.id for p in parts}
        components = [
            {
                "external_id": p.flow.id,
                "kind": _kind(p.flow),
                "format": _CONTAINER_FORMATS.get((p.flow.container or "").lower()),
                "provider_facts": _facts(
                    p, scope.get(p.flow.id, "outside"), full=p.flow.id != root.id
                ),
            }
            for p in parts
        ]
        components = [{k: v for k, v in c.items() if v is not None} for c in components]
        entry_video = (
            _entry(
                video,
                scope=scope.get(video.flow.id, "outside"),
                order=order[video.flow.id],
                component=carrier(video, component_ids),
            )
            if video is not None
            else None
        )
        entries_audio = [
            _entry(
                n,
                scope=scope.get(n.flow.id, "outside"),
                order=order[n.flow.id],
                component=carrier(n, component_ids),
            )
            for n in audio
        ]
        entries_text = [
            _entry(
                n,
                scope=scope.get(n.flow.id, "outside"),
                order=order[n.flow.id],
                component=carrier(n, component_ids),
            )
            for n in text
        ]
        rung = len(plans) > 1
        # R's rates (a split rung's: V's); a root without media takes its video carrier's,
        # else its only media component's.
        rate_source = (
            video.flow if (rung and video is not None and _holds_media(video.flow)) else root
        )
        if not _holds_media(rate_source):
            carriers = [
                p.flow
                for p in parts
                if video is not None and p.flow.id == carrier(video, component_ids)
            ]
            if carriers and _holds_media(carriers[0]):
                rate_source = carriers[0]
            elif len(parts) == 1:
                rate_source = parts[0].flow
        part_flows = [p.flow for p in parts]
        growing = any(_growing(f, now, complete_after_seconds) for f in part_flows)
        holds = any(_holds_media(f) for f in part_flows)
        state = "growing" if growing else ("stopped" if holds else "descriptive")
        span = _media_span(part_flows)
        general: dict[str, Any] = {
            "avg_bit_rate": bits_per_second(rate_source.avg_bit_rate),
            "max_bit_rate": bits_per_second(rate_source.max_bit_rate),
            "segment_duration_seconds": _seconds(rate_source.segment_duration),
            "video_track_count": 1 if entry_video else 0,
            "audio_track_count": len(entries_audio),
            "text_track_count": len(entries_text),
        }
        if state == "stopped" and span and "end" in span:
            general["duration_seconds"] = round((int(span["end"]) - int(span["start"])) / _NANOS, 3)
        container = (
            root.container or (parts[0].flow.container if parts else None) or ""
        ).lower() or None
        technical: dict[str, Any] = {
            "format": _CONTAINER_FORMATS.get(container or ""),
            "container": container,
            "general": {k: v for k, v in general.items() if v is not None},
            "audio": entries_audio,
            "text": entries_text,
        }
        if entry_video:
            technical["video"] = entry_video
        technical = {k: v for k, v in technical.items() if v is not None}
        height = entry_video.get("height") if entry_video else None
        label = root.label
        if rung and label and height:
            label = f"{label} {height}p"
        facts = _facts(by_id[root.id], scope.get(root.id, "outside"), full=True)
        nested = [
            n.flow.id
            for n in nodes
            if n.flow.format == FORMAT_MULTI and n.flow.id != root.id and not _holds_media(n.flow)
        ]
        if nested:
            facts["data"]["nested_collector_ids"] = nested[:24]
        members = [m["id"] for m in root.flow_collection]
        if members:
            facts["data"]["collection_member_ids"] = members[:24]
        if rung:
            facts["data"]["ladder_video_flow_id"] = external_id
        wire: dict[str, Any] = {
            "external_id": external_id,
            "purposes": [],
            "label": label[:256] if label else None,
            "description": root.description[:1024] if root.description else None,
            "state": state,
            "timerange": span if state != "descriptive" else None,
            "created_at": _iso(root.created),
            "updated_at": _iso(root.metadata_updated or root.created),
            "playback_ref": root.id,
            "technical": technical,
            "components": components,
            "provider_facts": facts,
        }
        video_carrier = entry_video["component_external_id"] if entry_video else None
        audio_carrier = entries_audio[0]["component_external_id"] if entries_audio else None
        out.append(
            _Rendition(
                root=root,
                wire={k: v for k, v in wire.items() if v is not None},
                growing=growing,
                height=height,
                bit_rate=(entry_video or {}).get("bit_rate") or general.get("avg_bit_rate"),
                video_carrier=video_carrier,
                audio_carrier=audio_carrier,
            )
        )
    return out


def _roots(read: _Read) -> list[TamsFlowDefinition]:
    collected = {m["id"] for flow in read.flows.values() for m in flow.flow_collection}
    roots = [
        flow
        for flow in read.flows.values()
        if read.scope.get(flow.id) == "source"
        or (read.scope.get(flow.id) == "member" and flow.id not in collected)
    ]
    return sorted(roots, key=lambda f: f.id)


def choose_playing(renditions: list[_Rendition]) -> _Rendition | None:
    """The rule: among growing or ``ingesting``-tagged roots that hold media, the best
    root; inside a ladder root, the best rung.

    A root whose renditions are all ``descriptive`` is never a candidate: ``proxy/viewing``
    goes only to media, and the reference store keeps the ``ingesting`` tag on a run
    before its first segment and on a stopped run whose segments retention removed."""
    by_root: dict[str, list[_Rendition]] = {}
    for rendition in renditions:
        by_root.setdefault(rendition.root.id, []).append(rendition)
    candidates = []
    for rungs in by_root.values():
        root = rungs[0].root
        rungs = [r for r in rungs if r.wire["state"] != "descriptive"]
        if not rungs:
            continue
        growing = any(r.growing for r in rungs)
        if not growing and _tag(root, TAG_FLOW_STATUS) != INGESTING:
            continue
        heights = [r.height for r in rungs if r.height]
        tallest = max(heights) if heights else None
        reach = max((int(r.wire.get("timerange", {}).get("end", 0) or 0) for r in rungs), default=0)
        updated = root.segments_updated.timestamp() if root.segments_updated else 0.0
        candidates.append(((not growing, _height_rank(tallest), -updated, -reach, root.id), rungs))
    if not candidates:
        return None
    rungs = min(candidates, key=lambda c: c[0])[1]
    return min(
        rungs,
        key=lambda r: (_height_rank(r.height), -(r.bit_rate or 0), r.wire["external_id"]),
    )


def _assign_purposes(renditions: list[_Rendition], playing: _Rendition | None) -> None:
    for rendition in renditions:
        if rendition.wire["state"] != "descriptive":
            rendition.wire["purposes"] = ["source/original"]
    if playing is None:
        return
    has_video = "video" in playing.wire["technical"]
    playing.wire["purposes"].append("proxy/viewing" if has_video else "proxy/audio")
    playing_rate = playing.wire["technical"].get("general", {}).get("avg_bit_rate")
    if playing_rate is None:
        return
    lower = [
        r
        for r in renditions
        if r is not playing
        and r.growing
        and "video" in r.wire["technical"]
        and (r.wire["technical"].get("general", {}).get("avg_bit_rate") or playing_rate)
        < playing_rate
    ]
    if lower:
        web = min(
            lower,
            key=lambda r: (r.wire["technical"]["general"]["avg_bit_rate"], r.wire["external_id"]),
        )
        web.wire["purposes"].append("proxy/web")


def map_snapshot(
    read: _Read,
    *,
    now: datetime,
    complete_after_seconds: int = DEFAULT_COMPLETE_AFTER_SECONDS,
    limits: SnapshotLimits = DEFAULT_LIMITS,
    first_write: bool = False,
) -> Snapshot:
    renditions: list[_Rendition] = []
    for root in _roots(read):
        renditions.extend(
            _renditions_of(
                root,
                read,
                now=now,
                complete_after_seconds=complete_after_seconds,
                max_depth=limits.max_depth,
            )
        )
    if not renditions:
        raise SnapshotError(
            SnapshotError.INCOMPLETE, "TAMS_NO_RENDITIONS", "The source has no flows"
        )
    if len(renditions) > MAX_RENDITIONS:
        raise _limit("the rendition limit", MAX_RENDITIONS)
    if any(len(r.wire["components"]) > MAX_COMPONENTS for r in renditions):
        raise _limit("the component limit", MAX_COMPONENTS)
    rows = sum(1 + 2 * len(r.wire["components"]) for r in renditions)
    cap = min(limits.max_rows, MAX_FIRST_SNAPSHOT_ROWS) if first_write else limits.max_rows
    if rows > cap:
        raise _limit("the snapshot row limit", cap)
    playing = choose_playing(renditions)
    _assign_purposes(renditions, playing)
    playing_flows: tuple[str, ...] = ()
    if playing is not None:
        playing_flows = tuple(
            dict.fromkeys(f for f in (playing.video_carrier, playing.audio_carrier) if f)
        )
        if not playing_flows:
            # A muxed root with no member Flows declares no essence, so there is no
            # video or audio entry to name a carrier; the media is in its own
            # components (the root itself), which is what plays.
            playing_flows = tuple(
                dict.fromkeys(c["external_id"] for c in playing.wire["components"])
            )
    ordered = sorted(renditions, key=lambda r: r.wire["external_id"])
    return Snapshot(
        source_id=read.watched.id,
        observed_at=now,
        renditions=tuple(r.wire for r in ordered),
        playing_external_id=playing.wire["external_id"] if playing else None,
        playing_flow_ids=playing_flows,
        scope_source_ids=tuple(read.sources),
        flow_ids=tuple(sorted(read.flows))[: limits.max_flows],
        row_count=rows,
        requests=read.requests,
    )


def read_snapshot(
    client: Any,
    source_id: str,
    *,
    now: datetime | None = None,
    complete_after_seconds: int = DEFAULT_COMPLETE_AFTER_SECONDS,
    limits: SnapshotLimits = DEFAULT_LIMITS,
    first_write: bool = False,
) -> Snapshot:
    """Read and map one watched Source; raises :class:`SnapshotError` (send nothing).

    ``now`` decides growing versus stopped (``segments_updated`` within
    ``complete_after_seconds``) and is the snapshot's ``observed_at``.
    """
    read = _gather(client, source_id, limits)
    return map_snapshot(
        read,
        now=now or datetime.now(UTC),
        complete_after_seconds=complete_after_seconds,
        limits=limits,
        first_write=first_write,
    )


__all__ = [
    "DEFAULT_COMPLETE_AFTER_SECONDS",
    "MAX_FIRST_SNAPSHOT_ROWS",
    "MAX_SNAPSHOT_ROWS",
    "PREFERRED_VIDEO_HEIGHTS",
    "Snapshot",
    "SnapshotError",
    "SnapshotLimits",
    "bits_per_second",
    "choose_playing",
    "map_snapshot",
    "read_snapshot",
]
