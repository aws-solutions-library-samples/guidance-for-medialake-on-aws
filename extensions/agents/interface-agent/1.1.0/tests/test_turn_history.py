"""turn_history: the page context rides on the question; settled turns lose their thinking.

Pure functions, so these run under the unit harness's stub strands. The wiring
into a real agent is tests/test_thinking_binding_real.py.
"""

from __future__ import annotations

import copy

import turn_history


def _reasoning(signature="sig"):
    return {"reasoningContent": {"reasoningText": {"text": "t", "signature": signature}}}


def _question(text):
    return {"role": "user", "content": [{"text": text}]}


def _tool_result():
    return {
        "role": "user",
        "content": [{"toolResult": {"toolUseId": "tu", "status": "success", "content": []}}],
    }


def test_a_question_and_a_continuation():
    assert turn_history.is_question(_question("hi"))
    assert not turn_history.is_question(_tool_result())
    assert not turn_history.is_question({"role": "user", "content": [{"interruptResponse": {}}]})
    assert not turn_history.is_question({"role": "assistant", "content": [{"text": "hi"}]})
    assert not turn_history.is_question({"role": "user", "content": []})


def test_the_context_is_appended_to_a_new_question_without_touching_the_input():
    messages = [_question("Save it.")]
    before = copy.deepcopy(messages)
    folded = turn_history.with_turn_context(messages, "**Current page:** /canvas")
    assert messages == before
    assert folded[-1]["content"][0] == {"text": "Save it."}
    assert folded[-1]["content"][1]["text"] == (
        f"{turn_history.CONTEXT_HEADING}\n**Current page:** /canvas"
    )


def test_a_continuation_or_an_empty_context_adds_nothing():
    assert turn_history.with_turn_context([_tool_result()], "ctx") is None
    assert turn_history.with_turn_context(None, "ctx") is None
    assert turn_history.with_turn_context([_question("hi")], "  ") is None


def test_settled_turns_lose_their_thinking_the_open_turn_keeps_it():
    settled = {"role": "assistant", "content": [_reasoning("a"), {"text": "Built."}]}
    open_call = {
        "role": "assistant",
        "content": [_reasoning("b"), {"toolUse": {"toolUseId": "tu", "name": "x", "input": {}}}],
    }
    messages = [_question("Build it."), settled, _question("Save it."), open_call, _tool_result()]
    before = copy.deepcopy(messages)

    sent = turn_history.without_settled_reasoning(messages)

    assert messages == before
    assert sent[1]["content"] == [{"text": "Built."}]
    assert sent[3] is open_call
    assert sent[2] is messages[2] and sent[4] is messages[4]


def test_nothing_to_drop_returns_the_same_list():
    messages = [_question("hi"), {"role": "assistant", "content": [{"text": "yo"}]}]
    assert turn_history.without_settled_reasoning(messages) is messages
    only = [_question("hi"), {"role": "assistant", "content": [_reasoning()]}, _question("again")]
    # A message of nothing but reasoning keeps it: an empty message is not a valid request.
    assert turn_history.without_settled_reasoning(only) is only


def _loop():
    call = {
        "role": "assistant",
        "tracking_id": "m-call",
        "content": [
            _reasoning(),
            {"toolUse": {"toolUseId": "tu", "name": "canvas_save", "input": {}}},
        ],
    }
    result = {
        "role": "user",
        "content": [
            {
                "toolResult": {
                    "toolUseId": "tu",
                    "status": "success",
                    "content": [{"json": {"saved": True}}, {"image": {}}],
                }
            }
        ],
    }
    return [_question("Save it."), call, result]


def test_a_binding_that_still_matches_is_kept():
    messages = _loop()
    tools = [{"name": "canvas_save"}]
    bindings = {"m-call": turn_history.binding_digest("sys", tools, messages[:1])}
    assert turn_history.stale_from(messages, "sys", tools, bindings) is None
    # No record (a loop from before bindings were kept) is trusted.
    assert turn_history.stale_from(messages, "sys", [], {}) is None


def test_a_changed_tools_list_or_system_prompt_marks_the_loop_stale():
    messages = _loop()
    tools = [{"name": "canvas_save"}]
    bindings = {"m-call": turn_history.binding_digest("sys", tools, messages[:1])}
    assert turn_history.stale_from(messages, "sys", [*tools, {"name": "other"}], bindings) == 1
    assert turn_history.stale_from(messages, "other sys", tools, bindings) == 1


def test_a_stale_loop_is_folded_to_text_with_roles_kept():
    messages = _loop()
    before = copy.deepcopy(messages)
    folded = turn_history.fold_tool_loop(messages, 1)
    assert messages == before
    assert [m["role"] for m in folded] == ["user", "assistant", "user"]
    assert folded[0] is messages[0]
    assert folded[1]["content"] == [{"text": "[Called tool canvas_save with input {}]"}]
    assert folded[2]["content"] == [
        {"text": '[Result of canvas_save (success): {"saved": true} [image omitted]]'}
    ]
