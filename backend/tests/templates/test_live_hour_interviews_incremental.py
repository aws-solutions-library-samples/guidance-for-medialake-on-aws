"""live-hour-interviews-incremental 1.0.0, the shadow phase.

One short run per committed transcript window of a live hour, grouped by the hour asset in
pipeline state. The body contract: the two triggers start the same first step, the chain
runs order, the partition and its guard send one request, the reconcile
step is in shadow mode, and nothing in the body writes an entity or a lane. The compiled
checks live in ``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from domain.substitution import substitute

from tests.shipped_templates import resource_dir

PIPELINE = "live-hour-interviews-incremental"
VERSION = "1.0.0"
HOUR_PIPELINE = ("news-interview-lower-third-live-pipeline", "1.0.0")
LIVE_PROMPT = "{{ref:prompt.dialogue.extraction_live}}"
WHOLE_HOUR_PROMPT = "{{ref:prompt.dialogue.extraction}}"

_NODE_REF = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_]+)([^}]*)\}\}")


def _body() -> dict[str, Any]:
    return json.loads((resource_dir(PIPELINE, VERSION) / "body.json").read_text())


def _manifest(resource: str = PIPELINE, version: str = VERSION) -> dict[str, Any]:
    return yaml.safe_load((resource_dir(resource, version) / "manifest.yaml").read_text())


def _variables(resource: str = PIPELINE, version: str = VERSION) -> dict[str, dict[str, Any]]:
    return {v["name"]: v for v in _manifest(resource, version)["spec"]["variables"]}


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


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


def _edges(body: dict[str, Any]) -> set[tuple[str, str, str]]:
    alias = {n["instanceId"]: n["alias"] for n in body["nodes"]}
    return {(alias[e["source"]], e["sourceHandle"], alias[e["target"]]) for e in body["edges"]}


def test_every_node_reference_names_a_step_and_an_output_it_produces() -> None:
    body = _body()
    nodes = _nodes(body)
    checked = 0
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
                checked += 1
    assert checked > 20


def test_substitution_gives_numbers_where_numbers_are_read() -> None:
    defaults = {
        name: decl["default"]
        for name, decl in _variables().items()
        if decl.get("substitute_into", "body") == "body"
    }
    body = substitute(_body(), defaults)
    assert body["settings"]["maxConcurrentExecutions"] == 50
    nodes = _nodes(body)
    assert nodes["extract_frames"]["configuration"]["maxFramesPerWindow"] == 5
    assert nodes["extract_frames"]["configuration"]["maxFrames"] == 100
    assert nodes["partition_guard"]["configuration"]["maxRetries"] == 2
    assert nodes["coverage"]["configuration"]["maxWaitSeconds"] == 600


def test_the_frame_cap_fits_the_frame_fan_out() -> None:
    cap = _variables()["live_lower_third_max_frames_per_run"]["validation"]["maximum"]
    assert cap <= _nodes(_body())["map_read"]["configuration"]["max_iterations"]
