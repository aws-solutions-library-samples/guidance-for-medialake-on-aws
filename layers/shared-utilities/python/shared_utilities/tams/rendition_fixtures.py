"""Fake stores for the renditions snapshot (live-source).

Each builder returns ``(client, watched_source_id)`` with a :class:`FakeTamsClient` seeded
the way a real store answers: list items are whole Flow documents (bit rates, segment
durations, ``created``), and only a by-id read with ``include_timerange=true`` carries a
``timerange``. The shapes:

* :func:`user_muxed` — the reference store's shape: two root ``multi`` Flows on the watched
  Source (one growing, one stopped), each collecting a descriptive audio and video member
  Flow on its own member Source, audio first;
* :func:`split_two_languages` — a collector without segments collecting one video and two
  audio Flows (``en``, ``fr``), each media-bearing;
* :func:`muxed_ladder` — one media-bearing root collecting two descriptive video Flows
  (1080, 720) and one audio;
* :func:`split_ladder` — a collector over two media-bearing video Flows and one audio;
* :func:`orphan` — a media-bearing Flow on a member Source that no root collects;
* :func:`ingesting_without_media` — a root the store tags ``ingesting`` that holds no media
  (a run before its first segment, or, with ``emptied``, one whose segments retention removed:
  ``segments_updated`` stays and the timerange is empty), alone or beside a stopped root with
  media that the store also tags ``ingesting``.

Customer confidentiality: neutral labels (``Example News``) and UUIDs only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from shared_utilities.tams.fake import FakeTamsClient
from shared_utilities.tams.models import (
    TamsFlow,
    TamsFlowDefinition,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
)

MULTI = "urn:x-nmos:format:multi"
VIDEO = "urn:x-nmos:format:video"
AUDIO = "urn:x-nmos:format:audio"

#: The fixtures' "now": a growing Flow was updated seconds before it.
NOW = datetime(2026, 11, 10, 18, 0, 0, tzinfo=UTC)
_T0 = 1_791_564_353  # seconds on the source's timeline
_NS = 1_000_000_000

VIDEO_PARAMS: dict[str, Any] = {
    "frame_width": 1920,
    "frame_height": 1080,
    "frame_rate": {"numerator": 2997, "denominator": 100},
}
AUDIO_PARAMS: dict[str, Any] = {"sample_rate": 48000, "channels": 2}


def _range(start_s: int, end_s: int) -> TamsTimeRange:
    return TamsTimeRange(start=TamsTimestamp(start_s * _NS), end=TamsTimestamp(end_s * _NS))


def _source(sid: str, fmt: str = MULTI, collection: tuple[str, ...] = ()) -> TamsSource:
    return TamsSource(
        id=sid,
        format=fmt,
        label="Example News",
        source_collection=tuple({"id": c, "role": "programme"} for c in collection),
    )


class _Store:
    def __init__(self) -> None:
        self.sources: list[TamsSource] = []
        self.flows: list[TamsFlow] = []
        self.definitions: list[TamsFlowDefinition] = []

    def source(self, sid: str, fmt: str = MULTI, collection: tuple[str, ...] = ()) -> None:
        self.sources.append(_source(sid, fmt, collection))

    def flow(
        self,
        fid: str,
        source_id: str,
        fmt: str,
        *,
        codec: str | None = None,
        container: str | None = None,
        params: dict[str, Any] | None = None,
        members: tuple[str, ...] = (),
        collected_by: tuple[str, ...] = (),
        media: tuple[int, int] | None = None,
        updated: datetime | None = None,
        emptied: datetime | None = None,
        avg: int | None = None,
        peak: int | None = None,
        segment_seconds: int | None = None,
        label: str = "Example News",
        tags: dict[str, Any] | None = None,
    ) -> None:
        collection = tuple({"id": m, "role": "programme"} for m in members)
        created = NOW - timedelta(days=30)
        self.flows.append(
            TamsFlow(
                id=fid,
                source_id=source_id,
                format=fmt,
                label=label,
                codec=codec,
                container=container,
                essence_parameters=params or {},
                created=created,
                segments_updated=updated if media else emptied,
                collected_by=collected_by,
                flow_collection=collection,
                tags=tags or {},
            )
        )
        self.definitions.append(
            TamsFlowDefinition(
                id=fid,
                source_id=source_id,
                format=fmt,
                label=label,
                description="HLS Import (example.m3u8)" if fmt == MULTI else None,
                codec=codec,
                container=container,
                essence_parameters=params or {},
                tags=tags or {},
                avg_bit_rate=avg,
                max_bit_rate=peak,
                segment_duration={"numerator": segment_seconds, "denominator": 1}
                if segment_seconds
                else None,
                flow_collection=collection,
                collected_by=collected_by,
                segments_updated=updated if media else emptied,
                created=created,
                metadata_updated=created,
                timerange=_range(*media) if media else None,
            )
        )

    def client(self) -> FakeTamsClient:
        return FakeTamsClient(
            sources=self.sources, flows=self.flows, flow_definitions=self.definitions
        )


# The reference store's shape (ids keep the reference prefixes; neutral otherwise).
W = "aedfa17e-0000-4000-8000-000000000001"
LIVE_ROOT = "087bd52b-0000-4000-8000-000000000002"
STOPPED_ROOT = "1dad986b-0000-4000-8000-000000000003"
LIVE_AUDIO = "f5e4ac2e-0000-4000-8000-000000000004"
LIVE_VIDEO = "86430d89-0000-4000-8000-000000000005"
STOPPED_AUDIO = "1c991a81-0000-4000-8000-000000000006"
STOPPED_VIDEO = "0d141ae1-0000-4000-8000-000000000007"
SRC_LIVE_AUDIO = "eb06a0db-0000-4000-8000-000000000008"
SRC_LIVE_VIDEO = "482b43f7-0000-4000-8000-000000000009"
SRC_STOPPED_AUDIO = "d9bc1218-0000-4000-8000-00000000000a"
SRC_STOPPED_VIDEO = "4204606e-0000-4000-8000-00000000000b"


def user_muxed() -> tuple[FakeTamsClient, str]:
    store = _Store()
    store.source(
        W, collection=(SRC_STOPPED_AUDIO, SRC_STOPPED_VIDEO, SRC_LIVE_AUDIO, SRC_LIVE_VIDEO)
    )
    for sid, fmt in (
        (SRC_STOPPED_AUDIO, AUDIO),
        (SRC_STOPPED_VIDEO, VIDEO),
        (SRC_LIVE_AUDIO, AUDIO),
        (SRC_LIVE_VIDEO, VIDEO),
    ):
        store.source(sid, fmt)
    for root, audio, video, src_a, src_v, media, updated in (
        (
            LIVE_ROOT,
            LIVE_AUDIO,
            LIVE_VIDEO,
            SRC_LIVE_AUDIO,
            SRC_LIVE_VIDEO,
            (_T0, _T0 + 2_769_000),
            NOW - timedelta(seconds=10),
        ),
        (
            STOPPED_ROOT,
            STOPPED_AUDIO,
            STOPPED_VIDEO,
            SRC_STOPPED_AUDIO,
            SRC_STOPPED_VIDEO,
            (_T0 - 700_000, _T0 - 50_851),
            NOW - timedelta(days=31),
        ),
    ):
        store.flow(
            root,
            W,
            MULTI,
            container="video/mp2t",
            members=(audio, video),
            media=media,
            updated=updated,
            avg=5_711_200,
            peak=5_929_880,
            segment_seconds=7,
            tags={"flow_status": "ingesting"},
        )
        store.flow(
            audio,
            src_a,
            AUDIO,
            codec="audio/aac",
            params=AUDIO_PARAMS,
            collected_by=(root,),
            tags={"editorial_purpose": "primary"},
        )
        store.flow(
            video,
            src_v,
            VIDEO,
            codec="video/h264",
            params=VIDEO_PARAMS,
            collected_by=(root,),
            tags={"editorial_purpose": "programme"},
        )
    return store.client(), W


SPLIT_W = "5a000000-0000-4000-8000-000000000001"
SPLIT_C = "5a000000-0000-4000-8000-0000000000c0"
SPLIT_V = "5a000000-0000-4000-8000-0000000000f1"
SPLIT_EN = "5a000000-0000-4000-8000-0000000000a1"
SPLIT_FR = "5a000000-0000-4000-8000-0000000000a2"
_SPLIT_SV = "5a000000-0000-4000-8000-000000000011"
_SPLIT_SEN = "5a000000-0000-4000-8000-000000000012"
_SPLIT_SFR = "5a000000-0000-4000-8000-000000000013"


def split_two_languages() -> tuple[FakeTamsClient, str]:
    store = _Store()
    store.source(SPLIT_W, collection=(_SPLIT_SV, _SPLIT_SEN, _SPLIT_SFR))
    store.source(_SPLIT_SV, VIDEO)
    store.source(_SPLIT_SEN, AUDIO)
    store.source(_SPLIT_SFR, AUDIO)
    live = (_T0, _T0 + 3600)
    updated = NOW - timedelta(seconds=5)
    store.flow(SPLIT_C, SPLIT_W, MULTI, members=(SPLIT_V, SPLIT_EN, SPLIT_FR))
    store.flow(
        SPLIT_V,
        _SPLIT_SV,
        VIDEO,
        codec="video/h264",
        container="video/mp2t",
        params={**VIDEO_PARAMS, "frame_rate": {"numerator": 25, "denominator": 1}},
        collected_by=(SPLIT_C,),
        media=live,
        updated=updated,
        avg=6000,
        segment_seconds=6,
    )
    store.flow(
        SPLIT_EN,
        _SPLIT_SEN,
        AUDIO,
        codec="audio/aac",
        container="video/mp2t",
        params=AUDIO_PARAMS,
        collected_by=(SPLIT_C,),
        media=live,
        updated=updated,
        avg=128,
        tags={"language": "en"},
    )
    store.flow(
        SPLIT_FR,
        _SPLIT_SFR,
        AUDIO,
        codec="audio/aac",
        container="video/mp2t",
        params=AUDIO_PARAMS,
        collected_by=(SPLIT_C,),
        media=live,
        updated=updated,
        avg=128,
        tags={"language": "fr"},
        label="Dialogue",
    )
    return store.client(), SPLIT_W


LADDER_W = "1a000000-0000-4000-8000-000000000001"
LADDER_R = "1a000000-0000-4000-8000-0000000000e0"
LADDER_V1080 = "1a000000-0000-4000-8000-0000000010f0"
LADDER_V720 = "1a000000-0000-4000-8000-0000000007f0"
LADDER_A = "1a000000-0000-4000-8000-0000000000a0"


_LADDER_SRC = "1a000000-0000-4000-8000-000000000002"


def muxed_ladder() -> tuple[FakeTamsClient, str]:
    store = _Store()
    store.source(LADDER_W, collection=(_LADDER_SRC,))
    store.source(_LADDER_SRC)
    store.flow(
        LADDER_R,
        LADDER_W,
        MULTI,
        container="video/mp2t",
        members=(LADDER_V1080, LADDER_V720, LADDER_A),
        media=(_T0, _T0 + 600),
        updated=NOW - timedelta(seconds=3),
        avg=8000,
        segment_seconds=6,
    )
    store.flow(
        LADDER_V1080,
        _LADDER_SRC,
        VIDEO,
        codec="video/h264",
        params=VIDEO_PARAMS,
        collected_by=(LADDER_R,),
    )
    store.flow(
        LADDER_V720,
        _LADDER_SRC,
        VIDEO,
        codec="video/h264",
        params={**VIDEO_PARAMS, "frame_width": 1280, "frame_height": 720},
        collected_by=(LADDER_R,),
    )
    store.flow(
        LADDER_A,
        _LADDER_SRC,
        AUDIO,
        codec="audio/aac",
        params=AUDIO_PARAMS,
        collected_by=(LADDER_R,),
    )
    return store.client(), LADDER_W


SLADDER_W = "2b000000-0000-4000-8000-000000000001"
SLADDER_C = "2b000000-0000-4000-8000-0000000000c0"
SLADDER_V1080 = "2b000000-0000-4000-8000-0000000010f0"
SLADDER_V720 = "2b000000-0000-4000-8000-0000000007f0"
SLADDER_A = "2b000000-0000-4000-8000-0000000000a0"
_SLADDER_SRC = "2b000000-0000-4000-8000-000000000002"


def split_ladder() -> tuple[FakeTamsClient, str]:
    store = _Store()
    store.source(SLADDER_W, collection=(_SLADDER_SRC,))
    store.source(_SLADDER_SRC)
    live = (_T0, _T0 + 600)
    updated = NOW - timedelta(seconds=3)
    store.flow(SLADDER_C, SLADDER_W, MULTI, members=(SLADDER_V1080, SLADDER_V720, SLADDER_A))
    store.flow(
        SLADDER_V1080,
        _SLADDER_SRC,
        VIDEO,
        codec="video/h264",
        container="video/mp2t",
        params=VIDEO_PARAMS,
        collected_by=(SLADDER_C,),
        media=live,
        updated=updated,
        avg=6000,
        segment_seconds=6,
    )
    store.flow(
        SLADDER_V720,
        _SLADDER_SRC,
        VIDEO,
        codec="video/h264",
        container="video/mp2t",
        params={**VIDEO_PARAMS, "frame_width": 1280, "frame_height": 720},
        collected_by=(SLADDER_C,),
        media=live,
        updated=updated,
        avg=3000,
        segment_seconds=6,
    )
    store.flow(
        SLADDER_A,
        _SLADDER_SRC,
        AUDIO,
        codec="audio/aac",
        container="video/mp2t",
        params=AUDIO_PARAMS,
        collected_by=(SLADDER_C,),
        media=live,
        updated=updated,
        avg=128,
    )
    return store.client(), SLADDER_W


ORPHAN_W = "3c000000-0000-4000-8000-000000000001"
ORPHAN_SRC = "3c000000-0000-4000-8000-000000000002"
ORPHAN_FLOW = "3c000000-0000-4000-8000-0000000000f0"


def orphan() -> tuple[FakeTamsClient, str]:
    store = _Store()
    store.source(ORPHAN_W, collection=(ORPHAN_SRC,))
    store.source(ORPHAN_SRC, VIDEO)
    store.flow(
        ORPHAN_FLOW,
        ORPHAN_SRC,
        VIDEO,
        codec="video/h264",
        container="video/mp2t",
        params=VIDEO_PARAMS,
        media=(_T0, _T0 + 60),
        updated=NOW - timedelta(days=2),
        avg=4000,
        segment_seconds=6,
    )
    return store.client(), ORPHAN_W


IDLE_W = "1d000000-0000-4000-8000-000000000001"
IDLE_ROOT = "1d000000-0000-4000-8000-0000000000e0"
IDLE_STOPPED_ROOT = "1d000000-0000-4000-8000-0000000000e1"
IDLE_STOPPED_VIDEO = "1d000000-0000-4000-8000-0000000000f1"
_IDLE_SRC_VIDEO = "1d000000-0000-4000-8000-000000000011"


def ingesting_without_media(
    *, beside_stopped: bool = False, emptied: bool = False
) -> tuple[FakeTamsClient, str]:
    store = _Store()
    store.source(IDLE_W, collection=(_IDLE_SRC_VIDEO,) if beside_stopped else ())
    store.flow(
        IDLE_ROOT,
        IDLE_W,
        MULTI,
        container="video/mp2t",
        emptied=NOW - timedelta(days=3) if emptied else None,
        avg=5_711_200,
        segment_seconds=7,
        tags={"flow_status": "ingesting"},
    )
    if beside_stopped:
        store.flow(
            IDLE_STOPPED_ROOT,
            IDLE_W,
            MULTI,
            container="video/mp2t",
            members=(IDLE_STOPPED_VIDEO,),
            media=(_T0 - 700_000, _T0 - 50_851),
            updated=NOW - timedelta(days=31),
            avg=5_711_200,
            segment_seconds=7,
            tags={"flow_status": "ingesting"},
        )
        store.source(_IDLE_SRC_VIDEO, VIDEO)
        store.flow(
            IDLE_STOPPED_VIDEO,
            _IDLE_SRC_VIDEO,
            VIDEO,
            codec="video/h264",
            params=VIDEO_PARAMS,
            collected_by=(IDLE_STOPPED_ROOT,),
        )
    return store.client(), IDLE_W


ALL_SHAPES = {
    "user_muxed": user_muxed,
    "split_two_languages": split_two_languages,
    "muxed_ladder": muxed_ladder,
    "split_ladder": split_ladder,
    "orphan": orphan,
    "ingesting_without_media": ingesting_without_media,
}
