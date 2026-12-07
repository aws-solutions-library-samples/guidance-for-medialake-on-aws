"""derived-source-write 1.0.3 (batching, decision 35)."""

from __future__ import annotations

import functools
import logging
from pathlib import Path

import handler as module
import pytest
from handler import handler
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError
from shared_utilities.tams import nodes
from shared_utilities.tams.derived_source import (
    CLOSED,
    TAG_DERIVED_END,
    TAG_DERIVED_START,
    TAG_ROLE,
    DerivedSourceContext,
    derived_flow_id,
    derived_source_id,
)
from shared_utilities.tams.fake_platform import NS, WORLD_T0, tams_world

T0 = WORLD_T0 * NS
SEG = 6 * NS
HOUR = 3600 * NS
DERIVED = "derived-1"
DCTX = DerivedSourceContext(deployment="ml-dev", tenant_id="t-1", connector_id="conn-1")

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    nodes.clear_store_cache()
    monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example.test/v1")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    yield
    nodes.clear_store_cache()


def _world(monkeypatch, **kw):
    world = tams_world(write_back=True, **kw)
    monkeypatch.setattr(
        module,
        "open_store",
        functools.partial(
            nodes.open_store, secrets=world.secrets, client_factory=lambda _c: world.store
        ),
    )
    return world


def _item(*, head, previous=None, opened=False, closed=False, start=T0, end=T0 + HOUR):
    return {
        "asset_id": DERIVED,
        "decision": "no_op",
        "rule_id": "interval-3600-0",
        "method": "interval",
        "range": {"start": str(start), "end": str(end)},
        "range_start": str(start),
        "previous_head": None if previous is None else str(previous),
        "head": str(head),
        "opened": opened,
        "closed": closed,
        "segment_duration": 6.0,
        "write_back": True,
    }


def _run(world, items, **config):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="derived-source-write",
        instance_id="n_write",
        version="1.0.3",
        http=world.platform,
        config=config,
        logger=logging.getLogger("write-test"),
    )
    data = {
        "connector_id": world.connector_id,
        "source_ref": world.source_ref,
        "source_asset_id": world.source_asset_id,
        "origin_external_id": world.playing_external_id,
        "derived": items,
    }
    out = handler.__wrapped__(ctx, NodeInput(data=data)).data
    # Every output shape the handler returns is held to the manifest's output_schema.
    assert_output_matches_manifest(out, _MANIFEST)
    return out


def _registered(world, origin_flow):
    flow = derived_flow_id(DCTX, DERIVED, origin_flow)
    latest = world.store.get_latest_segment(flow)
    return None if latest is None else latest.timerange.end.total_nanoseconds


# -------------------------------------------------------------------- write path


def test_default_appends_every_run_and_creates_the_source_once(monkeypatch) -> None:
    world = _world(monkeypatch)
    published = []
    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-bus")
    monkeypatch.setattr(
        module,
        "EventPublisher",
        lambda **kw: type("P", (), {"publish": lambda s, t, d: published.append((t, d))})(),
    )
    head = world.add_segments(5)
    out = _run(world, [_item(head=head, opened=True)])
    [asset] = out["assets"]
    assert asset["created"] is True and asset["segments"] == 5
    assert world.store.get_source(derived_source_id(DCTX, DERIVED)) is not None
    assert [t for t, _ in published] == ["TamsDerivedSourceCreated"]
    assert published[0][1]["derived_source_id"] == derived_source_id(DCTX, DERIVED)
    # Resume: the next run posts only what arrived since, from the Flow's latest segment.
    head = world.add_segments(3, first=5)
    out = _run(world, [_item(head=head, previous=head - 3 * SEG)])
    [asset] = out["assets"]
    assert (asset["created"], asset["segments"], asset["posts"]) == (False, 3, 1)
    assert _registered(world, world.playing_external_id) == head
    assert len(published) == 1


