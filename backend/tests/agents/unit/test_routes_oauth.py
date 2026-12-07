"""Connection and OAuth routes (tests after)."""

from __future__ import annotations

import pytest
from c1_schemas import validate

TENANT = "t-acme"
USER = "agents:read,agents:invoke"
SERVER = "srv-oauth"


class FakeVault:
    down = False

    def __init__(self, *_, **__):
        pass

    def start(self, *, provider_name, scopes, user_id, state, force):
        from domain.oauth import VaultUnavailable

        if FakeVault.down:
            raise VaultUnavailable()
        FakeVault.last_state = state
        return {
            "authorizationUrl": "https://provider.example.com/authorize",
            "sessionUri": "sess-1",
        }

    def complete(self, *, session_uri, user_id):
        return {"accountLabel": None}


@pytest.fixture
def oauth_server(agents_backend, monkeypatch):
    import infra.oauth_ports as ports
    from domain.models import CredentialProfile, McpServer
    from infra.fabric_repositories import McpServerRepository

    FakeVault.down = False
    monkeypatch.setattr(ports, "TokenVault", FakeVault)
    repo = McpServerRepository(agents_backend.name, tenant_id=TENANT)
    repo.put_server(
        McpServer(
            server_id=SERVER,
            owner_scope="tenant",
            owner_id=TENANT,
            tenant_id=TENANT,
            display_name="Acme",
            endpoint="https://mcp.example.com/mcp",
            credential_profile_id="cp-1",
            approval_status="approved",
            status="available",
            created_by="u",
            created_at="2026-11-03T00:00:00Z",
        )
    )
    repo.put_profile(
        CredentialProfile(
            credential_profile_id="cp-1",
            kind="user-delegated",
            provider="acme",
            credential_provider_name="m2-dev-cp-cp-1",
            scopes=["read"],
            owner_scope="tenant",
            owner_id=TENANT,
        )
    )


def _no_scope_approval(invoke, claims):
    admin = claims(tenant=TENANT, user="u-admin", permissions="agents:read,agents:manage")
    got = invoke("GET", "/agents/policy", claims=admin)["body"]["data"]
    actions = [a for a in got["approvalRequiredActions"] if a != "oauth-scope"]
    put = invoke(
        "PUT",
        "/agents/policy",
        claims=admin,
        body={"approvalRequiredActions": actions},
        headers={"If-Match": "0"},
    )
    assert put["statusCode"] == 200, put["body"]


def test_connection_routes(invoke, agents_backend, claims, oauth_server):
    _no_scope_approval(invoke, claims)
    me = claims(tenant=TENANT, user="u-1", permissions=USER)
    other = claims(tenant=TENANT, user="u-2", permissions=USER)

    started = invoke(
        "POST",
        "/agents/connections",
        claims=me,
        body={"serverId": SERVER},
        headers={"Idempotency-Key": "key-conn-00001"},
    )
    assert started["statusCode"] == 201, started["body"]
    attempt = started["body"]["data"]
    validate("OAuthAttemptStart", attempt)
    assert attempt["status"] == "ready" and attempt["authorizationUrl"]

    read = invoke("GET", f"/agents/oauth/attempts/{attempt['attemptId']}", claims=me)
    assert read["statusCode"] == 200
    assert (
        invoke("GET", f"/agents/oauth/attempts/{attempt['attemptId']}", claims=other)["statusCode"]
        == 403
    )

    listed = invoke("GET", "/agents/connections", claims=me)
    (conn,) = listed["body"]["data"]["items"]
    validate("Connection", conn)
    assert conn["status"] == "needs-authorization"
    assert invoke("GET", "/agents/connections", claims=other)["body"]["data"]["items"] == []

    gone = invoke("DELETE", f"/agents/connections/{conn['id']}", claims=me)
    assert gone["statusCode"] == 204
    assert (
        invoke("GET", f"/agents/connections/{conn['id']}", claims=me)["body"]["data"]["status"]
        == "revoked"
    )
    assert invoke("DELETE", f"/agents/connections/{conn['id']}", claims=other)["statusCode"] == 404
    again = invoke(
        "POST",
        f"/agents/connections/{conn['id']}/reconnect",
        claims=me,
        headers={"Idempotency-Key": "key-conn-00002"},
    )
    assert again["statusCode"] == 201 and again["body"]["data"]["status"] == "ready"


