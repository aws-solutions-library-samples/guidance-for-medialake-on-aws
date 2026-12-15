"""Pre-built topology fixtures for resolver tests.

Each function returns a tuple of (sources, flows) that can be passed directly
to ``FakeTamsClient(sources=..., flows=...)``.  The fixtures cover familiar
muxed, canonical split, and adversarial/ambiguous graphs per the TAMS topology limits.

Customer confidentiality: all identifiers use ``Example News`` and neutral
UUIDs.  No real customer or resource identifiers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import MappingProxyType

from shared_utilities.tams.models import (
    TamsFlow,
    TamsSegment,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
)

# ---------------------------------------------------------------------------
# Stable test UUIDs — deterministic, never random
# ---------------------------------------------------------------------------
_SRC_MULTI = "11111111-1111-4111-8111-111111111111"
_SRC_VIDEO = "22222222-2222-4222-8222-222222222222"
_SRC_AUDIO = "33333333-3333-4333-8333-333333333333"
_SRC_IMAGE = "44444444-4444-4444-8444-444444444444"
_SRC_DATA = "55555555-5555-4555-8555-555555555555"

_FLOW_MULTI = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_FLOW_VIDEO_1080 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_FLOW_VIDEO_720 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbc"
_FLOW_AUDIO_DEFAULT = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
_FLOW_AUDIO_ALT = "cccccccc-cccc-4ccc-8ccc-cccccccccccd"
_FLOW_IMAGE = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
_FLOW_DATA = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"

# Second multi for ambiguous-muxed tests
_FLOW_MULTI_2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaab"

_NOW = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)


def _source(
    sid: str,
    fmt: str = "urn:x-nmos:format:multi",
    label: str = "Example News",
    collected_by: str | None = None,
    **tag_kw: str,
) -> TamsSource:
    return TamsSource(
        id=sid,
        format=fmt,
        label=label,
        collected_by=(collected_by,) if collected_by else (),
        tags=MappingProxyType(tag_kw) if tag_kw else MappingProxyType({}),
    )


def _flow(
    fid: str,
    source_id: str,
    fmt: str = "urn:x-nmos:format:multi",
    label: str = "",
    codec: str | None = None,
    container: str | None = None,
    segments_updated: datetime | None = _NOW,
    collected_by: str | None = None,
    essence_parameters: dict[str, object] | None = None,
    **tag_kw: str,
) -> TamsFlow:
    return TamsFlow(
        id=fid,
        source_id=source_id,
        format=fmt,
        label=label,
        codec=codec,
        container=container,
        essence_parameters=essence_parameters or {},
        segments_updated=segments_updated,
        collected_by=(collected_by,) if collected_by else (),
        tags=MappingProxyType(tag_kw) if tag_kw else MappingProxyType({}),
    )


def _segment(flow_id: str, start_sec: int, end_sec: int) -> TamsSegment:
    return TamsSegment(
        flow_id=flow_id,
        object_id=f"obj-{flow_id[:8]}-{start_sec}",
        timerange=TamsTimeRange(
            start=TamsTimestamp.from_parts(start_sec, 0),
            end=TamsTimestamp.from_parts(end_sec, 0),
        ),
        media_url=f"https://fake.tams.invalid/{flow_id[:8]}/{start_sec}",
    )


# ===================================================================
# 1. Familiar muxed — one media-bearing multi Flow
# ===================================================================
def muxed_single_flow() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """The current deployed topology: one top-level multi Source, one media-bearing Flow."""
    sources = (
        _source(_SRC_MULTI),
        _source(_SRC_VIDEO, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio", collected_by=_SRC_MULTI),
    )
    flows = (
        _flow(
            _FLOW_MULTI,
            _SRC_MULTI,
            container="video/mp2t",
            essence_parameters={"width": 1920, "height": 1080},
        ),
        # Video and audio Flows exist but have no media (segments_updated=None).
        # They are collected BY the media-bearing multi Flow, which is what the
        # deployed store returns: flow_collection and collected_by are emitted on
        # the muxed path too, so this linkage is not a split-only signal.
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            segments_updated=None,
            collected_by=_FLOW_MULTI,
        ),
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            codec="audio/aac",
            segments_updated=None,
            collected_by=_FLOW_MULTI,
        ),
    )
    segments = tuple(_segment(_FLOW_MULTI, s, s + 6) for s in range(0, 60, 6))
    return sources, flows, segments


# ===================================================================
# 2. Canonical split — primary video + default audio collected by multi
# ===================================================================
def split_canonical() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Split essence: collector multi Flow groups video and audio children via flow_collection."""
    sources = (
        _source(_SRC_MULTI),
        _source(_SRC_VIDEO, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio", collected_by=_SRC_MULTI),
    )
    flows = (
        # Collector: no media, groups children
        _flow(
            _FLOW_MULTI,
            _SRC_MULTI,
            segments_updated=None,
            container="video/mp2t",
        ),
        # Primary video: 1080p, has media
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            container="video/mp2t",
            collected_by=_FLOW_MULTI,
            essence_parameters={"width": 1920, "height": 1080},
        ),
        # Default audio: has media, tagged as HLS default
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            codec="audio/aac",
            container="audio/aac",
            collected_by=_FLOW_MULTI,
            hls_default="true",
        ),
    )
    segments = (
        *(_segment(_FLOW_VIDEO_1080, s, s + 6) for s in range(0, 60, 6)),
        *(_segment(_FLOW_AUDIO_DEFAULT, s, s + 6) for s in range(0, 60, 6)),
    )
    return sources, flows, segments


