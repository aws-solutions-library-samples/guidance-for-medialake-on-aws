"""The agents API policy, restriction, UI action, tool-selection and assignment routes (tests
after)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from c1_schemas import validate

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
TENANT = "t-acme"
ADMIN = "agents:read,agents:manage,agents:invoke,agents:create,agents:delete"
USER = "agents:read,agents:invoke"


@pytest.fixture
def teams(monkeypatch):
    import infra.teams_client as tc

    monkeypatch.setattr(
        tc.TeamsClient,
        "keep_tenant_teams",
        lambda self, *, tenant_id, teams: [t for t in teams if t in ("team-a", "team-b")],
    )


def _number(value):
    """DynamoDB hands numbers back as Decimal; the event carried an integer."""
    return int(value) if value == int(value) else float(value)


def _outbox(table):
    from boto3.dynamodb.conditions import Key

    schema = json.loads((_EVENTS / "tenant-agent-policy-updated.schema.json").read_text())
    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    found = [r for r in rows if r["detail_type"] == "TenantAgentPolicyUpdated"]
    for row in found:
        jsonschema.Draft202012Validator(schema).validate(
            {
                "detail-type": row["detail_type"],
                "source": "media-lake.agents",
                "detail": json.loads(json.dumps(row["detail"], default=_number)),
            }
        )
    return found


def test_policy_routes(invoke, agents_backend, claims, teams):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    user = claims(tenant=TENANT, user="u-1", permissions=USER)

    got = invoke("GET", "/agents/policy", claims=user)
    assert got["statusCode"] == 200, got["body"]
    validate("TenantAgentPolicy", got["body"]["data"])
    assert got["body"]["data"]["policyVersion"] == 0
    assert got["body"]["data"]["externalClients"] == {
        "enabled": False,
        "allowedToolIds": [],
        "allowedAgentIds": [],
    }

    body = {
        "approvalRequiredActions": ["destructive", "write"],
        "uiActionModes": {"navigate": "confirm"},
    }
    refused = invoke("PUT", "/agents/policy", claims=user, body=body, headers={"If-Match": "0"})
    assert refused["statusCode"] == 403
    saved = invoke("PUT", "/agents/policy", claims=admin, body=body, headers={"If-Match": "0"})
    assert saved["statusCode"] == 200, saved["body"]
    assert saved["body"]["data"]["policyVersion"] == 1
    (event,) = _outbox(agents_backend)
    assert sorted(event["detail"]["changed_fields"]) == [
        "approval_required_actions",
        "ui_action_modes",
    ]

    stale = invoke(
        "PUT",
        "/agents/policy",
        claims=admin,
        body={"memoryEnabled": False},
        headers={"If-Match": "0"},
    )
    assert stale["statusCode"] == 409
    assert stale["body"]["error"]["code"] == "POLICY_CONFLICT"
    missing = invoke("PUT", "/agents/policy", claims=admin, body={"memoryEnabled": False})
    assert missing["statusCode"] == 400
    bad = invoke(
        "PUT",
        "/agents/policy",
        claims=admin,
        body={"uiActionModes": {"teleport": "auto"}},
        headers={"If-Match": "1"},
    )
    assert bad["statusCode"] == 422
    unknown_team = invoke(
        "PUT",
        "/agents/policy",
        claims=admin,
        body={"unattendedApproverTeamIds": ["team-x"]},
        headers={"If-Match": "1"},
    )
    assert unknown_team["statusCode"] == 422
    assert unknown_team["body"]["error"]["details"]["unknownTeamIds"] == ["team-x"]

    actions = invoke("GET", "/agents/ui-actions", claims=user)
    assert actions["statusCode"] == 200
    keys = {a["actionKey"] for a in actions["body"]["data"]["items"]}
    assert {"navigate", "bulk_tag"} <= keys


def test_restriction_routes(invoke, agents_backend, claims, teams):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    body = {"itemType": "server", "itemId": "srv-1", "allowedTeamIds": ["team-a"]}
    put = invoke("PUT", "/agents/policy/restrictions", claims=admin, body=body)
    assert put["statusCode"] == 200, put["body"]
    validate("EntitlementRestriction", put["body"]["data"])
    again = invoke(
        "PUT",
        "/agents/policy/restrictions",
        claims=admin,
        body={**body, "allowedTeamIds": ["team-b"]},
    )
    assert again["statusCode"] == 200
    listed = invoke("GET", "/agents/policy/restrictions", claims=admin)
    assert [r["allowedTeamIds"] for r in listed["body"]["data"]["items"]] == [["team-b"]]
    empty = invoke(
        "PUT", "/agents/policy/restrictions", claims=admin, body={**body, "allowedTeamIds": []}
    )
    assert empty["statusCode"] == 422


def test_tool_selection_routes(invoke, agents_backend, claims, teams):
    from domain.models import FabricSession
    from infra.fabric_repositories import SessionRepository

    SessionRepository(agents_backend.name).put(
        FabricSession(
            session_id="s-1",
            tenant_id=TENANT,
            user_id="u-1",
            agent_id="agent-1",
            title="t",
            created_at="2026-11-01T00:00:00Z",
            updated_at="2026-11-01T00:00:00Z",
        )
    )
    owner = claims(tenant=TENANT, user="u-1", permissions=USER)
    other = claims(tenant=TENANT, user="u-2", permissions=USER)

    got = invoke("GET", "/agents/sessions/s-1/tool-selection", claims=owner)
    assert got["statusCode"] == 200, got["body"]
    validate("ToolSelection", got["body"]["data"])
    assert got["body"]["data"]["configurationVersion"] == 0
    assert invoke("GET", "/agents/sessions/s-1/tool-selection", claims=other)["statusCode"] == 404

    body = {"enabledServerIds": ["srv-t"], "disabledServerIds": []}
    saved = invoke(
        "PUT",
        "/agents/sessions/s-1/tool-selection",
        claims=owner,
        body=body,
        headers={"If-Match": "0"},
    )
    assert saved["statusCode"] == 200, saved["body"]
    assert saved["body"]["data"]["configurationVersion"] == 1
    stale = invoke(
        "PUT",
        "/agents/sessions/s-1/tool-selection",
        claims=owner,
        body=body,
        headers={"If-Match": "0"},
    )
    assert stale["statusCode"] == 409
    assert stale["body"]["error"]["code"] == "SELECTION_CONFLICT"
    assert stale["body"]["error"]["details"]["current"]["configurationVersion"] == 1
    both = invoke(
        "PUT",
        "/agents/sessions/s-1/tool-selection",
        claims=owner,
        body={"enabledServerIds": ["x"], "disabledServerIds": ["x"]},
        headers={"If-Match": "1"},
    )
    assert both["statusCode"] == 400


def test_assignment_routes(invoke, agents_backend, claims, teams):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    user = claims(tenant=TENANT, user="u-1", permissions=USER + ",agents:create")
    body = {"agentId": "agent-1", "itemType": "server", "itemId": "srv-t"}

    refused = invoke(
        "POST",
        "/agents/assignments",
        claims=user,
        body=body,
        headers={"Idempotency-Key": "key-asg-000001"},
    )
    assert refused["statusCode"] == 403
    made = invoke(
        "POST",
        "/agents/assignments",
        claims=admin,
        body=body,
        headers={"Idempotency-Key": "key-asg-000002"},
    )
    assert made["statusCode"] == 201, made["body"]
    validate("Assignment", made["body"]["data"])
    assert made["body"]["data"]["scope"] == "tenant"
    dup = invoke(
        "POST",
        "/agents/assignments",
        claims=admin,
        body=body,
        headers={"Idempotency-Key": "key-asg-000003"},
    )
    assert dup["statusCode"] == 200 and dup["body"]["data"]["id"] == made["body"]["data"]["id"]

    platform = invoke(
        "POST",
        "/agents/assignments",
        claims=admin,
        body={**body, "scope": "platform"},
        headers={"Idempotency-Key": "key-asg-000004"},
    )
    assert platform["statusCode"] == 403  # operators only

    listed = invoke("GET", "/agents/assignments", claims=admin, query={"agentId": "agent-1"})
    assert [a["itemId"] for a in listed["body"]["data"]["items"]] == ["srv-t"]
    gone = invoke("DELETE", f"/agents/assignments/{made['body']['data']['id']}", claims=admin)
    assert gone["statusCode"] == 204
    listed = invoke("GET", "/agents/assignments", claims=admin, query={"agentId": "agent-1"})
    assert listed["body"]["data"]["items"] == []
    assert invoke("GET", "/agents/assignments", claims=admin)["statusCode"] == 400


def test_external_clients_edits_BR3_4_BR3_7(invoke, agents_backend, claims, teams):
    from infra.fabric_repositories import ToolCatalogueRepository, registry_keys

    pk, sk = registry_keys("platform", "tools", "medialake-api___search_assets")
    ToolCatalogueRepository(agents_backend.name, tenant_id="platform")._put(
        {
            "PK": pk,
            "SK": sk,
            "record_type": "fabric_tool",
            "tool_id": "medialake-api___search_assets",
            "gateway_tool_name": "medialake-api___search_assets",
            "server_id": "medialake-api",
            "status": "active",
        }
    )
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    ext = {
        "enabled": True,
        "allowedToolIds": ["medialake-api___search_assets"],
        "allowedAgentIds": [],
    }
    put = invoke(
        "PUT",
        "/agents/policy",
        claims=admin,
        body={"externalClients": ext},
        headers={"If-Match": "0"},
    )
    assert put["statusCode"] == 200, put["body"]
    assert put["body"]["data"]["externalClients"] == ext
    bad = {**ext, "allowedToolIds": ["medialake-api___nope"]}
    refused = invoke(
        "PUT",
        "/agents/policy",
        claims=admin,
        body={"externalClients": bad},
        headers={"If-Match": "1"},
    )
    assert refused["statusCode"] == 422
    assert refused["body"]["error"]["details"]["field"] == "externalClients.allowedToolIds"
