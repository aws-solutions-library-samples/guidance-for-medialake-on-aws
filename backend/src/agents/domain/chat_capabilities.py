"""Chat Capability Registry — configurable mentions + actions.

Replaces the previously hard-coded chat action vocabulary (a frontend TS union +
XML prompt) and the implicit "every routable Schema type is a mention" behavior
with a single, server-driven, admin-governed registry resolved per agent.

Two capability kinds:

* **Actions** — a data-defined catalog. Each enabled entry becomes (a) a tool /
  allowed CUSTOM ``ui_action`` the model may use and (b) a card the frontend
  renders (generic, driven by the entry). Replaces ``ResponseActionType`` +
  ``AUTO_APPLY_ACTION_TYPES`` + ``ARRIVAL_PATH`` + the XML system prompt.
* **Mentions** — an enablement overlay on top of the Schema Service capabilities
  document. The Schema doc defines what types structurally exist; the registry
  defines which are approved/enabled for this agent's ``@`` composer.

Resolution: platform default ⊕ per-agent overlay, minus the prohibited-scope
ceiling (an entry whose ``required_scopes`` exceed the ceiling can never be
enabled), and — for mentions — intersected with the Schema doc's routable types.
Mutation-plane actions may never auto-apply.

Pure Python, zero AWS imports (AGENTS.md rule B1).
"""

from __future__ import annotations

import json
from enum import Enum

from domain.skill_provisioning import scope_ceiling_excess

from shared_utilities.models import BaseResponse, InternalModel

# =============================================================================
# Enums
# =============================================================================


class CapabilityGate(str, Enum):
    """How an action reaches effect once proposed."""

    AUTO = "auto"  # auto-applies after auto_apply_ms (read/navigation only)
    CONFIRM = "confirm"  # user clicks Apply on the card
    INTERRUPT = "interrupt"  # AG-UI interrupt / approval gate (HITL) — required for writes


class CapabilityPlane(str, Enum):
    NAVIGATION = "navigation"
    SELECTION = "selection"
    SEARCH = "search"
    MUTATION = "mutation"  # writes — never AUTO
    CANVAS = "canvas"
    PIPELINE = "pipeline"


class CapabilityChannel(str, Enum):
    TOOL = "tool"  # AG-UI tool call the model decides to make
    DATA = "data"  # AG-UI CUSTOM ui_action the backend attaches


class CapabilitySurface(str, Enum):
    INLINE = "inline"
    STANDALONE = "standalone"


# =============================================================================
# Stored config models (per-agent overlay + per-platform default)
# =============================================================================


class ActionCapabilityConfig(InternalModel):
    """One entry in the action catalog (stored form)."""

    type: str
    enabled: bool = False
    label: str = ""
    description: str = ""
    payload_schema: dict = {}
    plane: CapabilityPlane = CapabilityPlane.NAVIGATION
    required_scopes: list[str] = []
    gate: CapabilityGate = CapabilityGate.CONFIRM
    auto_apply_ms: int | None = None
    arrival_path: str | None = None
    surface: CapabilitySurface = CapabilitySurface.INLINE
    channel: CapabilityChannel = CapabilityChannel.DATA
    supersedes: list[str] = []
    custom_renderer: str | None = None


class MentionCapabilityConfig(InternalModel):
    """Enablement overlay for ONE mention type (on top of the Schema doc)."""

    type: str
    enabled: bool = False
    label_override: str | None = None
    default_key_override: str | None = None
    searchable_override: bool | None = None
    required_scopes: list[str] = []


class ChatCapabilitiesConfig(InternalModel):
    """Stored per-agent (overlay) and per-platform (default)."""

    actions: list[ActionCapabilityConfig] = []
    mentions: list[MentionCapabilityConfig] = []


# =============================================================================
# Resolved (response) models — the wire contract to FE + runtime
# =============================================================================


class ResolvedActionCapability(BaseResponse):
    type: str
    label: str
    description: str
    payload_schema: dict
    plane: str
    gate: str
    auto_apply_ms: int | None = None
    arrival_path: str | None = None
    surface: str
    channel: str
    supersedes: list[str] = []
    custom_renderer: str | None = None


class ResolvedMentionCapability(BaseResponse):
    type: str
    label: str
    default_key: str | None = None
    searchable: bool = False


class ResolvedChatCapabilities(BaseResponse):
    agent_id: str
    actions: list[ResolvedActionCapability] = []
    mentions: list[ResolvedMentionCapability] = []


# =============================================================================
# Validation
# =============================================================================


class CapabilityValidationError(ValueError):
    """An action/mention config violates a hard rule (ceiling or gate)."""


def validate_action_config(action: ActionCapabilityConfig) -> None:
    """Raise if an action config cannot be enabled as written.

    Hard rules (enforced on write, defense-in-depth on read):
    - required_scopes must be within the prohibited-scope ceiling.
    - a MUTATION-plane action may never use gate=AUTO (writes are never auto).
    """
    excess = scope_ceiling_excess(action.required_scopes)
    if excess:
        raise CapabilityValidationError(
            f"action '{action.type}' requires scopes outside the ceiling: {excess}"
        )
    if action.plane == CapabilityPlane.MUTATION and action.gate == CapabilityGate.AUTO:
        raise CapabilityValidationError(
            f"action '{action.type}' is a mutation and may not auto-apply"
        )


def validate_mention_config(mention: MentionCapabilityConfig) -> None:
    excess = scope_ceiling_excess(mention.required_scopes)
    if excess:
        raise CapabilityValidationError(
            f"mention '{mention.type}' requires scopes outside the ceiling: {excess}"
        )


