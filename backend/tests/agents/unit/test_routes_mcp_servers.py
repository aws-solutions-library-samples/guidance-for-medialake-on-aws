"""The agents API MCP server and tool routes.

The AgentCore adapter is a fake that records what the route asks of it; the
table is moto. A registration answers 202 ``validating``, writes the key into
the credential secret through the adapter and nowhere else, emits
McpServerRegistered with the server row, and asks the health worker to start.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
TENANT = "t-acme"
ADMIN = "agents:read,agents:manage,agents.servers:create,agents.servers:edit,agents.servers:delete"
READER = "agents:read"
OPERATOR = ADMIN + ",platform.agents:manage"
KEY = "sk-live-0123456789"


class FakeAgentCore:
    def __init__(self):
        self.calls = []

    def write_secret(self, profile, value, *, server_id):
        self.calls.append(("secret", profile.credential_secret_name, value))
        return f"arn:aws:secretsmanager:us-east-1:1:secret:{profile.credential_secret_name}"

    def create_provider(self, profile, *, secret_arn, server_id):
        self.calls.append(("provider", profile.credential_provider_name, secret_arn))
        callback = "https://cb.example.com/x" if profile.kind.value == "user-delegated" else None
        return {"arn": "arn:provider", "callbackUrl": callback}

    def create_target(self, server, profile, *, provider_arn, wait=True):
        self.calls.append(("target", server.gateway_target_name, provider_arn, wait))
        return "TGT1"

    def rotate_secret(self, profile, value):
        self.calls.append(("rotate", profile.credential_secret_name, value))

    def synchronize(self, target_id):
        self.calls.append(("sync", target_id))

    def teardown(self, steps, *, provider_kind):
        self.calls.append(("teardown", steps, provider_kind))
        return [k for k, _ in steps]


@pytest.fixture
def agentcore(monkeypatch):
    import infra.toolregistry_service as svc
    import routes.mcp_servers as route

    fake = FakeAgentCore()
    started = []
    monkeypatch.setattr(route, "_aws", lambda tenant: fake)
    monkeypatch.setattr(
        route,
        "_start_validation",
        lambda server_id, tenant, *, mode="validate", actor="": started.append((server_id, mode)),
    )
    monkeypatch.setattr(svc, "resolve", lambda host: ["93.184.216.34"])
    fake.started = started
    return fake


def _register(invoke, claims, *, body=None, key="key-srv-0000001", permissions=ADMIN):
    payload = body or {
        "ownerScope": "tenant",
        "displayName": "Docs",
        "endpoint": "https://mcp.example.com/mcp",
        "credentialProfile": {
            "kind": "api-key",
            "apiKey": KEY,
            "apiKeyHeaderName": "Authorization",
            "apiKeyPrefix": "Bearer",
        },
    }
    return invoke(
        "POST",
        "/agents/mcp-servers",
        claims=claims(tenant=TENANT, user="u-admin", permissions=permissions),
        body=payload,
        headers={"Idempotency-Key": key},
    )


def _outbox(table, detail_type, tenant=TENANT):
    from boto3.dynamodb.conditions import Key

    schema_file = {
        "McpServerRegistered": "mcp-server-registered",
        "McpServerApproved": "mcp-server-approved",
        "McpServerSuspended": "mcp-server-suspended",
        "McpServerRetired": "mcp-server-retired",
    }[detail_type]
    schema = json.loads((_EVENTS / f"{schema_file}.schema.json").read_text())
    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    found = [r for r in rows if r["detail_type"] == detail_type]
    for row in found:
        event = {
            "detail-type": row["detail_type"],
            "source": "media-lake.agents",
            "detail": json.loads(json.dumps(row["detail"], default=str)),
        }
        jsonschema.Draft202012Validator(schema).validate(event)
    return found


def test_validating_202(invoke, agents_backend, claims, agentcore):
    answer = _register(invoke, claims)
    assert answer["statusCode"] == 202, answer["body"]
    server = answer["body"]["data"]
    assert server["status"] == "validating"
    assert server["credentialProfile"]["kind"] == "api-key"
    assert "apiKey" not in server["credentialProfile"]
    assert server["credentialProfile"]["apiKeySetAt"]

    kinds = [c[0] for c in agentcore.calls]
    assert kinds == ["secret", "provider", "target"]
    secret_call, _, target_call = agentcore.calls
    assert secret_call[2] == KEY  # the only place the key goes
    assert target_call[1].startswith("s-") and len(target_call[1]) == 10
    assert target_call[3] is False  # the worker waits, not the request
    assert agentcore.started == [(server["id"], "validate")]

    (event,) = _outbox(agents_backend, "McpServerRegistered")
    assert event["detail"]["server_id"] == server["id"]
    assert event["detail"]["approval_status"] == "pending"

    # Nothing stored holds the key.
    dump = json.dumps(agents_backend.scan()["Items"], default=str)
    assert KEY not in dump


def test_idempotent_repeat_answers_the_same_server(invoke, agents_backend, claims, agentcore):
    first = _register(invoke, claims)
    again = _register(invoke, claims)
    assert again["statusCode"] == 202
    assert again["body"]["data"]["id"] == first["body"]["data"]["id"]
    assert [c[0] for c in agentcore.calls] == ["secret", "provider", "target"]


def test_server_routes(invoke, agents_backend, claims, agentcore):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    server_id = _register(invoke, claims)["body"]["data"]["id"]

    listed = invoke("GET", "/agents/mcp-servers", claims=admin)
    assert listed["statusCode"] == 200, listed["body"]
    assert [s["id"] for s in listed["body"]["data"]["items"]] == [server_id]
    filtered = invoke(
        "GET", "/agents/mcp-servers", claims=admin, query={"approvalStatus": "approved"}
    )
    assert filtered["body"]["data"]["items"] == []

    got = invoke("GET", f"/agents/mcp-servers/{server_id}", claims=admin)
    assert got["statusCode"] == 200 and got["body"]["data"]["displayName"] == "Docs"

    renamed = invoke(
        "PATCH", f"/agents/mcp-servers/{server_id}", claims=admin, body={"displayName": "Docs 2"}
    )
    assert renamed["statusCode"] == 200, renamed["body"]
    assert renamed["body"]["data"]["displayName"] == "Docs 2"

    rotated = invoke(
        "PATCH",
        f"/agents/mcp-servers/{server_id}",
        claims=admin,
        body={"credentialProfile": {"apiKey": "sk-new"}},
    )
    assert rotated["statusCode"] == 200, rotated["body"]
    assert ("rotate", "m2-dev-agents-cred", "sk-new")[0] == agentcore.calls[-1][0]
    assert agentcore.calls[-1][2] == "sk-new"
    assert agentcore.started[-1] == (server_id, "resync")

    # A validating server cannot be suspended or re-synced yet.
    suspend = invoke(
        "POST",
        f"/agents/mcp-servers/{server_id}/suspend",
        claims=admin,
        body={"reason": "noisy"},
        headers={"Idempotency-Key": "key-sus-0000001"},
    )
    assert suspend["statusCode"] == 409
    sync = invoke(
        "POST",
        f"/agents/mcp-servers/{server_id}/sync",
        claims=admin,
        headers={"Idempotency-Key": "key-syn-0000001"},
    )
    assert sync["statusCode"] == 409


def _make_available(table, server_id, tools=()):
    """What the worker does once the scan passes (complete_validation)."""
    import infra.toolregistry_service as svc

    repo, service = svc.build(TENANT, table.name)
    report = {"protocolVersion": "2025-06-18", "tools": list(tools)}
    return service.complete_validation(server_id, report)


def test_approve_suspend_resume_sync_and_retire(invoke, agents_backend, claims, agentcore):
    # A platform server waits for an operator's approval.
    admin = claims(tenant=TENANT, user="u-op", permissions=OPERATOR)
    body = {
        "ownerScope": "platform",
        "displayName": "Docs",
        "endpoint": "https://mcp.example.com/mcp",
        "credentialProfile": {
            "kind": "api-key",
            "apiKey": KEY,
            "apiKeyHeaderName": "Authorization",
        },
    }
    server_id = _register(invoke, claims, body=body, permissions=OPERATOR)["body"]["data"]["id"]
    done = _make_available(
        agents_backend,
        server_id,
        [{"name": "search", "description": "Search docs", "inputSchema": {}}],
    )
    assert (done.status.value, done.approval_status.value) == ("available", "pending")

    approved = invoke(
        "POST",
        f"/agents/mcp-servers/{server_id}/approve",
        claims=admin,
        body={"decision": "approve"},
        headers={"Idempotency-Key": "key-apr-0000001"},
    )
    assert approved["statusCode"] == 200, approved["body"]
    assert approved["body"]["data"]["approvalStatus"] == "approved"
    assert (
        _outbox(agents_backend, "McpServerApproved", "SYSTEM")[0]["detail"]["decision"]
        == "approved"
    )

    suspended = invoke(
        "POST",
        f"/agents/mcp-servers/{server_id}/suspend",
        claims=admin,
        body={"reason": "noisy"},
        headers={"Idempotency-Key": "key-sus-0000002"},
    )
    assert suspended["statusCode"] == 200 and suspended["body"]["data"]["status"] == "suspended"
    assert len(_outbox(agents_backend, "McpServerSuspended", "SYSTEM")) == 1

    resumed = invoke(
        "POST",
        f"/agents/mcp-servers/{server_id}/resume",
        claims=admin,
        headers={"Idempotency-Key": "key-res-0000001"},
    )
    assert resumed["statusCode"] == 200 and resumed["body"]["data"]["status"] == "available"

    synced = invoke(
        "POST",
        f"/agents/mcp-servers/{server_id}/sync",
        claims=admin,
        headers={"Idempotency-Key": "key-syn-0000002"},
    )
    assert synced["statusCode"] == 202
    assert ("sync", "TGT1") in agentcore.calls
    assert agentcore.started[-1] == (server_id, "resync")

    retired = invoke("DELETE", f"/agents/mcp-servers/{server_id}", claims=admin)
    assert retired["statusCode"] == 204
    teardown = agentcore.calls[-1]
    assert teardown[0] == "teardown"
    assert [k for k, _ in teardown[1]] == ["gateway_target", "credential_provider", "secret"]
    assert teardown[1][0][1] == "TGT1"
    assert teardown[2] == "api-key"
    assert len(_outbox(agents_backend, "McpServerRetired", "SYSTEM")) == 1


def test_tool_routes(invoke, agents_backend, claims, agentcore):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    server_id = _register(invoke, claims)["body"]["data"]["id"]
    _make_available(
        agents_backend, server_id, [{"name": "search", "description": "d", "inputSchema": {}}]
    )

    listed = invoke("GET", "/agents/tools", claims=admin, query={"serverId": server_id})
    assert listed["statusCode"] == 200, listed["body"]
    (tool,) = listed["body"]["data"]["items"]

    got = invoke("GET", f"/agents/tools/{tool['id']}", claims=admin)
    assert got["statusCode"] == 200, got["body"]
    assert got["body"]["data"]["approvalNeed"] == "policy"

    stricter = invoke(
        "PATCH", f"/agents/tools/{tool['id']}", claims=admin, body={"approvalNeed": "always"}
    )
    assert stricter["statusCode"] == 200, stricter["body"]
    assert stricter["body"]["data"]["approvalNeed"] == "always"
    assert stricter["body"]["data"]["recordedApprovalNeed"] == "policy"

    looser = invoke(
        "PATCH", f"/agents/tools/{tool['id']}", claims=admin, body={"approvalNeed": "never"}
    )
    assert looser["statusCode"] == 422

    release = invoke(
        "POST",
        f"/agents/tools/{tool['id']}/approve",
        claims=admin,
        headers={"Idempotency-Key": "key-tool-000001"},
    )
    assert release["statusCode"] == 409  # not quarantined


def test_readers_and_missing_permissions_are_refused(invoke, agents_backend, claims, agentcore):
    refused = _register(invoke, claims, permissions="agents:read,agents:manage")
    assert refused["statusCode"] == 403
    assert agentcore.calls == []

    server_id = _register(invoke, claims)["body"]["data"]["id"]
    reader = claims(tenant=TENANT, user="u-reader", permissions=READER)
    assert invoke("GET", f"/agents/mcp-servers/{server_id}", claims=reader)["statusCode"] == 200
    patch = invoke(
        "PATCH", f"/agents/mcp-servers/{server_id}", claims=reader, body={"displayName": "x"}
    )
    assert patch["statusCode"] == 403, patch["body"]
    _make_available(agents_backend, server_id)
    assert invoke("DELETE", f"/agents/mcp-servers/{server_id}", claims=reader)["statusCode"] == 403
    assert invoke("GET", "/agents/mcp-servers/srv-missing", claims=reader)["statusCode"] == 404


def test_unsafe_endpoint_is_422_before_any_aws_call(
    invoke, agents_backend, claims, agentcore, monkeypatch
):
    import infra.toolregistry_service as svc

    monkeypatch.setattr(svc, "resolve", lambda host: ["169.254.169.254"])
    answer = _register(invoke, claims)
    assert answer["statusCode"] == 422
    assert agentcore.calls == []


def test_a_gateway_failure_fails_validation(invoke, agents_backend, claims, agentcore, monkeypatch):
    from botocore.exceptions import ClientError

    def broken(*_a, **_k):
        raise ClientError(
            {"Error": {"Code": "ValidationException", "Message": "bad"}}, "CreateGatewayTarget"
        )

    monkeypatch.setattr(agentcore, "create_target", broken)
    answer = _register(invoke, claims)
    assert answer["statusCode"] == 202, answer["body"]
    server = answer["body"]["data"]
    assert server["status"] == "failed-validation"
    assert "unreachable" in server["validationReport"]["reasons"]
    assert agentcore.started == [(server["id"], "validate")]


def test_a_client_side_sdk_error_fails_validation_not_502(
    invoke, agents_backend, claims, agentcore, monkeypatch
):
    """An old botocore raises ParamValidationError; the route must not answer 502."""
    from botocore.exceptions import ParamValidationError

    def old_sdk(*_a, **_k):
        raise ParamValidationError(report="Unknown parameter in input: apiKeySecretSource")

    monkeypatch.setattr(agentcore, "create_provider", old_sdk)
    answer = _register(invoke, claims)
    assert answer["statusCode"] == 202, answer["body"]
    assert answer["body"]["data"]["status"] == "failed-validation"
