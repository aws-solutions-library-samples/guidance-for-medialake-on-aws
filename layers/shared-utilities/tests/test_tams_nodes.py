"""What the TAMS pipeline nodes share (live-source to)."""

from __future__ import annotations

import pytest
from shared_utilities.tams import nodes
from shared_utilities.tams.derived_source import (
    DerivedRangeSpec,
    DerivedSourceContext,
    create,
    delete_source,
    derived_flow_id,
    pending_deletes,
    plan_flows,
)
from shared_utilities.tams.fake_platform import NS, WORLD_T0, FakePlatformHttp, tams_world
from shared_utilities.tams.models import TamsSegment, TamsTimeRange, TamsTimestamp

SEG = 6.0
S = WORLD_T0 * NS
N = 25
STEP = N * 6 * NS


@pytest.fixture(autouse=True)
def _clean():
    nodes.clear_store_cache()
    yield
    nodes.clear_store_cache()


# --------------------------------------------------------------------- batch rule


def _due(every=N, *, opened=False, closed=False, previous, head, duration=SEG):
    return nodes.append_due(
        every=every,
        opened=opened,
        closed=closed,
        previous_head=previous,
        head=head,
        range_start=S,
        segment_duration_seconds=duration,
    )


def test_batch_of_one_is_always_due() -> None:
    assert _due(1, previous=S + 1, head=S + 2)


def test_no_boundary_crossed_is_not_due() -> None:
    assert not _due(previous=S + 10 * 6 * NS, head=S + 20 * 6 * NS)


def test_crossing_a_boundary_is_due_once() -> None:
    assert _due(previous=S + STEP - 1, head=S + STEP)
    assert not _due(previous=S + STEP, head=S + STEP + 6 * NS)
    assert _due(previous=S + 10 * 6 * NS, head=S + 2 * STEP + 1)  # a jump over two


def test_opened_and_closed_are_always_due() -> None:
    assert _due(opened=True, previous=None, head=S + 1)
    assert _due(closed=True, previous=S + 1, head=S + 2)


def test_an_unknown_segment_duration_is_due() -> None:
    assert _due(previous=S + 1, head=S + 2, duration=None)


def test_a_head_before_the_range_start_counts_from_the_start() -> None:
    assert not _due(previous=S - 10 * NS, head=S + 6 * NS)


@pytest.mark.parametrize("value", [0, 26, 1.5, "x", True])
def test_batch_size_bounds(value) -> None:
    with pytest.raises(ValueError):
        nodes.append_batch_segments(value)


def test_batch_size_default_and_whole_numbers() -> None:
    assert nodes.append_batch_segments(None) == 1
    assert nodes.append_batch_segments(25.0) == 25


# ----------------------------------------------------------------------- platform


def test_calls_name_the_live_source_node_identity_and_the_connector() -> None:
    world = tams_world()
    platform = nodes.Platform(world.platform, world.platform.base_url, connector_id="conn-1")
    platform.put_media_timeline("src-asset", {"start": "1", "head": "2"})
    [call] = world.platform.calls
    assert call.headers == {"X-Source-Service": "live-source-node"}
    assert call.body["connectorId"] == "conn-1"


def test_errors_carry_the_route_code_and_whether_to_retry() -> None:
    http = FakePlatformHttp()
    http.add_connector("conn-1", {})
    platform = nodes.Platform(http, http.base_url, connector_id="conn-1")
    with pytest.raises(nodes.PlatformCallError) as missing:
        platform.get_asset("nope")
    assert (missing.value.status, missing.value.retryable) == (404, False)
    http.fail_next[("GET", "/connectors/conn-1")] = 503
    with pytest.raises(nodes.PlatformCallError) as down:
        platform.get_connector()
    assert down.value.retryable
    with pytest.raises(nodes.PlatformCallError, match="does not watch"):
        platform.watched_source("other")


def test_rendition_refresh_seconds_defaults_per_mode() -> None:
    assert nodes.rendition_refresh_seconds({"config": {"ingestMode": "webhook"}}) == 3600
    assert nodes.rendition_refresh_seconds({"config": {}}) == 600
    assert nodes.rendition_refresh_seconds({"config": {"renditionRefreshMinutes": 15}}) == 900


# -------------------------------------------------------------------------- store


def _open(world, *, write, clock=lambda: 0.0):
    platform = nodes.Platform(world.platform, world.platform.base_url, connector_id="conn-1")
    registered: list[str] = []
    store = nodes.open_store(
        platform,
        world.platform.connectors["conn-1"],
        write=write,
        secrets=world.secrets,
        register=registered.append,
        client_factory=lambda config: config,
        clock=clock,
    )
    return store, registered


