"""The renditions snapshot read and mapping (live-source)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from shared_utilities.http_exceptions import HttpServerError
from shared_utilities.tams import rendition_fixtures as fx
from shared_utilities.tams.renditions import (
    MAX_FIRST_SNAPSHOT_ROWS,
    SnapshotError,
    SnapshotLimits,
    bits_per_second,
    read_snapshot,
)


def _by_id(snapshot):
    return {r["external_id"]: r for r in snapshot.renditions}


def test_the_reference_store_maps_to_two_renditions_in_twelve_requests():
    client, w = fx.user_muxed()
    snap = read_snapshot(client, w, now=fx.NOW)

    assert snap.requests == 12 == len(client.calls)
    renditions = _by_id(snap)
    assert set(renditions) == {fx.LIVE_ROOT, fx.STOPPED_ROOT}
    live, stopped = renditions[fx.LIVE_ROOT], renditions[fx.STOPPED_ROOT]
    assert live["purposes"] == ["source/original", "proxy/viewing"]
    assert stopped["purposes"] == ["source/original"]
    assert (live["state"], stopped["state"]) == ("growing", "stopped")
    assert snap.playing_external_id == fx.LIVE_ROOT
    # A muxed collector with media alone carries the head.
    assert snap.playing_flow_ids == (fx.LIVE_ROOT,)

    technical = live["technical"]
    assert technical["format"] == "mpegts" and technical["container"] == "video/mp2t"
    assert technical["general"] == {
        "avg_bit_rate": 5711200,
        "max_bit_rate": 5929880,
        "segment_duration_seconds": 7.0,
        "video_track_count": 1,
        "audio_track_count": 1,
        "text_track_count": 0,
    }
    video, (audio,) = technical["video"], technical["audio"]
    assert video["track_id"] == fx.LIVE_VIDEO and video["stream_order"] == 1
    assert video["frame_rate_rational"] == {"numerator": 2997, "denominator": 100}
    assert video["frame_rate"] == 29.97 and video["height"] == 1080
    assert video["codec"] == "video/h264"
    assert audio["track_id"] == fx.LIVE_AUDIO and audio["stream_order"] == 0
    assert audio["sampling_rate"] == 48000 and audio["channels"] == 2
    # The store declares two channels and no positions: no channels_detail.
    assert "channels_detail" not in audio
    # Each entry names the one component, the root flow.
    assert [c["external_id"] for c in live["components"]] == [fx.LIVE_ROOT]
    assert video["component_external_id"] == audio["component_external_id"] == fx.LIVE_ROOT
    assert video["provider_facts"]["data"]["scope"] == "member"
    assert video["provider_facts"]["data"]["collected_by_flow_id"] == fx.LIVE_ROOT

    assert live["provider_facts"]["data"]["collection_member_ids"] == [fx.LIVE_AUDIO, fx.LIVE_VIDEO]
    assert live["provider_facts"]["data"]["store_status"] == "ingesting"
    # The root component carries only its ids; the full facts are on the rendition.
    assert set(live["components"][0]["provider_facts"]["data"]) == {"flow_id", "source_id"}
    assert stopped["technical"]["general"]["duration_seconds"] == 649149.0
    assert "duration_seconds" not in technical["general"]
    assert snap.row_count == 6
    assert set(snap.scope_source_ids) >= {w, fx.SRC_LIVE_AUDIO, fx.SRC_LIVE_VIDEO}


def test_a_split_collector_is_one_rendition_with_a_component_per_media_flow():
    client, w = fx.split_two_languages()
    snap = read_snapshot(client, w, now=fx.NOW)
    (rendition,) = snap.renditions
    assert rendition["external_id"] == fx.SPLIT_C
    assert [c["external_id"] for c in rendition["components"]] == [
        fx.SPLIT_V,
        fx.SPLIT_EN,
        fx.SPLIT_FR,
    ]
    assert [c["kind"] for c in rendition["components"]] == ["video", "audio", "audio"]
    technical = rendition["technical"]
    assert technical["video"]["component_external_id"] == fx.SPLIT_V
    assert [a["language"] for a in technical["audio"]] == ["en", "fr"]
    assert [a["component_external_id"] for a in technical["audio"]] == [fx.SPLIT_EN, fx.SPLIT_FR]
    assert technical["video"]["bit_rate"] == 6_000_000  # declared kbit/s -> bit/s
    assert technical["general"]["segment_duration_seconds"] == 6.0
    # A declared label is the only thing that sets content.
    assert "channels_detail" not in technical["audio"][0]
    assert {d["content"] for d in technical["audio"][1]["channels_detail"]} == {"dialogue"}
    # The poller reads the video and the first audio flow; the collector has no segments.
    assert snap.playing_flow_ids == (fx.SPLIT_V, fx.SPLIT_EN)


def test_a_muxed_ladder_gives_one_rendition_per_video_flow_playing_its_root():
    client, w = fx.muxed_ladder()
    snap = read_snapshot(client, w, now=fx.NOW)
    renditions = _by_id(snap)
    assert set(renditions) == {fx.LADDER_V1080, fx.LADDER_V720}
    for rung in renditions.values():
        assert rung["playback_ref"] == fx.LADDER_R
        assert [c["external_id"] for c in rung["components"]] == [fx.LADDER_R]
        assert rung["technical"]["audio"][0]["track_id"] == fx.LADDER_A
        assert rung["provider_facts"]["data"]["ladder_video_flow_id"] == rung["external_id"]
    assert renditions[fx.LADDER_V1080]["label"] == "Example News 1080p"
    # The preferred height wins inside the ladder.
    assert snap.playing_external_id == fx.LADDER_V1080
    assert renditions[fx.LADDER_V720]["purposes"] == ["source/original"]


def test_a_split_ladder_rung_lists_its_video_and_the_shared_audio_and_offers_a_web_proxy():
    client, w = fx.split_ladder()
    snap = read_snapshot(client, w, now=fx.NOW)
    renditions = _by_id(snap)
    assert [c["external_id"] for c in renditions[fx.SLADDER_V720]["components"]] == [
        fx.SLADDER_V720,
        fx.SLADDER_A,
    ]
    assert snap.playing_external_id == fx.SLADDER_V1080
    assert renditions[fx.SLADDER_V1080]["purposes"] == ["source/original", "proxy/viewing"]
    # The growing non-playing rung with a lower bit rate is the web proxy.
    assert renditions[fx.SLADDER_V720]["purposes"] == ["source/original", "proxy/web"]
    assert snap.playing_flow_ids == (fx.SLADDER_V1080, fx.SLADDER_A)


def test_an_orphan_member_flow_is_its_own_rendition_and_a_stopped_source_plays_nothing():
    client, w = fx.orphan()
    snap = read_snapshot(client, w, now=fx.NOW)
    (rendition,) = snap.renditions
    assert rendition["external_id"] == fx.ORPHAN_FLOW
    assert rendition["state"] == "stopped" and rendition["purposes"] == ["source/original"]
    assert snap.playing_external_id is None and snap.playing_flow_ids == ()


def test_a_growing_root_beats_a_stopped_one_whatever_its_id():
    client, w = fx.user_muxed()
    client.touch_flow(fx.LIVE_ROOT, fx.NOW - timedelta(days=40))
    client.touch_flow(fx.STOPPED_ROOT, fx.NOW - timedelta(seconds=1))
    snap = read_snapshot(client, w, now=fx.NOW)
    assert snap.playing_external_id == fx.STOPPED_ROOT


@pytest.mark.parametrize("emptied", (False, True), ids=("before-first-segment", "retention"))
def test_an_ingesting_root_without_media_is_descriptive_and_plays_nothing(emptied):
    client, w = fx.ingesting_without_media(emptied=emptied)
    snap = read_snapshot(client, w, now=fx.NOW)
    (rendition,) = snap.renditions
    assert rendition["external_id"] == fx.IDLE_ROOT
    assert rendition["state"] == "descriptive" and rendition["purposes"] == []
    assert "timerange" not in rendition
    assert snap.playing_external_id is None and snap.playing_flow_ids == ()


@pytest.mark.parametrize("emptied", (False, True), ids=("before-first-segment", "retention"))
def test_an_ingesting_root_without_media_never_outranks_a_stopped_root_with_media(emptied):
    client, w = fx.ingesting_without_media(beside_stopped=True, emptied=emptied)
    snap = read_snapshot(client, w, now=fx.NOW)
    renditions = _by_id(snap)
    assert renditions[fx.IDLE_ROOT]["purposes"] == []
    assert snap.playing_external_id == fx.IDLE_STOPPED_ROOT
    assert renditions[fx.IDLE_STOPPED_ROOT]["purposes"] == ["source/original", "proxy/viewing"]
    assert snap.playing_flow_ids == (fx.IDLE_STOPPED_ROOT,)


def test_a_failed_read_sends_nothing():
    client, w = fx.user_muxed()
    original = client.list_flow_definitions
    calls = {"n": 0}

    def failing(**kwargs):
        calls["n"] += 1
        if calls["n"] == 3:
            raise HttpServerError("store down", upstream_status_code=503, service_name="tams-api")
        return original(**kwargs)

    client.list_flow_definitions = failing  # type: ignore[method-assign]
    with pytest.raises(SnapshotError) as exc:
        read_snapshot(client, w, now=fx.NOW)
    assert exc.value.kind == SnapshotError.INCOMPLETE


def test_a_missing_source_is_not_found():
    client, _ = fx.user_muxed()
    with pytest.raises(SnapshotError) as exc:
        read_snapshot(client, "99999999-9999-4999-8999-999999999999", now=fx.NOW)
    assert exc.value.kind == SnapshotError.NOT_FOUND


@pytest.mark.parametrize(
    "limits",
    (
        SnapshotLimits(max_flows=3),
        SnapshotLimits(max_sources=2),
        SnapshotLimits(max_members=1),
        SnapshotLimits(max_rows=5),
    ),
)
def test_a_limit_hit_sends_nothing(limits):
    client, w = fx.user_muxed()
    with pytest.raises(SnapshotError) as exc:
        read_snapshot(client, w, now=fx.NOW, limits=limits)
    assert exc.value.kind == SnapshotError.LIMIT


def test_the_first_write_has_three_fewer_rows():
    assert MAX_FIRST_SNAPSHOT_ROWS == 93
    client, w = fx.user_muxed()
    assert read_snapshot(client, w, now=fx.NOW, first_write=True).row_count == 6


def test_the_body_is_the_route_s_wire_shape():
    client, w = fx.user_muxed()
    body = read_snapshot(client, w, now=fx.NOW).body(provider="tams", source_ref=w)
    assert body["complete"] is True and body["provider"] == "tams"
    assert body["observed_at"] == "2026-11-10T18:00:00Z"
    assert body["playing_external_id"] == fx.LIVE_ROOT


@pytest.mark.parametrize(
    ("declared", "expected"), ((5000, 5_000_000), (5_711_200, 5_711_200), (None, None))
)
def test_bit_rates_are_bit_per_second(declared, expected):
    assert bits_per_second(declared) == expected


def test_the_fake_answers_a_timerange_only_when_asked_and_lists_whole_documents():
    client, w = fx.user_muxed()
    assert client.get_flow(fx.LIVE_ROOT).timerange is None
    assert client.get_flow(fx.LIVE_ROOT, include_timerange=True).timerange is not None
    listed = client.list_flow_definitions(source_id=w)
    assert {f.id for f in listed} == {fx.LIVE_ROOT, fx.STOPPED_ROOT}
    assert all(f.timerange is None and f.avg_bit_rate == 5711200 for f in listed)


def test_a_lone_muxed_root_without_members_plays_itself():
    """A multi Flow with segments and no member Flows declares no essence.

    Seen on a test deployment with the synthetic store: no video or audio entry named a carrier,
    so the snapshot had a playing rendition but no playing flow, and registration
    answered WAITING_FOR_TAMS_MEDIA for a source that had media.
    """
    store = fx._Store()
    w, root = "10000000-0000-4000-8000-000000000001", "10000000-0000-4000-8000-000000000002"
    store.source(w)
    store.flow(
        root,
        w,
        fx.MULTI,
        container="video/mp2t",
        params={"frame_width": 1280, "frame_height": 720},
        media=(fx._T0, fx._T0 + 600),
        updated=fx.NOW - timedelta(seconds=5),
        segment_seconds=6,
    )
    snap = read_snapshot(store.client(), w, now=fx.NOW)
    assert snap.playing_external_id == root
    assert snap.playing_flow_ids == (root,)
