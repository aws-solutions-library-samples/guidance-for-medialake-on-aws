"""Platform-default seed for the Chat Capability Registry.

The initial catalog mirrors the vocabulary the chat previously hard-coded, but
now as configurable entries. Read/navigation/selection actions are enabled with
``auto``/``confirm`` gates; mutation-plane actions are enabled but ``interrupt``
(HITL) — or left disabled — so writes are opt-in and gated by default, matching
the deferred confirmation-gate stance.

Pure Python, zero AWS imports.
"""

from __future__ import annotations

from domain.chat_capabilities import (
    ActionCapabilityConfig,
    CapabilityChannel,
    CapabilityGate,
    CapabilityPlane,
    CapabilitySurface,
    ChatCapabilitiesConfig,
    MentionCapabilityConfig,
)


def _action(
    type_: str,
    label: str,
    description: str,
    plane: CapabilityPlane,
    *,
    gate: CapabilityGate = CapabilityGate.CONFIRM,
    auto_apply_ms: int | None = None,
    arrival_path: str | None = None,
    required_scopes: list[str] | None = None,
    channel: CapabilityChannel = CapabilityChannel.DATA,
    surface: CapabilitySurface = CapabilitySurface.INLINE,
    supersedes: list[str] | None = None,
    custom_renderer: str | None = None,
    payload_schema: dict | None = None,
    enabled: bool = True,
) -> ActionCapabilityConfig:
    return ActionCapabilityConfig(
        type=type_,
        enabled=enabled,
        label=label,
        description=description,
        plane=plane,
        gate=gate,
        auto_apply_ms=auto_apply_ms,
        arrival_path=arrival_path,
        required_scopes=required_scopes or [],
        channel=channel,
        surface=surface,
        supersedes=supersedes or [],
        custom_renderer=custom_renderer,
        payload_schema=payload_schema or {},
    )


