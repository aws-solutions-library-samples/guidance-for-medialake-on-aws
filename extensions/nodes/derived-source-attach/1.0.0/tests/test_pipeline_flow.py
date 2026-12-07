"""AC 23: the Default TAMS Pipeline's media path is idempotent end to end.

Replayed, duplicated and reordered ``TamsFlowSegmentsAdded`` events through
live-source-timeline → derived-source-write → derived-source-attach give one derived asset
per range, one own store Source, no duplicate segment and one rendition (fake store and
fake platform).
"""

from __future__ import annotations

import functools

import pytest
from flow import load, run_node
from shared_utilities.tams import nodes
from shared_utilities.tams.derived_source import (
    DerivedSourceContext,
    derived_flow_id,
    derived_source_id,
)
from shared_utilities.tams.fake_platform import NS, WORLD_T0, tams_world
from shared_utilities.tams.models import TamsTimeRange, TamsTimestamp

T0 = WORLD_T0 * NS
SEG = 6 * NS
DCTX = DerivedSourceContext(deployment="ml-dev", tenant_id="t-1", connector_id="conn-1")


@pytest.fixture
def world(monkeypatch):
    nodes.clear_store_cache()
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    world = tams_world(write_back=True)
    world.add_segments(25)  # 150 s of media: minutes 0, 1 and half of 2
    world.platform.assets["src-asset"]["mediaTimeline"] = {"start": str(T0), "head": str(T0)}
    for node_id in ("live-source-timeline", "derived-source-write", "derived-source-attach"):
        module = load(node_id)
        monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example.test/v1")
        monkeypatch.setattr(
            module,
            "open_store",
            functools.partial(
                nodes.open_store, secrets=world.secrets, client_factory=lambda _c: world.store
            ),
        )
    yield world
    nodes.clear_store_cache()


def _event(world, head: int) -> None:
    timeline = run_node(load("live-source-timeline"), world, params={"head": str(head)})
    if not timeline["any_write_back"]:
        return
    written = run_node(load("derived-source-write"), world, data=timeline)
    if written["any_covered"]:
        run_node(load("derived-source-attach"), world, data=written)


def test_replayed_duplicated_and_reordered_events_converge(world) -> None:
    heads = [T0 + n * SEG for n in (3, 7, 7, 12, 5, 12, 21, 25, 18, 25)]
    for head in heads:
        _event(world, head)

    # One derived asset per range the media reached.
    assert len(world.platform.mints) == 3
    first = world.platform.mints[("src-asset", "interval-60-0", str(T0))]
    # One own store Source for it, no duplicate segment on any of its Flows.
    source_id = derived_source_id(DCTX, first)
    assert world.store.get_source(source_id) is not None
    flow = derived_flow_id(DCTX, first, world.playing_external_id)
    refs = world.store.get_segment_refs(flow, _everything()).items
    starts = [r.timerange.start.total_nanoseconds for r in refs]
    assert starts == sorted(set(starts))
    assert len(starts) == 10  # 60 s of 6-second segments
    # One rendition: the closed first minute is attached once.
    attached = world.platform.assets[first]
    assert attached["sourceRenditions"]["representationCount"] == 1
    attaches = [
        c
        for c in world.platform.calls_to("POST", "/assets")
        if c.body.get("storageLocation") is not None
        and c.body["derivedFrom"]["range"]["start"] == str(T0)
    ]
    assert len({str(c.body["storageLocation"]) for c in attaches}) == 1
    assert world.platform.assets["src-asset"]["mediaTimeline"]["head"] == str(T0 + 25 * SEG)


def _everything() -> TamsTimeRange:
    return TamsTimeRange(start=TamsTimestamp(0), end=TamsTimestamp(T0 + 3600 * NS))
