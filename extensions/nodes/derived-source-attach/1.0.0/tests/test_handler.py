"""derived-source-attach 1.0.0."""

from __future__ import annotations

import functools
import logging
from datetime import UTC, datetime
from pathlib import Path

import handler as module
import pytest
from flow import load, run_node
from handler import handler
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput
from shared_utilities.tams import nodes
from shared_utilities.tams.derived_source import (
    DerivedSourceContext,
    derived_flow_id,
    derived_source_id,
)
from shared_utilities.tams.fake_platform import NS, WORLD_T0, tams_world

T0 = WORLD_T0 * NS
SEG = 6 * NS
DCTX = DerivedSourceContext(deployment="ml-dev", tenant_id="t-1", connector_id="conn-1")

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    nodes.clear_store_cache()
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    yield
    nodes.clear_store_cache()


def _wire(monkeypatch, mod, world):
    monkeypatch.setattr(mod, "get_base_url", lambda: "https://api.example.test/v1")
    monkeypatch.setattr(
        mod,
        "open_store",
        functools.partial(
            nodes.open_store, secrets=world.secrets, client_factory=lambda _c: world.store
        ),
    )


def _covered_world(monkeypatch):
    """A derived asset of the first minute whose own Source covers it."""
    world = tams_world(write_back=True)
    world.add_segments(12)
    write = load("derived-source-write")
    _wire(monkeypatch, write, world)
    _wire(monkeypatch, module, world)
    world.platform.assets["src-asset"]["mediaTimeline"] = {"start": str(T0), "head": str(T0)}
    timeline = load("live-source-timeline")
    _wire(monkeypatch, timeline, world)
    out = run_node(timeline, world, params={"head": str(T0 + 12 * SEG)})
    written = run_node(write, world, data=out)
    return world, written


def _run(world, data):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="derived-source-attach",
        instance_id="n_attach",
        version="1.0.0",
        http=world.platform,
        logger=logging.getLogger("attach-test"),
    )
    out = handler.__wrapped__(ctx, NodeInput(data=data)).data
    # Every output shape the handler returns is held to the manifest's output_schema.
    assert_output_matches_manifest(out, _MANIFEST)
    return out


def test_both_calls_register_the_own_source_as_the_one_rendition(monkeypatch) -> None:
    world, written = _covered_world(monkeypatch)
    covered = [a for a in written["assets"] if a.get("covered")]
    assert len(covered) == 1
    asset_id = covered[0]["asset_id"]
    out = _run(world, written)
    assert [a["asset_id"] for a in out["attached"]] == [asset_id]
    derived = world.platform.assets[asset_id]
    source_id = derived_source_id(DCTX, asset_id)
    root = derived_flow_id(DCTX, asset_id, world.playing_external_id)
    assert derived["storageLocation"] == {
        "provider": "source",
        "uri": f"source://store.example.test/{source_id}",
        "locator": {
            "sourceRef": source_id,
            "endpoint": "https://store.example.test/tams",
            "flowId": root,
        },
    }
    body = derived["renditionsBody"]
    assert body["playing_external_id"] == root
    assert body["refresh_interval_seconds"] == 86400
    assert body["source_ref"] == source_id
    assert [r["external_id"] for r in body["renditions"]] == [root]
    assert body["renditions"][0]["purposes"] == ["source/original", "proxy/viewing"]
    assert body["connector_id"] == world.connector_id


def test_a_closed_range_is_attached_stopped_with_its_duration(monkeypatch) -> None:
    """The attach runs right after the last segment, while the store still reads the
    Source as growing; the covered range is closed, so the rendition is stopped."""
    world, written = _covered_world(monkeypatch)
    covered = next(a for a in written["assets"] if a.get("covered"))
    # The real store stamps segments_updated on every append; the fake does not.
    world.store.touch_flow(covered["root_flow_id"], datetime.now(UTC))
    _run(world, written)
    rendition = world.platform.assets[covered["asset_id"]]["renditionsBody"]["renditions"][0]
    assert rendition["state"] == "stopped"
    span = rendition["timerange"]
    assert rendition["technical"]["general"]["duration_seconds"] == round(
        (int(span["end"]) - int(span["start"])) / NS, 3
    )


def test_a_repeated_attach_is_a_no_op(monkeypatch) -> None:
    world, written = _covered_world(monkeypatch)
    _run(world, written)
    again = _run(world, written)
    assert again["attached"][0]["changed"] is False
    assert again["attached"][0]["decision"] == "no_op"


def test_nothing_covered_attaches_nothing(monkeypatch) -> None:
    world = tams_world(write_back=True)
    out = _run(world, {"connector_id": "conn-1", "source_asset_id": "src-asset", "assets": []})
    assert out["attached"] == []
    assert world.platform.calls == []
