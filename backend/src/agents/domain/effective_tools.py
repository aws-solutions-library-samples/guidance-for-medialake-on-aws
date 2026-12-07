"""The effective tool set of a run.

Pure functions over plain facts, so the run start, the chat options and the
gateway interceptor apply one rule:

    effective = registered and approved, entitled to the tenant and
    the user, assigned to the agent, enabled in the chat
    (chat runs only), healthy, and not quarantined, suspended
    or retired — after the platform, tenant and version denies, in that
    order.

A session enable of a tool outside that set has no effect, and a disable only
narrows. An approved server that was not seeded is off in a chat until the user
switches it on. The run's grant (task and child runs) and the per-call
authorization are applied by their callers.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ServerFacts:
    """What the rules read of an MCP server, or of the seeded catalogue."""

    server_id: str
    owner_scope: str  # platform | tenant | team | user
    owner_id: str
    team_id: str | None = None
    approval_status: str = "approved"
    status: str = "available"
    health: str = "unknown"
    seeded: bool = False
    display_name: str = ""


@dataclass(frozen=True)
class ToolFacts:
    """What the rules read of a tool."""

    tool_id: str
    server_id: str
    gateway_tool_name: str
    status: str = "active"
    effect_class: str = "read"
    display_name: str = ""


@dataclass
class EffectiveInputs:
    """Everything one run start or one options read knows about the caller."""

    user_id: str
    team_ids: list[str]
    #: item id -> allowed team ids
    restrictions: dict[str, list[str]]
    #: owner kind -> whether that kind may own servers
    switches: dict[str, bool]
    catalogue_enablements: list[str]
    direct_tool_ids: list[str]
    #: server and tool ids assigned to the agent, in the platform or tenant partition
    assigned_ids: set[str]
    accepts_user_supplied_tools: bool
    platform_denies: list[str] = field(default_factory=list)
    tenant_denies: list[str] = field(default_factory=list)
    version_denies: list[str] = field(default_factory=list)
    #: The chat's saved tool selection for a chat run; None means no selection was saved
    selection: Any = None
    chat: bool = True


def entitled(
    server: ServerFacts,
    *,
    user_id: str,
    team_ids: Iterable[str],
    restrictions: dict[str, list[str]],
    switches: dict[str, bool],
    catalogue_enablements: Iterable[str],
) -> bool:
    """Whether the user is entitled to the server: catalogue enablement, team
    restrictions and the owner-kind switches."""
    teams = set(team_ids)
    scope = server.owner_scope
    if (
        scope == "platform"
        and not server.seeded
        and server.server_id not in set(catalogue_enablements)
    ):
        return False
    if scope in ("platform", "tenant"):
        allowed = restrictions.get(server.server_id)
        return not allowed or bool(teams & set(allowed))
    if scope == "team":
        return bool(switches.get("team")) and server.team_id in teams
    if scope == "user":
        return bool(switches.get("user")) and server.owner_id == user_id
    return False


def usable_server(server: ServerFacts) -> bool:
    """Registered and approved, available, and not unhealthy."""
    return (
        server.approval_status == "approved"
        and server.status == "available"
        and server.health != "unhealthy"
    )


def assigned(tool: ToolFacts, server: ServerFacts, inputs: EffectiveInputs) -> bool:
    """Direct, by assignment, or a user-supplied server the version accepts."""
    if tool.tool_id in inputs.direct_tool_ids:
        return True
    if tool.tool_id in inputs.assigned_ids or server.server_id in inputs.assigned_ids:
        return True
    return server.owner_scope in ("team", "user") and inputs.accepts_user_supplied_tools


def deny_reason(tool: ToolFacts, server: ServerFacts, inputs: EffectiveInputs) -> str | None:
    """The first deny that names the tool or its server, in the fixed order."""
    ids = {tool.tool_id, server.server_id}
    for reason, denies in (
        ("platform-deny", inputs.platform_denies),
        ("tenant-deny", inputs.tenant_denies),
        ("version-deny", inputs.version_denies),
    ):
        if ids & set(denies):
            return reason
    return None


def session_enabled(tool: ToolFacts, server: ServerFacts, selection: Any) -> bool:
    """A tool choice wins over its server's; seeded servers start on."""
    if selection is not None:
        if tool.tool_id in selection.disabled_tool_ids:
            return False
        if tool.tool_id in selection.enabled_tool_ids:
            return True
        if server.server_id in selection.disabled_server_ids:
            return False
        if server.server_id in selection.enabled_server_ids:
            return True
    return server.seeded


