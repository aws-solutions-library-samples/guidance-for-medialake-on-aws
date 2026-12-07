"""Chat Capability Registry route.

``GET /agents/{agentId}/chat-capabilities`` returns the **resolved** registry the
frontend and runtime consume: enabled mention types + the action catalog, with
the prohibited-scope ceiling applied and (for mentions) the Schema capabilities
document intersected.

Resolution = platform default ⊕ per-agent overlay ⊖ ceiling ∩ Schema. The
per-agent overlay is read from the agent record's ``chat_capabilities`` block
when present; absent means "inherit the platform default".
"""

import os

from aws_lambda_powertools import Logger
from domain.chat_capabilities import (
    ChatCapabilitiesConfig,
    resolve_chat_capabilities,
)
from domain.chat_capabilities_seed import default_chat_capabilities
from domain.errors import NotFoundError
from handler import app, tracer
from infra.fabric_repositories import AgentRegistryRepository

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)

TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")


def _agent_overlay(agent) -> ChatCapabilitiesConfig:
    """Read the per-agent chat_capabilities overlay, or an empty overlay.

    The overlay is stored on the agent record as a ``chat_capabilities`` block
    (same item family as skills). Absent → inherit the platform default. Tolerant
    of both an attribute (typed model) and a raw dict (untyped storage).
    """
    raw = getattr(agent, "chat_capabilities", None)
    if raw is None and isinstance(agent, dict):
        raw = agent.get("chat_capabilities")
    if raw is None:
        return ChatCapabilitiesConfig()
    if isinstance(raw, ChatCapabilitiesConfig):
        return raw
    try:
        return ChatCapabilitiesConfig.model_validate(raw)
    except Exception:  # noqa: BLE001 — a malformed overlay must not break chat
        logger.warning("Malformed chat_capabilities overlay — using platform default")
        return ChatCapabilitiesConfig()


@app.get("/agents/<agent_id>/chat-capabilities")
@tracer.capture_method
def get_chat_capabilities(agent_id: str):
    """Return the resolved chat capability registry for an agent."""
    ctx = get_current_context()
    # The tenant's agent or a platform agent (the seeded interface agent);
    # another tenant's is not found.
    agent = AgentRegistryRepository(TABLE_NAME, tenant_id=ctx.tenant_id).get_agent(agent_id)
    if agent is None:
        raise NotFoundError(f"unknown agent {agent_id}")

    # Schema mention types (the intrinsic capabilities document's resolvableTypes)
    # would further intersect the enabled mentions with what structurally exists.
    # Left as a follow-up cross-call; for now mentions resolve from the registry
    # (still ceiling-gated). Passing None skips the Schema intersection.
    schema_types = None

    resolved = resolve_chat_capabilities(
        agent_id,
        platform_default=default_chat_capabilities(),
        agent_overlay=_agent_overlay(agent),
        schema_mention_types=schema_types,
    )
    return json_response(resolved)
