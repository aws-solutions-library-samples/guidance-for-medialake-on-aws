"""A derived asset's own store Source, by reference (live-source)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from shared_utilities.tams.derived_source import (
    CLOSED,
    POSTS_PER_RUN,
    SEGMENTS_PER_POST,
    TAG_DERIVED_END,
    TAG_DERIVED_START,
    TAG_ROLE,
    DerivedRangeSpec,
    DerivedSourceContext,
    DerivedSourceDeferredError,
    append,
    close,
    create,
    created_by_this_deployment,
    derived_flow_id,
    derived_source_id,
    plan_flows,
)
from shared_utilities.tams.fake import FakeTamsClient
from shared_utilities.tams.models import (
    TamsFlow,
    TamsSegment,
    TamsSource,
    TamsTimeRange,
    TamsTimestamp,
)

W = "aaaa0000-0000-4000-8000-000000000001"
SRC_A = "aaaa0000-0000-4000-8000-000000000002"
SRC_V = "aaaa0000-0000-4000-8000-000000000003"
ROOT = "bbbb0000-0000-4000-8000-000000000001"
AUDIO = "bbbb0000-0000-4000-8000-000000000002"
VIDEO = "bbbb0000-0000-4000-8000-000000000003"
OTHER_VIDEO = "bbbb0000-0000-4000-8000-000000000004"
CTX = DerivedSourceContext(deployment="ml-dev", tenant_id="default", connector_id="conn-1")
NS = 1_000_000_000
T0 = 1_000_000


def _origin(segment_count: int = 10) -> FakeTamsClient:
    segments = [
        TamsSegment(
            flow_id=ROOT,
            object_id=f"obj-{i}",
            timerange=TamsTimeRange(
                start=TamsTimestamp((T0 + 6 * i) * NS), end=TamsTimestamp((T0 + 6 * (i + 1)) * NS)
            ),
            media_url=f"https://objects.example.test/obj-{i}",
        )
        for i in range(segment_count)
    ]
    now = datetime(2026, 11, 10, tzinfo=UTC)
    return FakeTamsClient(
        sources=[
            TamsSource(id=W, format="urn:x-nmos:format:multi"),
            TamsSource(id=SRC_A, format="urn:x-nmos:format:audio"),
            TamsSource(id=SRC_V, format="urn:x-nmos:format:video"),
        ],
        flows=[
            TamsFlow(
                id=ROOT,
                source_id=W,
                format="urn:x-nmos:format:multi",
                container="video/mp2t",
                segments_updated=now,
                flow_collection=(
                    {"id": AUDIO, "role": "programme"},
                    {"id": VIDEO, "role": "programme"},
                    {"id": OTHER_VIDEO, "role": "programme"},
                ),
            ),
            TamsFlow(
                id=AUDIO,
                source_id=SRC_A,
                format="urn:x-nmos:format:audio",
                codec="audio/aac",
                essence_parameters={"sample_rate": 48000, "channels": 2},
                collected_by=(ROOT,),
            ),
            TamsFlow(
                id=VIDEO,
                source_id=SRC_V,
                format="urn:x-nmos:format:video",
                codec="video/h264",
                essence_parameters={"frame_width": 1920, "frame_height": 1080},
                collected_by=(ROOT,),
            ),
            TamsFlow(
                id=OTHER_VIDEO,
                source_id=SRC_V,
                format="urn:x-nmos:format:video",
                codec="video/h264",
                essence_parameters={"frame_width": 1280, "frame_height": 720},
                collected_by=(ROOT,),
            ),
        ],
        segments=segments,
    )


SPEC = DerivedRangeSpec(
    asset_id="01a1_derived",
    start=T0 * NS,
    end=(T0 + 60) * NS,
    source_ref=W,
    origin_label="Example News",
)


def _created(client):
    plan = plan_flows(
        client, root_flow_id=ROOT, rendition_flow_ids={ROOT, AUDIO, VIDEO}, media_flow_ids={ROOT}
    )
    return create(client, plan, spec=SPEC, ctx=CTX)


def test_ids_are_the_2_3_0_uuidv5s():
    import uuid

    namespace = uuid.UUID("6b3a1c52-0f4e-4d7a-9c21-5e8f2a7d9b40")
    assert derived_source_id(CTX, "a1") == str(uuid.uuid5(namespace, "ml-dev|default|a1"))
    assert derived_flow_id(CTX, "a1", ROOT) == str(
        uuid.uuid5(namespace, f"ml-dev|default|a1|flow|{ROOT}")
    )


def test_the_plan_mirrors_only_the_rendition_s_flows_members_first():
    client = _origin()
    plan = plan_flows(
        client, root_flow_id=ROOT, rendition_flow_ids={ROOT, AUDIO, VIDEO}, media_flow_ids={ROOT}
    )
    assert [p.document["id"] for p in plan] == [AUDIO, VIDEO, ROOT]
    assert [p.top for p in plan] == [False, False, True]
    assert [p.media for p in plan] == [False, False, True]


def test_an_unreadable_origin_defers():
    with pytest.raises(DerivedSourceDeferredError):
        plan_flows(
            _origin(),
            root_flow_id="cccc0000-0000-4000-8000-000000000009",
            rendition_flow_ids=set(),
            media_flow_ids=set(),
        )


def test_create_writes_tagged_flows_under_the_derived_source():
    client = _origin()
    flows = _created(client)
    top = flows[-1]
    assert top.collector and top.source_id == derived_source_id(CTX, SPEC.asset_id)
    document = client.get_flow_document(top.flow_id)
    assert document is not None
    assert [m["id"] for m in document["flow_collection"]] == [f.flow_id for f in flows[:-1]]
    tags = document["tags"]
    assert tags[TAG_ROLE] == "derived"
    assert tags[TAG_DERIVED_START] == str(TamsTimestamp(SPEC.start))
    assert tags[TAG_DERIVED_END] == str(TamsTimestamp(SPEC.end))
    assert not any("cut" in key for key in tags)
    assert document["container"] == "video/mp2t"
    assert created_by_this_deployment(client.get_source(top.source_id), "ml-dev")
    assert not created_by_this_deployment(client.get_source(top.source_id), "other")
    # A repeated create converges on the same Flows.
    assert [f.flow_id for f in _created(client)] == [f.flow_id for f in flows]


def test_append_is_bounded_per_run_and_resumes_from_the_latest_segment():
    client = _origin(segment_count=200)
    flows = _created(client)
    long_spec = DerivedRangeSpec(
        asset_id=SPEC.asset_id, start=T0 * NS, end=(T0 + 6 * 200) * NS, source_ref=W
    )
    first = append(client, flows, spec=long_spec, head=long_spec.end, source_complete=False)
    assert first.segments == POSTS_PER_RUN * SEGMENTS_PER_POST and not first.covered
    second = append(client, first.flows, spec=long_spec, head=long_spec.end, source_complete=False)
    assert second.segments == 100 and second.covered
    # Nothing is posted twice: a third run finds the Flow covered.
    third = append(client, second.flows, spec=long_spec, head=long_spec.end, source_complete=False)
    assert third.segments == 0 and third.covered and third.posts == 0


def test_append_stops_at_the_head_while_the_range_is_open():
    client = _origin()
    flows = _created(client)
    result = append(client, flows, spec=SPEC, head=(T0 + 30) * NS, source_complete=False)
    assert result.segments == 5 and not result.covered


def test_a_complete_source_with_nothing_more_in_range_is_covered_with_a_gap():
    client = _origin(segment_count=5)
    flows = _created(client)
    result = append(client, flows, spec=SPEC, head=(T0 + 30) * NS, source_complete=True)
    assert result.covered and result.gap_ns == 30 * NS


def test_close_marks_every_flow_and_source_closed():
    client = _origin()
    flows = _created(client)
    close(client, flows)
    for flow in flows:
        assert client.get_flow_document(flow.flow_id)["tags"]["flow_status"] == CLOSED
    assert client.get_source(flows[-1].source_id).tags["flow_status"] == CLOSED
