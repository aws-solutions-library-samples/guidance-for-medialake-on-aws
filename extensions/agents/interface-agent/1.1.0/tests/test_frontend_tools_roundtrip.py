"""Round trip of a waiting frontend tool through the REAL ag-ui-strands adapter.

Run 1 parks on ``canvas_apply_edits``; run 2 carries the browser's ``ToolMessage`` and the
model receives it. A scripted model stands in for Bedrock. Skipped where strands is not
installed (the backend dev venv that runs this suite in CI); it runs in the agent image's
own environment.
"""

from __future__ import annotations

import asyncio
import json

import agui_runtime
import pytest

strands = pytest.importorskip("strands")
ag_ui_strands = pytest.importorskip("ag_ui_strands")
# The unit harness stubs `ag_ui`; the round trip needs the real protocol types.
pytest.importorskip("ag_ui.core", reason="real ag-ui protocol package not installed")
if not hasattr(__import__("ag_ui.core", fromlist=["x"]), "AssistantMessage"):
    pytest.skip("ag_ui is the unit harness stub", allow_module_level=True)


class TestRoundTrip:
    """Run 1 parks on the canvas tool; run 2 carries the browser's result to the model."""

    @pytest.mark.parametrize(
        ("tool_name", "tool_input", "answer_json"),
        [
            ("canvas_apply_edits", '{"edits": []}', '{"applied": 2, "valid": true}'),
            (
                "results_refine",
                '{"tab_id": "tc-1"}',
                '{"refined": true, "tab_id": "tc-1", "tabs": []}',
            ),
        ],
    )
    def test_the_model_receives_the_browsers_result(
        self, tmp_path, tool_name, tool_input, answer_json
    ):
        from ag_ui.core import (
            AssistantMessage,
            FunctionCall,
            RunAgentInput,
            Tool,
            ToolCall,
            ToolMessage,
            UserMessage,
        )
        from ag_ui_strands import StrandsAgent, StrandsAgentConfig
        from strands import Agent
        from strands.models.model import Model
        from strands.session.file_session_manager import FileSessionManager

        stub_names = []

        class Scripted(Model):
            def update_config(self, **kw):
                pass

            def get_config(self):
                return {}

            async def structured_output(self, *a, **k):  # pragma: no cover
                raise NotImplementedError

            async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
                stub_names.append([t["name"] for t in tool_specs or []])
                results = [
                    c["toolResult"] for c in messages[-1].get("content", []) if "toolResult" in c
                ]
                yield {"messageStart": {"role": "assistant"}}
                if results:
                    yield {
                        "contentBlockDelta": {
                            "delta": {"text": "GOT " + json.dumps(results[0]["content"])}
                        }
                    }
                    yield {"contentBlockStop": {}}
                    yield {"messageStop": {"stopReason": "end_turn"}}
                    return
                yield {
                    "contentBlockStart": {
                        "start": {"toolUse": {"toolUseId": "tu1", "name": tool_name}}
                    }
                }
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": tool_input}}}}
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "tool_use"}}

        def adapter():
            # A fresh adapter per run, as production builds one per turn.
            return StrandsAgent(
                agent=Agent(model=Scripted(), tools=[], callback_handler=None),
                name="t",
                description="t",
                config=StrandsAgentConfig(
                    tool_behaviors=agui_runtime.build_tool_behaviors([], custom_event_cls=object),
                    session_manager_provider=lambda _i: FileSessionManager(
                        session_id="s1", storage_dir=str(tmp_path)
                    ),
                    replay_history_into_strands=False,
                ),
            )

        tool = Tool(name=tool_name, description="d", parameters={"type": "object"})
        user = UserMessage(id="u1", role="user", content="build it")

        async def run(inp):
            return [
                e.model_dump(mode="json", by_alias=True, exclude_none=True)
                async for e in adapter().run(inp)
            ]

        r1 = asyncio.run(
            run(
                RunAgentInput(
                    thread_id="s1",
                    run_id="r1",
                    state={},
                    messages=[user],
                    tools=[tool],
                    context=[],
                    forwarded_props={},
                )
            )
        )
        start = next(e for e in r1 if e["type"] == "TOOL_CALL_START")
        assert start["toolCallName"] == tool_name
        assert not any(e["type"] == "TOOL_CALL_RESULT" for e in r1), (
            "the server must not answer for the browser"
        )

        call = ToolCall(
            id=start["toolCallId"],
            type="function",
            function=FunctionCall(name=tool_name, arguments="{}"),
        )
        answer = ToolMessage(
            id="t1",
            role="tool",
            tool_call_id=start["toolCallId"],
            content=answer_json,
        )
        r2 = asyncio.run(
            run(
                RunAgentInput(
                    thread_id="s1",
                    run_id="r2",
                    state={},
                    messages=[
                        user,
                        AssistantMessage(id="a1", role="assistant", tool_calls=[call]),
                        answer,
                    ],
                    tools=[tool],
                    context=[],
                    forwarded_props={},
                )
            )
        )
        text = "".join(e.get("delta", "") for e in r2 if e["type"] == "TEXT_MESSAGE_CONTENT")
        assert json.dumps(answer_json)[1:-1] in text or answer_json in text
        assert stub_names[0] == [tool_name]