# ===================================================================
# 3. Split with optional image and data Flows
# ===================================================================
def split_with_optional() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Split essence plus optional image and data Flows that never block readiness."""
    sources = (
        _source(_SRC_MULTI),
        _source(_SRC_VIDEO, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio", collected_by=_SRC_MULTI),
        _source(_SRC_IMAGE, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_DATA, fmt="urn:x-nmos:format:data", collected_by=_SRC_MULTI),
    )
    flows = (
        _flow(_FLOW_MULTI, _SRC_MULTI, segments_updated=None),
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            collected_by=_FLOW_MULTI,
            essence_parameters={"width": 1920, "height": 1080},
        ),
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            codec="audio/aac",
            collected_by=_FLOW_MULTI,
            hls_default="true",
        ),
        # Optional image Flow — has media
        _flow(
            _FLOW_IMAGE,
            _SRC_IMAGE,
            fmt="urn:x-nmos:format:video",
            codec="video/jpeg",
            collected_by=_FLOW_MULTI,
        ),
        # Optional data Flow — no media yet
        _flow(
            _FLOW_DATA,
            _SRC_DATA,
            fmt="urn:x-nmos:format:data",
            collected_by=_FLOW_MULTI,
            segments_updated=None,
        ),
    )
    segments = (
        *(_segment(_FLOW_VIDEO_1080, s, s + 6) for s in range(0, 60, 6)),
        *(_segment(_FLOW_AUDIO_DEFAULT, s, s + 6) for s in range(0, 60, 6)),
        *(_segment(_FLOW_IMAGE, s, s + 6) for s in range(0, 60, 6)),
    )
    return sources, flows, segments


# ===================================================================
# 4. Ambiguous muxed — two media-bearing multi Flows, same resolution
# ===================================================================
def ambiguous_muxed() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Two media-bearing multi Flows on the same Source with no tag to distinguish them."""
    sources = (_source(_SRC_MULTI),)
    flows = (
        _flow(_FLOW_MULTI, _SRC_MULTI, container="video/mp2t"),
        _flow(_FLOW_MULTI_2, _SRC_MULTI, container="video/mp2t"),
    )
    segments = (
        *(_segment(_FLOW_MULTI, s, s + 6) for s in range(0, 30, 6)),
        *(_segment(_FLOW_MULTI_2, s, s + 6) for s in range(0, 30, 6)),
    )
    return sources, flows, segments


# ===================================================================
# 5. Ambiguous split — two video Flows, no tag selector resolves them
# ===================================================================
def ambiguous_split_video() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Two video Flows (1080p and 720p) collected by the same multi, neither tagged."""
    sources = (
        _source(_SRC_MULTI),
        _source(_SRC_VIDEO, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio", collected_by=_SRC_MULTI),
    )
    flows = (
        _flow(_FLOW_MULTI, _SRC_MULTI, segments_updated=None),
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            collected_by=_FLOW_MULTI,
        ),
        _flow(
            _FLOW_VIDEO_720,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            collected_by=_FLOW_MULTI,
        ),
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            codec="audio/aac",
            collected_by=_FLOW_MULTI,
            hls_default="true",
        ),
    )
    segments = (
        *(_segment(_FLOW_VIDEO_1080, s, s + 6) for s in range(0, 30, 6)),
        *(_segment(_FLOW_VIDEO_720, s, s + 6) for s in range(0, 30, 6)),
        *(_segment(_FLOW_AUDIO_DEFAULT, s, s + 6) for s in range(0, 30, 6)),
    )
    return sources, flows, segments


# ===================================================================
# 6. Unsupported — video-only Source (no audio anywhere)
# ===================================================================
def unsupported_video_only() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """A single video Source with no audio — must fail with UNSUPPORTED_TAMS_TOPOLOGY."""
    sources = (_source(_SRC_VIDEO, fmt="urn:x-nmos:format:video"),)
    flows = (
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
        ),
    )
    segments = tuple(_segment(_FLOW_VIDEO_1080, s, s + 6) for s in range(0, 30, 6))
    return sources, flows, segments


# ===================================================================
# 7. Unsupported — audio-only Source
# ===================================================================
def unsupported_audio_only() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """A single audio Source with no video — must fail with UNSUPPORTED_TAMS_TOPOLOGY."""
    sources = (_source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio"),)
    flows = (
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            codec="audio/aac",
        ),
    )
    segments = tuple(_segment(_FLOW_AUDIO_DEFAULT, s, s + 6) for s in range(0, 30, 6))
    return sources, flows, segments


# ===================================================================
# 8. Waiting for media — Source exists but no Flow has segments_updated
# ===================================================================
def waiting_for_media() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Source and Flows exist but no media has arrived yet."""
    sources = (
        _source(_SRC_MULTI),
        _source(_SRC_VIDEO, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio", collected_by=_SRC_MULTI),
    )
    flows = (
        _flow(_FLOW_MULTI, _SRC_MULTI, segments_updated=None),
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            segments_updated=None,
            collected_by=_FLOW_MULTI,
        ),
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            segments_updated=None,
            collected_by=_FLOW_MULTI,
        ),
    )
    return sources, flows, ()


