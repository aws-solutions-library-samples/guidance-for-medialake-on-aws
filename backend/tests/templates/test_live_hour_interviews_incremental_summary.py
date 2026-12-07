"""live-hour-interviews-incremental 1.4.0: interview summaries.. 1.4.0 is 1.3.0 plus one step, ``summarize``
(``summarize-live-interview`` 1.0.0), between ``voice_store`` and ``materialize``, and one
variable, ``live_interview_summaries``, on by default. What is pinned: the summarize step
sits between the two and reads the decide step's actions, the speakers' transcript and the
summary prompt; materialize reads its actions; decide, ack and materialize run the node
versions that emit and apply the summary; nothing else of 1.3.0's body moved; package
2.3.0 installs 1.4.0 with the prompt. The compiled routes are checked in
``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
"""

from __future__ import annotations

import json
from typing import Any

import yaml

from tests.shipped_templates import resource_dir

PIPELINE = "live-hour-interviews-incremental"
VERSION = "1.0.0"
PREVIOUS = "1.0.0"
VARIABLE = "live_interview_summaries"
PROMPT = "interview-summary-live-prompt"


def _body(version: str = VERSION) -> dict[str, Any]:
    return json.loads((resource_dir(PIPELINE, version) / "body.json").read_text())


def _manifest(version: str = VERSION) -> dict[str, Any]:
    return yaml.safe_load((resource_dir(PIPELINE, version) / "manifest.yaml").read_text())


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _edges(body: dict[str, Any]) -> set[tuple[str, str, str, str]]:
    return {(e["source"], e["sourceHandle"], e["target"], e["targetHandle"]) for e in body["edges"]}


def _node_manifest(node_type: str, version: str) -> dict[str, Any]:
    root = resource_dir(PIPELINE, VERSION).parents[4] / "nodes"
    return json.loads((root / node_type / version / "node-manifest.json").read_text())


def test_the_variable_is_declared_on_by_default() -> None:
    variables = {v["name"]: v for v in _manifest()["spec"]["variables"]}
    declared = variables[VARIABLE]
    assert declared["type"] == "boolean" and declared["default"] is True
    assert declared["required"] is False


def test_summarize_announces_every_prompt_slot_it_fills_itself() -> None:
    # The node builds the whole slot map from the actions and the transcript, so the
    # pipeline has no ``slots`` map; without ``filledSlots`` the save-time binding check
    # (PIPE_020) refuses the pipeline for the required ``transcript`` slot.
    body = yaml.safe_load((resource_dir(PROMPT, "1.0.0") / "body.yaml").read_text())
    declared = {s["name"] for s in body["draft"]["slots"]}
    prompt = next(
        p
        for p in _node_manifest("summarize-live-interview", "1.0.0")["parameters"]
        if p["name"] == "prompt"
    )
    assert set(prompt["value_schema"]["filledSlots"]) == declared


def test_materialize_applies_the_summarized_actions() -> None:
    materialize = _nodes(_body())["materialize"]
    assert materialize["version"] == "1.0.0"
    assert materialize["configuration"]["actions"] == "{{nodes.summarize.output.pending_actions}}"


def test_decide_asks_for_summaries_and_ack_runs_the_same_version() -> None:
    nodes = _nodes(_body())
    assert nodes["decide"]["version"] == nodes["ack"]["version"] == "1.0.0"
    assert nodes["decide"]["configuration"]["summarizeInterviews"] == f"${{{VARIABLE}}}"
    params = {p["name"] for p in _node_manifest("reconcile-live-partition", "1.0.0")["parameters"]}
    assert "summarizeInterviews" in params
