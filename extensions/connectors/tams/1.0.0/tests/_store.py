"""Test doubles: an in-memory store shaped like the AWS TAMS reference implementation,
the connectors table (moto), and a recording platform.

The store's facts follow a real deployment: a live Source's Flows keep advancing
``segments_updated`` and growing timeranges; a finished Source's ``segments_updated`` is
old. A muxed Source has one media-bearing multi Flow whose collection lists descriptive
(media-less) video and audio Flows; a split Source has a media-less collector whose
video and audio Flows sit under their own per-essence Sources.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from platform_api import PlatformError
from shared_utilities.tams import (
    FakeTamsClient,
    TamsFlow,
    TamsFlowDefinition,
    TamsHttpClientConfig,
    TamsSegment,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
)

NANOS = 1_000_000_000
T0 = 1_761_200_000  # seconds on the store's timeline
NOW = datetime(2026, 10, 23, 12, 0, 0, tzinfo=UTC)
PK = "TENANT#t-1#CONNECTOR#c-1"
ENDPOINT = "https://tams.example.test/8.1"

SOURCE = "11111111-1111-4111-8111-111111111111"
SOURCE_VIDEO = "22222222-2222-4222-8222-222222222222"
SOURCE_AUDIO = "33333333-3333-4333-8333-333333333333"
MUX = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
COLLECTOR = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaab"
VIDEO = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
AUDIO = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"

VIDEO_ESSENCE = {
    "frame_width": 1920,
    "frame_height": 1080,
    "frame_rate": {"numerator": 25, "denominator": 1},
    "avc_parameters": {"profile": 100, "flags": 0, "level": 40},
}
AUDIO_ESSENCE = {"sample_rate": 48000, "channels": 2, "codec_parameters": {"mp4_oti": 2}}


def presigned(object_id: str) -> str:
    return (
        f"https://store-bucket.s3.example.test/media/{object_id}"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Date=20261023T115500Z"
        "&X-Amz-Expires=3600&X-Amz-Signature=deadbeef"
    )


def segment(flow_id: str, index: int, *, seconds: int = 6, offset: str = "0:0") -> TamsSegment:
    start = (T0 + index * seconds) * NANOS
    object_id = f"{flow_id[:8]}-{index:05d}"
    return TamsSegment(
        flow_id=flow_id,
        object_id=object_id,
        timerange=TamsTimeRange(
            start=TamsTimestamp(start), end=TamsTimestamp(start + seconds * NANOS)
        ),
        media_url=presigned(object_id),
        ts_offset=TamsTimestamp.parse(offset),
    )


def ns(index: int, seconds: int = 6) -> int:
    return (T0 + index * seconds) * NANOS


def muxed_store(*, count: int = 10, updated: datetime | None = None) -> FakeTamsClient:
    """A muxed Source with ``count`` six-second segments; ``updated`` is ``segments_updated``."""
    updated = updated or NOW - timedelta(seconds=5)
    sources = (
        TamsSource(id=SOURCE, format="urn:x-nmos:format:multi", label="Example News"),
        TamsSource(
            id=SOURCE_VIDEO, format="urn:x-nmos:format:video", label="v", collected_by=(SOURCE,)
        ),
        TamsSource(
            id=SOURCE_AUDIO, format="urn:x-nmos:format:audio", label="a", collected_by=(SOURCE,)
        ),
    )
    mux = TamsFlow(
        id=MUX,
        source_id=SOURCE,
        format="urn:x-nmos:format:multi",
        container="video/mp2t",
        segments_updated=updated,
        flow_collection=({"id": VIDEO, "role": "video"}, {"id": AUDIO, "role": "audio"}),
    )
    descriptive = (
        TamsFlow(
            id=VIDEO,
            source_id=SOURCE_VIDEO,
            format="urn:x-nmos:format:video",
            codec="video/h264",
            essence_parameters=VIDEO_ESSENCE,
            collected_by=(MUX,),
        ),
        TamsFlow(
            id=AUDIO,
            source_id=SOURCE_AUDIO,
            format="urn:x-nmos:format:audio",
            codec="audio/aac",
            essence_parameters=AUDIO_ESSENCE,
            collected_by=(MUX,),
        ),
    )
    store = FakeTamsClient(
        sources=sources,
        flows=(mux, *descriptive),
        segments=[segment(MUX, i) for i in range(count)],
    )
    store.put_flow_definition(
        TamsFlowDefinition(
            id=MUX,
            source_id=SOURCE,
            format="urn:x-nmos:format:multi",
            container="video/mp2t",
            max_bit_rate=6000,
            avg_bit_rate=5000,
            segment_duration={"numerator": 6, "denominator": 1},
            flow_collection=mux.flow_collection,
            segments_updated=updated,
        )
    )
    return store


def split_store(
    *, video: int = 10, audio: int = 10, updated: datetime | None = None
) -> FakeTamsClient:
    """A split Source: a media-less collector, a video and an audio Flow."""
    updated = updated or NOW - timedelta(seconds=5)
    sources = (
        TamsSource(id=SOURCE, format="urn:x-nmos:format:multi", label="Example Sport"),
        TamsSource(
            id=SOURCE_VIDEO, format="urn:x-nmos:format:video", label="v", collected_by=(SOURCE,)
        ),
        TamsSource(
            id=SOURCE_AUDIO, format="urn:x-nmos:format:audio", label="a", collected_by=(SOURCE,)
        ),
    )
    flows = (
        TamsFlow(id=COLLECTOR, source_id=SOURCE, format="urn:x-nmos:format:multi"),
        TamsFlow(
            id=VIDEO,
            source_id=SOURCE_VIDEO,
            format="urn:x-nmos:format:video",
            codec="video/h264",
            container="video/mp2t",
            essence_parameters=VIDEO_ESSENCE,
            segments_updated=updated,
            collected_by=(COLLECTOR,),
        ),
        TamsFlow(
            id=AUDIO,
            source_id=SOURCE_AUDIO,
            format="urn:x-nmos:format:audio",
            codec="audio/aac",
            container="audio/aac",
            essence_parameters=AUDIO_ESSENCE,
            segments_updated=updated - timedelta(seconds=2),
            collected_by=(COLLECTOR,),
        ),
    )
    store = FakeTamsClient(
        sources=sources,
        flows=flows,
        segments=[
            *(segment(VIDEO, i) for i in range(video)),
            *(segment(AUDIO, i) for i in range(audio)),
        ],
    )
    store.put_flow_definition(
        TamsFlowDefinition(
            id=VIDEO,
            source_id=SOURCE_VIDEO,
            format="urn:x-nmos:format:video",
            codec="video/h264",
            container="video/mp2t",
            essence_parameters=VIDEO_ESSENCE,
            max_bit_rate=5000,
            segment_duration={"numerator": 6, "denominator": 1},
            collected_by=(COLLECTOR,),
            segments_updated=updated,
        )
    )
    store.put_flow_definition(
        TamsFlowDefinition(
            id=AUDIO,
            source_id=SOURCE_AUDIO,
            format="urn:x-nmos:format:audio",
            codec="audio/aac",
            container="audio/aac",
            essence_parameters=AUDIO_ESSENCE,
            avg_bit_rate=128,
            segment_duration={"numerator": 6, "denominator": 1},
            collected_by=(COLLECTOR,),
            segments_updated=updated - timedelta(seconds=2),
        )
    )
    return store


def grow(store: FakeTamsClient, flow_id: str, index: int, *, at: datetime) -> None:
    """The store writes one more segment, and its Flow's ``segments_updated`` advances."""
    store.put_segment(segment(flow_id, index))
    store.touch_flow(flow_id, at)


