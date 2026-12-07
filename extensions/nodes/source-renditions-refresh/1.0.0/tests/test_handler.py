"""source-renditions-refresh 1.0.0 (F-48 / F-53)."""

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
from shared_utilities.tams.fake_platform import tams_world
from shared_utilities.tams.renditions import SnapshotError

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
#: What a run that does the work reports; a skipped run reports `skipped` instead.
_FULL_RUN = (
    "source_ref",
    "changed",
    "revision",
    "renditions",
    "playing_external_id",
    "flow_ids",
    "scope_reported",
    "store_requests",
)


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    nodes.clear_store_cache()
    monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example.test/v1")
    yield
    nodes.clear_store_cache()


def _world(monkeypatch, **kw):
    world = tams_world(**kw)
    world.add_segments(3)
    monkeypatch.setattr(
        module,
        "open_store",
        functools.partial(
            nodes.open_store, secrets=world.secrets, client_factory=lambda _c: world.store
        ),
    )
    return world


def _run(world):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="source-renditions-refresh",
        instance_id="n_refresh",
        version="1.0.0",
        http=world.platform,
        logger=logging.getLogger("refresh-test"),
    )
    params = {
        "connector_id": world.connector_id,
        "source_ref": world.source_ref,
        "asset_id": world.source_asset_id,
    }
    out = handler.__wrapped__(ctx, NodeInput(data={"params": params})).data
    # Every output shape the handler returns is held to the manifest's output_schema.
    absent_ok = _FULL_RUN if "skipped" in out else ("skipped",)
    assert_output_matches_manifest(out, _MANIFEST, absent_ok=absent_ok)
    return out


@pytest.mark.parametrize("split", [False, True])
def test_writes_the_snapshot_and_reports_the_scope(monkeypatch, split) -> None:
    world = _world(monkeypatch, split=split)
    out = _run(world)
    body = world.platform.assets["src-asset"]["renditionsBody"]
    assert body["complete"] is True
    assert body["provider"] == "tams"
    assert body["store"] == "store.example.test"
    assert body["source_ref"] == world.source_ref
    # the growing root plays; webhook mode's default refresh is 60 minutes.
    assert body["playing_external_id"] == world.playing_external_id
    assert body["refresh_interval_seconds"] == 3600
    scope = world.platform.scopes[(world.connector_id, world.source_ref)]
    assert scope["playing_external_id"] == world.playing_external_id
    assert scope["playing_flow_ids"] == world.playing_flow_ids
    assert world.source_ref in scope["source_ids"]
    assert set(world.playing_flow_ids) <= set(scope["flow_ids"])
    assert out["scope_reported"] is True and out["changed"] is True


def test_an_unchanged_snapshot_still_reports_the_scope(monkeypatch) -> None:
    world = _world(monkeypatch)
    _run(world)
    world.platform.scopes.clear()
    out = _run(world)
    assert out["changed"] is False
    assert world.platform.scopes


def test_an_incomplete_read_writes_nothing_and_fails(monkeypatch) -> None:
    world = _world(monkeypatch)
    lines = []
    monkeypatch.setattr(module, "NodeMetrics", lambda c: nodes.NodeMetrics(c, write=lines.append))

    def failing(*_a, **_k):
        raise SnapshotError(SnapshotError.INCOMPLETE, "TAMS_READ_FAILED", "a member read failed")

    monkeypatch.setattr(module, "read_snapshot", failing)
    with pytest.raises(NodeTransientError, match="nothing was written"):
        _run(world)
    assert "renditionsBody" not in world.platform.assets["src-asset"]
    assert world.platform.scopes == {}
    assert any('"Reason":"incomplete"' in line for line in lines)


def test_a_limit_hit_writes_nothing_and_is_not_retried(monkeypatch) -> None:
    world = _world(monkeypatch)

    def limited(*_a, **_k):
        raise SnapshotError(SnapshotError.LIMIT, "TAMS_TOPOLOGY_LIMIT_EXCEEDED", "too many")

    monkeypatch.setattr(module, "read_snapshot", limited)
    with pytest.raises(NodePermanentError, match="TAMS_TOPOLOGY_LIMIT_EXCEEDED"):
        _run(world)
    assert world.platform.scopes == {}


def test_a_stale_snapshot_is_skipped(monkeypatch) -> None:
    world = _world(monkeypatch)
    world.platform.assets["src-asset"]["renditionsBody"] = {"observed_at": "2999-01-01T00:00:00Z"}
    out = _run(world)
    assert out["skipped"] == "stale"
    assert world.platform.scopes == {}


def test_the_refresh_interval_follows_the_connector(monkeypatch) -> None:
    world = _world(monkeypatch)
    world.platform.connectors["conn-1"]["config"]["renditionRefreshMinutes"] = 15
    _run(world)
    assert world.platform.assets["src-asset"]["renditionsBody"]["refresh_interval_seconds"] == 900
