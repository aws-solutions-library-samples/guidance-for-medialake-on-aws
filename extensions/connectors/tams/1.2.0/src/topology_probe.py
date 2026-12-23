"""Read a TAMS Source's Flow graph and resolve it to one playable topology.

The topology rules — which Flow is a muxed Source's media, which are a split Source's
primary video and default audio, the deterministic revision — live in the shared layer
(``shared_utilities.tams.topology.resolve_topology``). This module gathers what they
need from the store:

* the Source and its direct Flows;
* where a store tags ingest runs with ``flow_status``, the ``ingesting`` run's Flows —
  and, when no run is ingesting any more (a finished Source), every Flow, because a
  finished Source's retained media is still its asset's media;
* for each media-less root, the collection members it groups, read by id — a split
  Source's essence Flows sit under their own per-essence Sources and are reachable only
  through the collector's collection — and their Sources;

then prefers a split topology over a muxed one, and among muxed candidates the
preferred video height.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.tams import (
    ResolvedTopology,
    TamsFlow,
    TopologyError,
    TopologyErrorKind,
    TopologyType,
    resolve_topology,
)

#: Bounds on what one probe reads (a pathological store cannot make a probe unbounded).
MAX_COLLECTION_DEPTH = 3
MAX_FLOWS = 64
PREFERRED_VIDEO_HEIGHTS = (1080, 720, 2160)

_ERROR_PRIORITY = {
    TopologyErrorKind.LIMIT_EXCEEDED: 0,
    TopologyErrorKind.AMBIGUOUS: 1,
    TopologyErrorKind.UNSUPPORTED: 2,
    TopologyErrorKind.WAITING_FOR_MEDIA: 3,
    TopologyErrorKind.STALE_MEDIA: 4,
}


class TopologyUnavailable(RuntimeError):
    """No usable topology; ``error`` says why (missing, waiting for media, ambiguous, …)."""

    def __init__(self, error: TopologyError, *, missing: bool = False) -> None:
        super().__init__(error.message)
        self.error = error
        #: The Source itself does not exist in the store.
        self.missing = missing


def _tag_has(value: Any, expected: str) -> bool:
    if isinstance(value, str):
        return value == expected
    if isinstance(value, (list, tuple)):
        return expected in value
    return False


def _playable_roots(flows: tuple[TamsFlow, ...]) -> tuple[TamsFlow, ...]:
    tagged = tuple(f for f in flows if "flow_status" in f.tags)
    if not tagged:
        return flows
    ingesting = tuple(f for f in tagged if _tag_has(f.tags.get("flow_status"), "ingesting"))
    return ingesting or flows


def _member(client: Any, flow_id: str, parent_id: str) -> TamsFlow:
    """One collection member, read by id, in the list shape the resolver takes."""
    definition = client.get_flow(flow_id)
    if definition is None:
        raise TopologyUnavailable(
            TopologyError(
                kind=TopologyErrorKind.UNSUPPORTED, message="A collection member Flow is missing"
            )
        )
    collected_by = tuple(definition.collected_by)
    if parent_id not in collected_by:
        # The collection naming the member is the authority on the edge.
        collected_by = (*collected_by, parent_id)
    return TamsFlow(
        id=definition.id,
        source_id=definition.source_id,
        format=definition.format,
        label=definition.label,
        codec=definition.codec,
        container=definition.container,
        essence_parameters=definition.essence_parameters,
        segments_updated=definition.segments_updated,
        collected_by=collected_by,
        flow_collection=definition.flow_collection,
        tags=definition.tags,
    )


def _candidate(client: Any, source: Any, root: TamsFlow) -> ResolvedTopology | TopologyError:
    flows: dict[str, TamsFlow] = {root.id: root}
    # A media-bearing root is muxed media even when it lists descriptive members.
    frontier = (root.id,) if root.segments_updated is None else ()
    for _ in range(MAX_COLLECTION_DEPTH + 1):
        if not frontier or len(flows) > MAX_FLOWS:
            break
        following: list[str] = []
        for parent_id in frontier:
            for child_id in client.get_flow_collection(parent_id):
                if child_id not in flows:
                    flows[child_id] = _member(client, child_id, parent_id)
                    following.append(child_id)
        frontier = tuple(following)
    sources = {source.id: source}
    for flow in flows.values():
        if flow.source_id not in sources:
            child = client.get_source(flow.source_id)
            if child is None:
                return TopologyError(
                    kind=TopologyErrorKind.UNSUPPORTED,
                    message="A child Source of the topology is missing",
                )
            sources[child.id] = child
    return resolve_topology(
        source,
        tuple(sources.values()),
        tuple(flows.values()),
        preferred_video_heights=PREFERRED_VIDEO_HEIGHTS,
    )


def _height(flow: Any) -> int | None:
    params = flow.essence_parameters if flow is not None else {}
    for key in ("height", "frame_height", "frameHeight"):
        value = params.get(key) if hasattr(params, "get") else None
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    return None


def _rank(candidate: ResolvedTopology) -> tuple[int, str]:
    collector = candidate.collector_flow
    height = _height(collector)
    rank = PREFERRED_VIDEO_HEIGHTS.index(height) if height in PREFERRED_VIDEO_HEIGHTS else 99
    return rank, collector.flow_id if collector is not None else ""


def probe(client: Any, source_id: str) -> tuple[ResolvedTopology, Any]:
    """``(topology, source)`` for ``source_id``, or raise :class:`TopologyUnavailable`."""
    source = client.get_source(source_id)
    if source is None:
        raise TopologyUnavailable(
            TopologyError(
                kind=TopologyErrorKind.UNSUPPORTED, message="The TAMS Source does not exist"
            ),
            missing=True,
        )
    candidates: list[ResolvedTopology] = []
    errors: list[TopologyError] = []
    for root in _playable_roots(tuple(client.list_flows(source_id=source.id))):
        resolved = _candidate(client, source, root)
        (errors if isinstance(resolved, TopologyError) else candidates).append(resolved)
    split = [c for c in candidates if c.topology_type == TopologyType.SPLIT]
    if len(split) > 1:
        raise TopologyUnavailable(
            TopologyError(
                kind=TopologyErrorKind.AMBIGUOUS,
                message="Several split topologies match the Source",
            )
        )
    if split:
        return split[0], source
    muxed = [c for c in candidates if c.topology_type == TopologyType.MUXED]
    if muxed:
        return min(muxed, key=_rank), source
    if errors:
        raise TopologyUnavailable(
            min(errors, key=lambda e: (_ERROR_PRIORITY.get(e.kind, 9), e.message))
        )
    raise TopologyUnavailable(
        TopologyError(
            kind=TopologyErrorKind.WAITING_FOR_MEDIA,
            message="The Source has no media-bearing Flow yet",
        )
    )
