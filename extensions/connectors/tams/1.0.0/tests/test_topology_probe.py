"""Gathering a Source's Flow graph for the shared topology rules."""

from __future__ import annotations

import pytest
from shared_utilities.tams import FakeTamsClient, TopologyErrorKind, TopologyType
from shared_utilities.tams.topology_fixtures import (
    ambiguous_split_video,
    muxed_single_flow,
    split_canonical,
    waiting_for_media,
)
from topology_probe import TopologyUnavailable, probe

from tests._store import MUX, SOURCE, muxed_store, split_store


def _client(fixture) -> FakeTamsClient:
    sources, flows, segments = fixture()
    return FakeTamsClient(sources=sources, flows=flows, segments=segments)


def test_a_muxed_source_resolves_to_its_media_bearing_flow():
    topology, source = probe(_client(muxed_single_flow), SOURCE)

    assert topology.topology_type == TopologyType.MUXED
    assert [f.role.value for f in topology.required_flows] == ["collector"]
    assert source.id == SOURCE


def test_a_split_source_resolves_its_essences_through_the_collection():
    topology, _ = probe(_client(split_canonical), SOURCE)

    assert topology.topology_type == TopologyType.SPLIT
    assert [f.role.value for f in topology.required_flows] == ["primary_video", "default_audio"]


def test_the_connectors_own_store_shapes_resolve():
    assert probe(muxed_store(), SOURCE)[0].topology_type == TopologyType.MUXED
    assert probe(split_store(), SOURCE)[0].topology_type == TopologyType.SPLIT


def test_two_split_candidates_are_ambiguous():
    with pytest.raises(TopologyUnavailable) as caught:
        probe(_client(ambiguous_split_video), SOURCE)

    assert caught.value.error.kind == TopologyErrorKind.AMBIGUOUS
    assert caught.value.missing is False


def test_a_source_without_media_waits():
    with pytest.raises(TopologyUnavailable) as caught:
        probe(_client(waiting_for_media), SOURCE)

    assert caught.value.error.kind in (
        TopologyErrorKind.WAITING_FOR_MEDIA,
        TopologyErrorKind.UNSUPPORTED,
    )


def test_an_unknown_source_is_missing():
    with pytest.raises(TopologyUnavailable) as caught:
        probe(_client(muxed_single_flow), "99999999-9999-4999-8999-999999999999")

    assert caught.value.missing is True


def test_a_finished_run_still_resolves_when_no_run_is_ingesting():
    from dataclasses import replace

    store = muxed_store()
    (flow,) = store.list_flows(source_id=SOURCE)
    store.put_flow(replace(flow, tags={"flow_status": "closed"}))

    topology, _ = probe(store, SOURCE)

    assert topology.required_flows[0].flow_id == MUX


def test_the_ingesting_run_wins_over_a_finished_one():
    from dataclasses import replace

    from shared_utilities.tams import TamsFlow

    store = muxed_store()
    old = store.list_flows(source_id=SOURCE)[0]
    store.put_flow(replace(old, tags={"flow_status": "closed"}))
    live = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    store.put_flow(
        TamsFlow(
            id=live,
            source_id=SOURCE,
            format="urn:x-nmos:format:multi",
            container="video/mp2t",
            segments_updated=old.segments_updated,
            tags={"flow_status": "ingesting"},
        )
    )

    topology, _ = probe(store, SOURCE)

    assert topology.required_flows[0].flow_id == live
