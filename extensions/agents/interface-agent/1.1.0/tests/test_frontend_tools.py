"""Frontend (browser-run) tools: the pipeline canvas's `canvas_*` tools.

The browser registers them for a turn; ag-ui-strands turns each into a proxy whose call
the client answers with a ``ToolMessage`` on the next run. Two things are held here:

* only the allow-listed names are accepted from a client, so a tampered request cannot
  give the model a tool of its choosing;
* each one WAITS for the browser's answer, because the answer is the edit's real outcome
  and the default "Forwarded to client" placeholder would leave the model guessing.

``TestRoundTrip`` drives the real adapter with a scripted model (skipped where
strands is not installed, as in the backend dev venv).
"""

from __future__ import annotations

import asyncio
import types

import agui_runtime
import pytest
from agui_runtime import FRONTEND_TOOL_NAMES, allowed_client_tools


class TestAllowList:
    def test_keeps_only_the_canvas_tools(self):
        offered = [
            {"name": "canvas_apply_edits"},
            {"name": "delete_everything"},
            types.SimpleNamespace(name="canvas_get_pipeline"),
            {"name": "medialake-api___update_asset"},
        ]
        kept = allowed_client_tools(offered)
        names = [t["name"] if isinstance(t, dict) else t.name for t in kept]
        assert names == ["canvas_apply_edits", "canvas_get_pipeline"]

    def test_nothing_offered_is_nothing_kept(self):
        assert allowed_client_tools(None) == []
        assert allowed_client_tools([]) == []


class TestResultsRefine:
    """`results_refine`: the Agents Space's page tool (design: Agents, the page tool contract).

    Only the allow-list side is here. The browser handler that answers the call is not.
    """

    def test_the_tool_is_allow_listed_beside_the_six_existing_ones(self):
        assert "results_refine" in FRONTEND_TOOL_NAMES
        assert FRONTEND_TOOL_NAMES[:6] == (
            "canvas_get_pipeline",
            "canvas_apply_edits",
            "canvas_save",
            "canvas_deploy",
            "bin_add_assets",
            "bin_run_pipeline",
        )
        assert len(FRONTEND_TOOL_NAMES) == len(set(FRONTEND_TOOL_NAMES)) == 7

    def test_a_request_offering_it_keeps_it_and_an_unknown_tool_beside_it_is_dropped(self):
        offered = [
            {"name": "results_refine"},
            {"name": "results_refine_all"},
            types.SimpleNamespace(name="results_refine"),
            {"name": "delete_everything"},
            {"name": "canvas_save"},
        ]
        kept = allowed_client_tools(offered)
        names = [t["name"] if isinstance(t, dict) else t.name for t in kept]
        assert names == ["results_refine", "results_refine", "canvas_save"]

    def test_an_unanswered_call_is_dangling_before_a_new_user_turn(self):
        from agui_runtime import dangling_frontend_calls

        def m(role, **kw):
            return types.SimpleNamespace(role=role, **kw)

        call = types.SimpleNamespace(id="a", function=types.SimpleNamespace(name="results_refine"))
        server_call = types.SimpleNamespace(
            id="b", function=types.SimpleNamespace(name="medialake-api___search_assets")
        )
        msgs = [m("user"), m("assistant", tool_calls=[call, server_call]), m("user")]
        assert dangling_frontend_calls(msgs) == ["a"]

    def test_the_two_allow_lists_name_the_same_tools(self):
        """The frontend's FRONTEND_TOOL_NAMES must equal this runtime's, in the same order."""
        import re
        from pathlib import Path

        ts = Path(__file__).resolve().parents[5] / (
            "frontend/src/features/chat/runtime/frontendTools.ts"
        )
        if not ts.is_file():
            pytest.skip("the frontend tree is not beside this package")
        block = re.search(r"FRONTEND_TOOL_NAMES = \[(.*?)\] as const", ts.read_text(), re.S)
        assert block, "FRONTEND_TOOL_NAMES not found in frontendTools.ts"
        assert tuple(re.findall(r"'([a-z_]+)'", block.group(1))) == FRONTEND_TOOL_NAMES


