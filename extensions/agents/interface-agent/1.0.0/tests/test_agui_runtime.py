"""AG-UI run-path behaviour: approval gates, shared state, and ui_action.

These cover the decisions that carry risk — which tools pause for a human, which
publish shared state, and whether a malformed UI-action proposal can reach the
frontend as a broken card.
"""

from __future__ import annotations

import asyncio

import json

import pytest

try:  # the deployed image has it; the stubbed unit harness may not
    import ag_ui_strands  # noqa: F401

    _HAS_LIB = True
except Exception:  # noqa: BLE001
    _HAS_LIB = False

needs_lib = pytest.mark.skipif(not _HAS_LIB, reason='ag-ui-strands not installed in this harness')

from agui_runtime import (
    HITL_OVERRIDE_ENV_VAR,
    PROPOSE_UI_ACTION_TOOL,
    build_tool_behaviors,
    make_ui_action_handler,
    requires_human_approval,
    state_prediction_specs_for,
)


class _CustomEvent:
    """Stand-in for the ag-ui CUSTOM event type."""

    def __init__(self, name: str, value: object) -> None:
        self.name = name
        self.value = value


class _Ctx:
    def __init__(self, result_data: object, tool_use_id: str = "t1") -> None:
        self.result_data = result_data
        self.tool_use_id = tool_use_id


def _drain(handler, ctx):
    """Collect an async generator synchronously (harness has no asyncio plugin)."""

    async def _collect():
        return [e async for e in handler(ctx)]

    return asyncio.run(_collect())


# ── Human-in-the-loop gating ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "tool",
    [
        "update_asset_details",
        "medialake-api___update_asset_details",
        "run_workflow_on_asset",
        "medialake-api___run_workflow_on_asset",
    ],
)
def test_mutating_tools_require_approval(tool):
    assert requires_human_approval(tool) is True


@pytest.mark.parametrize(
    "tool",
    [
        "list_pipelines",
        "medialake-api___list_pipelines",
        "search_assets",
        "get_asset",
        PROPOSE_UI_ACTION_TOOL,
    ],
)
def test_read_tools_are_not_gated(tool):
    # Gating reads would make the assistant unusable and train click-through.
    assert requires_human_approval(tool) is False


@needs_lib
def test_a_gated_tool_gets_interrupt_on_call():
    behaviors = build_tool_behaviors(
        ["medialake-api___update_asset_details"], custom_event_cls=_CustomEvent
    )
    assert behaviors["medialake-api___update_asset_details"].interrupt_on_call is True


# ── The per-deployment gate override ──────────────────────────────────────────
#
# The override exists so one environment can run writes unattended without the
# source every deployment ships changing meaning. These pin both directions,
# because the dangerous failure is not "the override does not work" — it is the
# override being in force when nobody intended it.


def test_unset_override_leaves_the_default_gate_in_force(monkeypatch):
    monkeypatch.delenv(HITL_OVERRIDE_ENV_VAR, raising=False)
    assert requires_human_approval("medialake-api___update_asset_details") is True
    assert requires_human_approval("medialake-api___run_workflow_on_asset") is True


def test_empty_override_ungates_every_write(monkeypatch):
    """The unattended-write configuration. Empty string, not unset."""
    monkeypatch.setenv(HITL_OVERRIDE_ENV_VAR, "")
    assert requires_human_approval("medialake-api___update_asset_details") is False
    assert requires_human_approval("medialake-api___run_workflow_on_asset") is False


def test_override_gates_exactly_what_it_names(monkeypatch):
    monkeypatch.setenv(HITL_OVERRIDE_ENV_VAR, "run_workflow_on_asset")
    assert requires_human_approval("medialake-api___run_workflow_on_asset") is True
    # Dropped from the list, so no longer gated — the point of a partial override.
    assert requires_human_approval("medialake-api___update_asset_details") is False


def test_override_tolerates_whitespace_and_blanks(monkeypatch):
    """A hand-edited env var is the normal way this gets set."""
    monkeypatch.setenv(HITL_OVERRIDE_ENV_VAR, " update_asset_details , , ")
    assert requires_human_approval("medialake-api___update_asset_details") is True
    assert requires_human_approval("medialake-api___run_workflow_on_asset") is False


