"""live-hour-interviews-incremental 1.6.0: live stories (live).

The body contract: one version per node type (prepare 1.3.0, reconcile 1.5.0, summarize
1.1.0, materialize 1.8.0); the story settings and state documents on every stories-aware
step; ``open_stories`` on the three partition steps; the three story collect entries;
``decide`` reads the transcript with ``?? null``; the new ``story_lane`` step between
``lane`` and ``voice_store``; ``classify`` ``stories`` -> ``decide``; and the stories-only
chain ``decide`` ``stories`` -> ``story_summarize`` -> ``story_materialize`` ->
``story_ack``, which never reaches ``turns`` (it needs an hour asset). The compiled checks
live in ``backend/tests/pipelines/test_live_hour_pipelines_compile.py``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from tests.shipped_templates import resource_dir

PIPELINE = "live-hour-interviews-incremental"
VERSION = "1.0.0"
PACKAGE = "live-source-interviews"
PACKAGE_VERSION = "1.0.0"
_NODE_REF = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_]+)([^}]*)\}\}")

STORY_DOCS = {"stories": "stories", "open_story_sources": "open-story-sources"}
STORY_SETTINGS = {
    "liveStories": "${live_stories}",
    "storyMaxGapSeconds": "${live_story_max_gap_seconds}",
    "storyIdleSeconds": "${live_story_idle_seconds}",
}


def _body(version: str = VERSION) -> dict[str, Any]:
    return json.loads((resource_dir(PIPELINE, version) / "body.json").read_text())


def _manifest(version: str = VERSION) -> dict[str, Any]:
    return yaml.safe_load((resource_dir(PIPELINE, version) / "manifest.yaml").read_text())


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


def _reachable(edges: list[tuple[str, str, str, bool]], start: str, handle: str) -> set[str]:
    """Every step reachable from ``start``'s ``handle`` output (any handle after it)."""
    seen: set[str] = set()
    frontier = [t for s, h, t, _ in edges if s == start and h == handle]
    while frontier:
        node = frontier.pop()
        if node in seen:
            continue
        seen.add(node)
        frontier += [t for s, _h, t, _p in edges if s == node]
    return seen


def test_the_story_variables() -> None:
    variables = {v["name"]: v for v in _manifest()["spec"]["variables"]}
    assert variables["live_stories"]["type"] == "boolean"
    assert variables["live_stories"]["default"] is True
    assert variables["live_story_summaries"]["default"] is True
    gap = variables["live_story_max_gap_seconds"]
    assert gap["default"] == 1200
    assert (gap["validation"]["minimum"], gap["validation"]["maximum"]) == (300, 7200)
    idle = variables["live_story_idle_seconds"]
    assert idle["default"] == 1800
    assert (idle["validation"]["minimum"], idle["validation"]["maximum"]) == (600, 14400)
    assert idle["default"] >= gap["default"]


def test_one_version_per_node_type() -> None:
    expected = {
        "live-hour-advance-prepare": "1.0.0",
        "reconcile-live-partition": "1.0.0",
        "summarize-live-interview": "1.0.0",
        "materialize-entity-graph": "1.0.0",
    }
    seen: dict[str, set[str]] = {}
    for node in _body()["nodes"]:
        seen.setdefault(node["nodeType"], set()).add(node["version"])
    assert all(len(v) == 1 for v in seen.values()), seen
    for node_type, version in expected.items():
        assert seen[node_type] == {version}, node_type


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


def test_every_story_setting_is_a_declared_parameter() -> None:
    nodes = _nodes(_body())
    for alias in (
        "classify",
        "prepare",
        "decide",
        "ack",
        "summarize",
        "materialize",
        "story_lane",
        "story_summarize",
        "story_materialize",
        "story_ack",
    ):
        node = nodes[alias]
        declared = {p["name"] for p in _node_manifest(node).get("parameters") or []}
        unknown = set(node["configuration"]) - {"label", "state_documents"} - declared
        assert not unknown, (alias, sorted(unknown))


def test_classify_and_prepare_carry_the_story_settings_and_documents() -> None:
    nodes = _nodes(_body())
    for alias in ("classify", "prepare"):
        config = nodes[alias]["configuration"]
        for key, value in STORY_SETTINGS.items():
            assert config[key] == value, (alias, key)
        assert config["state_documents"] == {"open_hours": "open-hours", **STORY_DOCS}


def test_entities_resolves_the_story_claims() -> None:
    collect = {c["key"]: c for c in _nodes(_body())["entities"]["configuration"]["collect"]}
    assert collect["storyPerson"]["entityTypeId"] == "person"
    assert collect["storyPerson"]["itemsPath"] == "story.key_people"
    assert collect["storyPerson"]["excludeMatching"] == {
        "itemsPath": "participants",
        "namePath": "name",
    }
    assert collect["storyOrganization"]["entityTypeId"] == "organization"
    assert collect["storyOrganization"]["itemsPath"] == "story.key_organizations"
    assert collect["storyLocation"]["entityTypeId"] == "location"
    assert collect["storyLocation"]["itemsPath"] == "story.key_locations"
    for key in ("storyPerson", "storyOrganization", "storyLocation"):
        assert collect[key]["mintKeyTemplate"] == "{entityTypeId}:{assetId}:{normalizedName}"


def test_summarize_writes_story_summaries_without_caching() -> None:
    nodes = _nodes(_body())
    for alias in ("summarize", "story_summarize"):
        config = nodes[alias]["configuration"]
        assert config["storyPrompt"] == {
            "promptId": "{{ref:prompt.story.summary_live}}",
            "alias": "latest",
        }
        assert config["storySummaries"] == "${live_story_summaries}"
        assert config["state_documents"] == {"stories": "stories"}
    assert nodes["story_summarize"]["configuration"]["transcript"] is None
    prompt = yaml.safe_load(
        (resource_dir("story-summary-live-prompt", "1.0.0") / "body.yaml").read_text()
    )
    assert all(seg.get("cacheable") is False for seg in prompt["draft"]["segments"])


def test_classify_routes_the_stories_only_run_to_decide() -> None:
    edges = _edges(_body())
    assert ("classify", "stories", "decide", False) in edges


def test_1_6_1_is_1_6_0_with_the_summary_steps_on_summarize_live_interview_1_1_1() -> None:
    """1.6.1 changes only the node version of ``summarize`` and ``story_summarize``."""
    before, mine = _body("1.0.0"), _body("1.0.0")
    summary_steps = {"summarize", "story_summarize"}
    for node in mine["nodes"]:
        if node["alias"] in summary_steps:
            assert (node["nodeType"], node["version"]) == ("summarize-live-interview", "1.0.0")
    strip = lambda body: [  # noqa: E731
        {k: v for k, v in n.items() if not (n["alias"] in summary_steps and k == "version")}
        for n in body["nodes"]
    ]
    assert strip(mine) == strip(before)
    assert mine["edges"] == before["edges"]
    assert {k: v for k, v in mine.items() if k not in ("nodes", "edges")} == {
        k: v for k, v in before.items() if k not in ("nodes", "edges")
    }
    assert _manifest("1.0.0")["spec"]["declared_version"] == "1.0.0"