# =============================================================================
# Resolution
# =============================================================================


def _overlay_actions(
    platform: list[ActionCapabilityConfig], overlay: list[ActionCapabilityConfig]
) -> list[ActionCapabilityConfig]:
    """Merge platform defaults with the per-agent overlay; overlay wins per ``type``."""
    by_type: dict[str, ActionCapabilityConfig] = {a.type: a for a in platform}
    for a in overlay:
        by_type[a.type] = a
    return list(by_type.values())


def _overlay_mentions(
    platform: list[MentionCapabilityConfig], overlay: list[MentionCapabilityConfig]
) -> dict[str, MentionCapabilityConfig]:
    by_type: dict[str, MentionCapabilityConfig] = {m.type: m for m in platform}
    for m in overlay:
        by_type[m.type] = m
    return by_type


def resolve_chat_capabilities(
    agent_id: str,
    *,
    platform_default: ChatCapabilitiesConfig,
    agent_overlay: ChatCapabilitiesConfig,
    schema_mention_types: dict[str, dict] | None = None,
) -> ResolvedChatCapabilities:
    """Resolve the effective chat capabilities for an agent.

    Args:
        schema_mention_types: the Schema capabilities document's ``resolvableTypes``
            (``{type: {dormant, resolver, displayName, defaultKey, searchable, ...}}``).
            A mention is only surfaced if it is present, routable (not dormant),
            and enabled in the registry. When ``None``, mentions resolve purely
            from the registry (Schema intersection skipped — used in unit tests).
    """
    # --- actions ---------------------------------------------------------
    merged_actions = _overlay_actions(platform_default.actions, agent_overlay.actions)
    resolved_actions: list[ResolvedActionCapability] = []
    for a in merged_actions:
        if not a.enabled:
            continue
        if scope_ceiling_excess(a.required_scopes):
            continue  # ceiling wins (defense-in-depth; also enforced on write)
        if a.plane == CapabilityPlane.MUTATION and a.gate == CapabilityGate.AUTO:
            continue  # writes never auto-apply
        resolved_actions.append(
            ResolvedActionCapability(
                type=a.type,
                label=a.label or a.type,
                description=a.description,
                payload_schema=a.payload_schema,
                plane=a.plane.value,
                gate=a.gate.value,
                auto_apply_ms=a.auto_apply_ms if a.gate == CapabilityGate.AUTO else None,
                arrival_path=a.arrival_path,
                surface=a.surface.value,
                channel=a.channel.value,
                supersedes=list(a.supersedes),
                custom_renderer=a.custom_renderer,
            )
        )

    # --- mentions --------------------------------------------------------
    merged_mentions = _overlay_mentions(platform_default.mentions, agent_overlay.mentions)
    resolved_mentions: list[ResolvedMentionCapability] = []
    for mtype, cfg in merged_mentions.items():
        if not cfg.enabled:
            continue
        if scope_ceiling_excess(cfg.required_scopes):
            continue
        schema_entry: dict = {}
        if schema_mention_types is not None:
            schema_entry = schema_mention_types.get(mtype) or {}
            if not schema_entry:
                continue  # not present in Schema doc → cannot mention it
            resolver = schema_entry.get("resolver") or {}
            template = resolver.get("endpointTemplate")
            if schema_entry.get("dormant") or not template:
                continue  # dormant / unroutable → not selectable
        label = cfg.label_override or schema_entry.get("displayName") or mtype
        default_key = cfg.default_key_override or schema_entry.get("defaultKey")
        searchable = (
            cfg.searchable_override
            if cfg.searchable_override is not None
            else bool(schema_entry.get("searchable", False))
        )
        resolved_mentions.append(
            ResolvedMentionCapability(
                type=mtype,
                label=label,
                default_key=default_key,
                searchable=searchable,
            )
        )

    return ResolvedChatCapabilities(
        agent_id=agent_id,
        actions=resolved_actions,
        mentions=resolved_mentions,
    )


# =============================================================================
# Prompt fragment generation (for the runtime's system prompt)
# =============================================================================


def generate_action_prompt_fragment(resolved: ResolvedChatCapabilities) -> str:
    """Generate the system-prompt fragment describing the enabled actions.

    Replaces the hand-written XML examples. A disabled action is absent here AND
    from the model's tool set, so the model cannot invoke it. Deterministic
    (sorted by type) so the prompt is stable across resolves.
    """
    if not resolved.actions:
        return ""
    lines = [
        "## UI actions you may take",
        "When the user's intent matches one of these, take the action — the "
        "runtime turns it into a card the user approves. Describe your intent in "
        "one short sentence; do NOT emit XML or raw JSON.",
        "",
    ]
    for a in sorted(resolved.actions, key=lambda x: x.type):
        gate_note = {
            "auto": "applies automatically",
            "confirm": "the user confirms on a card",
            "interrupt": "requires explicit approval",
        }.get(a.gate, a.gate)
        lines.append(f"- **{a.type}** ({a.plane}): {a.label} — {a.description} [{gate_note}]")
        # payload_schema is the only description of the payload's field names that
        # exists anywhere. Omitting it here left the model to infer the shape from
        # the label, which is how canvas change sets arrived with nodes and no
        # connections. Compact separators keep the prompt budget honest.
        if a.payload_schema and a.payload_schema.get("properties"):
            lines.append(f"  - payload: `{json.dumps(a.payload_schema, separators=(',', ':'))}`")
    return "\n".join(lines)
