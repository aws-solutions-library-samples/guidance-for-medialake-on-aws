"""live-hour-interviews-incremental 1.5.0: the live speaker-turns lane (decision D17–).

The body contract: ``turns`` runs after ``materialize`` and writes the hour's
``audio.speaker-turns`` lane through ``turns_lane`` on its ``write`` route only; ``ack``
keeps ``materialize`` as its primary input and waits for both new steps; no node writes
``audio.transcript`` (the pipeline's own trigger), so the write namespaces and the trigger
namespaces never meet; every ``assign-hour-speakers`` step is 1.1.0, and the speakers step
carries the registry's ``policyRef``. The compiled checks live in
``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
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


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _edges(body: dict[str, Any]) -> list[tuple[str, str, str, bool]]:
    alias = {n["instanceId"]: n["alias"] for n in body["nodes"]}
    return [
        (alias[e["source"]], e["sourceHandle"], alias[e["target"]], bool(e["isPrimary"]))
        for e in body["edges"]
    ]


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


def test_the_manifest_declares_this_version() -> None:
    manifest = yaml.safe_load((resource_dir(PIPELINE, VERSION) / "manifest.yaml").read_text())
    assert manifest["spec"]["declared_version"] == VERSION
    assert manifest["spec"]["source"]["repo_path"].endswith(f"/{VERSION}")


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


def test_the_turns_step_reads_a_range_on_every_route() -> None:
    config = _nodes(_body())["turns"]["configuration"]
    assert config["headMs"] == "{{nodes.prepare.output.head_ms ?? null}}"
    assert config["closeHeadMs"] == "{{nodes.classify.output.head_ms ?? null}}"
    assert config["voicePersistence"] == "{{nodes.speakers_plan.output.voice_persistence ?? null}}"
    assert config["shadow"] == "${live_hour_shadow}"


def _trigger_namespaces(body: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for node in body["nodes"]:
        # Some long-shipped bodies predate the node `configuration` object (the
        # sports-review-main-pipeline 1.5.9 sketch); such a node has no trigger filter.
        detail = (node.get("configuration") or {}).get("detail_filter") or {}
        out |= set(detail.get("namespace") or [])
    return out


def _write_namespaces(body: dict[str, Any]) -> set[str]:
    return {
        str(n["configuration"].get("segmentsNamespace"))
        for n in body["nodes"]
        if n["nodeType"] == "update-asset-metadata"
    }


def test_no_node_writes_the_trigger_lane() -> None:
    body = _body()
    assert "audio.transcript" in _trigger_namespaces(body)
    writes = _write_namespaces(body)
    assert "audio.transcript" not in writes
    assert writes & _trigger_namespaces(body) == set()


def test_no_shipped_pipeline_triggers_on_speaker_turns() -> None:
    root = resource_dir(PIPELINE, VERSION).parents[1]
    for path in root.glob("*/*/body.json"):
        body = json.loads(path.read_text())
        assert "audio.speaker-turns" not in _trigger_namespaces(body), path
