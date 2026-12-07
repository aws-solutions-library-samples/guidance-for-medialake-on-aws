"""Chat Capability Registry resolution + validation."""

from __future__ import annotations

import json

import pytest

from agents.domain.chat_capabilities import (
    ActionCapabilityConfig,
    CapabilityGate,
    CapabilityPlane,
    CapabilityValidationError,
    ChatCapabilitiesConfig,
    MentionCapabilityConfig,
    generate_action_prompt_fragment,
    resolve_chat_capabilities,
    validate_action_config,
)
from agents.domain.chat_capabilities_seed import default_chat_capabilities


def _cfg(actions=None, mentions=None) -> ChatCapabilitiesConfig:
    return ChatCapabilitiesConfig(actions=actions or [], mentions=mentions or [])


def test_disabled_actions_are_omitted():
    platform = _cfg(
        actions=[
            ActionCapabilityConfig(type="navigate", enabled=True, plane=CapabilityPlane.NAVIGATION),
            ActionCapabilityConfig(
                type="set_filter", enabled=False, plane=CapabilityPlane.SELECTION
            ),
        ]
    )
    r = resolve_chat_capabilities("a1", platform_default=platform, agent_overlay=_cfg())
    assert [a.type for a in r.actions] == ["navigate"]


def test_agent_overlay_wins_per_type():
    platform = _cfg(
        actions=[
            ActionCapabilityConfig(type="navigate", enabled=True, plane=CapabilityPlane.NAVIGATION)
        ]
    )
    overlay = _cfg(
        actions=[
            ActionCapabilityConfig(type="navigate", enabled=False, plane=CapabilityPlane.NAVIGATION)
        ]
    )
    r = resolve_chat_capabilities("a1", platform_default=platform, agent_overlay=overlay)
    assert r.actions == []  # overlay disabled it


def test_ceiling_removes_over_scoped_actions():
    platform = _cfg(
        actions=[
            ActionCapabilityConfig(
                type="delete_all",
                enabled=True,
                plane=CapabilityPlane.MUTATION,
                gate=CapabilityGate.CONFIRM,
                required_scopes=["assets:delete"],  # not in ceiling
            ),
        ]
    )
    r = resolve_chat_capabilities("a1", platform_default=platform, agent_overlay=_cfg())
    assert r.actions == []


def test_mutation_auto_gate_is_dropped():
    platform = _cfg(
        actions=[
            ActionCapabilityConfig(
                type="save",
                enabled=True,
                plane=CapabilityPlane.MUTATION,
                gate=CapabilityGate.AUTO,
                auto_apply_ms=1000,
            ),
        ]
    )
    r = resolve_chat_capabilities("a1", platform_default=platform, agent_overlay=_cfg())
    assert r.actions == []  # writes never auto-apply


def test_validate_rejects_mutation_auto_and_over_scope():
    with pytest.raises(CapabilityValidationError):
        validate_action_config(
            ActionCapabilityConfig(
                type="x", plane=CapabilityPlane.MUTATION, gate=CapabilityGate.AUTO
            )
        )
    with pytest.raises(CapabilityValidationError):
        validate_action_config(ActionCapabilityConfig(type="y", required_scopes=["tenants:admin"]))


def test_mentions_intersect_schema_when_provided():
    platform = _cfg(
        mentions=[
            MentionCapabilityConfig(type="asset", enabled=True, required_scopes=["assets:read"]),
            MentionCapabilityConfig(type="ghost", enabled=True),
        ]
    )
    schema = {
        "asset": {
            "displayName": "Asset",
            "defaultKey": "name",
            "searchable": True,
            "resolver": {"endpointTemplate": "/assets/{id}"},
            "dormant": False,
        },
        # "ghost" is absent from schema -> dropped
        "collection": {"resolver": {"endpointTemplate": "/c/{id}"}},
    }
    r = resolve_chat_capabilities(
        "a1", platform_default=platform, agent_overlay=_cfg(), schema_mention_types=schema
    )
    assert [m.type for m in r.mentions] == ["asset"]
    assert r.mentions[0].label == "Asset" and r.mentions[0].searchable is True


def test_dormant_schema_type_is_not_selectable():
    platform = _cfg(
        mentions=[
            MentionCapabilityConfig(type="asset", enabled=True, required_scopes=["assets:read"])
        ]
    )
    schema = {"asset": {"dormant": True, "resolver": {"endpointTemplate": "/assets/{id}"}}}
    r = resolve_chat_capabilities(
        "a1", platform_default=platform, agent_overlay=_cfg(), schema_mention_types=schema
    )
    assert r.mentions == []


def test_seed_default_is_valid_and_resolvable():
    seed = default_chat_capabilities()
    # Every enabled action in the seed must pass validation (ceiling + gate).
    for a in seed.actions:
        if a.enabled:
            validate_action_config(a)
    r = resolve_chat_capabilities("a1", platform_default=seed, agent_overlay=_cfg())
    types = {a.type for a in r.actions}
    assert "navigate" in types and "apply_search_filter" in types
    # bulk_tag ships disabled (no write scope in ceiling) -> not resolved.
    assert "bulk_tag" not in types


def test_prompt_fragment_lists_enabled_actions_only():
    seed = default_chat_capabilities()
    r = resolve_chat_capabilities("a1", platform_default=seed, agent_overlay=_cfg())
    frag = generate_action_prompt_fragment(r)
    assert "navigate" in frag and "apply_search_filter" in frag
    assert "bulk_tag" not in frag


def test_prompt_fragment_carries_the_payload_schema():
    """The payload's field names have to reach the model, or it invents them.

    The fragment used to emit only type/plane/label/description/gate. The registry
    knew the payload shape and threw it away, so the entire specification the model
    had for a canvas change set was the phrase "Build on canvas" — which is how
    pipelines arrived as nodes with no connections.
    """
    seed = default_chat_capabilities()
    r = resolve_chat_capabilities("a1", platform_default=seed, agent_overlay=_cfg())
    frag = generate_action_prompt_fragment(r)
    assert "addNodes" in frag, "the model cannot fill in a field it is never shown"
    assert "addConnections" in frag
    assert "fromHandle" in frag and "toHandle" in frag


def test_canvas_schema_requires_connections_and_names_the_handle_fields():
    """`addConnections` is required, and an edge's fields are spelled out.

    Both were absent: `{"type": "array"}` with no `items` and no `required` made
    edges optional and their field names unknowable.
    """
    seed = default_chat_capabilities()
    canvas = next(a for a in seed.actions if a.type == "apply_canvas_change_set")
    schema = canvas.payload_schema
    assert schema["required"] == ["addNodes", "addConnections"]
    edge = schema["properties"]["addConnections"]["items"]
    assert set(edge["properties"]) == {"from", "fromHandle", "to", "toHandle"}
    assert edge["required"] == ["from", "to"]
    node = schema["properties"]["addNodes"]["items"]
    assert node["required"] == ["ref", "nodeId"]


def test_canvas_description_does_not_teach_the_output_input_handle_names():
    """The defaults that broke this must not be recommended anywhere.

    Only 8 of 132 shipped node types have an output named `output` and 18 of 122
    have an input named `input`, so those two names are close to always wrong.
    """
    seed = default_chat_capabilities()
    canvas = next(a for a in seed.actions if a.type == "apply_canvas_change_set")
    blob = canvas.description + json.dumps(canvas.payload_schema)
    assert "never guess 'output'" in blob
    assert "never guess 'input'" in blob