def test_oauth_complete(invoke, agents_backend, claims, oauth_server):
    _no_scope_approval(invoke, claims)
    me = claims(tenant=TENANT, user="u-1", permissions=USER)
    other = claims(tenant=TENANT, user="u-2", permissions=USER)
    started = invoke(
        "POST",
        "/agents/connections",
        claims=me,
        body={"serverId": SERVER},
        headers={"Idempotency-Key": "key-conn-00003"},
    )
    state = FakeVault.last_state
    body = {"state": state, "sessionReference": "sess-1"}

    refused = invoke(
        "POST",
        "/agents/oauth/complete",
        claims=other,
        body=body,
        headers={"Idempotency-Key": "key-done-00001"},
    )
    assert refused["statusCode"] == 403 and refused["body"]["error"]["code"] == "ACTOR_MISMATCH"
    done = invoke(
        "POST",
        "/agents/oauth/complete",
        claims=me,
        body=body,
        headers={"Idempotency-Key": "key-done-00002"},
    )
    assert done["statusCode"] == 200, done["body"]
    assert done["body"]["data"]["status"] == "authorized"
    assert done["body"]["data"]["id"] == started["body"]["data"]["connectionId"]
    reused = invoke(
        "POST",
        "/agents/oauth/complete",
        claims=me,
        body=body,
        headers={"Idempotency-Key": "key-done-00003"},
    )
    assert reused["statusCode"] == 409


def test_scope_approval_by_the_starter_only(invoke, agents_backend, claims, oauth_server):
    """The default policy pauses a new OAuth scope for the starter's approval."""
    me = claims(tenant=TENANT, user="u-1", permissions=USER)
    other = claims(tenant=TENANT, user="u-2", permissions=USER)
    started = invoke(
        "POST",
        "/agents/connections",
        claims=me,
        body={"serverId": SERVER},
        headers={"Idempotency-Key": "key-conn-00004"},
    )
    attempt = started["body"]["data"]
    assert attempt["status"] == "awaiting-approval" and "authorizationUrl" not in attempt
    decision = {"decision": "approve"}
    path = f"/agents/actions/{attempt['approvalActionId']}/decision"
    assert (
        invoke(
            "POST", path, claims=other, body=decision, headers={"Idempotency-Key": "key-dec-00001"}
        )["statusCode"]
        == 403
    )
    ok = invoke(
        "POST", path, claims=me, body=decision, headers={"Idempotency-Key": "key-dec-00002"}
    )
    assert ok["statusCode"] == 200, ok["body"]
    read = invoke("GET", f"/agents/oauth/attempts/{attempt['attemptId']}", claims=me)["body"][
        "data"
    ]
    assert read["status"] == "ready" and read["authorizationUrl"]


def test_identity_outage_is_503(invoke, agents_backend, claims, oauth_server):
    _no_scope_approval(invoke, claims)
    FakeVault.down = True
    me = claims(tenant=TENANT, user="u-1", permissions=USER)
    down = invoke(
        "POST",
        "/agents/connections",
        claims=me,
        body={"serverId": SERVER},
        headers={"Idempotency-Key": "key-conn-00005"},
    )
    assert down["statusCode"] == 503


