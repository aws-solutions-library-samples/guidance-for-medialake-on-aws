"""Resolve a TAMS Source/Flow graph into a normalized topology.

Given a top-level Source and its Flows (including children via ``collected_by``
/ ``flow_collection``), this module classifies each Flow's role, validates the
graph against the TAMS topology limits, detects cycles, selects primary video and
default audio, and produces a deterministic ``ResolvedTopology`` or a
controlled ``TopologyError``.

The resolver never calls TAMS directly — it operates on the models already
fetched by the shared client.  The caller (the connector reconciliation loop)
is responsible for fetching Sources and Flows.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

from shared_utilities.tams.models import (
    TOPOLOGY_MAX_COLLECTION_DEPTH,
    TOPOLOGY_MAX_COLLECTION_MEMBERS,
    TOPOLOGY_MAX_FLOWS,
    TOPOLOGY_MAX_SOURCES,
    FlowRole,
    ResolvedFlow,
    ResolvedTopology,
    TamsFlow,
    TamsSource,
    TopologyError,
    TopologyErrorKind,
    TopologyType,
)

type TamsTagValue = str | tuple[str, ...]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def resolve_topology(
    top_level_source: TamsSource,
    all_sources: tuple[TamsSource, ...],
    all_flows: tuple[TamsFlow, ...],
    *,
    preferred_video_heights: tuple[int, ...] = (1080, 720, 2160),
    preferred_audio_language: str | None = None,
    primary_video_flow_tag: Mapping[str, str] | None = None,
    default_audio_flow_tag: Mapping[str, str] | None = None,
) -> ResolvedTopology | TopologyError:
    """Resolve a top-level Source into a validated topology or a controlled error.

    Parameters
    ----------
    top_level_source:
        The configured Source.
    all_sources:
        Every Source visible to the connector (used for ``collected_by`` checks).
    all_flows:
        Every Flow visible to the connector.
    preferred_video_heights:
        Resolution priority for muxed sticky selection (default 1080, 720, 4K).
    preferred_audio_language:
        Optional ISO language code for default audio selection.
    primary_video_flow_tag:
        Optional ``{"key": "medialake_primary", "value": "true"}`` override.
    default_audio_flow_tag:
        Optional ``{"key": "medialake_default", "value": "true"}`` override.
    """
    # --- Limit checks on the raw input ---
    if len(all_sources) > TOPOLOGY_MAX_SOURCES:
        return TopologyError(
            kind=TopologyErrorKind.LIMIT_EXCEEDED,
            message=f"Source count {len(all_sources)} exceeds maximum {TOPOLOGY_MAX_SOURCES}",
            limit_name="TOPOLOGY_MAX_SOURCES",
            limit_value=TOPOLOGY_MAX_SOURCES,
            actual_value=len(all_sources),
        )
    if len(all_flows) > TOPOLOGY_MAX_FLOWS:
        return TopologyError(
            kind=TopologyErrorKind.LIMIT_EXCEEDED,
            message=f"Flow count {len(all_flows)} exceeds maximum {TOPOLOGY_MAX_FLOWS}",
            limit_name="TOPOLOGY_MAX_FLOWS",
            limit_value=TOPOLOGY_MAX_FLOWS,
            actual_value=len(all_flows),
        )

    # --- Build lookup indexes ---
    source_by_id = {s.id: s for s in all_sources}
    flows_by_source = _flows_by_source(all_flows)
    flow_by_id = {f.id: f for f in all_flows}

    # --- Find Flows that belong to the top-level Source ---
    top_flows = flows_by_source.get(top_level_source.id, ())

    if not top_flows:
        return TopologyError(
            kind=TopologyErrorKind.WAITING_FOR_MEDIA,
            message="No Flows found for the configured Source",
        )

    # --- Detect collection structure (split vs muxed) ---
    # A Flow that has children (other Flows list it as collected_by) is a collector.
    collector_flow = _find_collector(top_flows, all_flows)

    if collector_flow is not None:
        return _resolve_split(
            top_level_source,
            collector_flow,
            all_sources,
            all_flows,
            flow_by_id,
            source_by_id,
            preferred_video_heights=preferred_video_heights,
            preferred_audio_language=preferred_audio_language,
            primary_video_flow_tag=primary_video_flow_tag,
            default_audio_flow_tag=default_audio_flow_tag,
        )
    else:
        return _resolve_muxed(
            top_level_source,
            top_flows,
            preferred_video_heights=preferred_video_heights,
            primary_video_flow_tag=primary_video_flow_tag,
        )


# ---------------------------------------------------------------------------
# Muxed resolution
# ---------------------------------------------------------------------------


def _resolve_muxed(
    top_level_source: TamsSource,
    top_flows: tuple[TamsFlow, ...],
    *,
    preferred_video_heights: tuple[int, ...],
    primary_video_flow_tag: Mapping[str, str] | None,
) -> ResolvedTopology | TopologyError:
    """Resolve a muxed topology: pick one media-bearing multi Flow."""
    media_flows = [f for f in top_flows if f.segments_updated is not None]

    if not media_flows:
        return TopologyError(
            kind=TopologyErrorKind.WAITING_FOR_MEDIA,
            message="Source has Flows but none have media yet",
        )

    if len(media_flows) == 1:
        chosen = media_flows[0]
    else:
        if primary_video_flow_tag:
            tagged = _filter_by_tag(media_flows, primary_video_flow_tag)
            if len(tagged) == 1:
                chosen = tagged[0]
            elif len(tagged) > 1:
                return _ambiguous(
                    "muxed media",
                    len(tagged),
                    "matching the configured selector",
                )
            else:
                chosen = _select_muxed_by_priority(media_flows, preferred_video_heights)
        else:
            chosen = _select_muxed_by_priority(media_flows, preferred_video_heights)
        # Sticky selection: try resolution priority, then lexicographic tiebreak
        if chosen is None:
            return TopologyError(
                kind=TopologyErrorKind.AMBIGUOUS,
                message=(
                    f"Multiple media-bearing Flows ({len(media_flows)}) "
                    "with no resolution to distinguish them"
                ),
                candidate_count=len(media_flows),
            )

    resolved_flow = ResolvedFlow(
        flow_id=chosen.id,
        source_id=chosen.source_id,
        role=FlowRole.COLLECTOR,  # In muxed, the single Flow is both collector and media
        format=chosen.format,
        codec=chosen.codec,
        container=chosen.container,
        essence_parameters=chosen.essence_parameters,
        segments_updated=chosen.segments_updated,
        has_media=True,
        tags=chosen.tags,
    )

    revision = _compute_revision((resolved_flow,))

    return ResolvedTopology(
        topology_type=TopologyType.MUXED,
        revision=revision,
        top_level_source_id=top_level_source.id,
        flows=(resolved_flow,),
    )


def _select_muxed_by_priority(
    media_flows: list[TamsFlow],
    preferred_heights: tuple[int, ...],
) -> TamsFlow | None:
    """Select the best muxed Flow by resolution priority, then lexicographic tiebreak."""
    if not media_flows:
        return None

    # Q26 explicitly ranks technical resolution, never a Flow label or the
    # most-recent metadata update. Equal-priority candidates have a stable
    # initial lexical choice; the runtime persists that choice while healthy.
    best_rank = min(_height_rank(_flow_height(flow), preferred_heights) for flow in media_flows)
    return min(
        (
            flow
            for flow in media_flows
            if _height_rank(_flow_height(flow), preferred_heights) == best_rank
        ),
        key=lambda flow: flow.id,
    )


# ---------------------------------------------------------------------------
# Split-essence resolution
# ---------------------------------------------------------------------------


def _resolve_split(
    top_level_source: TamsSource,
    collector_flow: TamsFlow,
    all_sources: tuple[TamsSource, ...],
    all_flows: tuple[TamsFlow, ...],
    flow_by_id: dict[str, TamsFlow],
    source_by_id: dict[str, TamsSource],
    *,
    preferred_video_heights: tuple[int, ...],
    preferred_audio_language: str | None,
    primary_video_flow_tag: Mapping[str, str] | None,
    default_audio_flow_tag: Mapping[str, str] | None,
) -> ResolvedTopology | TopologyError:
    """Resolve a split-essence topology."""
    # Find children: Flows whose collected_by contains the collector Flow ID
    children = [f for f in all_flows if collector_flow.id in f.collected_by]
    # A Flow that names the collector belongs to this asset only when the Source it
    # carries is one the multi Source declares in its source_collection (when it
    # declares any): an unrelated Source's Flow never becomes its video or audio.
    declared_sources = top_level_source.collected_source_ids
    if declared_sources:
        children = [f for f in children if f.source_id in declared_sources]

    # Check collection member limit
    if len(children) > TOPOLOGY_MAX_COLLECTION_MEMBERS:
        return TopologyError(
            kind=TopologyErrorKind.LIMIT_EXCEEDED,
            message=(
                f"Collection has {len(children)} members, exceeds maximum "
                f"{TOPOLOGY_MAX_COLLECTION_MEMBERS}"
            ),
            limit_name="TOPOLOGY_MAX_COLLECTION_MEMBERS",
            limit_value=TOPOLOGY_MAX_COLLECTION_MEMBERS,
            actual_value=len(children),
        )

    # Check for cycles
    cycle_err = _detect_cycle(collector_flow.id, all_flows)
    if cycle_err is not None:
        return cycle_err

    # Classify children by format
    video_flows = [
        f for f in children if "video" in f.format and f.format != "urn:x-nmos:format:data"
    ]
    audio_flows = [f for f in children if "audio" in f.format]
    image_flows = [f for f in children if f.codec and "jpeg" in f.codec.lower()]
    data_flows = [f for f in children if "data" in f.format]

    # Remove image flows from video list (image is video/jpeg but optional)
    image_ids = {f.id for f in image_flows}
    video_flows = [f for f in video_flows if f.id not in image_ids]

    # Check for unsupported: must have at least one video AND one audio
    if not video_flows and not audio_flows:
        return TopologyError(
            kind=TopologyErrorKind.WAITING_FOR_MEDIA,
            message="Collection has no video or audio Flows",
        )

    # Check if any required essence actually has media
    video_with_media = [f for f in video_flows if f.segments_updated is not None]
    audio_with_media = [f for f in audio_flows if f.segments_updated is not None]
    if not video_with_media and not audio_with_media:
        return TopologyError(
            kind=TopologyErrorKind.WAITING_FOR_MEDIA,
            message="Collection has video and audio Flows but none have media yet",
        )

    if not video_flows:
        return TopologyError(
            kind=TopologyErrorKind.UNSUPPORTED,
            message="No video Flow in the collection — audio-only topology is unsupported",
            detected_topology_type="audio_only",
            missing_role="primary_video",
        )
    if not audio_flows:
        return TopologyError(
            kind=TopologyErrorKind.UNSUPPORTED,
            message="No audio Flow in the collection — video-only topology is unsupported",
            detected_topology_type="video_only",
            missing_role="default_audio",
        )

    # Select primary video
    primary_video = _select_primary_video(
        video_flows, preferred_video_heights, primary_video_flow_tag
    )
    if isinstance(primary_video, TopologyError):
        return primary_video

    # Select default audio
    default_audio = _select_default_audio(
        audio_flows, preferred_audio_language, default_audio_flow_tag
    )
    if isinstance(default_audio, TopologyError):
        return default_audio

    # Build resolved Flows
    resolved: list[ResolvedFlow] = []

    # Collector (no media)
    resolved.append(
        ResolvedFlow(
            flow_id=collector_flow.id,
            source_id=collector_flow.source_id,
            role=FlowRole.COLLECTOR,
            format=collector_flow.format,
            codec=collector_flow.codec,
            container=collector_flow.container,
            essence_parameters=collector_flow.essence_parameters,
            segments_updated=collector_flow.segments_updated,
            has_media=collector_flow.segments_updated is not None,
            tags=collector_flow.tags,
        )
    )

    # Primary video
    resolved.append(
        ResolvedFlow(
            flow_id=primary_video.id,
            source_id=primary_video.source_id,
            role=FlowRole.PRIMARY_VIDEO,
            format=primary_video.format,
            codec=primary_video.codec,
            container=primary_video.container,
            essence_parameters=primary_video.essence_parameters,
            segments_updated=primary_video.segments_updated,
            collected_by=collector_flow.id,
            has_media=primary_video.segments_updated is not None,
            tags=primary_video.tags,
        )
    )

    # Default audio
    resolved.append(
        ResolvedFlow(
            flow_id=default_audio.id,
            source_id=default_audio.source_id,
            role=FlowRole.DEFAULT_AUDIO,
            format=default_audio.format,
            codec=default_audio.codec,
            container=default_audio.container,
            essence_parameters=default_audio.essence_parameters,
            segments_updated=default_audio.segments_updated,
            collected_by=collector_flow.id,
            has_media=default_audio.segments_updated is not None,
            tags=default_audio.tags,
        )
    )

    # Optional: remaining video, audio, image, data
    primary_video_id = primary_video.id
    default_audio_id = default_audio.id

    for f in video_flows:
        if f.id != primary_video_id:
            resolved.append(_optional_flow(f, FlowRole.OPTIONAL_VIDEO, collector_flow.id))
    for f in audio_flows:
        if f.id != default_audio_id:
            resolved.append(_optional_flow(f, FlowRole.OPTIONAL_AUDIO, collector_flow.id))
    for f in image_flows:
        resolved.append(_optional_flow(f, FlowRole.OPTIONAL_IMAGE, collector_flow.id))
    for f in data_flows:
        resolved.append(_optional_flow(f, FlowRole.OPTIONAL_DATA, collector_flow.id))

    flows_tuple = tuple(resolved)
    revision = _compute_revision(flows_tuple)

    return ResolvedTopology(
        topology_type=TopologyType.SPLIT,
        revision=revision,
        top_level_source_id=top_level_source.id,
        flows=flows_tuple,
    )


def _optional_flow(f: TamsFlow, role: FlowRole, collector_id: str) -> ResolvedFlow:
    return ResolvedFlow(
        flow_id=f.id,
        source_id=f.source_id,
        role=role,
        format=f.format,
        codec=f.codec,
        container=f.container,
        essence_parameters=f.essence_parameters,
        segments_updated=f.segments_updated,
        collected_by=collector_id,
        has_media=f.segments_updated is not None,
        tags=f.tags,
    )


# ---------------------------------------------------------------------------
# Selection helpers
# ---------------------------------------------------------------------------


def _select_primary_video(
    video_flows: list[TamsFlow],
    preferred_heights: tuple[int, ...],
    tag_selector: Mapping[str, str] | None,
) -> TamsFlow | TopologyError:
    """Select exactly one primary video Flow."""
    if len(video_flows) == 1:
        return video_flows[0]

    # Configured selectors are explicit overrides. A duplicate match is unsafe,
    # not an invitation to fall through to a different selection rule.
    if tag_selector:
        tagged = _filter_by_tag(video_flows, tag_selector)
        if len(tagged) == 1:
            return tagged[0]
        if len(tagged) > 1:
            return _ambiguous("video", len(tagged), "matching the configured selector")

    primary_tagged = [
        flow for flow in video_flows if _tag_matches(flow.tags.get("medialake_primary"), "true")
    ]
    if len(primary_tagged) == 1:
        return primary_tagged[0]
    if len(primary_tagged) > 1:
        return _ambiguous("video", len(primary_tagged), "tagged medialake_primary=true")

    best_rank = min(_height_rank(_flow_height(flow), preferred_heights) for flow in video_flows)
    best = [
        flow
        for flow in video_flows
        if _height_rank(_flow_height(flow), preferred_heights) == best_rank
    ]
    if len(best) == 1:
        return best[0]
    return _ambiguous("video", len(best), "at the preferred technical resolution")


def _select_default_audio(
    audio_flows: list[TamsFlow],
    preferred_language: str | None,
    tag_selector: Mapping[str, str] | None,
) -> TamsFlow | TopologyError:
    """Select exactly one default audio Flow."""
    if len(audio_flows) == 1:
        return audio_flows[0]

    # Configured selectors are explicit overrides. A duplicate match is unsafe.
    if tag_selector:
        tagged = _filter_by_tag(audio_flows, tag_selector)
        if len(tagged) == 1:
            return tagged[0]
        if len(tagged) > 1:
            return _ambiguous("audio", len(tagged), "matching the configured selector")

    default_tagged = [
        flow for flow in audio_flows if _tag_matches(flow.tags.get("medialake_default"), "true")
    ]
    if len(default_tagged) == 1:
        return default_tagged[0]
    if len(default_tagged) > 1:
        return _ambiguous("audio", len(default_tagged), "tagged medialake_default=true")

    hls_default = [
        flow for flow in audio_flows if _tag_matches(flow.tags.get("hls_default"), "true")
    ]
    if preferred_language:
        preferred = [
            flow for flow in hls_default if _flow_language(flow) == preferred_language.casefold()
        ]
        if len(preferred) == 1:
            return preferred[0]
        if len(preferred) > 1:
            return _ambiguous(
                "audio",
                len(preferred),
                "marked HLS default in the preferred language",
            )
    if len(hls_default) == 1:
        return hls_default[0]
    if len(hls_default) > 1:
        return _ambiguous("audio", len(hls_default), "marked hls_default=true")

    if preferred_language:
        preferred = [
            flow for flow in audio_flows if _flow_language(flow) == preferred_language.casefold()
        ]
        if len(preferred) == 1:
            return preferred[0]
        if len(preferred) > 1:
            return _ambiguous("audio", len(preferred), "in the preferred language")

    return _ambiguous("audio", len(audio_flows), "with no selector to distinguish them")


def _filter_by_tag(flows: list[TamsFlow], selector: Mapping[str, str]) -> list[TamsFlow]:
    """Filter Flows that match all key/value pairs in the selector."""
    key = selector.get("key", "")
    value = selector.get("value", "")
    if not key or not value:
        return []
    return [flow for flow in flows if _tag_matches(flow.tags.get(key.strip()), value.strip())]


def _ambiguous(essence: str, count: int, reason: str) -> TopologyError:
    return TopologyError(
        kind=TopologyErrorKind.AMBIGUOUS,
        message=f"Multiple {essence} Flows ({count}) {reason}",
        candidate_count=count,
    )


def _tag_matches(value: TamsTagValue | None, expected: str) -> bool:
    return value == expected or (isinstance(value, tuple) and expected in value)


def _flow_height(flow: TamsFlow) -> int | None:
    for key in ("height", "frame_height", "frameHeight"):
        value = flow.essence_parameters.get(key)
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str) and value.isdigit() and int(value) > 0:
            return int(value)
    return None


def _height_rank(height: int | None, preferred_heights: tuple[int, ...]) -> int:
    try:
        return preferred_heights.index(height) if height is not None else len(preferred_heights)
    except ValueError:
        return len(preferred_heights)


def _flow_language(flow: TamsFlow) -> str | None:
    for key in ("hls_language", "language", "lang"):
        value = flow.tags.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().casefold()
        if isinstance(value, tuple) and len(value) == 1 and value[0].strip():
            return value[0].strip().casefold()
    for key in ("language", "lang"):
        value = flow.essence_parameters.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().casefold()
    return None


# ---------------------------------------------------------------------------
# Collection structure helpers
# ---------------------------------------------------------------------------


def _find_collector(
    top_flows: tuple[TamsFlow, ...],
    all_flows: tuple[TamsFlow, ...],
) -> TamsFlow | None:
    """Find a collecting top-level Flow that carries no media of its own.

    Collection linkage alone cannot separate the two topologies: the deployed
    muxed ingest also lists descriptive video and audio members on its
    media-bearing multi Flow, and those members carry no media. Content presence
    is what decides, so a Flow that has carried media is muxed media and is never
    a split collector.
    """
    for tf in top_flows:
        if tf.segments_updated is not None:
            continue
        children = [f for f in all_flows if tf.id in f.collected_by]
        if children:
            return tf
    return None


def _detect_cycle(
    start_flow_id: str,
    all_flows: tuple[TamsFlow, ...],
) -> TopologyError | None:
    """Detect cycles in the flow_collection graph using DFS."""
    children_of: dict[str, list[str]] = {}
    for f in all_flows:
        for parent_id in f.collected_by:
            children_of.setdefault(parent_id, []).append(f.id)

    visited: set[str] = set()
    in_stack: set[str] = set()

    def _dfs(node: str, depth: int) -> TopologyError | None:
        if depth > TOPOLOGY_MAX_COLLECTION_DEPTH:
            return TopologyError(
                kind=TopologyErrorKind.LIMIT_EXCEEDED,
                message=f"Collection depth {depth} exceeds maximum {TOPOLOGY_MAX_COLLECTION_DEPTH}",
                limit_name="TOPOLOGY_MAX_COLLECTION_DEPTH",
                limit_value=TOPOLOGY_MAX_COLLECTION_DEPTH,
                actual_value=depth,
            )
        if node in in_stack:
            return TopologyError(
                kind=TopologyErrorKind.LIMIT_EXCEEDED,
                message="Cycle detected in flow_collection graph",
                limit_name="cycle",
            )
        if node in visited:
            return None

        visited.add(node)
        in_stack.add(node)
        for child in children_of.get(node, []):
            err = _dfs(child, depth + 1)
            if err is not None:
                return err
        in_stack.discard(node)
        return None

    return _dfs(start_flow_id, 0)


def _flows_by_source(flows: tuple[TamsFlow, ...]) -> dict[str, tuple[TamsFlow, ...]]:
    """Group Flows by their source_id."""
    by_source: dict[str, list[TamsFlow]] = {}
    for f in flows:
        by_source.setdefault(f.source_id, []).append(f)
    return {sid: tuple(flist) for sid, flist in by_source.items()}


# ---------------------------------------------------------------------------
# Deterministic graph revision
# ---------------------------------------------------------------------------


def _compute_revision(flows: tuple[ResolvedFlow, ...]) -> str:
    """Compute a deterministic revision hash from the resolved graph.

    The hash is built from sorted (flow_id, role, format) tuples so that
    the same graph always produces the same revision, regardless of
    enumeration order.
    """
    parts = sorted(f"{f.flow_id}:{f.role.value}:{f.format}" for f in flows)
    digest_input = "|".join(parts).encode("utf-8")
    return hashlib.sha256(digest_input).hexdigest()[:16]