def connectors_table() -> Any:
    """The connectors table (call inside ``mock_aws``)."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName="connectors",
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def watch(
    table: Any,
    ref: str = SOURCE,
    *,
    label: str | None = "Newsroom",
    status="watching",
    config: dict[str, Any] | None = None,
):
    item: dict[str, Any] = {
        "PK": PK,
        "SK": f"SOURCE#{ref}",
        "source_ref": ref,
        "label": label,
        "status": status,
        "added_at": "2026-10-23T11:00:00Z",
        "added_by": "user-1",
    }
    if config is not None:
        item["config"] = config
    table.put_item(Item=item)


#: The write integration of webhook mode, and the scopes its app client holds.
WRITE_INTEGRATION = "int-write"
WRITE_SCOPES = "tams-api/read tams-api/write tams-api/delete"


@dataclass
class RecordingPlatform:
    """The platform API as the worker sees it, recording every call."""

    connector_id: str = "c-1"
    tenant_id: str = "t-1"
    asset_id: str = "asset-1"
    registrations: list[dict[str, Any]] = field(default_factory=list)
    resolutions: int = 0
    register_error: PlatformError | None = None
    #: ``integration id -> scope`` and ``-> endpoint``; the read scope and ENDPOINT else.
    scopes: dict[str, str] = field(default_factory=lambda: {WRITE_INTEGRATION: WRITE_SCOPES})
    endpoints: dict[str, str] = field(default_factory=dict)

    def tams_config(self, integration_id: str) -> TamsHttpClientConfig:
        self.resolutions += 1
        return TamsHttpClientConfig(
            endpoint=self.endpoints.get(integration_id, ENDPOINT),
            token_url="https://auth.example.test/oauth2/token",
            client_id="client",
            client_secret="secret",
            scope=self.scopes.get(integration_id, "tams-api/read"),
        )

    def register_source_asset(self, **kwargs: Any) -> str:
        if self.register_error is not None:
            raise self.register_error
        self.registrations.append(kwargs)
        return self.asset_id


CONFIG = '{"integrationId": "int-1", "completeAfterSeconds": 3600}'
#: The same connector with "Create TAMS sources for derived assets" on (the worker only
#: stamps ``write_since``; the Default TAMS Pipeline writes).
WRITE_CONFIG = (
    '{"integrationId": "int-1", "completeAfterSeconds": 3600, '
    '"createDerivedAssetSources": true, "writeIntegrationId": "int-write"}'
)
DEPLOYMENT = "mlake-test"