def test_pending_actions_list_what_the_caller_may_decide(
    invoke, agents_backend, claims, oauth_server
):
    """GET /agents/actions (approvals): pending actions the
    caller may decide; a decided action leaves the list."""
    me = claims(tenant=TENANT, user="u-1", permissions=USER)
    other = claims(tenant=TENANT, user="u-2", permissions=USER)
    started = invoke(
        "POST",
        "/agents/connections",
        claims=me,
        body={"serverId": SERVER},
        headers={"Idempotency-Key": "key-conn-00006"},
    )
    action_id = started["body"]["data"]["approvalActionId"]
    mine = invoke("GET", "/agents/actions", claims=me, query={"status": "pending"})
    assert mine["statusCode"] == 200, mine["body"]
    (row,) = mine["body"]["data"]["items"]
    assert row["id"] == action_id and row["effectClass"] == "oauth-scope"
    assert (
        invoke("GET", "/agents/actions", claims=other, query={"status": "pending"})["body"]["data"][
            "items"
        ]
        == []
    )
    decided = invoke(
        "POST",
        f"/agents/actions/{action_id}/decision",
        claims=me,
        body={"decision": "approve"},
        headers={"Idempotency-Key": "key-dec-00003"},
    )
    assert decided["statusCode"] == 200
    assert invoke("GET", "/agents/actions", claims=me)["body"]["data"]["items"] == []


def test_a_user_delegated_servers_first_sign_in(
    invoke, agents_backend, claims, oauth_server, monkeypatch
):
    """POST /agents/mcp-servers/{id}/authorize returns the target's link; the landing
    route completes it with no state, and the server is checked again."""
    import infra.oauth_ports as ports
    import routes.mcp_servers as route
    from infra.fabric_repositories import McpServerRepository

    repo = McpServerRepository(agents_backend.name, tenant_id=TENANT)
    repo.put_server(
        repo.get_server(SERVER).model_copy(
            update={"gateway_target_id": "TGT1234567", "status": "failed-validation"}
        )
    )
    url = "https://bedrock-agentcore.us-east-1.amazonaws.com/identities/oauth2/authorize?request_uri=urn%3Aietf%3Aparams%3Aoauth%3Arequest_uri%3AXYZ"

    class Aws:
        def target_authorization(self, target_id):
            assert target_id == "TGT1234567"
            return "CREATE_PENDING_AUTH", {"authorizationUrl": url, "userId": "gw-user"}

    completed = []

    class Vault:
        def __init__(self, *_a, **_k):
            pass

        def complete_target(self, *, session_uri, gateway_user_id):
            completed.append((session_uri, gateway_user_id))

    monkeypatch.setattr(route, "_aws", lambda tenant: Aws())
    monkeypatch.setattr(route, "_start_validation", lambda *a, **k: completed.append("validate"))
    monkeypatch.setattr(ports, "TargetVault", Vault)
    editor = claims(
        tenant=TENANT,
        user="u-admin",
        permissions="agents:read,agents:invoke,agents:manage,agents.servers:edit",
    )
    other = claims(
        tenant=TENANT,
        user="u-2",
        permissions="agents:read,agents:invoke,agents:manage,agents.servers:edit",
    )

    got = invoke("POST", f"/agents/mcp-servers/{SERVER}/authorize", claims=editor)
    assert got["statusCode"] == 200, got["body"]
    assert (
        got["body"]["data"]["status"] == "pending"
        and got["body"]["data"]["authorizationUrl"] == url
    )
    session = "urn:ietf:params:oauth:request_uri:XYZ"
    refused = invoke(
        "POST",
        "/agents/oauth/complete",
        claims=other,
        body={"sessionReference": session},
        headers={"Idempotency-Key": "key-tgt-00001"},
    )
    assert refused["statusCode"] == 403
    done = invoke(
        "POST",
        "/agents/oauth/complete",
        claims=editor,
        body={"sessionReference": session},
        headers={"Idempotency-Key": "key-tgt-00002"},
    )
    assert done["statusCode"] == 200, done["body"]
    assert done["body"]["data"]["serverId"] == SERVER and done["body"]["data"]["provider"] == "acme"
    assert completed == [(session, "gw-user"), "validate"]
    assert repo.get_server(SERVER).status.value == "validating"
    assert repo.get_server(SERVER).first_sign_in_at is not None
    # Not a user-delegated server, or no target: nothing to sign in to.
    viewer = claims(tenant=TENANT, user="u-3", permissions=USER)
    assert (
        invoke("POST", f"/agents/mcp-servers/{SERVER}/authorize", claims=viewer)["statusCode"]
        == 403
    )
