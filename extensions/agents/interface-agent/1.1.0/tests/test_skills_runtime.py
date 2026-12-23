"""Skills load on demand (amendment 2026-11-10).

The runtime no longer pastes skill bodies into the system prompt. Each C2 skill
becomes a Strands ``Skill`` in the ``AgentSkills`` plugin, which shows only the
name and description and returns the instructions when the model calls the
``skills`` tool. Reference files are read from the run's own context with
``read_skill_reference``, never from the filesystem. The activation reply names
the skill's requested tools this run actually has. The recorder reports each
activation as ``SkillActivated``.
"""

from __future__ import annotations

import json

import fabric_run
import pytest
import skills_runtime
from c2_client import C2Client
from run_redactor import RunRedactor
from test_ingest import Transport

_SKILLS = [
    {
        "skillId": "sk-a",
        "name": "asset-discovery",
        "description": "Find assets. Use when the user asks to find or inspect assets.",
        "version": "2",
        "digest": "sha256:a",
        "instructions": "Call search_assets first.",
        "references": [{"path": "references/filters.md", "content": "Filter by type."}],
        "requestedToolIds": ["medialake-api___search_assets", "medialake-api___delete_asset"],
        "source": "version",
    },
    {
        "skillId": "sk-b",
        "name": "pipeline-authoring",
        "description": "Build pipelines. Use when the user asks to create or edit a workflow.",
        "version": "1",
        "digest": "sha256:b",
        "instructions": "Inspect nodes before you propose a change.",
        "references": [],
        "requestedToolIds": [],
        "source": "assignment",
    },
]
_CONTEXT = {
    "agentVersion": {"instructions": "You help with media.", "skills": _SKILLS},
    "tools": {"allowedGatewayToolNames": ["medialake-api___search_assets"]},
}


def test_the_prompt_carries_no_skill_bodies():
    prompt = fabric_run.system_prompt(_CONTEXT, fallback="DEFAULT")
    assert prompt.startswith("You help with media.")
    assert "Call search_assets first." not in prompt
    assert "## Your skills" not in prompt


def test_reading_a_reference():
    assert skills_runtime.reference_tool(_CONTEXT) is not None
    fn = skills_runtime.reference_reader(_CONTEXT)
    assert fn(skill_name="asset-discovery", path="references/filters.md") == "Filter by type."
    assert "not found" in fn(skill_name="asset-discovery", path="references/missing.md").lower()
    assert "not found" in fn(skill_name="nope", path="references/filters.md").lower()
    assert skills_runtime.reference_tool({"agentVersion": {"skills": [_SKILLS[1]]}}) is None


def _recorder():
    transport = Transport()
    c2 = C2Client(transport, "run-1", redactor=RunRedactor(), clock=lambda: "2026-11-10T00:00:00Z")
    c2.fetch_context("tok-123456")
    return fabric_run.AgUiRecorder(c2, model_profile_id="mp-1", skills=_SKILLS), transport


def test_an_activation_is_reported():
    recorder, transport = _recorder()
    for event in (
        {"type": "TOOL_CALL_START", "toolCallId": "c1", "toolCallName": "skills"},
        {
            "type": "TOOL_CALL_ARGS",
            "toolCallId": "c1",
            "delta": json.dumps({"skill_name": "asset-discovery"}),
        },
        {"type": "TOOL_CALL_END", "toolCallId": "c1"},
        {"type": "TOOL_CALL_START", "toolCallId": "c2", "toolCallName": "skills"},
        {
            "type": "TOOL_CALL_ARGS",
            "toolCallId": "c2",
            "delta": json.dumps({"skill_name": "unknown"}),
        },
        {"type": "TOOL_CALL_END", "toolCallId": "c2"},
    ):
        recorder.observe(event)
    recorder.finish()
    activated = [e for b in transport.batches for e in b["events"] if e["type"] == "SkillActivated"]
    assert [e["payload"] for e in activated] == [
        {"skillId": "sk-a", "name": "asset-discovery", "version": "2"}
    ]


@pytest.mark.parametrize("name", ["skills", "read_skill_reference"])
def test_skill_tools_are_local_not_gateway_tools(name):
    assert name in skills_runtime.LOCAL_TOOL_NAMES
