"""The effective tools a run pins, read from the agents table.

The seeded medialake-api catalogue is on by default; a tenant server's tool
joins only once it is approved, available, assigned and switched on in the
chat. The run's registry snapshot keeps the gateway
names, and run context lists exactly those.
"""

from __future__ import annotations

import infra.fabric_repositories as fr
import pytest
from domain.effective_tools import effective_tools
from domain.models import (
    AgentItemAssignment,
    McpServer,
    RegistrySnapshot,
    SessionToolSelection,
    TenantAgentPolicy,
)
from infra.effective_tools_reader import EffectiveToolsReader, refs

from shared_utilities.tenant_keys import registry_keys

TENANT = "t-1"
NOW = "2026-11-01T00:00:00Z"


class Version:
    direct_tool_ids = ["medialake-api___search_assets", "medialake-api___get_asset"]
    accepts_user_supplied_tools = False
    policy_bundle = {"deniedToolIds": ["medialake-api___get_asset"]}


def _seed(table):
    for tool_id in ("medialake-api___search_assets", "medialake-api___get_asset"):
        table.put_item(
            Item={
                "PK": registry_keys("platform", "tools", tool_id)[0],
                "SK": tool_id,
                "record_type": "fabric_tool",
                "tool_id": tool_id,
                "server_id": "medialake-api",
                "gateway_tool_name": tool_id,
            }
        )
    servers = fr.McpServerRepository(table.name, tenant_id=TENANT)
    servers.put_server(
        McpServer(
            server_id="srv-t",
            owner_scope="tenant",
            owner_id=TENANT,
            tenant_id=TENANT,
            display_name="Docs",
            endpoint="https://mcp.example.com/mcp",
            gateway_target_name="s-aaaa2222",
            approval_status="approved",
            status="available",
            created_by="u",
            created_at=NOW,
        )
    )
    table.put_item(
        Item={
            "PK": registry_keys(TENANT, "tools", "tool-1")[0],
            "SK": "tool-1",
            "record_type": "fabric_tool",
            "tool_id": "tool-1",
            "server_id": "srv-t",
            "gateway_tool_name": "s-aaaa2222___search",
            "status": "active",
        }
    )


def _chosen(table, selection=None, assigned=False):
    if assigned:
        fr.AssignmentRepository(table.name, tenant_id=TENANT).put(
            AgentItemAssignment(
                assignment_id="asg-1",
                tenant_id=TENANT,
                agent_id="agent-1",
                item_type="server",
                item_id="srv-t",
                scope="tenant",
                assigned_by="u",
                created_at=NOW,
            )
        )
    reader = EffectiveToolsReader(TENANT, table.name)
    tools, servers = reader.facts()
    inputs = reader.inputs(
        policy=TenantAgentPolicy(tenant_id=TENANT),
        version=Version(),
        agent_id="agent-1",
        user_id="u-1",
        team_ids=[],
        selection=selection,
    )
    return [t.gateway_tool_name for t in effective_tools(tools, servers, inputs)]


def test_seeded_catalogue_is_on_and_the_version_deny_applies(aws):
    table = aws["agents_table"]
    _seed(table)
    assert _chosen(table) == ["medialake-api___search_assets"]


def test_a_tenant_server_needs_assignment_and_the_chat_switch(aws):
    table = aws["agents_table"]
    _seed(table)
    on = SessionToolSelection(
        session_id="s-1",
        tenant_id=TENANT,
        user_id="u-1",
        agent_id="agent-1",
        configuration_version=1,
        enabled_server_ids=["srv-t"],
    )
    assert _chosen(table, selection=on) == ["medialake-api___search_assets"]  # not assigned
    assert _chosen(table, selection=on, assigned=True) == [
        "medialake-api___search_assets",
        "s-aaaa2222___search",
    ]


def test_the_context_lists_the_snapshot_tools(aws):
    from infra.run_catalog import RunCatalogAssembler

    table = aws["agents_table"]
    fr.SnapshotRepository(table.name, tenant_id=TENANT).put(
        RegistrySnapshot(
            registry_snapshot_id="rs-1",
            run_id="run-1",
            agent_version_ref={"agent_id": "agent-1", "version": "1"},
            tool_version_refs=refs([])
            + [{"tool_id": "tool-1", "gateway_tool_name": "s-aaaa2222___search"}],
            model_profile_ref="mp",
            provider_model_id="p",
            deployment_id="d",
            digest="x",
        )
    )

    class Run:
        run_id, tenant_id, registry_snapshot_id = "run-1", TENANT, "rs-1"

    assembler = RunCatalogAssembler(tenant_id=TENANT, table_name=table.name)
    assert assembler._allowed_tool_names(Run(), Version()) == ["s-aaaa2222___search"]

    class Old:
        run_id, tenant_id, registry_snapshot_id = "run-0", TENANT, None

    assert assembler._allowed_tool_names(Old(), Version()) == Version.direct_tool_ids


def test_a_run_start_over_the_tool_bound_is_refused_NFR13_16(aws, monkeypatch):
    """At run start: the catalog refuses an effective set over the bound."""
    import domain.effective_tools as et_mod
    from domain.errors import FabricError, FabricErrorCode
    from domain.runs import RunCatalog
    from infra.run_catalog import RunCatalogAssembler

    table = aws["agents_table"]
    _seed(table)
    monkeypatch.setattr(et_mod, "MAX_EFFECTIVE_TOOLS", 0)
    assembler = RunCatalogAssembler(tenant_id=TENANT, table_name=table.name)

    class Policy:
        def get_effective_policy(self, tenant_id):
            return TenantAgentPolicy(tenant_id=TENANT)

    assembler._policy = Policy()
    with pytest.raises(FabricError) as refused:
        assembler._effective(RunCatalog(), Version(), "agent-1", "u-1", [], None, chat=False)
    assert refused.value.code is FabricErrorCode.LIMIT_EXCEEDED
    assert refused.value.details["servers"]
