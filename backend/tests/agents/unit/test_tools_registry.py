"""ToolRegistry rules (tests first)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402
from domain import tools_registry as tr  # noqa: E402
from domain.errors import FabricError  # noqa: E402

NOW = "2026-10-31T12:00:00Z"
CREATE = {"agents.servers:create", "agents.servers:delete", "agents:read"}
ADMIN = CREATE | {"agents:manage"}
OPERATOR = ADMIN | {"platform.agents:manage"}
PUBLIC = {"mcp.example.com": ["93.184.216.34"], "auth.example.com": ["93.184.216.35"]}


def resolver(table=None):
    table = {**PUBLIC, **(table or {})}

    def resolve(host):
        if host not in table:
            raise tr.ResolveFailed(host)
        return table[host]

    return resolve


class Repo:
    def __init__(self):
        self.servers: dict[str, m.McpServer] = {}
        self.tools: dict[str, m.ToolDefinition] = {}
        self.profiles: dict[str, m.CredentialProfile] = {}
        self.claims: set[str] = set()

    def get_server(self, server_id):
        return self.servers.get(server_id)

    def get_tool(self, tool_id):
        return self.tools.get(tool_id)

    def get_profile(self, profile_id):
        return self.profiles.get(profile_id)

    def put_server(self, s):
        self.servers[s.server_id] = s

    def put_profile(self, p):
        self.profiles[p.credential_profile_id] = p

    def put_tool(self, t):
        self.tools[t.tool_id] = t

    def tools_of(self, server_id):
        return [t for t in self.tools.values() if t.server_id == server_id]

    def claim_server_key(self, key):
        if key in self.claims:
            return False
        self.claims.add(key)
        return True


def _svc(*, switches=True, defaults=None, admins=frozenset(), keys=None):
    repo = Repo()
    keys = iter(keys) if keys else None
    svc = tr.ToolRegistryService(
        repo,
        clock=lambda: NOW,
        resolve=resolver(),
        owner_kind_allowed=lambda o, k: switches,
        approval_defaults=defaults
        or {"user": "tenant-admin", "team": "tenant-admin", "tenant": "none"},
        team_admin=lambda team, user: (team, user) in admins,
        new_key=(lambda: next(keys)) if keys else None,
        ids=iter(f"id{i}" for i in range(1000)).__next__,
        resource_prefix="m2",
        environment="dev",
    )
    return svc, repo


def caller(user="u-1", permissions=CREATE, teams=()):
    return tr.ToolCaller(user_id=user, permissions=set(permissions), team_ids=list(teams))


def body(**over):
    b = {
        "ownerScope": "user",
        "displayName": "Docs",
        "endpoint": "https://mcp.example.com/mcp",
        "transport": "streamable-http",
        "credentialProfile": {"kind": "none"},
    }
    b.update(over)
    return b


def register(svc, c=None, **over):
    return svc.register(tenant_id="t-1", body=body(**over), caller=c or caller())


def test_register_needs_permission_owner_and_switch_BR5_1():
    svc, _ = _svc()
    with pytest.raises(tr.ToolOwnerCheckFailed):
        register(svc, caller(permissions={"agents:read"}))
    svc_off, _ = _svc(switches=False)
    with pytest.raises(tr.ToolOwnerCheckFailed):
        register(svc_off)
    with pytest.raises(tr.ToolValidationError):
        register(svc, ownerScope="team")  # no teamId
    with pytest.raises(tr.ToolValidationError):
        register(svc, teamId="team-a")  # teamId on a user server
    with pytest.raises(tr.ToolOwnerCheckFailed):
        register(svc, caller(), ownerScope="tenant")  # tenant server needs agents:manage
    with pytest.raises(tr.ToolOwnerCheckFailed):
        register(svc, caller(permissions=ADMIN), ownerScope="platform")


def test_a_registered_server_is_validating_with_a_key_and_target_BR5_9():
    svc, repo = _svc(keys=["abcdefgh"])
    result = register(svc)
    server = result.server
    assert (server.status, server.approval_status, server.owner_id) == (
        m.ServerStatus.VALIDATING,
        m.ServerApprovalStatus.PENDING,
        "u-1",
    )
    assert (server.server_key, server.gateway_target_name) == ("abcdefgh", "s-abcdefgh")
    assert server.validating_since == NOW and repo.claims == {"abcdefgh"}


def test_server_keys_are_base32_and_never_reused_BR5_9():
    key = tr.mint_server_key()
    assert len(key) == 8 and set(key) <= set("abcdefghijklmnopqrstuvwxyz234567")
    svc, repo = _svc(keys=["aaaaaaaa", "aaaaaaaa", "bbbbbbbb"])
    register(svc)
    assert register(svc).server.server_key == "bbbbbbbb"
    svc3, _ = _svc(keys=["cccccccc"] * 4)
    register(svc3)
    with pytest.raises(FabricError) as exc:
        register(svc3)
    assert exc.value.http_status == 503


@pytest.mark.parametrize(
    "url,table",
    [
        ("https://localhost/mcp", None),
        ("https://127.0.0.1/mcp", None),
        ("https://169.254.169.254/latest", None),
        ("https://internal.example.com/mcp", {"internal.example.com": ["10.0.0.7"]}),
        ("https://v6.example.com/mcp", {"v6.example.com": ["::1"]}),
        (
            "https://rebind.example.com/mcp",
            {"rebind.example.com": ["93.184.216.34", "192.168.1.1"]},
        ),
        ("https://link.example.com/mcp", {"link.example.com": ["fe80::1"]}),
        ("https://meta6.example.com/mcp", {"meta6.example.com": ["fd00:ec2::254"]}),
    ],
)
def test_unsafe_endpoints_are_refused_BR5_2(url, table):
    with pytest.raises(tr.UnsafeAddress):
        tr.check_url(url, resolver(table))


def test_register_checks_the_address_before_any_write_WF08_step3():
    """The key is written only "once the address checks pass" (WF-08 step 3)."""
    svc, repo = _svc()
    with pytest.raises(tr.UnsafeAddress):
        register(svc, endpoint="https://169.254.169.254/latest")
    assert (repo.servers, repo.profiles, repo.claims) == ({}, {}, set())


def test_approved_private_ranges_pass():
    tr.check_url(
        "https://vpc.example.com/mcp",
        resolver({"vpc.example.com": ["10.1.2.3"]}),
        approved_private=["10.1.0.0/16"],
    )


def test_stdio_and_other_transports_are_refused_at_the_request_BR5_2():
    svc, _ = _svc()
    with pytest.raises(tr.ToolValidationError):
        register(svc, transport="stdio")
    with pytest.raises(tr.ToolValidationError):
        register(svc, command="npx some-server")
    with pytest.raises(tr.ToolValidationError):
        register(svc, endpoint="http://mcp.example.com/mcp")


# ------------------------------------------------------------------ credentials


def test_credential_kinds_by_caller_BR5_12():
    svc, _ = _svc(admins={("team-a", "lead")})
    m2m = {
        "kind": "m2m",
        "provider": "Acme",
        "clientId": "c",
        "clientSecret": "s",
        "discoveryUrl": "https://auth.example.com/.well-known/openid-configuration",
    }
    with pytest.raises(tr.ToolOwnerCheckFailed):
        register(svc, credentialProfile=m2m)  # a user may not choose m2m
    register(svc, caller(permissions=ADMIN), ownerScope="tenant", credentialProfile=dict(m2m))
    # api-key: a user on their own personal server only.
    key = {"kind": "api-key", "apiKey": "k-123", "apiKeyHeaderName": "X-Api-Key"}
    register(svc, credentialProfile=dict(key))
    lead = caller("lead", teams=["team-a"])
    with pytest.raises(tr.ToolOwnerCheckFailed):
        register(svc, lead, ownerScope="team", teamId="team-a", credentialProfile=dict(key))
    with pytest.raises(tr.ToolValidationError):
        register(svc, credentialProfile={"kind": "iam"})


@pytest.mark.parametrize(
    "header", ["X-ML-Run-Id", "x-ml-action-id", "IDEMPOTENCY-KEY", "X-ML-Idempotency-Key"]
)
def test_api_key_header_may_not_be_a_reference_header_BR5_13(header):
    svc, _ = _svc()
    with pytest.raises(tr.ToolValidationError):
        register(
            svc, credentialProfile={"kind": "api-key", "apiKey": "k", "apiKeyHeaderName": header}
        )


def test_secrets_are_returned_for_the_adapter_never_stored_BR5_13():
    svc, repo = _svc()
    result = register(
        svc,
        credentialProfile={
            "kind": "api-key",
            "apiKey": "k-123",
            "apiKeyHeaderName": "X-Api-Key",
            "apiKeyPrefix": "Bearer ",
        },
    )
    assert result.secret == "k-123"
    profile = repo.profiles[result.server.credential_profile_id]
    assert "k-123" not in profile.model_dump_json()
    assert (profile.api_key_header_name, profile.api_key_prefix, profile.api_key_set_at) == (
        "X-Api-Key",
        "Bearer ",
        NOW,
    )
    assert profile.credential_secret_name == f"m2-dev-agents-cred-{profile.credential_profile_id}"
    assert profile.credential_provider_name == f"m2-dev-cp-{profile.credential_profile_id}"
    assert (
        "apiKey"
        not in tr.request_hash_body(body(credentialProfile={"kind": "api-key", "apiKey": "k"}))[
            "credentialProfile"
        ]
    )


@pytest.mark.parametrize(
    "profile",
    [
        {"kind": "m2m", "provider": "A", "clientId": "c", "clientSecret": "s"},  # neither form
        {
            "kind": "m2m",
            "provider": "A",
            "clientId": "c",
            "clientSecret": "s",
            "discoveryUrl": "https://auth.example.com/.well-known/openid-configuration",
            "issuer": "https://auth.example.com",
        },  # both forms
        {
            "kind": "m2m",
            "provider": "A",
            "clientId": "c",
            "clientSecret": "s",
            "discoveryUrl": "https://auth.example.com/discovery",
        },  # bad path
        {
            "kind": "m2m",
            "provider": "A",
            "clientId": "",
            "clientSecret": "s",
            "discoveryUrl": "https://auth.example.com/.well-known/openid-configuration",
        },
        {
            "kind": "m2m",
            "provider": "A",
            "clientId": "c\n",
            "clientSecret": "s",
            "discoveryUrl": "https://auth.example.com/.well-known/openid-configuration",
        },
        {
            "kind": "m2m",
            "provider": "A",
            "clientId": "c",
            "clientSecret": "s",
            "issuer": "https://auth.example.com",
            "authorizationEndpoint": "https://auth.example.com/a",
        },
        {"kind": "none", "clientId": "c"},
    ],
)
def test_oauth_client_inputs_BR5_18(profile):
    svc, _ = _svc()
    with pytest.raises(tr.ToolValidationError):
        register(svc, caller(permissions=ADMIN), ownerScope="tenant", credentialProfile=profile)


# ------------------------------------------------------------------ validation and the scan


def inventory(*tools, versions=("2025-06-18",)):
    return {"protocolVersion": versions[0], "tools": list(tools)}


def tool(name, *, read=False, destructive=False, desc="d", schema=None):
    annotations = {"readOnlyHint": read, "destructiveHint": destructive}
    return {
        "name": name,
        "description": desc,
        "inputSchema": schema or {"type": "object"},
        "annotations": annotations,
    }


def test_validation_scans_tools_and_applies_approval_defaults_BR5_2_BR5_3():
    svc, repo = _svc(keys=["abcdefgh"])
    server = register(svc).server
    done = svc.complete_validation(
        server.server_id,
        inventory(tool("search", read=True), tool("delete_doc", destructive=True), tool("update")),
    )
    assert (done.status, done.approval_status) == (
        m.ServerStatus.AVAILABLE,
        m.ServerApprovalStatus.PENDING,
    )
    by = {t.source_name: t for t in repo.tools_of(server.server_id)}
    assert {n: (t.effect_class.value, t.approval_need.value) for n, t in by.items()} == {
        "search": ("read", "policy"),
        "delete_doc": ("destructive", "policy"),
        "update": ("write", "policy"),
    }
    assert by["search"].gateway_tool_name == "s-abcdefgh___search" and by["search"].alias is None
    assert done.risk_tier is m.RiskTier.HIGH  # a destructive tool


def test_tenant_server_with_no_default_is_approved_at_once_BR5_3():
    svc, _ = _svc()
    server = register(svc, caller(permissions=ADMIN), ownerScope="tenant").server
    done = svc.complete_validation(server.server_id, inventory(tool("search", read=True)))
    assert done.approval_status is m.ServerApprovalStatus.APPROVED


@pytest.mark.parametrize(
    "report",
    [
        {"protocolVersion": "2024-11-05", "tools": []},
        {"error": "connection refused"},
    ],
)
def test_failed_checks_end_failed_validation_BR5_2(report):
    svc, _ = _svc()
    server = register(svc).server
    done = svc.complete_validation(server.server_id, report)
    assert done.status is m.ServerStatus.FAILED_VALIDATION
    assert done.validation_report["reasons"]


def test_validating_times_out_after_10_minutes_BR5_2():
    svc, repo = _svc()
    server = register(svc).server
    assert svc.expire_validation(server.server_id, now="2026-10-31T12:09:59Z") is None
    done = svc.expire_validation(server.server_id, now="2026-10-31T12:10:00Z")
    assert done.status is m.ServerStatus.FAILED_VALIDATION
    assert done.validation_report["reasons"] == ["timeout"]


def test_user_delegated_needs_a_callback_url_BR5_18():
    svc, repo = _svc()
    ud = {
        "kind": "user-delegated",
        "provider": "A",
        "clientId": "c",
        "clientSecret": "s",
        "discoveryUrl": "https://auth.example.com/.well-known/openid-configuration",
    }
    server = register(svc, credentialProfile=ud).server
    done = svc.complete_validation(server.server_id, inventory(tool("x")))
    assert done.status is m.ServerStatus.FAILED_VALIDATION
    assert "callback-url-missing" in done.validation_report["reasons"]
    server2 = register(svc, credentialProfile=dict(ud)).server
    svc.set_callback_url(
        server2.server_id,
        "https://bedrock-agentcore.us-east-1.amazonaws.com/identities/oauth2/callback/x",
    )
    assert (
        svc.complete_validation(server2.server_id, inventory(tool("x"))).status
        is m.ServerStatus.AVAILABLE
    )


def test_long_and_odd_names_get_an_alias_and_clashes_are_reported_BR5_16():
    long = "a" * 60
    assert tr.alias_for("s-abcdefgh", long).startswith("s-abcdefgh___" + "a" * 42 + "_")
    assert len(tr.alias_for("s-abcdefgh", long)) <= 64
    assert tr.alias_for("s-abcdefgh", "get.doc") == tr.alias_for("s-abcdefgh", "get.doc")
    assert tr.alias_for("s-abcdefgh", "ok_name") is None
    svc, repo = _svc(keys=["abcdefgh"])
    server = register(svc).server
    done = svc.complete_validation(server.server_id, inventory(tool("get.doc"), tool("get_doc")))
    names = sorted(t.alias or t.gateway_tool_name for t in repo.tools_of(server.server_id))
    assert done.status is m.ServerStatus.AVAILABLE
    assert len(names) == 2 and len(set(names)) == 2  # the alias hash keeps them apart


# ------------------------------------------------------------------ approval, overrides, quarantine


def _available(svc, c=None, **over):
    server = register(svc, c, **over).server
    return svc.complete_validation(
        server.server_id, inventory(tool("search", read=True), tool("update"))
    )


def test_who_approves_BR5_3():
    svc, _ = _svc()
    server = _available(svc)
    with pytest.raises(tr.ToolOwnerCheckFailed):
        svc.decide(server.server_id, approve=True, caller=caller())
    done = svc.decide(server.server_id, approve=True, caller=caller("boss", ADMIN))
    assert done.approval_status is m.ServerApprovalStatus.APPROVED
    with pytest.raises(FabricError) as exc:
        svc.decide(server.server_id, approve=True, caller=caller("boss", ADMIN))
    assert exc.value.http_status == 409


def test_overrides_are_stricter_only_BR5_6_BR5_11():
    svc, repo = _svc()
    server = _available(svc)
    t = next(x for x in repo.tools_of(server.server_id) if x.source_name == "update")
    boss = caller("boss", ADMIN)
    with pytest.raises(tr.ToolOwnerCheckFailed):
        svc.change_tool(t.tool_id, caller=caller(), approval_need="always")
    changed = svc.change_tool(
        t.tool_id, caller=boss, approval_need="always", effect_class="destructive"
    )
    assert (changed.approval_need, changed.effect_class) == (
        m.ApprovalNeed.ALWAYS,
        m.ToolEffectClass.DESTRUCTIVE,
    )
    assert (changed.recorded_approval_need, changed.recorded_effect_class) == (
        m.ApprovalNeed.POLICY,
        m.ToolEffectClass.WRITE,
    )
    for bad in (
        {"approval_need": "policy"},
        {"effect_class": "write"},
        {"effect_class": "external-publish"},
    ):
        with pytest.raises(tr.ToolValidationError):
            svc.change_tool(t.tool_id, caller=boss, **bad)


def test_resync_quarantines_changes_retires_gone_and_keeps_stricter_BR5_6_BR5_7():
    svc, repo = _svc()
    server = _available(svc)
    boss = caller("boss", ADMIN)
    update = next(x for x in repo.tools_of(server.server_id) if x.source_name == "update")
    svc.change_tool(update.tool_id, caller=boss, approval_need="always")
    result = svc.resync(
        server.server_id,
        inventory(tool("update", desc="changed"), tool("new_one", read=True)),
        caller=boss,
    )
    tools = {t.source_name: t for t in repo.tools_of(server.server_id)}
    assert tools["search"].status is m.ToolStatus.RETIRED
    assert (
        tools["update"].status is m.ToolStatus.QUARANTINED
        and tools["update"].approval_need is m.ApprovalNeed.ALWAYS
    )
    assert tools["new_one"].status is m.ToolStatus.ACTIVE
    assert result.quarantined == [tools["update"].tool_id]
    assert repo.servers[server.server_id].status is m.ServerStatus.AVAILABLE
    released = svc.release_tool(tools["update"].tool_id, caller=boss)
    assert released.status is m.ToolStatus.ACTIVE


def test_resync_needs_agents_manage_and_a_failure_moves_the_server_BR5_2():
    svc, repo = _svc()
    server = _available(svc)
    with pytest.raises(tr.ToolOwnerCheckFailed):
        svc.resync(server.server_id, inventory(tool("search", read=True)), caller=caller())
    svc.resync(server.server_id, {"error": "down"}, caller=caller("boss", ADMIN))
    assert repo.servers[server.server_id].status is m.ServerStatus.FAILED_VALIDATION


# ------------------------------------------------------------------ suspend, resume, retire


def test_suspend_resume_and_failed_resync_while_suspended_BR5_8():
    svc, repo = _svc()
    server = _available(svc)
    boss = caller("boss", ADMIN)
    with pytest.raises(tr.ToolOwnerCheckFailed):
        svc.suspend(server.server_id, caller=caller())
    assert (
        svc.suspend(server.server_id, caller=boss, reason="noisy").status
        is m.ServerStatus.SUSPENDED
    )
    assert svc.resume(server.server_id, caller=boss).status is m.ServerStatus.AVAILABLE
    svc.suspend(server.server_id, caller=boss)
    svc.resync(server.server_id, {"error": "down"}, caller=boss)
    assert repo.servers[server.server_id].status is m.ServerStatus.SUSPENDED
    assert svc.resume(server.server_id, caller=boss).status is m.ServerStatus.FAILED_VALIDATION


def test_retire_owner_rules_and_teardown_order_BR5_8_BR5_9():
    svc, repo = _svc(switches=True)
    validating = register(svc).server
    with pytest.raises(FabricError) as exc:
        svc.retire(validating.server_id, caller=caller())
    assert exc.value.http_status == 409
    server = _available(
        svc, credentialProfile={"kind": "api-key", "apiKey": "k", "apiKeyHeaderName": "X-Key"}
    )
    with pytest.raises(tr.ToolOwnerCheckFailed):
        svc.retire(server.server_id, caller=caller("u-2"))
    svc._owner_kind_allowed = lambda o, k: False  # a switch that is off never refuses a retire
    retired, teardown = svc.retire(server.server_id, caller=caller())
    assert retired.status is m.ServerStatus.RETIRED
    assert [kind for kind, _ in teardown] == ["gateway_target", "credential_provider", "secret"]
    assert {t.status for t in repo.tools_of(server.server_id)} == {m.ToolStatus.RETIRED}


def test_a_tenant_admin_retires_a_personal_server():
    svc, _ = _svc()
    server = _available(svc)
    retired, _ = svc.retire(server.server_id, caller=caller("boss", ADMIN))
    assert retired.status is m.ServerStatus.RETIRED


# ------------------------------------------------------------------ seeded tools and usability


def test_the_seeded_tools_BR5_5():
    classes = tr.SEEDED_TOOL_CLASSES
    assert len(classes) == 17  # get_asset_tags left: get_asset carries the tags
    assert classes["update_asset_details"] == ("write", "always")
    assert classes["run_workflow_on_asset"] == ("write", "always")
    assert classes["generate_video"] == ("write", "policy")
    assert classes["search_assets"] == ("read", "policy")


def test_a_tool_is_usable_only_when_its_server_is_BR5_8():
    svc, repo = _svc()
    server = _available(svc)
    t = repo.tools_of(server.server_id)[0]
    assert not tr.usable(repo.servers[server.server_id], t)  # still pending approval
    svc.decide(server.server_id, approve=True, caller=caller("boss", ADMIN))
    assert tr.usable(repo.servers[server.server_id], t)
    svc.suspend(server.server_id, caller=caller("boss", ADMIN))
    assert not tr.usable(repo.servers[server.server_id], t)
