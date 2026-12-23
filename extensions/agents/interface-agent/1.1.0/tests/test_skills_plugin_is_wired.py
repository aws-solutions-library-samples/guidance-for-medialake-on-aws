"""The skills plugin must reach the agent that actually runs (amendment 2026-11-10).

The AG-UI adapter builds its own Strands agent per thread and copies only some of
the template's constructor arguments; ``plugins`` is a dedicated ``StrandsAgent``
argument, as ``hooks`` is (see test_usage_hook_is_wired.py). So the chat path
passes the plugins to ``build_agui_agent``, and the task path to ``Agent``. The
reference reader joins the agent's tools, and the recorder learns the skills.
"""

from __future__ import annotations

import asyncio
import types

import agui_runtime
import server


class _Recording:
    last_kwargs: dict = {}

    def __init__(self, **kwargs):
        type(self).last_kwargs = kwargs


def _stub(monkeypatch):
    stub = types.ModuleType("ag_ui_strands")
    stub.StrandsAgent = _Recording
    stub.StrandsAgentConfig = lambda **kw: types.SimpleNamespace(**kw)
    stub.ToolBehavior = lambda **kw: types.SimpleNamespace(**kw)
    stub.PredictStateMapping = lambda **kw: types.SimpleNamespace(**kw)
    monkeypatch.setitem(__import__("sys").modules, "ag_ui_strands", stub)


def test_build_agui_agent_forwards_plugins(monkeypatch):
    _stub(monkeypatch)
    plugin = object()
    agui_runtime.build_agui_agent(
        object(), tool_names=[], custom_event_cls=type("E", (), {}), plugins=[plugin]
    )
    assert _Recording.last_kwargs["plugins"] == [plugin]
    agui_runtime.build_agui_agent(object(), tool_names=[], custom_event_cls=type("E", (), {}))
    assert "plugins" not in _Recording.last_kwargs


def test_drive_agui_hands_the_plugins_on():
    captured: dict = {}

    def fake_build(_agent, **kwargs):
        captured.update(kwargs)

        class _A:
            async def run(self, _input):
                for e in ():
                    yield e

        return _A()

    plugin = object()

    async def drive():
        async for _ in server._drive_agui(
            object(),
            [],
            object(),
            types.SimpleNamespace(session_manager=None),
            type("E", (), {}),
            fake_build,
            plugins=[plugin],
        ):
            pass

    asyncio.run(drive())
    assert captured.get("plugins") == [plugin]
    # The skills tool is a local tool, so the adapter treats it like propose_ui_action.
    assert "skills" in captured["tool_names"]


def test_build_agent_takes_plugins_and_tools(monkeypatch):
    seen: dict = {}

    class FakeAgent:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr(server, "Agent", FakeAgent)
    monkeypatch.setattr(server, "BedrockModel", lambda **kw: object())
    plugin, reader = object(), object()
    server._build_agent({"model_id": "m", "instructions": "x"}, plugins=[plugin], tools=[reader])
    assert seen["plugins"] == [plugin]
    assert reader in seen["tools"]
    seen.clear()
    server._build_agent({"model_id": "m", "instructions": "x"})
    assert "plugins" not in seen
