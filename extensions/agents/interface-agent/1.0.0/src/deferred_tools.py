"""Load a skill's specialised tools when the skill is opened, not on every model call.

Every tool definition the model is offered is sent with every model call. With all 56
Media Lake gateway tools offered, the definitions alone were about 18k input tokens per
call, and a graph question takes four or five calls (measured on a test deployment: 90k to 140k input
tokens per turn). Most of those tools serve one skill: prompt editing and node lookups
for pipeline-authoring, run records and logs for pipeline-troubleshooting, the graph
tools for graph-search.

So the model is offered:

* the **core** tools (below), which the agent's own instructions use directly;
* every allowed tool that no skill requests (a new gateway tool is never hidden just
  because no skill knows it yet);
* the tools it already called earlier in this conversation, and every tool of a skill
  it opened earlier (each turn is a new run, and the model does not reopen a skill it
  already read, so a skill's tools must stay offered once it is open);

and a skill's other requested tools are registered when the model opens that skill with
the ``skills`` tool. A deferred tool the model calls by name anyway is resolved at call
time, so deferring only changes what is advertised, never what may run: the allowed set
(the run's pinned ceiling) is unchanged and is still enforced by the gateway.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

logger = logging.getLogger("interface-agent.tools")

#: The gateway prefix on every Media Lake tool name.
_PREFIX = "medialake-api___"

#: Tools the interface instructions use without opening a skill. Asset discovery is
#: the common case, and the gated writes the instructions tell the model to call
#: directly (update_asset_details, run_workflow_on_asset) must not need a skill first.
CORE_TOOLS: frozenset[str] = frozenset(
    _PREFIX + name
    for name in (
        "search_assets",
        "get_asset",
        "list_asset_segments",
        "resolve_refs",
        "get_playback",
        "show_assets",
        "get_context",
        "list_entities",
        "get_entity",
        "update_asset",
        "update_asset_details",
        "list_pipelines",
        "get_pipeline",
        "find_runnable_workflows",
        "run_workflow_on_asset",
    )
)

SKILLS_TOOL = "skills"


def _name(tool: Any) -> str:
    return str(getattr(tool, "tool_name", "") or "")


def split_tools(
    tools: Iterable[Any],
    skills: Iterable[dict[str, Any]],
    used: Iterable[str] = (),
    opened_skills: Iterable[str] = (),
) -> tuple[list[Any], dict[str, Any], dict[str, list[str]]]:
    """``(offered, deferred_by_name, deferred_names_by_skill)``.

    ``tools`` are the run's allowed gateway tools. A tool is deferred only when a skill
    requests it, it is not core, and the conversation has not used it. ``offered`` keeps
    the input order, so the tool block (and its prompt cache) is stable across turns.
    """
    requested: dict[str, list[str]] = {}
    for skill in skills:
        name = str(skill.get("name") or "")
        for tool_name in skill.get("requestedToolIds") or []:
            requested.setdefault(str(tool_name), []).append(name)
    opened = set(opened_skills)
    used_set = set(used) | {
        str(t)
        for skill in skills
        if str(skill.get("name") or "") in opened
        for t in skill.get("requestedToolIds") or []
    }

    offered: list[Any] = []
    deferred: dict[str, Any] = {}
    by_skill: dict[str, list[str]] = {}
    for tool in tools:
        name = _name(tool)
        if name in requested and name not in CORE_TOOLS and name not in used_set:
            deferred[name] = tool
            for skill_name in requested[name]:
                by_skill.setdefault(skill_name, []).append(name)
        else:
            offered.append(tool)
    return offered, deferred, by_skill


def _calls(messages: Iterable[Any]) -> Iterable[tuple[str, Any]]:
    """``(name, arguments)`` for every tool call in AG-UI messages (dicts or objects)."""
    for message in messages or []:
        calls = (
            message.get("toolCalls") or message.get("tool_calls")
            if isinstance(message, dict)
            else getattr(message, "tool_calls", None)
        ) or []
        for call in calls:
            function = (
                call.get("function") if isinstance(call, dict) else getattr(call, "function", None)
            )
            if isinstance(function, dict):
                name, arguments = function.get("name"), function.get("arguments")
            else:
                name = getattr(function, "name", None)
                arguments = getattr(function, "arguments", None)
            if name:
                yield str(name), arguments


def tool_names_in_messages(messages: Iterable[Any]) -> set[str]:
    """Tool names the conversation already called."""
    return {name for name, _ in _calls(messages)}


def skills_opened_in_messages(messages: Iterable[Any]) -> set[str]:
    """Skills the conversation already opened with the ``skills`` tool."""
    opened: set[str] = set()
    for name, arguments in _calls(messages):
        if name != SKILLS_TOOL:
            continue
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                continue
        skill = arguments.get("skill_name") if isinstance(arguments, dict) else None
        if skill:
            opened.add(str(skill))
    return opened


class DeferredToolLoader:
    """A Strands hook provider that registers deferred tools when they are needed.

    * After the ``skills`` tool opens a skill, that skill's deferred tools are registered
      on the agent, so the next model call offers them.
    * A deferred tool called before its skill was opened is registered and selected at
      call time instead of failing as an unknown tool.

    The event loop reads ``agent.tool_registry`` before every model call, so a tool
    registered here is offered from the next call on.
    """

    def __init__(self, deferred: dict[str, Any], by_skill: dict[str, list[str]]) -> None:
        self._deferred = dict(deferred)
        self._by_skill = {k: list(v) for k, v in by_skill.items()}
        self.loaded: list[str] = []

    def register_hooks(self, registry: Any, **_kwargs: Any) -> None:
        from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent  # noqa: PLC0415

        registry.add_callback(BeforeToolCallEvent, self.on_before_tool)
        registry.add_callback(AfterToolCallEvent, self.on_after_tool)

    def _register(self, agent: Any, name: str) -> Any | None:
        tool = self._deferred.get(name)
        if tool is None or agent is None:
            return None
        registry = getattr(agent, "tool_registry", None)
        if registry is None:
            return None
        if name not in getattr(registry, "registry", {}):
            try:
                registry.register_tool(tool)
            except ValueError:
                # Registered meanwhile (a parallel call): the registry already has it.
                return tool
            self.loaded.append(name)
            logger.info("Loaded deferred tool", extra={"tool": name})
        return tool

    def on_after_tool(self, event: Any) -> None:
        tool_use = getattr(event, "tool_use", None) or {}
        if tool_use.get("name") != SKILLS_TOOL:
            return
        skill_name = str((tool_use.get("input") or {}).get("skill_name") or "")
        for name in self._by_skill.get(skill_name, []):
            self._register(getattr(event, "agent", None), name)

    def on_before_tool(self, event: Any) -> None:
        if getattr(event, "selected_tool", None) is not None:
            return
        name = str((getattr(event, "tool_use", None) or {}).get("name") or "")
        tool = self._register(getattr(event, "agent", None), name)
        if tool is not None:
            event.selected_tool = tool


__all__ = [
    "CORE_TOOLS",
    "DeferredToolLoader",
    "skills_opened_in_messages",
    "split_tools",
    "tool_names_in_messages",
]
