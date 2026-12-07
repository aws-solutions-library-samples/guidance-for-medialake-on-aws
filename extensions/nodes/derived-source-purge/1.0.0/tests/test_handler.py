"""derived-source-purge 1.0.0."""

from __future__ import annotations

import functools
import logging
from pathlib import Path

import handler as module
import pytest
from handler import handler
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodeTransientError
from shared_utilities.tams import nodes
from shared_utilities.tams.derived_source import (
    TAG_ASSET_ID,
    DerivedRangeSpec,
    DerivedSourceContext,
    create,
    derived_flow_id,
    derived_source_id,
    plan_flows,
)
from shared_utilities.tams.fake_platform import NS, WORLD_T0, tams_world

T0 = WORLD_T0 * NS
DERIVED = "derived-9"
DCTX = DerivedSourceContext(deployment="ml-dev", tenant_id="t-1", connector_id="conn-1")

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
#: What a run that does the work reports; a skipped run reports `skipped` instead.
_FULL_RUN = ("derived_source_id", "deleted", "refused", "missing")


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    nodes.clear_store_cache()
    monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example.test/v1")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    yield
    nodes.clear_store_cache()


def _world(monkeypatch, *, written=True):
    world = tams_world(write_back=True)
    monkeypatch.setattr(
        module,
        "open_store",
        functools.partial(
            nodes.open_store, secrets=world.secrets, client_factory=lambda _c: world.store
        ),
    )
    if written:
        plan = plan_flows(
            world.store,
            root_flow_id=world.playing_external_id,
            rendition_flow_ids=[world.playing_external_id],
            media_flow_ids=[world.playing_external_id],
        )
        spec = DerivedRangeSpec(DERIVED, T0, T0 + 60 * NS, world.source_ref)
        create(world.store, plan, spec=spec, ctx=DCTX)
    return world


def _run(world):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="derived-source-purge",
        instance_id="n_purge",
        version="1.0.0",
        http=world.platform,
        logger=logging.getLogger("purge-test"),
    )
    params = {
        "connector_id": world.connector_id,
        "asset_id": DERIVED,
        "source_asset_id": "src-asset",
        "connector_type": "tams",
    }
    out = handler.__wrapped__(ctx, NodeInput(data={"params": params})).data
    # Every output shape the handler returns is held to the manifest's output_schema.
    absent_ok = _FULL_RUN if "skipped" in out else ("skipped",)
    assert_output_matches_manifest(out, _MANIFEST, absent_ok=absent_ok)
    return out


def test_deletes_the_derived_source_tagged_for_this_asset(monkeypatch) -> None:
    world = _world(monkeypatch)
    out = _run(world)
    assert out["deleted"] == 1 and out["refused"] == 0
    assert out["derived_source_id"] == derived_source_id(DCTX, DERIVED)
    flow = derived_flow_id(DCTX, DERIVED, world.playing_external_id)
    assert world.store.get_flow_document(flow) is None
    # The origin is untouched.
    assert world.store.get_flow_document(world.playing_external_id) is not None


def test_a_flow_tagged_for_another_asset_is_not_deleted(monkeypatch) -> None:
    world = _world(monkeypatch)
    flow = derived_flow_id(DCTX, DERIVED, world.playing_external_id)
    world.store.put_flow_tag(flow, TAG_ASSET_ID, "another-asset")
    out = _run(world)
    assert (out["deleted"], out["refused"]) == (0, 1)
    assert world.store.get_flow_document(flow) is not None


def test_pending_store_deletes_are_retried(monkeypatch) -> None:
    from shared_utilities.tams.models import TamsSegment, TamsTimeRange, TamsTimestamp

    world = _world(monkeypatch)
    flow = derived_flow_id(DCTX, DERIVED, world.playing_external_id)
    world.store.put_segment(
        TamsSegment(
            flow_id=flow,
            object_id="obj-0",
            timerange=TamsTimeRange(start=TamsTimestamp(T0), end=TamsTimestamp(T0 + 6 * NS)),
            media_url="https://objects.example.test/0",
        )
    )
    with pytest.raises(NodeTransientError, match="DELETE_PENDING"):
        _run(world)


def test_a_missing_source_is_success(monkeypatch) -> None:
    world = _world(monkeypatch, written=False)
    out = _run(world)
    assert out["missing"] is True and out["derived_source_id"] is None


def test_a_deleted_connector_is_skipped(monkeypatch) -> None:
    world = _world(monkeypatch)
    del world.platform.connectors["conn-1"]
    out = _run(world)
    assert out["skipped"] == "connector_deleted"
    assert world.store.get_source(derived_source_id(DCTX, DERIVED)) is not None
