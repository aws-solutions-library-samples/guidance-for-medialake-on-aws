"""Replayed thinking blocks stay valid when the page context changes (real adapter).

Claude signs each thinking block against the request prefix it was produced
under (system prompt, tools list and earlier messages), and Bedrock refuses a
replayed block whose prefix changed: "Invalid `signature` in `thinking` block. The block
is bound to a different conversation." The runtime used to append the page
context to the system prompt on every request, so the continuation after an
approved canvas_save (the canvas now has an id) failed. The browser also offers
different tools on different pages, which changes the tools list.

The chat turns run through ``server._invoke_agui_native`` with the real
ag-ui-strands adapter and a Strands session store. A scripted model stands in
for Bedrock and enforces the binding rule. Skipped under the unit harness's stub
strands; runs in the pinned environment (requirements.txt).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import types

import pytest

strands = pytest.importorskip("strands")
if getattr(strands, "__file__", None) is None:
    pytest.skip("the stub strands cannot run an agent", allow_module_level=True)
pytest.importorskip("ag_ui_strands")
if not hasattr(__import__("ag_ui.core", fromlist=["x"]), "AssistantMessage"):
    pytest.skip("ag_ui is the unit harness stub", allow_module_level=True)

from test_ingest import _CONTEXT, Transport  # noqa: E402

_BINDING_ERROR = (
    "Invalid `signature` in `thinking` block. The block is bound to a different conversation."
)


def _prefix_digest(system_prompt, tool_specs, messages) -> str:
    """What a signature binds to: system prompt, tools and the messages before the block."""
    prefix = [{"role": m["role"], "content": m["content"]} for m in messages]
    tools = sorted(json.dumps(t, sort_keys=True, default=str) for t in tool_specs or [])
    blob = json.dumps([system_prompt, tools, prefix], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _binding_model():
    from strands.models.model import Model

    class BindingModel(Model):
        """Answers like Claude with thinking and checks every replayed signature."""

        calls: list[dict] = []

        def update_config(self, **kw):
            pass

        def get_config(self):
            return {}

        async def structured_output(self, *a, **k):  # pragma: no cover
            raise NotImplementedError

        async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
            type(self).calls.append(
                {"system": system_prompt, "messages": messages, "tools": tool_specs}
            )
            assistants = [m for m in messages if m["role"] == "assistant"]
            if assistants and any("toolUse" in b for b in assistants[-1]["content"]):
                if "reasoningContent" not in assistants[-1]["content"][0]:
                    raise RuntimeError(
                        "Expected `thinking` or `redacted_thinking`, but found `tool_use`."
                    )
            for index, message in enumerate(messages):
                for block in message.get("content", []):
                    text = (block.get("reasoningContent") or {}).get("reasoningText") or {}
                    if text.get("signature") and text["signature"] != _prefix_digest(
                        system_prompt, tool_specs, messages[:index]
                    ):
                        raise RuntimeError(f"messages.{index}: {_BINDING_ERROR}")

            last = messages[-1]
            texts = " ".join(b.get("text", "") for b in last["content"] if "text" in b)
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockDelta": {"delta": {"reasoningContent": {"text": "thinking"}}}}
            yield {
                "contentBlockDelta": {
                    "delta": {
                        "reasoningContent": {
                            "signature": _prefix_digest(system_prompt, tool_specs, messages)
                        }
                    }
                }
            }
            yield {"contentBlockStop": {}}
            if "Save it." in texts:
                yield {
                    "contentBlockStart": {
                        "start": {"toolUse": {"toolUseId": "tu-save", "name": "canvas_save"}}
                    }
                }
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}}
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "tool_use"}}
                return
            yield {"contentBlockDelta": {"delta": {"text": "Done."}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}

    return BindingModel


def _canvas(pipeline_id=None, nodes=3):
    page = {"type": "canvas", "definition": {"nodes": [{}] * nodes, "edges": []}}
    if pipeline_id:
        page["pipelineId"] = pipeline_id
    return {"currentPage": "/pipelines/canvas", "activePageContext": page}


@pytest.fixture
def chat(monkeypatch, tmp_path):
    """Run chat turns the way the browser does, against one stored conversation."""
    import server
    import tools
    from strands.session.file_session_manager import FileSessionManager

    model_cls = _binding_model()
    model_cls.calls = []
    context = {**_CONTEXT, "kind": "chat", "history": {"fromSequence": 0, "messages": []}}
    monkeypatch.setattr(server.fabric_run, "SigV4Transport", lambda: Transport(context))
    monkeypatch.setattr(server, "BedrockModel", lambda **_kw: model_cls())
    monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "")
    monkeypatch.setattr(server, "MEMORY_ID", "memory-1")
    monkeypatch.setattr(server, "AgentCoreMemoryConfig", lambda **kw: kw)
    monkeypatch.setattr(
        server,
        "AgentCoreMemorySessionManager",
        lambda config, **_kw: FileSessionManager(
            session_id=config["session_id"], storage_dir=str(tmp_path)
        ),
    )
    session = types.SimpleNamespace(session_id="s" * 40, request_headers={})

    def run(run_id, messages, page, tools=("canvas_save",)):
        payload = {
            "threadId": session.session_id,
            "runId": run_id,
            "state": {},
            "messages": messages,
            # The browser offers the tools of the page it is on.
            "tools": [
                {"name": name, "description": "d", "parameters": {"type": "object"}}
                for name in tools
            ],
            "context": [],
            "forwardedProps": {"userAccessToken": "tok-123456", **page},
        }

        async def collect():
            return [e async for e in server._invoke_agui_native(payload, session)]

        return asyncio.run(collect())

    run.calls = model_cls.calls
    return run


def _errors(events):
    return [e for e in events if e.get("type") == "RUN_ERROR"]


def test_the_continuation_after_an_approved_save_keeps_its_thinking_valid(chat):
    u1 = {"id": "u1", "role": "user", "content": "Build a pipeline."}
    a1 = {"id": "a1", "role": "assistant", "content": "Done."}
    u2 = {"id": "u2", "role": "user", "content": "Save it."}
    call = {
        "id": "tu-save",
        "type": "function",
        "function": {"name": "canvas_save", "arguments": "{}"},
    }
    a2 = {"id": "a2", "role": "assistant", "toolCalls": [call]}
    t1 = {"id": "t1", "role": "tool", "toolCallId": "tu-save", "content": '{"saved": true}'}

    assert not _errors(chat("r1", [u1], _canvas()))
    parked = chat("r2", [u1, a1, u2], _canvas())
    assert not _errors(parked)
    assert any(e.get("toolCallName") == "canvas_save" for e in parked)

    # The browser saved the pipeline: the canvas now has an id.
    resumed = chat("r3", [u1, a1, u2, a2, t1], _canvas(pipeline_id="pl-1"))
    assert not _errors(resumed), resumed
    last = chat.calls[-1]["messages"]
    assert any("toolResult" in b for b in last[-1]["content"])
    # The open tool loop still carries its thinking block.
    assert "reasoningContent" in last[-2]["content"][0]


def test_a_new_question_after_the_context_changed_is_answered(chat):
    u1 = {"id": "u1", "role": "user", "content": "Build a pipeline."}
    a1 = {"id": "a1", "role": "assistant", "content": "Done."}
    u2 = {"id": "u2", "role": "user", "content": "Add a node."}

    assert not _errors(chat("r1", [u1], _canvas(nodes=0)))
    events = chat("r2", [u1, a1, u2], _canvas(pipeline_id="pl-1", nodes=4))
    assert not _errors(events), events
    first, second = chat.calls
    # One system prompt for the whole conversation.
    assert first["system"] == second["system"]
    # The context the user saw travels with each question and stays as it was.
    question_1 = " ".join(b.get("text", "") for b in second["messages"][0]["content"])
    question_2 = " ".join(b.get("text", "") for b in second["messages"][-1]["content"])
    assert "building a new, unsaved pipeline" in question_1
    assert "Canvas has 0 nodes" in question_1
    assert "User is editing pipeline: pl-1" in question_2
    # The settled turn is sent without its thinking.
    assert all("reasoningContent" not in b for b in second["messages"][1]["content"])


_U1 = {"id": "u1", "role": "user", "content": "Build a pipeline."}
_A1 = {"id": "a1", "role": "assistant", "content": "Done."}
_SAVE_CALL = {
    "id": "tu-save",
    "type": "function",
    "function": {"name": "canvas_save", "arguments": "{}"},
}


def test_a_new_question_after_the_tools_changed_is_answered(chat):
    """The user moved to a page that offers other tools between two questions."""
    u2 = {"id": "u2", "role": "user", "content": "What is on this page?"}

    assert not _errors(chat("r1", [_U1], _canvas(), tools=("canvas_save", "canvas_get_pipeline")))
    events = chat("r2", [_U1, _A1, u2], _canvas(), tools=())
    assert not _errors(events), events
    assert chat.calls[0]["tools"] != chat.calls[-1]["tools"]


def test_resuming_a_tool_loop_under_a_changed_tools_list_is_answered(chat):
    """The loop parked on one page's tools and resumes on another page's."""
    u2 = {"id": "u2", "role": "user", "content": "Save it."}
    a2 = {"id": "a2", "role": "assistant", "toolCalls": [_SAVE_CALL]}
    t1 = {"id": "t1", "role": "tool", "toolCallId": "tu-save", "content": '{"saved": true}'}

    assert not _errors(chat("r1", [_U1], _canvas()))
    assert not _errors(chat("r2", [_U1, _A1, u2], _canvas()))
    resumed = chat(
        "r3",
        [_U1, _A1, u2, a2, t1],
        _canvas(pipeline_id="pl-1"),
        tools=("canvas_save", "canvas_get_pipeline"),
    )
    assert not _errors(resumed), resumed
    sent = chat.calls[-1]["messages"]
    # The loop is sent as text: the call, then its result, with no open tool call.
    assert "[Called tool canvas_save" in sent[-2]["content"][0]["text"]
    assert '"saved": true' in sent[-1]["content"][0]["text"]
    assert not any("toolUse" in b or "toolResult" in b for m in sent[-2:] for b in m["content"])