def test_tags_name_the_derived_range_without_cut(monkeypatch) -> None:
    world = _world(monkeypatch)
    _run(world, [_item(head=world.add_segments(2), opened=True)])
    document = world.store.get_flow_document(
        derived_flow_id(DCTX, DERIVED, world.playing_external_id)
    )
    tags = document["tags"]
    assert tags[TAG_ROLE] == "derived"
    assert TAG_DERIVED_START in tags and TAG_DERIVED_END in tags
    assert not any("cut" in name for name in tags)


def test_bounds_four_posts_of_25_segments_a_run(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(150)
    [asset] = _run(world, [_item(head=head, opened=True)])["assets"]
    assert (asset["posts"], asset["segments"], asset["covered"]) == (4, 100, False)
    assert asset["recovered"] is False


def test_a_recovered_range_gets_eight_posts_and_resumes_until_closed(monkeypatch) -> None:
    """A closed hour left short (an outage) or never written: each run registers up to
    8 posts (a live run stops at 4), and the next recovery check resumes from the Flow's
    latest segment until the hour is covered and closed."""
    world = _world(monkeypatch)
    end = T0 + 450 * SEG
    world.add_segments(460)
    item = {**_item(head=end, previous=end, closed=True, end=end), "recovered": True}
    seen = []
    for _ in range(3):
        [asset] = _run(world, [item])["assets"]
        seen.append((asset["segments"], asset["posts"], asset["covered"]))
    assert seen == [(200, 8, False), (200, 8, False), (50, 2, True)]
    assert asset["recovered"] is True
    assert _registered(world, world.playing_flow_ids[0]) == end
    flow = derived_flow_id(DCTX, DERIVED, world.playing_external_id)
    assert world.store.get_flow_document(flow)["tags"]["flow_status"] == CLOSED


def _failing_for(monkeypatch, world, asset_id, *, status=503):
    """Store writes fail only while ``asset_id`` is appended."""
    original = module.append

    def append(client, flows, *, spec, **kw):
        world.store.refuse_writes_with = status if spec.asset_id == asset_id else None
        try:
            return original(client, flows, spec=spec, **kw)
        finally:
            world.store.refuse_writes_with = None

    monkeypatch.setattr(module, "append", append)


def test_a_store_failure_on_a_recovered_range_is_deferred_not_raised(monkeypatch) -> None:
    """The run (and the gate execution holding the source's ordered group) goes on: the
    live item is written, the back-fill is reported and left to the next check."""
    world = _world(monkeypatch)
    head = world.add_segments(30)
    recovered = {
        **_item(head=T0 + 20 * SEG, previous=T0 + 20 * SEG, closed=True, end=T0 + 20 * SEG),
        "asset_id": "derived-2",
        "recovered": True,
    }
    _failing_for(monkeypatch, world, "derived-2")
    out = _run(world, [recovered, _item(head=head, opened=True)])
    live, deferred = out["assets"]
    assert (live["asset_id"], live["outcome"], live["segments"]) == (DERIVED, "written", 30)
    assert deferred["asset_id"] == "derived-2"
    assert deferred["outcome"] == "deferred" and deferred["recovered"] is True
    assert "STORE" in deferred["reason"] or "503" in deferred["reason"]
    assert out["any_covered"] is False


def test_a_store_failure_on_a_live_range_still_fails_the_run(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(5)
    _failing_for(monkeypatch, world, DERIVED)
    with pytest.raises(NodeTransientError):
        _run(world, [_item(head=head, opened=True)])


def test_close_when_the_range_is_closed_and_covered(monkeypatch) -> None:
    world = _world(monkeypatch, split=True)
    end = T0 + 10 * SEG
    head = world.add_segments(12)
    out = _run(world, [_item(head=end, opened=True, closed=True, end=end)])
    [asset] = out["assets"]
    assert asset["covered"] is True and out["any_covered"] is True
    for origin in (*world.playing_flow_ids, world.playing_external_id):
        flow = derived_flow_id(DCTX, DERIVED, origin)
        assert world.store.get_flow_document(flow)["tags"]["flow_status"] == CLOSED
    assert head > end


def test_a_bad_write_integration_is_refused(monkeypatch) -> None:
    world = _world(
        monkeypatch, write_scopes="tams-api/read tams-api/write tams-api/delete tams-api/admin"
    )
    with pytest.raises(NodePermanentError, match="WRITE_INTEGRATION_INVALID"):
        _run(world, [_item(head=world.add_segments(2), opened=True)])


def test_no_write_back_is_skipped(monkeypatch) -> None:
    world = _world(monkeypatch)
    item = {**_item(head=world.add_segments(2), opened=True), "write_back": False}
    out = _run(world, [item])
    assert out["assets"] == [{"asset_id": DERIVED, "skipped": "no_write_back"}]
    assert world.store.calls == ()


def test_output_carries_no_secret(monkeypatch) -> None:
    world = _world(monkeypatch)
    out = str(_run(world, [_item(head=world.add_segments(2), opened=True)]))
    for forbidden in ("write-secret-value", "read-secret-value", "https://", "secretArn"):
        assert forbidden not in out


# --------------------------------------------------------------------- batching


def _resolves(world):
    return world.platform.calls_to("POST", "/integrations")


def test_batch_of_one_is_always_due(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(3)
    [asset] = _run(world, [_item(head=head, previous=head - SEG)], appendBatchSegments=1)["assets"]
    assert asset["outcome"] == "written"


def test_batch_of_25_skips_a_run_that_crosses_no_boundary(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(20)
    out = _run(world, [_item(head=head, previous=T0 + 10 * SEG)], appendBatchSegments=25)
    assert out["assets"] == [{"asset_id": DERIVED, "skipped": "batching"}]
    assert world.store.calls == ()
    assert _resolves(world) == []
    assert world.platform.calls == []


@pytest.mark.parametrize(
    ("previous", "head", "opened", "closed"),
    [
        (T0 + 20 * SEG, T0 + 26 * SEG, False, False),  # crosses the 25-segment boundary
        (None, T0 + 3 * SEG, True, False),  # the range opened
        (T0 + 20 * SEG, T0 + 22 * SEG, False, True),  # the range closed
    ],
)
def test_boundary_opened_and_closed_are_due(monkeypatch, previous, head, opened, closed) -> None:
    world = _world(monkeypatch)
    world.add_segments(26)
    end = T0 + 22 * SEG if closed else T0 + HOUR
    item = _item(head=head, previous=previous, opened=opened, closed=closed, end=end)
    [asset] = _run(world, [item], appendBatchSegments=25)["assets"]
    assert asset["outcome"] == "written"


def test_a_superseded_jump_over_two_boundaries_appends_once(monkeypatch) -> None:
    world = _world(monkeypatch)
    head = world.add_segments(60)
    item = _item(head=head, previous=T0 + 10 * SEG)
    [asset] = _run(world, [item], appendBatchSegments=25)["assets"]
    assert (asset["segments"], asset["posts"]) == (60, 3)
    assert _registered(world, world.playing_external_id) == head


def test_a_failed_boundary_run_is_caught_up_by_the_next_boundary(monkeypatch) -> None:
    world = _world(monkeypatch)
    world.add_segments(51)
    world.store.refuse_writes_with = 503
    with pytest.raises((NodeTransientError, NodePermanentError)):
        _run(world, [_item(head=T0 + 26 * SEG, previous=T0 + 20 * SEG)], appendBatchSegments=25)
    world.store.refuse_writes_with = None
    item = _item(head=T0 + 51 * SEG, previous=T0 + 49 * SEG)
    [asset] = _run(world, [item], appendBatchSegments=25)["assets"]
    assert asset["segments"] == 51
    assert _registered(world, world.playing_external_id) == T0 + 51 * SEG


def test_batch_size_out_of_bounds_is_refused(monkeypatch) -> None:
    world = _world(monkeypatch)
    with pytest.raises(NodePermanentError, match="from 1 to 25"):
        _run(world, [_item(head=T0 + SEG)], appendBatchSegments=26)
