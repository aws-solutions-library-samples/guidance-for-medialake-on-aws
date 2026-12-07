"""Skills on demand for the interface agent (amendment 2026-11-10).

The run's C2 context lists its pinned skills. Each becomes a Strands ``Skill`` in
the ``AgentSkills`` plugin, which puts only each skill's name and description in
the system prompt and returns the instructions when the model calls the
``skills`` tool (progressive disclosure, as the Agent Skills specification and
AgentCore describe it). Nothing is written to disk: the skills are ``Skill``
objects, and reference files are served from the context by
``read_skill_reference``.

A skill's requested tools are a request, never a grant. The
activation reply says which of them this run has, so the model does not plan
around a tool it cannot call.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: The plugin's activation tool and the reference reader: local to the runtime,
#: never gateway tools.
SKILLS_TOOL = "skills"
REFERENCE_TOOL = "read_skill_reference"
LOCAL_TOOL_NAMES = frozenset({SKILLS_TOOL, REFERENCE_TOOL})


def context_skills(context: dict[str, Any]) -> list[dict[str, Any]]:
    """The run's skills from the C2 context, those with a name and instructions."""
    version = context.get("agentVersion") or {}
    return [
        s
        for s in version.get("skills") or []
        if isinstance(s, dict) and s.get("name") and str(s.get("instructions") or "").strip()
    ]


def _allowed(context: dict[str, Any]) -> set[str]:
    return set((context.get("tools") or {}).get("allowedGatewayToolNames") or [])


def _activation_text(skill: dict[str, Any], allowed: set[str]) -> str:
    """The instructions the model gets on activation, with references and tools."""
    parts = [str(skill["instructions"]).strip()]
    refs = [r.get("path") for r in skill.get("references") or [] if isinstance(r, dict)]
    if refs:
        parts.append(
            "Reference files (read one with "
            f"{REFERENCE_TOOL}, giving skill_name={skill['name']!r} and its path):\n"
            + "\n".join(f"- {p}" for p in refs)
        )
    requested = list(skill.get("requestedToolIds") or [])
    if requested:
        lines = [
            f"- {t} ({'available' if t in allowed else 'not available in this chat'})"
            for t in requested
        ]
        parts.append("Tools this skill uses:\n" + "\n".join(lines))
    return "\n\n".join(parts)


def strands_skills(context: dict[str, Any]) -> list[Any]:
    """Strands ``Skill`` objects for the run's skills (in memory, no filesystem)."""
    from strands import Skill  # noqa: PLC0415 - the runtime's pinned strands

    allowed = _allowed(context)
    return [
        Skill(
            name=str(s["name"]),
            description=str(s.get("description") or s["name"]),
            instructions=_activation_text(s, allowed),
            allowed_tools=[t for t in s.get("requestedToolIds") or [] if t in allowed] or None,
            metadata={
                "skillId": str(s.get("skillId") or ""),
                "version": str(s.get("version") or ""),
                "source": str(s.get("source") or "version"),
            },
        )
        for s in context_skills(context)
    ]


def plugins_for(context: dict[str, Any]) -> list[Any]:
    """The ``AgentSkills`` plugin for the run, or none when it has no skills."""
    skills = strands_skills(context)
    if not skills:
        return []
    from strands import AgentSkills  # noqa: PLC0415

    return [AgentSkills(skills=skills)]


def reference_reader(context: dict[str, Any]) -> Callable[..., str]:
    """``(skill_name, path) -> content`` over the context's reference files."""
    files = {
        (str(s["name"]), str(r.get("path"))): str(r.get("content") or "")
        for s in context_skills(context)
        for r in s.get("references") or []
        if isinstance(r, dict)
    }

    def read(skill_name: str, path: str) -> str:
        found = files.get((skill_name, path))
        if found is None:
            return f"Reference {path} of skill {skill_name} was not found."
        return found

    return read


def reference_tool(context: dict[str, Any]) -> Any:
    """The ``read_skill_reference`` tool, or None when no skill has references."""
    if not any(s.get("references") for s in context_skills(context)):
        return None
    from strands import tool  # noqa: PLC0415

    read = reference_reader(context)

    @tool
    def read_skill_reference(skill_name: str, path: str) -> str:
        """Read a reference file of an activated skill.

        Args:
            skill_name: The skill's name, as listed in your available skills.
            path: The file's path, for example references/guide.md.
        """
        return read(skill_name, path)

    return read_skill_reference


def skill_for_name(context: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The context skill with ``name``, for reporting an activation."""
    return next((s for s in context_skills(context) if s.get("name") == name), None)