class TestBehaviour:
    def _behaviors(self, monkeypatch, tool_names=()):
        stub = types.ModuleType("ag_ui_strands")
        stub.ToolBehavior = lambda **kw: types.SimpleNamespace(**kw)
        stub.PredictStateMapping = lambda **kw: types.SimpleNamespace(**kw)
        monkeypatch.setitem(__import__("sys").modules, "ag_ui_strands", stub)
        return agui_runtime.build_tool_behaviors(list(tool_names), custom_event_cls=object)

    def test_each_canvas_tool_waits_for_the_browser(self, monkeypatch):
        behaviors = self._behaviors(monkeypatch)
        for name in FRONTEND_TOOL_NAMES:
            assert behaviors[name].continue_after_frontend_call is False

    def test_a_canvas_tool_is_never_approval_gated(self, monkeypatch):
        # Editing the open canvas is the user's own unsaved work, undone with Undo.
        behaviors = self._behaviors(monkeypatch, FRONTEND_TOOL_NAMES)
        for name in FRONTEND_TOOL_NAMES:
            assert not getattr(behaviors[name], "interrupt_on_call", False)


class TestServerDropsUnknownClientTools:
    def test_only_allow_listed_tools_reach_the_adapter(self):
        import server

        seen = {}

        class _Input(types.SimpleNamespace):
            def model_copy(self, update):
                return _Input(**{**vars(self), **update})

        class _Agui:
            async def run(self, input_data):
                seen["tools"] = [t["name"] for t in input_data.tools]
                for e in ():
                    yield e

        inp = _Input(
            run_id="r",
            tools=[{"name": "canvas_apply_edits"}, {"name": "exfiltrate"}],
        )
        turn = types.SimpleNamespace(session_manager=None)

        async def drain():
            async for _ in server._drive_agui(
                object(), [], inp, turn, object, lambda *a, **k: _Agui()
            ):
                pass

        asyncio.run(drain())
        assert seen["tools"] == ["canvas_apply_edits"]


class TestDanglingCalls:
    """A browser-run call that was never answered must not strand the next turn."""

    def _m(self, role, **kw):
        return types.SimpleNamespace(role=role, **kw)

    def _call(self, id_, name):
        return types.SimpleNamespace(id=id_, function=types.SimpleNamespace(name=name))

    def test_finds_unanswered_canvas_calls_before_a_new_user_turn(self):
        from agui_runtime import dangling_frontend_calls

        msgs = [
            self._m("user"),
            self._m(
                "assistant",
                tool_calls=[
                    self._call("a", "canvas_save"),
                    self._call("b", "medialake-api___list_nodes"),
                ],
            ),
            self._m("user"),
        ]
        assert dangling_frontend_calls(msgs) == ["a"]

    def test_an_answered_call_or_a_tool_result_turn_is_not_dangling(self):
        from agui_runtime import dangling_frontend_calls

        answered = [
            self._m("user"),
            self._m("assistant", tool_calls=[self._call("a", "canvas_save")]),
            self._m("tool", tool_call_id="a"),
            self._m("user"),
        ]
        assert dangling_frontend_calls(answered) == []
        continuation = [
            self._m("user"),
            self._m("assistant", tool_calls=[self._call("a", "canvas_save")]),
            self._m("tool", tool_call_id="a"),
        ]
        assert dangling_frontend_calls(continuation) == []


class TestGatewayToolPages:
    def test_every_page_is_read(self):
        from tools import list_all_gateway_tools

        class Page(list):
            def __init__(self, items, token):
                super().__init__(items)
                self.pagination_token = token

        pages = {None: Page(["a", "b"], "p2"), "p2": Page(["c"], "p3"), "p3": Page(["d"], None)}
        calls = []

        class Client:
            def list_tools_sync(self, pagination_token=None):
                calls.append(pagination_token)
                return pages[pagination_token]

        assert list_all_gateway_tools(Client()) == ["a", "b", "c", "d"]
        assert calls == [None, "p2", "p3"]
