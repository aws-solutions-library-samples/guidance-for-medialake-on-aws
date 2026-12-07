"""Gap 2: a server's activity, for whoever may manage the server.

``GET /agents/mcp-servers/{serverId}/activity`` lists the server's registry
changes and recent tool calls, newest first and cursor-paged, kept 30 days. The
entries are projected from the agents service's own AgentAuditRecorded records
(registry_changed and tool_called) by the outbox relay, so the call path writes
nothing more. A tool-call entry names the tool, the outcome and when, never who
called it. A caller who may not manage the server gets 404.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_RELAY = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "outbox_relay"


def _relay_logic():
    spec = importlib.util.spec_from_file_location("activity_relay_logic", _RELAY / "logic.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _audit_row(audit_type, *, server_id="srv-1", occurred="2026-11-07T22:00:00+00:00", **detail):
    return {
        "PK": "TENANT#t-1",
        "SK": f"OUTBOX#{audit_type}-{occurred}",
        "record_type": "fabric_outbox",
        "tenant_id": "t-1",
        "event_id": f"e-{audit_type}-{occurred}",
        "detail_type": "AgentAuditRecorded",
        "detail": {
            "tenant_id": "t-1",
            "audit_type": audit_type,
            "outcome": "completed",
            "occurred_at": occurred,
            "performed_by": "u-1",
            "server_id": server_id,
            **detail,
        },
    }


def test_the_relay_projects_registry_changes_and_tool_calls():
    logic = _relay_logic()
    called = logic.activity_item(
        _audit_row("tool_called", outcome="started", resource="s-abcd___echo")
    )
    assert called["PK"] == "TENANT#t-1#SERVERACTIVITY#srv-1"
    assert called["SK"].startswith("ACTIVITY#2026-11-07T22:00:00")
    assert (called["kind"], called["tool_id"], called["outcome"]) == (
        "tool_called",
        "s-abcd___echo",
        "started",
    )
    assert "performed_by" not in called  # Never the user who called
    assert called["ttl"] > 0
    changed = logic.activity_item(
        _audit_row("registry_changed", resource="McpServerSuspended:srv-1")
    )
    assert (changed["kind"], changed["performed_by"]) == ("registry_changed", "u-1")
    assert changed["change"] == {"event": "McpServerSuspended"}


@pytest.mark.parametrize(
    "row",
    [
        _audit_row("run_started"),
        _audit_row("tool_called", server_id=None),
        {**_audit_row("tool_called"), "detail_type": "SkillCreated"},
    ],
)
def test_other_records_are_not_activity(row):
    if row["detail"].get("server_id") is None:
        row["detail"].pop("server_id")
    assert _relay_logic().activity_item(row) is None


def test_a_registry_event_names_its_server():
    from domain.audit_records import derive

    (record,) = derive(
        {
            "record_type": "fabric_outbox",
            "event_id": "evt-1",
            "tenant_id": "t-1",
            "detail_type": "McpServerSuspended",
            "detail": {"server_id": "srv-1"},
        },
        now="2026-11-07T22:00:00+00:00",
    )
    assert record.detail["server_id"] == "srv-1"


# -- the route ------------------------------------------------------------------


def _seed_server(table, *, owner_scope="tenant", owner_id="t-1", team_id=None):
    from domain.models import McpServer
    from infra.fabric_repositories import McpServerRepository

    McpServerRepository(table.name, tenant_id="t-1").put_server(
        McpServer(
            server_id="srv-1",
            owner_scope=owner_scope,
            owner_id=owner_id,
            tenant_id="t-1",
            team_id=team_id,
            display_name="Probe",
            endpoint="https://mcp.example.com/mcp",
            gateway_target_name="s-abcd",
            approval_status="approved",
            status="available",
            created_by="u",
            created_at="2026-11-01T00:00:00Z",
        )
    )


def _seed_activity(table, n):
    logic = _relay_logic()
    for i in range(n):
        kind = "tool_called" if i % 2 else "registry_changed"
        item = logic.activity_item(
            _audit_row(kind, occurred=f"2026-11-07T22:00:{i:02d}+00:00", resource="s-abcd___echo")
        )
        table.put_item(Item=item)


ADMIN = "agents:read,agents:manage"


def test_a_tenant_admin_reads_the_activity_newest_first(invoke, agents_backend, claims):
    _seed_server(agents_backend)
    _seed_activity(agents_backend, 3)
    resp = invoke(
        "GET", "/agents/mcp-servers/srv-1/activity", claims=claims(user="admin", permissions=ADMIN)
    )
    assert resp["statusCode"] == 200, resp["body"]
    items = resp["body"]["data"]["items"]
    assert [i["occurredAt"] for i in items] == sorted(
        (i["occurredAt"] for i in items), reverse=True
    )
    call = next(i for i in items if i["kind"] == "tool_called")
    assert call["toolId"] == "s-abcd___echo" and call["performedBy"] is None
    change = next(i for i in items if i["kind"] == "registry_changed")
    assert change["performedBy"] == "u-1"


def test_the_activity_pages_with_a_cursor(invoke, agents_backend, claims):
    _seed_server(agents_backend)
    _seed_activity(agents_backend, 5)
    who = claims(user="admin", permissions=ADMIN)
    first = invoke("GET", "/agents/mcp-servers/srv-1/activity", claims=who, query={"pageSize": "2"})
    data = first["body"]["data"]
    assert len(data["items"]) == 2 and data["pagination"]["nextCursor"]
    second = invoke(
        "GET",
        "/agents/mcp-servers/srv-1/activity",
        claims=who,
        query={"pageSize": "2", "cursor": data["pagination"]["nextCursor"]},
    )
    assert second["body"]["data"]["items"][0]["occurredAt"] < data["items"][-1]["occurredAt"]


def test_someone_who_may_not_manage_the_server_gets_404(invoke, agents_backend, claims):
    _seed_server(agents_backend)
    resp = invoke(
        "GET",
        "/agents/mcp-servers/srv-1/activity",
        claims=claims(user="u-2", permissions="agents:read"),
    )
    assert resp["statusCode"] == 404


def test_the_owner_of_a_personal_server_reads_it(invoke, agents_backend, claims):
    _seed_server(agents_backend, owner_scope="user", owner_id="u-5")
    resp = invoke(
        "GET",
        "/agents/mcp-servers/srv-1/activity",
        claims=claims(user="u-5", permissions="agents:read"),
    )
    assert resp["statusCode"] == 200
