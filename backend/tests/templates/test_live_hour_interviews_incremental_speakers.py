"""live-hour-interviews-incremental 1.1.0: hour speakers and stored voiceprints (shadow).

Rollout phase 2. The body contract: the
speaker steps run between ``prepare`` and the frames, every step that reads the tail reads
the speaker step's relabelled tail, the voiceprint steps run only on the plan step's
``voice`` route, cross-hour matching only on the assign step's ``match`` route, and the
shadow path stores the selected voiceprints, binds them and acknowledges, writing no
interview, link or lane. The compiled checks live in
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


def _manifest(version: str = VERSION) -> dict[str, Any]:
    return yaml.safe_load((resource_dir(PIPELINE, version) / "manifest.yaml").read_text())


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
    assert checked > 40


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
        "speakers_plan": ("assign-hour-speakers", "1.0.0"),
        "speakers": ("assign-hour-speakers", "1.0.0"),
        "voice_match": ("assign-hour-speakers", "1.0.0"),
        "voice_stage": ("stage-media-range", "1.0.0"),
        "voice_submit": ("voice-embed-submit", "1.0.0"),
        "voice": ("voice-embed", "1.0.0"),
        "entities": ("collect-entities", "1.0.0"),
        "decide": ("reconcile-live-partition", "1.0.0"),
        "voice_store": ("store-embeddings", "1.0.0"),
        "materialize": ("materialize-entity-graph", "1.0.0"),
        "ack": ("reconcile-live-partition", "1.0.0"),
    }
    for alias, pair in expected.items():
        assert (nodes[alias]["nodeType"], nodes[alias]["version"]) == pair, alias
    assert [
        nodes[a]["configuration"]["step"] for a in ("speakers_plan", "speakers", "voice_match")
    ] == [
        "plan",
        "assign",
        "match",
    ]


def test_the_mode_follows_the_tenant_switch_by_default() -> None:
    variables = {v["name"]: v for v in _manifest()["spec"]["variables"]}
    mode = variables["live_hour_speaker_mode"]
    assert mode["default"] == "auto"
    assert mode["enum"] == ["auto", "voiceprint", "model_hint", "window"]
    assert _nodes(_body())["speakers_plan"]["configuration"]["speakers"] == (
        "${live_hour_speaker_mode}"
    )


def test_the_stretch_is_staged_as_wav_cut_to_the_stretch_and_voiceprinted_by_reference() -> None:
    nodes = _nodes(_body())
    stage = nodes["voice_stage"]["configuration"]
    assert (stage["stage"], stage["audioFormat"], stage["alignAudioToRange"]) == (
        "audio",
        "wav",
        True,
    )
    assert stage["rangeSeconds"] == "{{nodes.speakers_plan.output.range_seconds}}"
    submit = nodes["voice_submit"]["configuration"]
    assert submit["audioUri"] == "{{nodes.voice_stage.output.audio.uri}}"
    assert submit["utterances"] == "{{nodes.speakers_plan.output.sentences}}"
    assert submit["overlapRegions"] == []
    speakers = nodes["speakers"]["configuration"]
    assert speakers["embeddings"] == "{{nodes.voice.output.embeddings_artifact ?? null}}"
    assert speakers["utterances"] == "{{nodes.speakers_plan.output.utterances}}"
