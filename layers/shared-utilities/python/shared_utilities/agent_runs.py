"""The agent run a write belongs to — what an owner needs before it stamps ``origin: agent``.

An agent writes through the AgentCore Gateway. The custom authorizer binds every
gateway delegated call to an open run of the caller (the run index: the run
exists, is open, is in the token's tenant, and its actor is the user the call is on
behalf of), and the gateway interceptor — the only writer of a gateway call's
headers — names the run's agent, version and session. The authorizer copies those
facts into its context for the gateway path only; the API middleware puts them on
the request context (``agent_invocation_id``, ``agent_id``, ``agent_version``,
``agent_session_id``, ``agent_run_kind``).

So the owner reads the run off its own request context: no call to the agents
service, no header a person could set. A request that did
not come through the gateway, or whose run has no agent (an external MCP client's
direct call), names no run, and the write is stamped as its principal.
"""

from __future__ import annotations

from typing import Any


def verified_agent_run_for(ctx: Any, *, source_service: str = "") -> dict[str, Any] | None:
    """The verified agent run a request carries, or ``None``.

    ``source_service`` is kept for the callers' signature; nothing is fetched.
    """
    invocation_id = str(getattr(ctx, "agent_invocation_id", "") or "")
    agent_id = str(getattr(ctx, "agent_id", "") or "")
    if not invocation_id or not agent_id:
        return None
    # The gateway path only: a service principal acting for the gateway client.
    if getattr(ctx, "principal_type", "") != "service" or not getattr(ctx, "acting_service", ""):
        return None
    agent: dict[str, Any] = {"kind": "agent", "id": agent_id, "nameAtWrite": ""}
    version = str(getattr(ctx, "agent_version", "") or "")
    if version:
        agent["version"] = version
    run: dict[str, Any] = {
        "verified": True,
        "invocationId": invocation_id,
        "agent": agent,
        "kind": str(getattr(ctx, "agent_run_kind", "") or ""),
        "principalId": str(getattr(ctx, "user_id", "") or ""),
    }
    session_id = str(getattr(ctx, "agent_session_id", "") or "")
    if session_id:
        run["sessionId"] = session_id
    return run