def test_read_store_resolves_the_read_integration_once_per_ttl() -> None:
    world = tams_world()
    store, registered = _open(world, write=False)
    assert store.host == "store.example.test"
    assert store.client.scope == "tams-api/read"
    assert registered == ["read-secret-value"]
    _open(world, write=False, clock=lambda: 10.0)
    assert len(world.platform.calls_to("POST", "/integrations")) == 1
    _open(world, write=False, clock=lambda: nodes.STORE_CACHE_SECONDS + 1.0)
    assert len(world.platform.calls_to("POST", "/integrations")) == 2


def test_write_store_needs_the_write_rule() -> None:
    world = tams_world()
    store, _ = _open(world, write=True)
    assert store.integration_id == "int-write"
    nodes.clear_store_cache()
    admin = tams_world(write_scopes="tams-api/read tams-api/write tams-api/delete tams-api/admin")
    with pytest.raises(nodes.StoreAccessError, match="admin_granted"):
        _open(admin, write=True)
    nodes.clear_store_cache()
    missing = tams_world()
    del missing.platform.connectors["conn-1"]["config"]["writeIntegrationId"]
    with pytest.raises(nodes.StoreAccessError) as exc:
        _open(missing, write=True)
    assert exc.value.code == "WRITE_INTEGRATION_MISSING"


def test_a_non_tams_integration_is_refused() -> None:
    world = tams_world()
    world.platform.integrations["int-read"]["provider"] = "s3"
    with pytest.raises(nodes.StoreAccessError, match="not a TAMS integration"):
        _open(world, write=False)


# --------------------------------------------------------------- origin rendition


def test_origin_from_the_asset_read_and_from_a_snapshot_agree() -> None:
    asset = {
        "representations": [
            {
                "status": "active",
                "sourceRendition": {"externalId": "root-1", "playbackRef": "root-1"},
                "components": [{"sourceRendition": {"externalId": "root-1"}}],
                "technical": {"video": {"trackId": "v-1"}, "audio": [{"trackId": "a-1"}]},
            }
        ]
    }
    from_asset = nodes.origin_from_asset(asset, "root-1")
    wire = {
        "external_id": "root-1",
        "playback_ref": "root-1",
        "components": [{"external_id": "root-1"}],
        "technical": {"video": {"track_id": "v-1"}, "audio": [{"track_id": "a-1"}]},
    }
    assert from_asset == nodes.origin_from_snapshot([wire], "root-1")
    assert from_asset.flow_ids == ("root-1", "v-1", "a-1")
    assert from_asset.media_flow_ids == ("root-1",)
    assert nodes.origin_from_asset(asset, "other") is None


def test_metrics_dimensions_are_bounded() -> None:
    lines: list[str] = []
    metrics = nodes.NodeMetrics("conn-1", write=lines.append, clock=lambda: 1.0)
    metrics.write_failure("append")
    metrics.write_failure("per-source-value")
    metrics.renditions_skipped("limit")
    metrics.appends_skipped(0)
    assert len(lines) == 2
    assert '"Kind":"append"' in lines[0] and '"Reason":"limit"' in lines[1]


# ------------------------------------------------------------------------- delete


def test_delete_source_deletes_only_this_deployments_flows_for_the_asset() -> None:
    world = tams_world(split=True)
    ctx = DerivedSourceContext(deployment="ml-dev", tenant_id="t-1", connector_id="conn-1")
    plan = plan_flows(
        world.store,
        root_flow_id=world.playing_external_id,
        rendition_flow_ids=[*world.playing_flow_ids, world.playing_external_id],
        media_flow_ids=world.playing_flow_ids,
    )
    spec = DerivedRangeSpec("derived-1", S, S + 60 * NS, world.source_ref)
    flows = create(world.store, plan, spec=spec, ctx=ctx)
    video = derived_flow_id(ctx, "derived-1", world.playing_flow_ids[0])
    world.store.put_segment(
        TamsSegment(
            flow_id=video,
            object_id="obj-0",
            timerange=TamsTimeRange(start=TamsTimestamp(S), end=TamsTimestamp(S + 6 * NS)),
            media_url="https://objects.example.test/0",
        )
    )
    other = DerivedSourceContext(deployment="ml-prod", tenant_id="t-1", connector_id="conn-1")
    assert delete_source(world.store, other, "derived-1").missing is True
    result = delete_source(world.store, ctx, "derived-1")
    assert (result.deleted, result.refused, len(result.requests)) == (len(flows), 0, 1)
    assert pending_deletes(world.store, result.requests) == result.requests
    world.store.complete_delete_requests()
    assert pending_deletes(world.store, result.requests) == []
