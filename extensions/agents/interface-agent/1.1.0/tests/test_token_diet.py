"""Fewer input tokens per model call: prompt caching, deferred skill tools, cache usage.

Measured on a test deployment before this change: 90k to 140k input tokens per graph question, most
of it the 56 tool definitions resent on each of four or five model calls.
"""

from __future__ import annotations

from types import SimpleNamespace

import deferred_tools
import server
from usage_collector import UsageCollector

P = "medialake-api___"


def _tool(name):
    return SimpleNamespace(tool_name=P + name)


_SKILLS = [
    {"name": "asset-discovery", "requestedToolIds": [P + "search_assets", P + "get_asset"]},
    {"name": "graph-search", "requestedToolIds": [P + "get_graph_schema", P + "search_graph"]},
    {
        "name": "pipeline-troubleshooting",
        "requestedToolIds": [P + "get_step_logs", P + "get_pipeline"],
    },
]
_TOOLS = [
    _tool(n)
    for n in (
        "search_assets",
        "get_asset",
        "get_graph_schema",
        "search_graph",
        "get_step_logs",
        "get_pipeline",
        "generate_image",
    )
]


class TestCaching:
    def test_the_model_caches_tools_system_and_history(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(server, "BedrockModel", lambda **kw: seen.update(kw) or object())
        monkeypatch.setattr(server, "Agent", lambda **kw: kw)
        server._build_agent({"model_id": "us.anthropic.claude-sonnet-5-5", "instructions": "x"})
        config = seen["cache_config"]
        assert config.strategy == "auto"
        assert config.tools_ttl is True and config.system_prompt_ttl is True


class TestSplit:
    def test_skill_only_tools_are_deferred_core_and_unrequested_are_offered(self):
        offered, deferred, by_skill = deferred_tools.split_tools(_TOOLS, _SKILLS)
        names = [t.tool_name for t in offered]
        # search_assets/get_asset/get_pipeline are core; generate_image no skill requests.
        assert names == [
            P + "search_assets",
            P + "get_asset",
            P + "get_pipeline",
            P + "generate_image",
        ]
        assert set(deferred) == {P + "get_graph_schema", P + "search_graph", P + "get_step_logs"}
        assert by_skill["graph-search"] == [P + "get_graph_schema", P + "search_graph"]
        assert by_skill["pipeline-troubleshooting"] == [P + "get_step_logs"]
        assert "asset-discovery" not in by_skill

    def test_tools_the_conversation_already_used_stay_offered(self):
        history = [
            {"role": "assistant", "toolCalls": [{"function": {"name": P + "search_graph"}}]},
            SimpleNamespace(
                tool_calls=[SimpleNamespace(function=SimpleNamespace(name=P + "get_step_logs"))]
            ),
            {"role": "user", "content": "hi"},
        ]
        used = deferred_tools.tool_names_in_messages(history)
        assert used == {P + "search_graph", P + "get_step_logs"}
        offered, deferred, _ = deferred_tools.split_tools(_TOOLS, _SKILLS, used)
        assert set(deferred) == {P + "get_graph_schema"}
        assert P + "search_graph" in [t.tool_name for t in offered]

    def test_a_skill_opened_earlier_keeps_all_its_tools_offered(self):
        # Found on a test deployment: the pipeline skill was opened in turn 1, and in turn 4 the model
        # said it could not create a prompt because create_prompt was deferred again.
        history = [
            {
                "role": "assistant",
                "toolCalls": [
                    {
                        "function": {
                            "name": "skills",
                            "arguments": '{"skill_name": "pipeline-troubleshooting"}',
                        }
                    },
                    {"function": {"name": "skills", "arguments": "not json"}},
                ],
            },
            SimpleNamespace(
                tool_calls=[
                    SimpleNamespace(
                        function=SimpleNamespace(
                            name="skills", arguments={"skill_name": "graph-search"}
                        )
                    )
                ]
            ),
        ]
        opened = deferred_tools.skills_opened_in_messages(history)
        assert opened == {"pipeline-troubleshooting", "graph-search"}
        _, deferred, _ = deferred_tools.split_tools(_TOOLS, _SKILLS, (), opened)
        assert deferred == {}

    def test_no_skills_means_nothing_is_deferred(self):
        offered, deferred, _ = deferred_tools.split_tools(_TOOLS, [])
        assert len(offered) == len(_TOOLS) and deferred == {}


class _Registry:
    def __init__(self, names=()):
        self.registry = {n: object() for n in names}

    def register_tool(self, tool):
        if tool.tool_name in self.registry:
            raise ValueError("exists")
        self.registry[tool.tool_name] = tool


class TestLoader:
    def _loader(self):
        _, deferred, by_skill = deferred_tools.split_tools(_TOOLS, _SKILLS)
        return deferred_tools.DeferredToolLoader(deferred, by_skill)

    def test_opening_a_skill_registers_its_tools(self):
        loader = self._loader()
        agent = SimpleNamespace(tool_registry=_Registry())
        event = SimpleNamespace(
            agent=agent, tool_use={"name": "skills", "input": {"skill_name": "graph-search"}}
        )
        loader.on_after_tool(event)
        assert set(agent.tool_registry.registry) == {P + "get_graph_schema", P + "search_graph"}
        loader.on_after_tool(event)  # opening it twice registers nothing twice
        assert loader.loaded == [P + "get_graph_schema", P + "search_graph"]

    def test_other_tool_calls_load_nothing(self):
        loader = self._loader()
        agent = SimpleNamespace(tool_registry=_Registry())
        loader.on_after_tool(
            SimpleNamespace(agent=agent, tool_use={"name": P + "search_assets", "input": {}})
        )
        assert agent.tool_registry.registry == {}

    def test_a_deferred_tool_called_directly_is_resolved_at_call_time(self):
        loader = self._loader()
        agent = SimpleNamespace(tool_registry=_Registry())
        event = SimpleNamespace(
            agent=agent, selected_tool=None, tool_use={"name": P + "get_step_logs"}
        )
        loader.on_before_tool(event)
        assert event.selected_tool.tool_name == P + "get_step_logs"
        assert P + "get_step_logs" in agent.tool_registry.registry

    def test_an_unknown_tool_stays_unknown(self):
        loader = self._loader()
        event = SimpleNamespace(
            agent=SimpleNamespace(tool_registry=_Registry()),
            selected_tool=None,
            tool_use={"name": "nope"},
        )
        loader.on_before_tool(event)
        assert event.selected_tool is None

    def test_registers_for_both_tool_events(self):
        calls = []
        self._loader().register_hooks(
            SimpleNamespace(add_callback=lambda ev, fn: calls.append(ev.__name__))
        )
        assert calls == ["BeforeToolCallEvent", "AfterToolCallEvent"]


class TestCacheUsage:
    def test_cache_reads_and_writes_count_as_input(self):
        agent = SimpleNamespace(
            event_loop_metrics=SimpleNamespace(
                accumulated_usage={
                    "inputTokens": 100,
                    "outputTokens": 10,
                    "totalTokens": 110,
                    "cacheReadInputTokens": 0,
                    "cacheWriteInputTokens": 0,
                }
            )
        )
        c = UsageCollector()
        c.anchor(agent)
        agent.event_loop_metrics.accumulated_usage.update(
            inputTokens=400,
            outputTokens=60,
            totalTokens=460,
            cacheReadInputTokens=18000,
            cacheWriteInputTokens=2000,
        )
        c.observe(agent)
        u = c.usage(1)
        assert u["uncached_input_tokens"] == 300
        assert (u["cache_read_tokens"], u["cache_write_tokens"]) == (18000, 2000)
        assert u["input_tokens"] == 20300  # priced at the full rate: never under-reported
