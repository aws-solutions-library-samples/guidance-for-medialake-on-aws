"""live-hour-interviews-incremental 1.2.0: live entities and the finalize backstop.

Rollout phase 3. The body
contract: three triggers including the hourly finalize sweep, the sweep re-drives through
requeue-self under PIPE_041's guard, classify's and prepare's close reach the reconcile step
without a model, the live path writes the lane, the entity actions and acknowledges, a
finalize validates against one whole-hour partition and seals, and one shadow variable
drives both the reconcile step and the entity resolution. The compiled routes are checked
in ``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from tests.shipped_templates import resource_dir

PIPELINE = "live-hour-interviews-incremental"
VERSION = "1.0.0"
_NODE_REF = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_]+)([^}]*)\}\}")


def _body() -> dict[str, Any]:
    return json.loads((resource_dir(PIPELINE, VERSION) / "body.json").read_text())


def _manifest() -> dict[str, Any]:
    return yaml.safe_load((resource_dir(PIPELINE, VERSION) / "manifest.yaml").read_text())


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _edges(body: dict[str, Any]) -> set[tuple[str, str, str]]:
    alias = {n["instanceId"]: n["alias"] for n in body["nodes"]}
    return {(alias[e["source"]], e["sourceHandle"], alias[e["target"]]) for e in body["edges"]}


def _node_manifest(node: dict[str, Any]) -> dict[str, Any]:
    root = resource_dir(PIPELINE, VERSION).parents[4] / "nodes"
    return json.loads(
        (root / node["nodeType"] / node["version"] / "node-manifest.json").read_text()
    )


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def test_every_node_reference_names_a_step_and_an_output_it_produces() -> None:
    body = _body()
    nodes = _nodes(body)
    for node in body["nodes"]:
        for text in _strings(node["configuration"]):
            for alias, first, _rest in _NODE_REF.findall(text):
                assert alias in nodes, f"{node['alias']} references undeclared step {alias}"
                declared = {
                    re.split(r"[.\[]", field["path"])[0]
                    for output in (_node_manifest(nodes[alias]).get("connections") or {}).get(
                        "outputs"
                    )
                    or []
                    for field in output.get("output_schema") or []
                }
                if declared:
                    assert first in declared, (node["alias"], text, sorted(declared))


def test_every_edge_names_real_handles() -> None:
    body = _body()
    by_id = {n["instanceId"]: n for n in body["nodes"]}
    for edge in body["edges"]:
        source, target = by_id[edge["source"]], by_id[edge["target"]]
        if source["category"] != "trigger":
            outputs = {o["name"] for o in _node_manifest(source)["connections"]["outputs"]}
            assert edge["sourceHandle"] in outputs, edge["id"]
        inputs = {i["name"] for i in _node_manifest(target)["connections"]["inputs"]}
        assert edge["targetHandle"] in inputs, edge["id"]


def test_the_steps_are_the_new_versions() -> None:
    nodes = _nodes(_body())
    expected = {
        "classify": ("live-hour-advance-prepare", "1.0.0"),
        "prepare": ("live-hour-advance-prepare", "1.0.0"),
        "decide": ("reconcile-live-partition", "1.0.0"),
        "ack": ("reconcile-live-partition", "1.0.0"),
        "finalize_sweep": ("schedule-trigger", "1.0.0"),
        "redrive": ("requeue-self", "1.0.0"),
        "lane": ("update-asset-metadata", "1.0.0"),
        "seal": ("append-window-filmstrip", "1.0.0"),
        "materialize": ("materialize-entity-graph", "1.0.0"),
        "entities": ("collect-entities", "1.0.0"),
    }
    for alias, pair in expected.items():
        assert (nodes[alias]["nodeType"], nodes[alias]["version"]) == pair, alias


def test_the_close_reaches_the_reconcile_step_without_a_model() -> None:
    edges = _edges(_body())
    assert ("classify", "close", "decide") in edges
    assert ("prepare", "close", "decide") in edges
    decide = _nodes(_body())["decide"]["configuration"]
    # On the close route the partition steps never ran: every reference to them defaults.
    for key in ("headMs", "finalize", "partitionAttempts", "speakers", "lookup"):
        assert "??" in decide[key], key


def test_one_shadow_variable_drives_the_reconcile_and_the_entity_resolution() -> None:
    nodes = _nodes(_body())
    assert nodes["decide"]["configuration"]["shadow"] == "${live_hour_shadow}"
    assert nodes["entities"]["configuration"]["resolveOnly"] == "${live_hour_shadow}"
    variables = {v["name"]: v for v in _manifest()["spec"]["variables"]}
    assert variables["live_hour_shadow"]["type"] == "boolean"
    assert variables["live_hour_shadow"]["default"] is False
    assert variables["live_hour_stall_close_seconds"]["default"] == 7200


def test_validation_partitions_the_whole_hour_itself() -> None:
    validate = _nodes(_body())["validate"]["configuration"]
    assert validate["reference"] == "partition"
    assert validate["prompt"]["promptId"] == "{{ref:prompt.dialogue.extraction}}"
