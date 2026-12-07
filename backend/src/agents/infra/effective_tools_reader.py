"""Gathers the facts domain.effective_tools reads, from the agents table.

One reader per request: the tenant's and the platform's tool rows (the seeded
medialake-api catalogue and registered servers' tools), the servers, the
agent's assignments, the tenant's restrictions and policy switches, and, for a
chat, the selection the run pins.
"""

from __future__ import annotations

from typing import Any

from domain import effective_tools as et

_PLATFORM = "platform"


class EffectiveToolsReader:
    def __init__(self, tenant_id: str, table_name: str) -> None:
        self._tenant_id = tenant_id
        self._table = table_name

    # -- facts ---------------------------------------------------------------

    def facts(self) -> tuple[list[et.ToolFacts], dict[str, et.ServerFacts]]:
        return self.facts_from(self.tool_rows(), self.server_rows())

    # -- reads (each one independent, so they can run at once) --------------

    def tool_rows(self) -> list[dict[str, Any]]:
        from infra.fabric_repositories import ToolCatalogueRepository

        return ToolCatalogueRepository(self._table, tenant_id=self._tenant_id).list_tools()

    def server_rows(self) -> list[Any]:
        from infra.fabric_repositories import McpServerRepository

        return McpServerRepository(self._table, tenant_id=self._tenant_id).list_servers()

    def restrictions(self) -> dict[str, list[str]]:
        from infra.fabric_repositories import PolicyRepository

        return {
            r.item_id: list(r.allowed_team_ids)
            for r in PolicyRepository(self._table).list_restrictions(self._tenant_id)
            if r.item_type == "server"
        }

    def assigned(self, agent_id: str) -> set[str]:
        from infra.fabric_repositories import AssignmentRepository

        return {
            a.item_id
            for a in AssignmentRepository(self._table, tenant_id=self._tenant_id).for_agent(
                agent_id
            )
            if a.item_type in ("server", "tool")
        }

    @staticmethod
    def facts_from(
        rows: list[dict[str, Any]], server_rows: list[Any]
    ) -> tuple[list[et.ToolFacts], dict[str, et.ServerFacts]]:
        servers: dict[str, et.ServerFacts] = {}
        for s in server_rows:
            servers[s.server_id] = et.ServerFacts(
                server_id=s.server_id,
                owner_scope=s.owner_scope.value,
                owner_id=s.owner_id,
                team_id=s.team_id,
                approval_status=s.approval_status.value,
                status=s.status.value,
                health=s.health.value,
                seeded=s.seeded,
                display_name=s.display_name,
            )
        tools: list[et.ToolFacts] = []
        for row in rows:
            server_id = str(row.get("server_id") or "")
            if server_id and server_id not in servers:
                # A seeded catalogue (medialake-api) has tool rows and no server row.
                servers[server_id] = et.ServerFacts(
                    server_id=server_id,
                    owner_scope="platform",
                    owner_id=_PLATFORM,
                    seeded=True,
                    display_name="Media Lake" if server_id == "medialake-api" else server_id,
                )
            tools.append(
                et.ToolFacts(
                    tool_id=str(row["tool_id"]),
                    server_id=server_id,
                    gateway_tool_name=str(row.get("gateway_tool_name") or row["tool_id"]),
                    status=str(row.get("status") or "active"),
                    effect_class=str(row.get("effect_class") or "read"),
                    display_name=str(row.get("alias") or row.get("source_name") or row["tool_id"]),
                )
            )
        return tools, servers

    # -- inputs --------------------------------------------------------------

    def inputs(
        self,
        *,
        policy: Any,
        version: Any,
        agent_id: str,
        user_id: str,
        team_ids: list[str],
        selection: Any = None,
        chat: bool = True,
    ) -> et.EffectiveInputs:
        return self.inputs_from(
            policy=policy,
            version=version,
            user_id=user_id,
            team_ids=team_ids,
            restrictions=self.restrictions(),
            assigned=self.assigned(agent_id),
            selection=selection,
            chat=chat,
        )

    @staticmethod
    def inputs_from(
        *,
        policy: Any,
        version: Any,
        user_id: str,
        team_ids: list[str],
        restrictions: dict[str, list[str]],
        assigned: set[str],
        selection: Any = None,
        chat: bool = True,
    ) -> et.EffectiveInputs:
        bundle = getattr(version, "policy_bundle", None) or {}
        return et.EffectiveInputs(
            user_id=user_id,
            team_ids=list(team_ids),
            restrictions=restrictions,
            switches={"user": policy.user_servers_allowed, "team": policy.team_servers_allowed},
            catalogue_enablements=list(policy.catalogue_enablements),
            direct_tool_ids=list(version.direct_tool_ids),
            assigned_ids=assigned,
            accepts_user_supplied_tools=bool(version.accepts_user_supplied_tools),
            tenant_denies=list(policy.tenant_denies),
            version_denies=[str(i) for i in bundle.get("deniedToolIds") or []],
            selection=selection,
            chat=chat,
        )

    def gather(
        self, *, agent_id: str, session_id: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        """Every read the effective tool set needs, at once, plus ``extra`` reads.

        Keys: ``tools``, ``servers`` (the assembled facts), ``restrictions``,
        ``assigned``, ``selection`` (only when ``session_id`` is given) and each
        ``extra`` name.
        """
        from infra.parallel import gather

        reads: dict[str, Any] = {
            "tool_rows": self.tool_rows,
            "server_rows": self.server_rows,
            "restrictions": self.restrictions,
            "assigned": lambda: self.assigned(agent_id),
            **extra,
        }
        if session_id:
            reads["selection"] = lambda: self.selection(session_id)
        out = gather(**reads)
        out["tools"], out["servers"] = self.facts_from(out.pop("tool_rows"), out.pop("server_rows"))
        out.setdefault("selection", None)
        return out

    def selection(self, session_id: str | None) -> Any:
        """The selection the next run of this chat pins, or None."""
        if not session_id:
            return None
        from infra.fabric_repositories import ToolSelectionRepository

        return ToolSelectionRepository(self._table, tenant_id=self._tenant_id).get_selection(
            session_id
        )


def refs(tools: list[et.ToolFacts]) -> list[dict[str, str]]:
    """What a run's registry snapshot keeps of its effective tools."""
    return [
        {"tool_id": t.tool_id, "server_id": t.server_id, "gateway_tool_name": t.gateway_tool_name}
        for t in tools
    ]


def _default_version(table_name: str, tenant_id: str, agent_id: str) -> Any:
    """The agent's default version, or None (the one read that waits on another)."""
    from infra.fabric_repositories import AgentRegistryRepository

    agents = AgentRegistryRepository(table_name, tenant_id=tenant_id)
    agent = agents.get_agent(agent_id)
    if agent is None or not agent.default_version:
        return None
    return agents.get_version(agent_id, agent.default_version)


def chat_tool_limit_check(
    *, tenant_id: str, table_name: str, session: Any, user_id: str, team_ids: list[str]
) -> Any:
    """At chat options save: a check of the chat run's effective set
    under a candidate selection (the run start applies the same bound)."""
    from domain.policy import PolicyService
    from infra.fabric_repositories import PolicyRepository

    reader = EffectiveToolsReader(tenant_id, table_name)
    got = reader.gather(
        agent_id=session.agent_id,
        version=lambda: _default_version(table_name, tenant_id, session.agent_id),
        policy=lambda: PolicyService(
            PolicyRepository(table_name), clock=lambda: "", models=None
        ).get_effective_policy(tenant_id),
    )
    if got["version"] is None:
        return None

    def check(candidate: Any) -> None:
        inputs = reader.inputs_from(
            policy=got["policy"],
            version=got["version"],
            user_id=user_id,
            team_ids=team_ids,
            restrictions=got["restrictions"],
            assigned=got["assigned"],
            selection=candidate,
            chat=True,
        )
        et.check_tool_limit(
            et.effective_tools(got["tools"], got["servers"], inputs), got["servers"]
        )

    return check


def chat_server_options(
    *, tenant_id: str, table_name: str, session: Any, user_id: str, team_ids: list[str]
) -> list[dict[str, Any]]:
    """ChatOptions.servers for a chat; a convenience, never enforcement."""
    from domain.policy import PolicyService
    from infra.fabric_repositories import PolicyRepository

    reader = EffectiveToolsReader(tenant_id, table_name)
    got = reader.gather(
        agent_id=session.agent_id,
        session_id=session.session_id,
        version=lambda: _default_version(table_name, tenant_id, session.agent_id),
        policy=lambda: PolicyService(
            PolicyRepository(table_name), clock=lambda: "", models=None
        ).get_effective_policy(tenant_id),
    )
    if got["version"] is None:
        return []
    inputs = reader.inputs_from(
        policy=got["policy"],
        version=got["version"],
        user_id=user_id,
        team_ids=team_ids,
        restrictions=got["restrictions"],
        assigned=got["assigned"],
        selection=got["selection"],
    )
    return et.chat_servers(got["tools"], got["servers"], inputs)