# ===================================================================
# 9. Limit exceeded — more than 32 Flows
# ===================================================================
def limit_exceeded_flows() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """33 Flows under one Source — exceeds TOPOLOGY_MAX_FLOWS."""
    sources = (_source(_SRC_MULTI),)
    flows = tuple(
        _flow(
            f"ff{i:06d}ff-ffff-4fff-8fff-ffffffffffff"[:8] + f"-{i:04d}-4fff-8fff-ffffffffffff",
            _SRC_MULTI,
            label=f"flow-{i}",
            segments_updated=None,
        )
        for i in range(33)
    )
    return sources, flows, ()


# ===================================================================
# 10. Cycle — flow_collection forms a cycle
# ===================================================================
def cycle_in_collection() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Two Flows that collect each other — must be rejected.

    Both Flows are medialess on purpose. A collector carries no media, so a
    medialess collecting Flow is the only shape whose collection graph is ever
    walked, and therefore the only shape where a cycle can be encountered.
    """
    _flow_a = "11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    _flow_b = "22222222-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    sources = (_source(_SRC_MULTI),)
    flows = (
        _flow(_flow_a, _SRC_MULTI, collected_by=_flow_b, segments_updated=None),
        _flow(_flow_b, _SRC_MULTI, collected_by=_flow_a, segments_updated=None),
    )
    return sources, flows, ()


# ===================================================================
# 11. Split with tagged video selector resolving ambiguity
# ===================================================================
def split_tagged_video() -> tuple[
    tuple[TamsSource, ...], tuple[TamsFlow, ...], tuple[TamsSegment, ...]
]:
    """Two video Flows where exactly one carries medialake_primary=true."""
    sources = (
        _source(_SRC_MULTI),
        _source(_SRC_VIDEO, fmt="urn:x-nmos:format:video", collected_by=_SRC_MULTI),
        _source(_SRC_AUDIO, fmt="urn:x-nmos:format:audio", collected_by=_SRC_MULTI),
    )
    flows = (
        _flow(_FLOW_MULTI, _SRC_MULTI, segments_updated=None),
        _flow(
            _FLOW_VIDEO_1080,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            collected_by=_FLOW_MULTI,
            medialake_primary="true",
        ),
        _flow(
            _FLOW_VIDEO_720,
            _SRC_VIDEO,
            fmt="urn:x-nmos:format:video",
            codec="video/h264",
            collected_by=_FLOW_MULTI,
        ),
        _flow(
            _FLOW_AUDIO_DEFAULT,
            _SRC_AUDIO,
            fmt="urn:x-nmos:format:audio",
            codec="audio/aac",
            collected_by=_FLOW_MULTI,
            hls_default="true",
        ),
    )
    segments = (
        *(_segment(_FLOW_VIDEO_1080, s, s + 6) for s in range(0, 60, 6)),
        *(_segment(_FLOW_VIDEO_720, s, s + 6) for s in range(0, 60, 6)),
        *(_segment(_FLOW_AUDIO_DEFAULT, s, s + 6) for s in range(0, 60, 6)),
    )
    return sources, flows, segments


# Convenience: all fixture functions for parametrized tests
ALL_FIXTURES = {
    "muxed_single_flow": muxed_single_flow,
    "split_canonical": split_canonical,
    "split_with_optional": split_with_optional,
    "ambiguous_muxed": ambiguous_muxed,
    "ambiguous_split_video": ambiguous_split_video,
    "unsupported_video_only": unsupported_video_only,
    "unsupported_audio_only": unsupported_audio_only,
    "waiting_for_media": waiting_for_media,
    "limit_exceeded_flows": limit_exceeded_flows,
    "cycle_in_collection": cycle_in_collection,
    "split_tagged_video": split_tagged_video,
}
