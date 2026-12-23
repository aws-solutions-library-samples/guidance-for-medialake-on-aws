"""The skills plugin against the real, pinned Strands (amendment 2026-11-10).

The runtime suite runs with a stub ``strands`` (conftest.py); these checks need the
real ``AgentSkills`` and ``Skill``, so they skip under the stub and run in the
pinned environment (``make test-agent-runtime``, requirements.txt).
"""

from __future__ import annotations

import asyncio

import pytest

strands = pytest.importorskip("strands")
if getattr(strands, "__file__", None) is None:
    pytest.skip(
        "the stub strands has no AgentSkills; run with requirements.txt", allow_module_level=True
    )

import skills_runtime  # noqa: E402
from test_skills_runtime import _CONTEXT  # noqa: E402


def test_skills_become_strands_skills_with_tools_marked():
    from strands import Skill

    skills = skills_runtime.strands_skills(_CONTEXT)
    assert [s.name for s in skills] == ["asset-discovery", "pipeline-authoring"]
    first = skills[0]
    assert isinstance(first, Skill)
    assert first.description.startswith("Find assets")
    assert "Call search_assets first." in first.instructions
    # The reply lists the references and which requested tools this run has.
    assert "references/filters.md" in first.instructions
    assert "read_skill_reference" in first.instructions
    assert "medialake-api___search_assets (available)" in first.instructions
    assert "medialake-api___delete_asset (not available in this chat)" in first.instructions
    assert first.allowed_tools == ["medialake-api___search_assets"]
    assert skills[1].metadata["skillId"] == "sk-b"


def test_no_skills_no_plugin():
    assert skills_runtime.plugins_for({"agentVersion": {"skills": []}}) == []
    (plugin,) = skills_runtime.plugins_for(_CONTEXT)
    from strands import AgentSkills

    assert isinstance(plugin, AgentSkills)


def test_the_plugin_activates_from_memory():
    """The real plugin returns our instructions and needs no filesystem."""
    from strands import Agent

    plugin = skills_runtime.plugins_for(_CONTEXT)[0]

    class Ctx:
        agent = Agent(tools=[], plugins=[plugin], callback_handler=None)

    reply = asyncio.run(plugin.skills._tool_func("asset-discovery", Ctx()))
    assert "Call search_assets first." in reply
    assert "Location:" not in reply