class TestANewTurnAfterAnUnansweredCall:
    """Found on a test deployment: a run failed while a canvas call was parked, and every later message
    in the chat was refused PENDING_INTERRUPTS. The server now closes the call first."""

    def test_the_new_message_reaches_the_model(self, tmp_path):
        import types as _types

        import server
        from ag_ui.core import (
            AssistantMessage,
            FunctionCall,
            RunAgentInput,
            Tool,
            ToolCall,
            UserMessage,
        )
        from ag_ui_strands import StrandsAgent, StrandsAgentConfig
        from strands import Agent
        from strands.models.model import Model
        from strands.session.file_session_manager import FileSessionManager

        seen = []

        class Scripted(Model):
            def update_config(self, **kw):
                pass

            def get_config(self):
                return {}

            async def structured_output(self, *a, **k):  # pragma: no cover
                raise NotImplementedError

            async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
                last = messages[-1]
                seen.append(last)
                yield {"messageStart": {"role": "assistant"}}
                texts = [c.get("text") for c in last.get("content", []) if "text" in c]
                if len(seen) == 1:
                    yield {
                        "contentBlockStart": {
                            "start": {"toolUse": {"toolUseId": "tu1", "name": "canvas_save"}}
                        }
                    }
                    yield {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}}
                    yield {"contentBlockStop": {}}
                    yield {"messageStop": {"stopReason": "tool_use"}}
                    return
                yield {
                    "contentBlockDelta": {
                        "delta": {"text": "SAW " + json.dumps(texts or last.get("content"))[:200]}
                    }
                }
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "end_turn"}}

        def adapter(*_a, **_k):
            return StrandsAgent(
                agent=Agent(model=Scripted(), tools=[], callback_handler=None),
                name="t",
                description="t",
                config=StrandsAgentConfig(
                    tool_behaviors=agui_runtime.build_tool_behaviors([], custom_event_cls=object),
                    session_manager_provider=lambda _i: FileSessionManager(
                        session_id="s2", storage_dir=str(tmp_path)
                    ),
                    replay_history_into_strands=False,
                ),
            )

        tool = Tool(name="canvas_save", description="d", parameters={"type": "object"})
        user1 = UserMessage(id="u1", role="user", content="save it")

        async def drive(inp):
            turn = _types.SimpleNamespace(session_manager=None)
            return [e async for e in server._drive_agui(object(), [], inp, turn, object, adapter)]

        asyncio.run(
            drive(
                RunAgentInput(
                    thread_id="s2",
                    run_id="r1",
                    state={},
                    messages=[user1],
                    tools=[tool],
                    context=[],
                    forwarded_props={},
                )
            )
        )
        call = ToolCall(
            id="tu1", type="function", function=FunctionCall(name="canvas_save", arguments="{}")
        )
        user2 = UserMessage(id="u2", role="user", content="rename it first")
        r2 = asyncio.run(
            drive(
                RunAgentInput(
                    thread_id="s2",
                    run_id="r2",
                    state={},
                    messages=[
                        user1,
                        AssistantMessage(id="a1", role="assistant", tool_calls=[call]),
                        user2,
                    ],
                    tools=[tool],
                    context=[],
                    forwarded_props={},
                )
            )
        )
        assert not [e for e in r2 if e["type"] == "RUN_ERROR"], r2
        text = "".join(e.get("delta", "") for e in r2 if e["type"] == "TEXT_MESSAGE_CONTENT")
        assert "rename it first" in text
