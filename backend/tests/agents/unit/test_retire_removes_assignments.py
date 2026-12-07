"""Retiring a skill or an MCP server removes its assignments.

A retired skill or server can never be assigned or used again, so its
assignments are removed in the same write as the retire, each with a
``registry_changed`` audit record, and only that item's assignments go.
"""

from __future__ import annotations

import pytest
from boto3.dynamodb.conditions import Key
from test_audit_records import _valid
from test_routes_mcp_servers import ADMIN as SERVER_ADMIN
from test_routes_mcp_servers import (
    _make_available,
    _register,
    agentcore,  # noqa: F401 — fixture
)

TENANT = "t-acme"
ADMIN = "agents:read,agents:manage,agents:invoke,agents:create,agents:delete,skills:delete"


@pytest.fixture
def skills(agents_backend):
    from domain.models import FabricSkill
    from infra.fabric_repositories import SkillRegistryRepository

    repo = SkillRegistryRepository(agents_backend.name, tenant_id=TENANT)
    for skill_id in ("sk-a", "sk-b"):
        repo.put_skill(
            FabricSkill(
                skill_id=skill_id,
                owner_scope="tenant",
                owner_id=TENANT,
                tenant_id=TENANT,
                name=skill_id,
                status="active",
                default_version="1",
            )
        )


def _assign(invoke, who, agent, item_type, item_id, n):
    made = invoke(
        "POST",
        "/agents/assignments",
        claims=who,
        body={"agentId": agent, "itemType": item_type, "itemId": item_id},
        headers={"Idempotency-Key": f"key-retire-asg-{n:04d}"},
    )
    assert made["statusCode"] == 201, made["body"]


def _items(invoke, who, agent):
    listed = invoke("GET", "/agents/assignments", claims=who, query={"agentId": agent})
    return sorted((a["itemType"], a["itemId"]) for a in listed["body"]["data"]["items"])


def _removal_audits(table):
    from domain.models import OutboxRecord

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    found = [
        r
        for r in rows
        if (r.get("detail") or {}).get("audit_type") == "registry_changed"
        and str((r.get("detail") or {}).get("resource", "")).startswith("assignment_removed:")
    ]
    _valid(
        [
            OutboxRecord.model_validate(
                {k: v for k, v in r.items() if k not in ("PK", "SK", "record_type")}
            )
            for r in found
        ]
    )
    return sorted(r["detail"]["resource"] for r in found)


def test_retiring_a_skill_removes_its_assignments(invoke, agents_backend, claims, skills):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    _assign(invoke, admin, "agent-1", "skill", "sk-a", 1)
    _assign(invoke, admin, "agent-2", "skill", "sk-a", 2)
    _assign(invoke, admin, "agent-1", "skill", "sk-b", 3)

    gone = invoke("DELETE", "/agents/skills/sk-a", claims=admin)

    assert gone["statusCode"] == 204, gone["body"]
    assert _items(invoke, admin, "agent-1") == [("skill", "sk-b")]
    assert _items(invoke, admin, "agent-2") == []
    assert _removal_audits(agents_backend) == [
        "assignment_removed:agent-1:skill:sk-a",
        "assignment_removed:agent-2:skill:sk-a",
    ]
    # Retiring again is a no-op that removes nothing more.
    again = invoke("DELETE", "/agents/skills/sk-a", claims=admin)
    assert again["statusCode"] == 204
    assert _items(invoke, admin, "agent-1") == [("skill", "sk-b")]


def test_retiring_a_server_removes_its_assignments(invoke, agents_backend, claims, agentcore):  # noqa: F811
    admin = claims(tenant=TENANT, user="u-admin", permissions=SERVER_ADMIN + "," + ADMIN)
    server_id = _register(invoke, claims)["body"]["data"]["id"]
    _make_available(
        agents_backend, server_id, [{"name": "ping", "description": "p", "inputSchema": {}}]
    )
    _assign(invoke, admin, "agent-1", "server", server_id, 11)
    _assign(invoke, admin, "agent-1", "server", "srv-other", 12)

    gone = invoke("DELETE", f"/agents/mcp-servers/{server_id}", claims=admin)

    assert gone["statusCode"] == 204, gone["body"]
    assert _items(invoke, admin, "agent-1") == [("server", "srv-other")]
    assert _removal_audits(agents_backend) == [f"assignment_removed:agent-1:server:{server_id}"]


def test_the_retire_route_reports_how_many_assignments_an_item_has(
    invoke, agents_backend, claims, skills
):
    """GET /agents/assignments?itemType=&itemId= lists an item's assignments for the confirm."""
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    _assign(invoke, admin, "agent-1", "skill", "sk-a", 21)
    _assign(invoke, admin, "agent-2", "skill", "sk-a", 22)

    listed = invoke(
        "GET", "/agents/assignments", claims=admin, query={"itemType": "skill", "itemId": "sk-a"}
    )

    assert listed["statusCode"] == 200, listed["body"]
    assert sorted(a["agentId"] for a in listed["body"]["data"]["items"]) == ["agent-1", "agent-2"]