DEFAULT_ACTIONS: list[ActionCapabilityConfig] = [
    _action(
        "navigate",
        "Navigate",
        "Take the user to a page or resource.",
        CapabilityPlane.NAVIGATION,
        gate=CapabilityGate.AUTO,
        auto_apply_ms=3000,
        payload_schema={
            "type": "object",
            "properties": {"target_path": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["target_path"],
        },
    ),
    _action(
        "apply_search_filter",
        "Apply search filter",
        "Run a search with the given query.",
        CapabilityPlane.SEARCH,
        gate=CapabilityGate.AUTO,
        auto_apply_ms=3000,
        arrival_path="/search",
        required_scopes=["assets:search"],
        payload_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    ),
    _action(
        "set_filter",
        "Set filter",
        "Set a field filter on the current view.",
        CapabilityPlane.SELECTION,
        gate=CapabilityGate.CONFIRM,
        payload_schema={
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "op": {"type": "string"},
                "value": {},
            },
            "required": ["field", "op", "value"],
        },
    ),
    _action(
        "select_rows",
        "Select assets",
        "Select the given assets in the current view.",
        CapabilityPlane.SELECTION,
        gate=CapabilityGate.CONFIRM,
        payload_schema={
            "type": "object",
            "properties": {"assetIds": {"type": "array", "items": {"type": "string"}}},
            "required": ["assetIds"],
        },
    ),
    _action(
        "open_drawer",
        "Open detail",
        "Open a detail drawer for an asset or entity.",
        CapabilityPlane.NAVIGATION,
        gate=CapabilityGate.CONFIRM,
        payload_schema={
            "type": "object",
            "properties": {"target": {"type": "string"}, "id": {"type": "string"}},
            "required": ["target", "id"],
        },
    ),
    _action(
        "select_workflow",
        "Choose a workflow",
        "Present runnable workflows for the user to pick from (↑/↓ + Enter).",
        CapabilityPlane.PIPELINE,
        gate=CapabilityGate.CONFIRM,
        custom_renderer="select_workflow",
        surface=CapabilitySurface.STANDALONE,
        required_scopes=["pipelines:read"],
        payload_schema={
            "type": "object",
            "properties": {
                "assetId": {"type": "string"},
                "choices": {"type": "array"},
            },
            "required": ["choices"],
        },
    ),
    _action(
        "apply_canvas_change_set",
        "Build on canvas",
        (
            "Add nodes AND the connections between them on the pipeline canvas for "
            "user review. Handle names are the node's declared output/input names "
            "(e.g. trigger, image, analysis, upstream_result) — read them off the "
            "node catalog; they are almost never 'output'/'input'."
        ),
        CapabilityPlane.CANVAS,
        gate=CapabilityGate.CONFIRM,
        custom_renderer="apply_canvas_change_set",
        surface=CapabilitySurface.STANDALONE,
        required_scopes=["pipelines:read"],
        # Spelled out to `items` level on purpose. This was `{"type": "array"}`
        # twice over with no `required`, which told the model nothing: it never
        # learned that `addConnections` existed, let alone that an edge names
        # handles, so change sets arrived as nodes with no edges. The runtime
        # renders this schema verbatim into the system prompt, so every field name
        # and description here is instruction the model actually reads.
        payload_schema={
            "type": "object",
            "properties": {
                "addNodes": {
                    "type": "array",
                    "description": "Nodes to place on the canvas.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ref": {
                                "type": "string",
                                "description": (
                                    "Your own id for this node, unique within the "
                                    "change set; addConnections refers to it."
                                ),
                            },
                            "nodeId": {
                                "type": "string",
                                "description": "Catalog node id, e.g. 'analyze-image'.",
                            },
                            "fieldValues": {
                                "type": "object",
                                "description": "The node's parameter values.",
                            },
                        },
                        "required": ["ref", "nodeId"],
                    },
                },
                "addConnections": {
                    "type": "array",
                    "description": (
                        "Edges wiring the nodes together. Required whenever the "
                        "change set has more than one node — nodes without edges "
                        "are not a pipeline."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "from": {
                                "type": "string",
                                "description": "ref of the source node.",
                            },
                            "fromHandle": {
                                "type": "string",
                                "description": (
                                    "Declared OUTPUT handle name on the source "
                                    "node, e.g. 'trigger', 'analysis'. Omit only "
                                    "if unknown; never guess 'output'."
                                ),
                            },
                            "to": {
                                "type": "string",
                                "description": "ref of the target node.",
                            },
                            "toHandle": {
                                "type": "string",
                                "description": (
                                    "Declared INPUT handle name on the target "
                                    "node, e.g. 'image', 'upstream_result'. Omit "
                                    "only if unknown; never guess 'input'."
                                ),
                            },
                        },
                        "required": ["from", "to"],
                    },
                },
            },
            "required": ["addNodes", "addConnections"],
        },
    ),
    _action(
        "save_media_result",
        "Save result",
        "Save a generated media result as a new version or derived asset.",
        CapabilityPlane.MUTATION,
        gate=CapabilityGate.INTERRUPT,
        payload_schema={
            "type": "object",
            "properties": {"assetId": {"type": "string"}, "operation": {"type": "string"}},
        },
    ),
    # Mutation-plane actions are enabled but INTERRUPT-gated (HITL). run_workflow
    # and bulk_tag launch/mutate, so they require explicit approval.
    _action(
        "run_workflow",
        "Run workflow",
        "Launch a workflow (asynchronous).",
        CapabilityPlane.MUTATION,
        gate=CapabilityGate.INTERRUPT,
        required_scopes=["pipelines:read"],
        payload_schema={
            "type": "object",
            "properties": {"workflowId": {"type": "string"}, "assetId": {"type": "string"}},
            "required": ["workflowId"],
        },
    ),
    _action(
        "bulk_tag",
        "Bulk tag",
        "Add tags to multiple assets.",
        CapabilityPlane.MUTATION,
        gate=CapabilityGate.INTERRUPT,
        # No assets:write in the ceiling yet — ships DISABLED until the write
        # scope is admitted, so it cannot be enabled in violation of the ceiling.
        enabled=False,
        payload_schema={
            "type": "object",
            "properties": {
                "assetIds": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["assetIds", "tags"],
        },
    ),
]


# Mentions default-enable the currently-live content types; dormant ones stay off
# and are additionally gated by the Schema-doc intersection at resolve time.
DEFAULT_MENTIONS: list[MentionCapabilityConfig] = [
    MentionCapabilityConfig(type="asset", enabled=True, required_scopes=["assets:read"]),
    MentionCapabilityConfig(type="collection", enabled=True, required_scopes=["collections:read"]),
    MentionCapabilityConfig(type="pipeline", enabled=True, required_scopes=["pipelines:read"]),
    MentionCapabilityConfig(type="person", enabled=True),
]


def default_chat_capabilities() -> ChatCapabilitiesConfig:
    """The platform-default registry seeded for a fresh deployment."""
    return ChatCapabilitiesConfig(
        actions=list(DEFAULT_ACTIONS),
        mentions=list(DEFAULT_MENTIONS),
    )
