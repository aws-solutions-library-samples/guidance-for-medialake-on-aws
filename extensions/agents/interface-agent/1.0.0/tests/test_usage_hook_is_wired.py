"""The usage collector must reach the agent ag-ui-strands actually builds.

WHY THIS IS A SEPARATE TEST FROM test_usage_collector.py
-------------------------------------------------------
The collector's arithmetic being right is worth nothing if it is never attached to
the run — and "attached to the wrong object" is precisely the shipped bug. The
adapter skips `hooks` when it copies the template agent's constructor kwargs (it
is in the adapter's `_AGUI_EXPLICIT_PARAMS`), so hooks set on the agent this
container builds are silently dropped. The ONLY route that reaches the per-thread
agent is `StrandsAgent(..., hooks=[...])`.

So there are two things to hold in place, and neither is visible in the collector's
own unit tests:

1. `build_agui_agent` forwards `hooks` to the adapter constructor.
2. `_drive_agui` passes the turn's collector as that argument.

Both are asserted here against the seam, so a refactor that drops the argument
fails a test instead of quietly restoring "every turn costs nothing".
"""

from __future__ import annotations

import asyncio
import types

import agui_runtime
import server


class _RecordingStrandsAgent:
    """Captures what the adapter was constructed with."""

    last_kwargs: dict = {}

    def __init__(self, **kwargs):
        type(self).last_kwargs = kwargs

    async def run(self, _input_data):
        for event in ():
            yield event


class TestBuildAguiAgentForwardsHooks:
    def test_hooks_are_passed_to_the_adapter(self, monkeypatch):
        sentinel = object()
        stub = types.ModuleType("ag_ui_strands")
        stub.StrandsAgent = _RecordingStrandsAgent
        stub.StrandsAgentConfig = lambda **kw: types.SimpleNamespace(**kw)
        stub.ToolBehavior = lambda **kw: types.SimpleNamespace(**kw)
        stub.PredictStateMapping = lambda **kw: types.SimpleNamespace(**kw)
        monkeypatch.setitem(__import__("sys").modules, "ag_ui_strands", stub)

        agui_runtime.build_agui_agent(
            object(),
            tool_names=[],
            custom_event_cls=type("E", (), {}),
            hooks=[sentinel],
        )

        assert "hooks" in _RecordingStrandsAgent.last_kwargs, (
            "hooks were not forwarded — the adapter builds its own agent, so a "
            "hook it is not given never fires"
        )
        assert _RecordingStrandsAgent.last_kwargs["hooks"] == [sentinel]

    def test_no_hooks_forwards_none_rather_than_an_empty_list(self, monkeypatch):
        # The adapter prepends its own interrupt hook when `hooks` is falsy; an
        # empty list and None are equivalent there, and None is the documented
        # "nothing supplied" value.
        stub = types.ModuleType("ag_ui_strands")
        stub.StrandsAgent = _RecordingStrandsAgent
        stub.StrandsAgentConfig = lambda **kw: types.SimpleNamespace(**kw)
        stub.ToolBehavior = lambda **kw: types.SimpleNamespace(**kw)
        stub.PredictStateMapping = lambda **kw: types.SimpleNamespace(**kw)
        monkeypatch.setitem(__import__("sys").modules, "ag_ui_strands", stub)

        agui_runtime.build_agui_agent(object(), tool_names=[], custom_event_cls=type("E", (), {}))
        assert _RecordingStrandsAgent.last_kwargs["hooks"] is None


class TestDriveAguiPassesTheCollector:
    def test_the_turns_collector_is_handed_to_build_agui_agent(self):
        captured: dict = {}

        def fake_build_agui_agent(_agent, **kwargs):
            captured.update(kwargs)

            class _A:
                async def run(self, _input):
                    for e in ():
                        yield e

            return _A()

        collector = object()
        turn = types.SimpleNamespace(session_manager=object())

        async def drive():
            async for _ in server._drive_agui(
                object(),
                [],
                object(),
                turn,
                type("E", (), {}),
                fake_build_agui_agent,
                usage=collector,
            ):
                pass

        asyncio.run(drive())

        assert captured.get("hooks") == [collector], (
            "_drive_agui did not forward the turn's usage collector; token usage "
            "would be measured on an agent that never ran"
        )

    def test_omitting_the_collector_forwards_no_hooks(self):
        captured: dict = {}

        def fake_build_agui_agent(_agent, **kwargs):
            captured.update(kwargs)

            class _A:
                async def run(self, _input):
                    for e in ():
                        yield e

            return _A()

        async def drive():
            async for _ in server._drive_agui(
                object(),
                [],
                object(),
                types.SimpleNamespace(session_manager=object()),
                type("E", (), {}),
                fake_build_agui_agent,
            ):
                pass

        asyncio.run(drive())
        assert captured.get("hooks") is None
