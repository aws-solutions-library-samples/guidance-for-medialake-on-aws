"""``observe``: watching a source registers its asset through the renditions snapshot and
publishes ``TamsSourceWatched`` (live-source)."""

from __future__ import annotations

import pytest
from handler import answer
from platform_api import PlatformError
from shared_utilities.tams import TamsSource
from shared_utilities.tams import rendition_fixtures as rf
from state import load_state

from tests._live import Publisher, muxed, split, watch
from tests._store import PK


@pytest.fixture
def publisher() -> Publisher:
    return Publisher()


def _worker(make_worker, clock, store, publisher, **kwargs):
    clock.now = rf.NOW
    return make_worker(store, publisher=publisher, **kwargs)


def test_a_muxed_source_registers_with_the_playing_root_and_its_scope(
    table, platform, make_worker, clock, publisher
):
    store, source = muxed()
    watch(table, source)
    worker = _worker(make_worker, clock, store, publisher)

    result = answer(worker, {"action": "observe", "sourceRef": source})

    assert result["ok"], result
    assert result["result"]["playingExternalId"] == rf.LIVE_ROOT
    assert result["result"]["playingFlowIds"] == [rf.LIVE_ROOT]
    (registration,) = platform.registrations
    # The locator's flowId is the playing rendition's external id: the root multi flow.
    assert registration["flow_id"] == rf.LIVE_ROOT
    assert registration["media_type"] == "video"
    assert registration["media_format"] == "mpegts"
    assert registration["title"] == "Example News"
    state = load_state(table, PK, source)
    assert state.asset_id == "asset-1"
    assert state.store == "tams.example.test"
    assert state.clock == "epoch_tai"
    assert state.playing_external_id == rf.LIVE_ROOT
    assert state.playing_flow_ids == (rf.LIVE_ROOT,)
    assert set(state.renditions_scope_source_ids) == {
        source,
        rf.SRC_LIVE_AUDIO,
        rf.SRC_LIVE_VIDEO,
        rf.SRC_STOPPED_AUDIO,
        rf.SRC_STOPPED_VIDEO,
    }
    assert rf.LIVE_ROOT in state.flow_ids and rf.LIVE_VIDEO in state.flow_ids
    assert state.renditions_requested_at == "2026-11-10T18:00:00Z"
    assert state.head is None  # the timeline is the pipeline's; nothing is written here
    (watched,) = publisher.events
    assert watched["detail_type"] == "TamsSourceWatched"
    assert watched["asset_id"] == "asset-1" and watched["source_ref"] == source
    assert watched["observed_by"] == "watch" and watched["tams_event_type"] is None
    assert watched["event_group_id"] == f"c-1:{source}"
    assert len(watched["deduplication_id"]) == 64


def test_a_split_source_registers_with_its_collector_not_its_video_flow(
    table, platform, make_worker, clock, publisher
):
    store, source = split()
    watch(table, source)
    worker = _worker(make_worker, clock, store, publisher)

    result = answer(worker, {"action": "observe", "sourceRef": source})

    assert result["ok"], result
    assert platform.registrations[0]["flow_id"] == rf.SPLIT_C
    state = load_state(table, PK, source)
    assert state.playing_external_id == rf.SPLIT_C
    # The poller reads the video flow and the first audio flow, never the collector.
    assert state.playing_flow_ids == (rf.SPLIT_V, rf.SPLIT_EN)


def test_a_rewatch_publishes_the_same_watch_key(table, make_worker, clock, publisher):
    store, source = muxed()
    watch(table, source)
    worker = _worker(make_worker, clock, store, publisher)
    answer(worker, {"action": "observe", "sourceRef": source})
    answer(worker, {"action": "observe", "sourceRef": source})

    first, second = publisher.events
    assert first["deduplication_id"] == second["deduplication_id"]


@pytest.mark.parametrize(
    ("shape", "code", "status"),
    [
        ("missing", "SOURCE_NOT_FOUND", 404),
        ("no_media", "WAITING_FOR_TAMS_MEDIA", 409),
        ("limit", "TAMS_TOPOLOGY_LIMIT_EXCEEDED", 409),
    ],
)
def test_a_source_that_cannot_be_read_registers_nothing(
    table, platform, make_worker, clock, publisher, monkeypatch, shape, code, status
):
    if shape == "no_media":
        store, source = rf.ingesting_without_media()
    else:
        store, source = muxed()
    if shape == "missing":
        source = "99999999-9999-4999-8999-999999999999"
    if shape == "limit":
        import register
        from shared_utilities.tams.renditions import SnapshotLimits

        real = register.read_snapshot
        monkeypatch.setattr(
            register,
            "read_snapshot",
            lambda *a, **k: real(*a, **{**k, "limits": SnapshotLimits(max_flows=2)}),
        )
    watch(table, source)
    worker = _worker(make_worker, clock, store, publisher)

    result = answer(worker, {"action": "observe", "sourceRef": source})

    assert result["ok"] is False
    assert (result["error"]["code"], result["error"]["status"]) == (code, status)
    assert platform.registrations == [] and publisher.events == []
    state = load_state(table, PK, source)
    assert state.error["code"] == code and state.error["origin"] == "store_read"
    assert state.failure_count == 1


def test_a_source_this_deployment_wrote_for_a_derived_asset_is_refused(
    table, platform, make_worker, clock, publisher
):
    store, source = muxed()
    store.put_source(
        TamsSource(
            id=source,
            format="urn:x-nmos:format:multi",
            label="Example News 18:00",
            tags={"medialake.asset_id": "derived-1", "medialake.deployment": "mlake-test"},
        )
    )
    watch(table, source)
    worker = _worker(make_worker, clock, store, publisher)

    result = answer(worker, {"action": "observe", "sourceRef": source})

    assert result["error"]["code"] == "SOURCE_CREATED_BY_MEDIA_LAKE"
    assert platform.registrations == []


def test_a_refused_registration_is_recorded_and_publishes_nothing(
    table, platform, make_worker, clock, publisher
):
    store, source = muxed()
    watch(table, source)
    platform.register_error = PlatformError("refused", status=403, code="FORBIDDEN")
    worker = _worker(make_worker, clock, store, publisher)

    result = answer(worker, {"action": "observe", "sourceRef": source})

    assert result["error"]["code"] == "FORBIDDEN"
    assert publisher.events == []
    assert load_state(table, PK, source).error["code"] == "FORBIDDEN"


def test_an_unwatched_source_is_skipped(table, make_worker, clock, publisher):
    store, source = muxed()
    worker = _worker(make_worker, clock, store, publisher)

    result = answer(worker, {"action": "observe", "sourceRef": source})

    assert result == {"ok": True, "result": {"sourceRef": source, "skipped": "not watched"}}