@needs_lib
def test_ungated_write_gets_no_interrupt(monkeypatch):
    """The behaviour that matters: no interrupt means the write just runs."""
    monkeypatch.setenv(HITL_OVERRIDE_ENV_VAR, "")
    behaviors = build_tool_behaviors(
        ["medialake-api___update_asset_details"], custom_event_cls=_CustomEvent
    )
    # It may be absent entirely (no predictions, no gate) or present ungated.
    behavior = behaviors.get("medialake-api___update_asset_details")
    assert behavior is None or behavior.interrupt_on_call is False


@needs_lib
def test_an_ungated_tool_with_no_state_gets_no_behaviour_entry():
    behaviors = build_tool_behaviors(["medialake-api___list_pipelines"], custom_event_cls=_CustomEvent)
    assert "medialake-api___list_pipelines" not in behaviors


# ── Shared state ──────────────────────────────────────────────────────────────


def test_search_publishes_its_query_as_shared_state():
    assert state_prediction_specs_for("medialake-api___search_assets") == [
        ("search_query", "q")
    ]


def test_a_tool_with_no_mapping_publishes_nothing():
    assert state_prediction_specs_for("medialake-api___list_pipelines") == []


@needs_lib
def test_a_gated_tool_can_also_publish_state():
    behaviors = build_tool_behaviors(
        ["medialake-api___run_workflow_on_asset"], custom_event_cls=_CustomEvent
    )
    b = behaviors["medialake-api___run_workflow_on_asset"]
    assert b.interrupt_on_call is True
    assert [p.state_key for p in b.predict_state] == ["target_pipeline"]


# ── proposed actions as media.action parts ────────────────────────────────────


def test_a_proposed_action_is_emitted_as_a_media_action_part():
    handler = make_ui_action_handler(_CustomEvent)
    action = {
        "actionId": "act_0_1",
        "actionType": "navigate",
        "payload": {"target_path": "/assets/a1"},
        "summary": "Open a1",
    }
    events = _drain(handler, _Ctx(json.dumps({**action, "status": "proposed", "note": "x"})))
    assert len(events) == 1
    assert events[0].name == "ml.part"
    assert events[0].value == {
        "id": "act_0_1",
        "type": "media.action",
        "version": "1.0.0",
        "payload": {
            "actionId": "act_0_1",
            "uiActionKey": "navigate",
            "mode": "auto",
            "arguments": {"target_path": "/assets/a1"},
            "summary": "Open a1",
        },
    }


def test_an_action_the_user_must_apply_is_a_confirm_part():
    handler = make_ui_action_handler(_CustomEvent)
    action = {"actionId": "act_1_2", "actionType": "apply_canvas_change_set", "payload": {}}
    (event,) = _drain(handler, _Ctx(json.dumps(action)))
    assert event.value["payload"]["mode"] == "confirm"


def test_an_action_returned_as_content_blocks_is_still_read():
    handler = make_ui_action_handler(_CustomEvent)
    action = {"actionId": "act_2_3", "actionType": "apply_search_filter", "payload": {}}
    events = _drain(handler, _Ctx([{"text": json.dumps(action)}]))
    assert events and events[0].value["payload"]["uiActionKey"] == "apply_search_filter"


def test_the_action_part_passes_the_run_contract_profile():
    # A `ui_action` CUSTOM event is outside the C3 profile, so the run contract dropped
    # every proposed action before it reached the browser.
    from c3_profile import check_event, renderable

    handler = make_ui_action_handler(_CustomEvent)
    action = {"actionId": "act_3_4", "actionType": "open_drawer", "payload": {"id": "a1"}}
    (event,) = _drain(handler, _Ctx(json.dumps(action)))
    wire = {"type": "CUSTOM", "name": event.name, "value": event.value}
    assert check_event(wire) is wire
    assert renderable(event.value) == event.value


@pytest.mark.parametrize("bad", ["not json", "", None, "[1,2,3]", json.dumps({"noType": 1})])
def test_an_unusable_proposal_emits_nothing(bad):
    # Better a missing card than a malformed one the frontend cannot render.
    handler = make_ui_action_handler(_CustomEvent)
    assert _drain(handler, _Ctx(bad)) == []


@needs_lib
def test_the_ui_action_tool_always_has_a_behaviour():
    behaviors = build_tool_behaviors([], custom_event_cls=_CustomEvent)
    assert PROPOSE_UI_ACTION_TOOL in behaviors
    assert behaviors[PROPOSE_UI_ACTION_TOOL].skip_messages_snapshot is True