def effective_tools(
    tools: Iterable[ToolFacts], servers: dict[str, ServerFacts], inputs: EffectiveInputs
) -> list[ToolFacts]:
    """The tools a run may use, sorted by tool id."""
    out: list[ToolFacts] = []
    for tool in tools:
        server = servers.get(tool.server_id)
        if server is None or tool.status != "active" or not usable_server(server):
            continue
        if not entitled(
            server,
            user_id=inputs.user_id,
            team_ids=inputs.team_ids,
            restrictions=inputs.restrictions,
            switches=inputs.switches,
            catalogue_enablements=inputs.catalogue_enablements,
        ):
            continue
        if not assigned(tool, server, inputs):
            continue
        if deny_reason(tool, server, inputs) is not None:
            continue
        if inputs.chat and not session_enabled(tool, server, inputs.selection):
            continue
        out.append(tool)
    return sorted(out, key=lambda t: t.tool_id)


def server_switch_state(
    server_id: str, tools: Iterable[ToolFacts], server: ServerFacts, selection: Any
) -> str:
    """On, off or mixed over the server's tools."""
    states = {session_enabled(t, server, selection) for t in tools if t.server_id == server_id}
    if states == {True}:
        return "on"
    if states == {False} or not states:
        return "off"
    return "mixed"


def chat_servers(
    tools: Iterable[ToolFacts], servers: dict[str, ServerFacts], inputs: EffectiveInputs
) -> list[dict[str, Any]]:
    """The servers a chat may switch, each with its tools and availability.

    Entitled, approved, available or suspended, with at least one
    assigned tool that no deny removes; quarantined and retired tools are not
    offered. ``enabled`` is the server switch (on or mixed counts as on).
    """
    by_server: dict[str, list[ToolFacts]] = {}
    for tool in tools:
        server = servers.get(tool.server_id)
        if server is None or tool.status != "active":
            continue
        if server.approval_status != "approved" or server.status not in ("available", "suspended"):
            continue
        if not entitled(
            server,
            user_id=inputs.user_id,
            team_ids=inputs.team_ids,
            restrictions=inputs.restrictions,
            switches=inputs.switches,
            catalogue_enablements=inputs.catalogue_enablements,
        ):
            continue
        if not assigned(tool, server, inputs) or deny_reason(tool, server, inputs) is not None:
            continue
        by_server.setdefault(server.server_id, []).append(tool)
    out: list[dict[str, Any]] = []
    for server_id, listed in sorted(by_server.items()):
        server = servers[server_id]
        if server.status == "suspended":
            availability = "suspended"
        elif server.health == "unhealthy":
            availability = "unhealthy"
        else:
            availability = "available"
        state = server_switch_state(server_id, listed, server, inputs.selection)
        out.append(
            {
                "serverId": server_id,
                "displayName": server.display_name or server_id,
                "ownerScope": server.owner_scope,
                "teamId": server.team_id,
                "teamName": None,
                "availability": {"status": availability, "reason": None},
                "enabled": state != "off",
                "tools": [
                    {
                        "toolId": t.tool_id,
                        "displayName": t.display_name or t.tool_id,
                        "enabled": session_enabled(t, server, inputs.selection),
                        "effectClass": t.effect_class,
                    }
                    for t in sorted(listed, key=lambda t: t.tool_id)
                ],
            }
        )
    return out


#: At most 128 tools in one run's effective set.
MAX_EFFECTIVE_TOOLS = 128


def check_tool_limit(tools: Iterable[ToolFacts], servers: dict[str, ServerFacts]) -> None:
    """Refuse a set over the bound, naming the servers to deselect
    (most tools first). Applied at chat options save and at run start."""
    from .errors import FabricError, FabricErrorCode

    listed = list(tools)
    if len(listed) <= MAX_EFFECTIVE_TOOLS:
        return
    counts: dict[str, int] = {}
    for tool in listed:
        counts[tool.server_id] = counts.get(tool.server_id, 0) + 1
    names = [
        (servers[sid].display_name if sid in servers and servers[sid].display_name else sid)
        for sid, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    raise FabricError(
        FabricErrorCode.LIMIT_EXCEEDED,
        f"at most {MAX_EFFECTIVE_TOOLS} tools can be on in one run ({len(listed)} would be); "
        f"turn off some of: {', '.join(names)}",
        details={"count": len(listed), "max": MAX_EFFECTIVE_TOOLS, "servers": names},
    )
