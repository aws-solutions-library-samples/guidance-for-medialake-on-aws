"""``propose_ui_action`` — what it RETURNS, because that is what reaches the UI.

The tool's result is the delivery mechanism: ``make_ui_action_handler`` is
registered as its ``custom_result_handler``, parses the result as JSON and emits
it as a ``media.action`` part in a ``CUSTOM ml.part`` event (the run contract
streams no other CUSTOM name). The frontend renders that part as an action card.

That contract had no test, and it was broken the whole time the AG-UI rebuild was
live: the tool returned a prose acknowledgement, so the handler's ``json.loads``
raised on every call and dropped the action. Nothing failed loudly — the model was
told the card had been shown and wrote "click Go on the card above" over an empty
space. These tests exist so the result shape cannot drift from the reader again.
"""

from __future__ import annotations

import json

import server


def _call(**kwargs):
    """Invoke the tool through whichever calling convention the wrapper exposes."""
    fn = getattr(server.propose_ui_action, "__wrapped__", server.propose_ui_action)
    try:
        return fn(**kwargs)
    except TypeError:
        # Some tool wrappers require a single dict arg.
        return fn(kwargs)


def test_the_result_is_the_action_as_json():
    if server.propose_ui_action is None:
        # strands.tool unavailable in this env — the tool is guarded; skip.
        return
    server._reset_ui_actions()
    raw = _call(action_type="navigate", payload={"target_path": "/pipelines"}, summary="Go")
    action = json.loads(raw)
    assert action["actionType"] == "navigate"
    assert action["payload"]["target_path"] == "/pipelines"
    assert action["summary"] == "Go"
    assert action["actionId"]


def test_the_result_carries_the_keys_the_handler_and_frontend_read():
    """camelCase, exactly.

    ``make_ui_action_handler`` drops anything without ``actionType``, and the
    frontend's ``UiActionData`` reads ``actionId``/``actionType``/``payload``/
    ``summary``. snake_case here is silently dropped, not rejected.
    """
    if server.propose_ui_action is None:
        return
    server._reset_ui_actions()
    action = json.loads(_call(action_type="open_drawer", payload={}, summary="Open"))
    assert {"actionId", "actionType", "payload", "summary"} <= set(action)


def test_the_result_tells_the_model_the_action_has_not_happened_yet():
    """The model reads this result; it must not read it as "done".

    The browser applies the action after the run has moved on, and the user can
    cancel it, so nothing the agent sees says it happened. A bare action object
    read as a completed one: asked to "take me to the asset", the agent replied
    that it had, while the page stayed where it was.
    """
    if server.propose_ui_action is None:
        return
    server._reset_ui_actions()
    result = json.loads(
        _call(action_type="navigate", payload={"target_path": "/assets/abc"}, summary="Go")
    )
    assert result["status"] == "proposed"
    note = result["note"].lower()
    assert "not" in note and "applied" in note
    assert "do not tell the user" in note


def test_the_emitted_card_carries_only_the_action():
    """The status and note are for the model; the card gets the action alone."""
    if server.propose_ui_action is None:
        return
    import asyncio

    from agui_runtime import make_ui_action_handler

    class _Event:
        def __init__(self, name, value):
            self.name, self.value = name, value

    class _Ctx:
        tool_use_id = "t1"

        def __init__(self, result_data):
            self.result_data = result_data

    async def _drain(gen):
        return [e async for e in gen]

    server._reset_ui_actions()
    raw = _call(action_type="navigate", payload={"target_path": "/assets/abc"}, summary="Go")
    events = asyncio.run(_drain(make_ui_action_handler(_Event)(_Ctx(raw))))
    assert len(events) == 1
    assert events[0].name == "ml.part"
    payload = events[0].value["payload"]
    assert set(payload) == {"actionId", "uiActionKey", "mode", "arguments", "summary"}
    assert payload["arguments"] == {"target_path": "/assets/abc"}
    assert "status" not in payload and "note" not in payload


def test_the_handler_accepts_the_result_the_tool_produces():
    """The two halves, checked against each other rather than in isolation.

    This is the test whose absence let the mismatch ship: each side had its own
    passing test, and nothing put the tool's real output into the real reader.
    """
    if server.propose_ui_action is None:
        return
    from agui_runtime import _decode_ui_action

    server._reset_ui_actions()
    raw = _call(action_type="navigate", payload={"target_path": "/assets"}, summary="Go")
    decoded = _decode_ui_action(raw)
    assert decoded is not None, "the handler could not decode the tool's own result"
    assert decoded.get("actionType") == "navigate", "the handler would drop this action"


def test_the_handler_also_accepts_a_strands_content_block():
    """Strands delivers tool results as content blocks, not a bare string."""
    if server.propose_ui_action is None:
        return
    from agui_runtime import _decode_ui_action

    server._reset_ui_actions()
    raw = _call(action_type="navigate", payload={"target_path": "/assets"}, summary="Go")
    decoded = _decode_ui_action([{"text": raw}])
    assert decoded is not None
    assert decoded.get("actionType") == "navigate"


def test_actions_are_numbered_within_a_turn():
    """The collector's one remaining job: distinct ids for repeated proposals."""
    if server.propose_ui_action is None:
        return
    server._reset_ui_actions()
    first = json.loads(_call(action_type="navigate", payload={}, summary="a"))
    second = json.loads(_call(action_type="navigate", payload={}, summary="b"))
    assert first["actionId"] != second["actionId"]


def test_reset_clears_actions():
    server._reset_ui_actions()
    assert server._collected_ui_actions() == []
