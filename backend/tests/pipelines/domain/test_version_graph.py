"""resolve_version_graph — an audit version record is never served as a graph."""

import json

from domain.version_graph import graph_of, resolve_version_graph

GRAPH = {
    "nodes": [
        {"instance_id": "n_trigger", "node_type": "t", "version": "1.0.0"},
        {"instance_id": "n_media_info", "node_type": "source-media-info", "version": "1.0.0"},
    ],
    "edges": [{"id": "e1", "source": "n_trigger", "target": "n_media_info"}],
}


def adoption(to: str) -> dict:
    # The shape adopt_node_patch writes: pins, no edges.
    return {
        "trigger": "node_patch",
        "outcome": "adopted",
        "node_type": "source-media-info",
        "from": "1.0.0",
        "to": to,
        "nodes": [
            {"instance_id": "n_trigger", "node_type": "t", "version": "1.0.0"},
            {"instance_id": "n_media_info", "node_type": "source-media-info", "version": to},
        ],
    }


def store(records: dict[int, dict]):
    return lambda v: {"snapshot": json.dumps(records[v])} if v in records else None


def test_a_deploy_snapshot_is_its_own_graph():
    get = store({1: {"configuration": GRAPH, "compiler_manifest": {}}})
    assert resolve_version_graph(get, 1) == GRAPH


def test_an_audit_record_is_not_a_graph():
    assert graph_of(adoption("1.0.1")) is None


def test_an_adoption_version_is_the_earlier_graph_with_its_pins():
    get = store({1: {"configuration": GRAPH}, 2: adoption("1.0.1")})
    got = resolve_version_graph(get, 2)
    assert got["edges"] == GRAPH["edges"]  # the shape that ran — connected
    versions = {n["instance_id"]: n["version"] for n in got["nodes"]}
    assert versions == {"n_trigger": "1.0.0", "n_media_info": "1.0.1"}


def test_pins_apply_oldest_first_across_several_audit_versions():
    # The live sequence on the reported pipeline: adopt, adopt, revert.
    revert = {
        "trigger": "node_patch",
        "outcome": "reverted_deploy_failed",
        "from": "1.0.2",
        "to": "1.0.1",
        "instances": ["n_media_info"],
    }
    get = store(
        {1: {"configuration": GRAPH}, 2: adoption("1.0.1"), 3: adoption("1.0.2"), 4: revert}
    )
    versions = {n["instance_id"]: n["version"] for n in resolve_version_graph(get, 3)["nodes"]}
    assert versions["n_media_info"] == "1.0.2"
    # A revert puts its instances back to `to`.
    at4 = resolve_version_graph(get, 4)
    assert at4["edges"] == GRAPH["edges"]
    assert {n["instance_id"]: n["version"] for n in at4["nodes"]}["n_media_info"] == "1.0.1"


def test_no_graph_anywhere_is_none_not_an_audit_dict():
    assert resolve_version_graph(store({1: adoption("1.0.1")}), 1) is None
    assert resolve_version_graph(store({}), 3) is None


def test_a_bare_configuration_is_accepted():
    assert resolve_version_graph(store({1: GRAPH}), 1) == GRAPH
