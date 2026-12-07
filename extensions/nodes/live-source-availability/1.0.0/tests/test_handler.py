"""live-source-availability 1.0.0."""

from __future__ import annotations

import logging
from pathlib import Path

import handler as module
import pytest
from handler import handler
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput
from shared_utilities.tams.fake_platform import NS, WORLD_T0, tams_world

T0 = WORLD_T0 * NS
MIN = 60 * NS

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example.test/v1")


def _world(*, available_from=T0, head=T0 + 5 * MIN):
    world = tams_world()
    world.platform.assets["src-asset"]["mediaTimeline"] = {
        "start": str(T0),
        "head": str(head),
        "end": None,
        "availableFrom": str(available_from),
    }
    return world


def _mint(world, minute: int) -> str:
    world.platform._next_id += 1
    asset_id = f"derived-{world.platform._next_id}"
    start = T0 + minute * MIN
    world.platform.mints[("src-asset", "interval-60-0", str(start))] = asset_id
    world.platform.add_asset(
        asset_id,
        sourceAssetId="src-asset",
        derivation={"range": {"start": str(start), "end": str(start + MIN)}},
        mediaTimeline={"start": str(start), "head": str(start + MIN), "end": str(start + MIN)},
    )
    return asset_id


def _run(world, available_from: int):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="live-source-availability",
        instance_id="n_avail",
        version="1.0.0",
        http=world.platform,
        logger=logging.getLogger("availability-test"),
    )
    params = {
        "connector_id": world.connector_id,
        "source_ref": world.source_ref,
        "asset_id": world.source_asset_id,
        "available_from": str(available_from),
    }
    out = handler.__wrapped__(ctx, NodeInput(data={"params": params})).data
    # Every output shape the handler returns is held to the manifest's output_schema.
    assert_output_matches_manifest(out, _MANIFEST)
    return out


def test_writes_available_from_with_no_store_request() -> None:
    world = _world()
    out = _run(world, T0 + MIN + 30 * NS)
    assert world.platform.assets["src-asset"]["mediaTimeline"]["availableFrom"] == str(
        T0 + MIN + 30 * NS
    )
    assert world.store.calls == ()
    assert world.platform.calls_to("POST", "/integrations") == []
    assert out["written"] is True


def test_ranges_from_the_stored_available_from_cover_a_superseded_step() -> None:
    world = _world(available_from=T0 + 30 * NS)
    first, second, third = (_mint(world, m) for m in (0, 1, 2))
    # A superseded event moved it to minute 1; this one to 2 m 10 s: minutes 0, 1 and 2.
    out = _run(world, T0 + 2 * MIN + 10 * NS)
    assert [d["asset_id"] for d in out["derived"]] == [first, second, third]
    assert world.platform.assets[first]["mediaTimeline"]["availableFrom"] == str(T0 + MIN)
    assert world.platform.assets[third]["mediaTimeline"]["availableFrom"] == str(
        T0 + 2 * MIN + 10 * NS
    )


def test_only_registered_ranges_are_touched() -> None:
    world = _world()
    registered = _mint(world, 2)
    out = _run(world, T0 + 3 * MIN)
    assert [d["asset_id"] for d in out["derived"]] == [registered]
    assert len(world.platform.mints) == 1  # nothing minted for minutes 0 and 1


def test_an_attached_derived_asset_is_skipped() -> None:
    world = _world()
    attached = _mint(world, 0)
    world.platform.assets[attached]["sourceRenditions"] = {"representationCount": 1}
    out = _run(world, T0 + 30 * NS)
    assert out["derived"] == [{"asset_id": attached, "skipped": "own_source"}]
    assert "availableFrom" not in world.platform.assets[attached]["mediaTimeline"]


def test_nothing_when_it_did_not_move_later() -> None:
    world = _world(available_from=T0 + 2 * MIN)
    _mint(world, 1)
    out = _run(world, T0 + MIN)
    assert out["derived"] == []
