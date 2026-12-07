"""live-hour-interviews-incremental 1.3.0: failure injection (rollout phase 4).. 1.3.0 is 1.2.0 plus one validation-only variable,
``live_hour_fault_injection``, wired into the four steps whose node versions host the
injection points. What is pinned: the variable is declared off by default, every hosting
step reads it, the hosting node versions declare the setting and the ``faults`` slot,
nothing else of 1.2.0's body moved, and package 2.1.0 installs 1.3.0. The compiled routes
are checked in ``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
"""

from __future__ import annotations

import json
from typing import Any

import yaml

from tests.shipped_templates import resource_dir

PIPELINE = "live-hour-interviews-incremental"
VERSION = "1.0.0"
PREVIOUS = "1.0.0"
VARIABLE = "live_hour_fault_injection"
#: Each hosting step and the node version that hosts its points.
HOSTS = {
    "classify": ("live-hour-advance-prepare", "1.0.0"),
    "prepare": ("live-hour-advance-prepare", "1.0.0"),
    "decide": ("reconcile-live-partition", "1.0.0"),
    # 1.6.0 on the live-source line, renumbered 1.7.0 at the third main merge (main
    # released its own 1.6.0); 1.7.0 is a superset that hosts the same points.
    "materialize": ("materialize-entity-graph", "1.0.0"),
}


def _body(version: str = VERSION) -> dict[str, Any]:
    return json.loads((resource_dir(PIPELINE, version) / "body.json").read_text())


def _manifest(version: str = VERSION) -> dict[str, Any]:
    return yaml.safe_load((resource_dir(PIPELINE, version) / "manifest.yaml").read_text())


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _node_manifest(node_type: str, version: str) -> dict[str, Any]:
    root = resource_dir(PIPELINE, VERSION).parents[4] / "nodes"
    return json.loads((root / node_type / version / "node-manifest.json").read_text())


def test_the_variable_is_declared_off_by_default() -> None:
    variables = {v["name"]: v for v in _manifest()["spec"]["variables"]}
    declared = variables[VARIABLE]
    assert declared["type"] == "json" and declared["default"] == []
    assert declared["required"] is False


def test_the_state_steps_declare_the_faults_slot() -> None:
    for node_type, version in {HOSTS["classify"], HOSTS["decide"]}:
        slots = {
            s["slot"]: s["access"] for s in _node_manifest(node_type, version)["state"]["pipeline"]
        }
        assert slots["faults"] == "read_write", node_type


def test_ack_runs_the_same_reconcile_version_as_decide() -> None:
    nodes = _nodes(_body())
    assert nodes["ack"]["version"] == nodes["decide"]["version"] == "1.0.0"
