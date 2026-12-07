"""live-hour-interviews-incremental 1.8.0: the window run in parallel, the close off its path.

The compiled layout (three ``Wave_`` stages) is checked in
``tests/pipelines/test_live_hour_pipelines_compile.py``; these pin the body: the settings,
the node versions, the edges of the target layout and the configs that moved.
"""

from __future__ import annotations

import json
from typing import Any

from tests.shipped_templates import resource_dir

PIPELINE = "live-hour-interviews-incremental"
VERSION = "1.0.0"


def _body() -> dict[str, Any]:
    return json.loads((resource_dir(PIPELINE, VERSION) / "body.json").read_text())


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["alias"]: n for n in body["nodes"]}


def _edges(body: dict[str, Any]) -> set[tuple[str, str, str]]:
    alias = {n["instanceId"]: n["alias"] for n in body["nodes"]}
    return {(alias[e["source"]], e["sourceHandle"], alias[e["target"]]) for e in body["edges"]}


def test_parallel_branches_and_coalescing_are_on() -> None:
    settings = _body()["settings"]
    assert settings["parallelBranches"] is True
    assert settings["state"]["singleFlight"] is True
    assert settings["state"]["coalesce"] == {"eventTypes": ["AssetMetadataUpdated"]}


def test_the_steps_are_the_new_versions() -> None:
    nodes = _nodes(_body())
    expected = {
        "analyze_frame": "1.0.0",
        "read_lower_thirds": "1.0.0",
        "speakers_plan": "1.0.0",
        "speakers": "1.0.0",
        "voice_match": "1.0.0",
        "turns": "1.0.0",
        "relabel": "1.0.0",
        # merge-onscreen-names 1.6.0 on the live-source line, renumbered 1.11.0 at the
        # third main merge (main released its own 1.3.0-1.7.0).
        "names": "1.0.0",
        "decide": "1.0.0",
        "ack": "1.0.0",
        "story_ack": "1.0.0",
        "pending": "1.0.0",
        "post_ack": "1.0.0",
        "summarize": "1.0.0",
        "story_summarize": "1.0.0",
        "classify": "1.0.0",
        "prepare": "1.0.0",
    }
    assert {a: nodes[a]["version"] for a in expected} == expected


def test_the_frame_reads_run_at_low_effort() -> None:
    nodes = _nodes(_body())
    assert nodes["analyze_frame"]["configuration"]["reasoningEffort"] == "low"
    assert nodes["read_lower_thirds"]["configuration"]["reasoningEffort"] == "low"


def test_one_target_per_routed_outcome() -> None:
    body = _body()
    routed: dict[tuple[str, str], set[str]] = {}
    for source, handle, target in _edges(body):
        routed.setdefault((source, handle), set()).add(target)
    for key in [("decide", h) for h in ("live", "shadow", "done", "skip", "stories")] + [
        ("ack", h) for h in ("apply", "finalized", "closed")
    ]:
        assert len(routed.get(key, set())) == 1, key


def test_the_verbatim_card_reading_is_a_person_alias() -> None:
    collect = _nodes(_body())["entities"]["configuration"]["collect"]
    person = next(c for c in collect if c["key"] == "person")
    assert "name_on_screen_verbatim" in person["aliasPaths"]
