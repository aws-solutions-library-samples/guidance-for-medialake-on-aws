"""The action prompt fragment — what the model is actually told about a payload.

This fragment is the model's only description of an action's payload fields. It was
built from the registry's resolved capabilities and dropped the one part that
mattered: `payloadSchema` was fetched and discarded, so for `apply_canvas_change_set`
the whole specification the model received was the label "Build on canvas". It
invented the payload shape from there, and the wiring was the part it left out —
pipelines arrived on the canvas as nodes with no connections.

These tests pin the schema into the prompt so it cannot silently go missing again.
"""

from __future__ import annotations

import server

CANVAS_SCHEMA = {
    "type": "object",
    "properties": {
        "addNodes": {"type": "array", "items": {"type": "object"}},
        "addConnections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "from": {"type": "string"},
                    "fromHandle": {"type": "string"},
                    "to": {"type": "string"},
                    "toHandle": {"type": "string"},
                },
                "required": ["from", "to"],
            },
        },
    },
    "required": ["addNodes", "addConnections"],
}


def _canvas_action(**overrides):
    action = {
        "type": "apply_canvas_change_set",
        "plane": "canvas",
        "label": "Build on canvas",
        "description": "Add nodes AND the connections between them.",
        "gate": "confirm",
        "payloadSchema": CANVAS_SCHEMA,
    }
    action.update(overrides)
    return action


def test_no_actions_yields_no_fragment():
    assert server._render_action_prompt([]) == ""


def test_the_fragment_still_lists_the_action():
    frag = server._render_action_prompt([_canvas_action()])
    assert "apply_canvas_change_set" in frag
    assert "the user confirms on a card" in frag


def test_an_auto_action_is_not_described_as_already_done():
    """An auto action runs in the browser later, and the user can cancel it.

    Told only that `navigate` "applies automatically", the agent reported the
    navigation as done in the same reply that proposed it.
    """
    frag = server._render_action_prompt(
        [{"type": "navigate", "plane": "navigation", "label": "Navigate", "gate": "auto"}]
    )
    assert "countdown" in frag
    assert "cancel" in frag
    assert "never say it already happened" in frag


def test_the_payload_schema_reaches_the_prompt():
    """The regression itself: the field names have to be in the text."""
    frag = server._render_action_prompt([_canvas_action()])
    assert "addNodes" in frag
    assert "addConnections" in frag
    assert "fromHandle" in frag and "toHandle" in frag


def test_the_wire_name_is_read():
    """`payload_schema` is aliased to `payloadSchema` by the API's BaseResponse.

    Reading only the snake_case name would silently emit nothing — the same failure
    with a different cause, and equally invisible.
    """
    camel = server._render_action_prompt([_canvas_action()])
    snake = server._render_action_prompt(
        [_canvas_action(payloadSchema=None, payload_schema=CANVAS_SCHEMA)]
    )
    assert "addConnections" in camel
    assert "addConnections" in snake


def test_a_schema_with_no_properties_is_skipped():
    """No point spending prompt budget on `{}`."""
    frag = server._render_action_prompt([_canvas_action(payloadSchema={})])
    assert "payload:" not in frag


def test_the_canvas_guidance_is_appended_only_for_the_canvas_action():
    """Handle names are per-node data no JSON Schema can enumerate.

    So the schema alone is not enough — the model also has to be told to read the
    real names off the catalog, and specifically NOT to fall back on
    `output`/`input`, which almost no shipped node declares.
    """
    with_canvas = server._render_action_prompt([_canvas_action()])
    assert "fromHandle" in with_canvas
    assert "list_nodes" in with_canvas
    assert "get_node_version" in with_canvas
    assert "never `output` / `input`" in with_canvas

    without_canvas = server._render_action_prompt(
        [
            {
                "type": "navigate",
                "plane": "navigation",
                "label": "Navigate",
                "description": "Go somewhere.",
                "gate": "auto",
                "payloadSchema": {
                    "type": "object",
                    "properties": {"target_path": {"type": "string"}},
                    "required": ["target_path"],
                },
            }
        ]
    )
    assert "target_path" in without_canvas
    assert "list_nodes" not in without_canvas


def test_actions_are_ordered_deterministically():
    """A stable prompt keeps model behaviour reproducible between turns."""
    a = _canvas_action()
    b = {"type": "navigate", "plane": "navigation", "label": "Navigate", "gate": "auto"}
    assert server._render_action_prompt([a, b]) == server._render_action_prompt([b, a])
