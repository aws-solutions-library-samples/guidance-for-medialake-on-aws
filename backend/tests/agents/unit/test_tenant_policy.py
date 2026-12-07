"""Tenant policy, entitlement, effective tools and per-chat selection (tests first).

Versioned, validated saves; UI action modes;
Entitlement and restrictions; Effective tools and the deny
order; assignment; server switch state; versioned selection
with SELECTION_CONFLICT; the next run pins the new selection; the
approval-required list.

"""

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

from domain import effective_tools as et  # noqa: E402
from domain import models as m  # noqa: E402
from domain import policy as pol  # noqa: E402
from domain import tool_selection as sel  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402

NOW = "2026-11-01T00:00:00Z"
ADMIN = {"agents:manage"}


class Repo:
    def __init__(self):
        self.policies = {}
        self.restrictions = {}

    def get_policy(self, tenant_id):
        return self.policies.get(tenant_id)

    def put_policy(self, policy):
        self.policies[policy.tenant_id] = policy

    def list_restrictions(self, tenant_id):
        return [r for (t, *_), r in self.restrictions.items() if t == tenant_id]

    def put_restriction(self, r):
        self.restrictions[(r.tenant_id, r.item_type, r.item_id)] = r


class Models:
    def active_chat_profile_ids(self):
        return ["mp-a", "mp-b"]


def _svc(repo=None, *, kept=None, teams_down=False):
    def keep(tenant_id, team_ids):
        if teams_down:
            from domain.errors import FabricError, SharedErrorCode

            raise FabricError(SharedErrorCode.SERVICE_UNAVAILABLE, "teams down", http_status=503)
        return [t for t in team_ids if t in (kept if kept is not None else {"team-a", "team-b"})]

    return pol.PolicyService(repo or Repo(), clock=lambda: NOW, models=Models(), keep_teams=keep)


def test_versioned_save_policy_conflict_BR3():
    svc = _svc()
    saved, changed = svc.save_policy_changes(
        "t-1",
        {"approval_required_actions": ["destructive"], "ui_action_modes": {"navigate": "confirm"}},
        if_match=0,
        permissions=ADMIN,
        updated_by="u-1",
    )
    assert saved.policy_version == 1
    assert sorted(changed) == ["approval_required_actions", "ui_action_modes"]
    with pytest.raises(pol.PolicyConflict) as exc:
        svc.save_policy_changes(
            "t-1", {"memory_enabled": False}, if_match=0, permissions=ADMIN, updated_by="u-1"
        )
    assert exc.value.current.policy_version == 1

    # Every invalid field refuses the whole save, with the field named.
    for change, field in (
        ({"approval_required_actions": ["teleport"]}, "approvalRequiredActions"),
        ({"high_cost_run_threshold": "-1"}, "highCostRunThreshold"),
        ({"allowed_model_profile_ids": ["mp-z"]}, "allowedModelProfileIds"),
        ({"ui_action_modes": {"launch_rocket": "auto"}}, "uiActionModes"),
        ({"ui_action_modes": {"navigate": "sometimes"}}, "uiActionModes"),
    ):
        with pytest.raises(pol.PolicyInvalid) as bad:
            svc.save_policy_changes("t-1", change, if_match=1, permissions=ADMIN, updated_by="u-1")
        assert bad.value.details["field"] == field
    assert svc.get_effective_policy("t-1").policy_version == 1

    # Approver teams must exist in the tenant; the unknown ids are named.
    with pytest.raises(pol.PolicyInvalid) as unknown:
        svc.save_policy_changes(
            "t-1",
            {"unattended_approver_team_ids": ["team-a", "team-x"]},
            if_match=1,
            permissions=ADMIN,
            updated_by="u-1",
        )
    assert unknown.value.details["unknownTeamIds"] == ["team-x"]
    with pytest.raises(FabricError) as down:
        _svc(teams_down=True).save_policy_changes(
            "t-1",
            {"unattended_approver_team_ids": ["team-a"]},
            if_match=0,
            permissions=ADMIN,
            updated_by="u-1",
        )
    assert down.value.http_status == 503


def test_ui_action_modes_BR3_10():
    policy = m.TenantAgentPolicy(tenant_id="t-1", ui_action_modes={"navigate": "interrupt"})
    assert pol.ui_action_mode(policy, "navigate") == "interrupt"
    assert pol.ui_action_mode(policy, "bulk_tag") == pol.UI_ACTIONS["bulk_tag"]
    assert {a["actionKey"] for a in pol.ui_action_list()} == set(pol.UI_ACTIONS)


def test_approval_required_list_FR9_2():
    svc = _svc()
    default = svc.get_effective_policy("t-1").approval_required_actions
    assert set(default) == {
        m.EffectClass(v)
        for v in (
            "destructive",
            "external-publish",
            "permission-change",
            "protected-export",
            "external-message",
            "oauth-scope",
            "high-cost-run",
        )
    }
    saved, _ = svc.save_policy_changes(
        "t-1",
        {"approval_required_actions": ["write", "destructive"]},
        if_match=0,
        permissions=ADMIN,
        updated_by="u",
    )
    assert pol.needs_approval(saved, effect_class="write", approval_need="policy") is True
    assert (
        pol.needs_approval(saved, effect_class="external-publish", approval_need="policy") is False
    )
    assert pol.needs_approval(saved, effect_class="read", approval_need="always") is True
    assert pol.needs_approval(saved, effect_class="destructive", approval_need="never") is False


# ------------------------------------------------------------------ Entitlement


def test_entitlement_restrictions_BR6_3():
    svc = _svc()
    with pytest.raises(pol.PolicyOwnerCheckFailed):
        svc.put_restriction(
            "t-1",
            item_type="server",
            item_id="srv-1",
            allowed_team_ids=["team-a"],
            permissions=set(),
            updated_by="u",
        )
    with pytest.raises(pol.PolicyInvalid):
        svc.put_restriction(
            "t-1",
            item_type="server",
            item_id="srv-1",
            allowed_team_ids=[],
            permissions=ADMIN,
            updated_by="u",
        )
    with pytest.raises(pol.PolicyInvalid):
        svc.put_restriction(
            "t-1",
            item_type="server",
            item_id="srv-1",
            allowed_team_ids=["team-x"],
            permissions=ADMIN,
            updated_by="u",
        )
    r = svc.put_restriction(
        "t-1",
        item_type="server",
        item_id="srv-1",
        allowed_team_ids=["team-a"],
        permissions=ADMIN,
        updated_by="u",
    )
    again = svc.put_restriction(
        "t-1",
        item_type="server",
        item_id="srv-1",
        allowed_team_ids=["team-b"],
        permissions=ADMIN,
        updated_by="u",
    )
    assert (r.allowed_team_ids, again.allowed_team_ids) == (["team-a"], ["team-b"])
    assert len(svc.list_restrictions("t-1")) == 1  # replaced by item

    switches = {"user": True, "team": True}
    tenant_srv = et.ServerFacts(server_id="srv-1", owner_scope="tenant", owner_id="t-1")
    team_srv = et.ServerFacts(
        server_id="srv-2", owner_scope="team", owner_id="team-a", team_id="team-a"
    )
    user_srv = et.ServerFacts(server_id="srv-3", owner_scope="user", owner_id="u-1")
    restricted = {"srv-1": ["team-b"]}

    def ok(server, user, teams, **kw):
        return et.entitled(
            server,
            user_id=user,
            team_ids=teams,
            restrictions=kw.get("restrictions", {}),
            switches=kw.get("switches", switches),
            catalogue_enablements=[],
        )

    assert ok(tenant_srv, "u-1", []) is True
    assert ok(tenant_srv, "u-1", ["team-a"], restrictions=restricted) is False
    assert ok(tenant_srv, "u-2", ["team-b"], restrictions=restricted) is True
    assert ok(team_srv, "u-2", ["team-a"]) is True
    assert ok(team_srv, "u-2", ["team-b"]) is False
    assert ok(user_srv, "u-1", []) is True
    assert ok(user_srv, "u-2", []) is False
    # A switch off hides kept items.
    assert ok(team_srv, "u-2", ["team-a"], switches={"user": True, "team": False}) is False
    assert ok(user_srv, "u-1", [], switches={"user": False, "team": True}) is False
    # An operator-added platform server needs the tenant's enablement; a seeded one does not.
    added = et.ServerFacts(server_id="srv-p", owner_scope="platform", owner_id="platform")
    seeded = et.ServerFacts(
        server_id="medialake-api", owner_scope="platform", owner_id="platform", seeded=True
    )
    assert (
        et.entitled(
            added,
            user_id="u",
            team_ids=[],
            restrictions={},
            switches=switches,
            catalogue_enablements=[],
        )
        is False
    )
    assert (
        et.entitled(
            added,
            user_id="u",
            team_ids=[],
            restrictions={},
            switches=switches,
            catalogue_enablements=["srv-p"],
        )
        is True
    )
    assert (
        et.entitled(
            seeded,
            user_id="u",
            team_ids=[],
            restrictions={},
            switches=switches,
            catalogue_enablements=[],
        )
        is True
    )


def _world():
    servers = {
        "medialake-api": et.ServerFacts(
            server_id="medialake-api", owner_scope="platform", owner_id="platform", seeded=True
        ),
        "srv-t": et.ServerFacts(server_id="srv-t", owner_scope="tenant", owner_id="t-1"),
        "srv-u": et.ServerFacts(server_id="srv-u", owner_scope="user", owner_id="u-1"),
        "srv-sick": et.ServerFacts(
            server_id="srv-sick", owner_scope="tenant", owner_id="t-1", health="unhealthy"
        ),
        "srv-pend": et.ServerFacts(
            server_id="srv-pend", owner_scope="tenant", owner_id="t-1", approval_status="pending"
        ),
    }
    tools = [
        et.ToolFacts(
            tool_id="ml-search",
            server_id="medialake-api",
            gateway_tool_name="medialake-api___search",
        ),
        et.ToolFacts(
            tool_id="ml-delete",
            server_id="medialake-api",
            gateway_tool_name="medialake-api___delete",
        ),
        et.ToolFacts(tool_id="t-read", server_id="srv-t", gateway_tool_name="s-aaaa2222___read"),
        et.ToolFacts(
            tool_id="t-quar",
            server_id="srv-t",
            gateway_tool_name="s-aaaa2222___quar",
            status="quarantined",
        ),
        et.ToolFacts(tool_id="u-read", server_id="srv-u", gateway_tool_name="s-bbbb3333___read"),
        et.ToolFacts(tool_id="sick", server_id="srv-sick", gateway_tool_name="s-cccc4444___x"),
        et.ToolFacts(tool_id="pend", server_id="srv-pend", gateway_tool_name="s-dddd5555___x"),
    ]
    return servers, tools


def _inputs(**over):
    base = {
        "user_id": "u-1",
        "team_ids": [],
        "restrictions": {},
        "switches": {"user": True, "team": True},
        "catalogue_enablements": [],
        "direct_tool_ids": ["ml-search", "ml-delete"],
        "assigned_ids": {"srv-t", "srv-sick", "srv-pend"},
        "accepts_user_supplied_tools": True,
        "platform_denies": [],
        "tenant_denies": [],
        "version_denies": [],
        "selection": None,
    }
    base.update(over)
    return et.EffectiveInputs(**base)


def test_effective_tools_intersection_and_deny_order():
    servers, tools = _world()
    chosen = et.effective_tools(tools, servers, _inputs())
    # Seeded medialake-api tools are on by default; other servers are off in a
    # chat until switched on. Quarantined, unhealthy and unapproved are out.
    assert [t.tool_id for t in chosen] == ["ml-delete", "ml-search"]

    on = sel_state(enabled_servers=["srv-t", "srv-u", "srv-sick", "srv-pend"])
    chosen = et.effective_tools(tools, servers, _inputs(selection=on))
    assert [t.tool_id for t in chosen] == ["ml-delete", "ml-search", "t-read", "u-read"]

    # A user-owned server needs acceptsUserSuppliedTools.
    chosen = et.effective_tools(
        tools, servers, _inputs(selection=on, accepts_user_supplied_tools=False)
    )
    assert "u-read" not in [t.tool_id for t in chosen]

    # Platform, then tenant, then version denies, before any enable.
    for field in ("platform_denies", "tenant_denies", "version_denies"):
        chosen = et.effective_tools(
            tools, servers, _inputs(selection=on, **{field: ["ml-delete", "srv-t"]})
        )
        assert [t.tool_id for t in chosen] == ["ml-search", "u-read"], field
    reason = et.deny_reason(
        tools[1],
        servers["medialake-api"],
        _inputs(platform_denies=["ml-delete"], tenant_denies=["ml-delete"]),
    )
    assert reason == "platform-deny"

    # A session enable outside the effective set has no effect; a disable narrows.
    narrowed = sel_state(
        enabled_servers=["srv-t"], disabled_tools=["ml-delete"], enabled_tools=["nonexistent"]
    )
    chosen = et.effective_tools(tools, servers, _inputs(selection=narrowed))
    assert [t.tool_id for t in chosen] == ["ml-search", "t-read"]

    # Task and child runs have no session selection: every assigned, entitled tool.
    chosen = et.effective_tools(tools, servers, _inputs(selection=None, chat=False))
    assert [t.tool_id for t in chosen] == ["ml-delete", "ml-search", "t-read", "u-read"]


def test_server_switch_state_BR6_5():
    servers, tools = _world()
    srv_tools = [t for t in tools if t.server_id == "medialake-api"]
    assert (
        et.server_switch_state("medialake-api", srv_tools, servers["medialake-api"], None) == "on"
    )
    off = sel_state(disabled_servers=["medialake-api"])
    assert (
        et.server_switch_state("medialake-api", srv_tools, servers["medialake-api"], off) == "off"
    )
    mixed = sel_state(disabled_tools=["ml-delete"])
    assert (
        et.server_switch_state("medialake-api", srv_tools, servers["medialake-api"], mixed)
        == "mixed"
    )


def sel_state(*, enabled_servers=(), disabled_servers=(), enabled_tools=(), disabled_tools=()):
    return m.SessionToolSelection(
        session_id="s-1",
        tenant_id="t-1",
        user_id="u-1",
        agent_id="a-1",
        configuration_version=1,
        enabled_server_ids=list(enabled_servers),
        disabled_server_ids=list(disabled_servers),
        enabled_tool_ids=list(enabled_tools),
        disabled_tool_ids=list(disabled_tools),
        policy_version=0,
    )


class SelectionRepo:
    def __init__(self):
        self.rows = {}

    def get_selection(self, session_id):
        return self.rows.get(session_id)

    def put_selection(self, selection, *, expected_version):
        current = self.rows.get(selection.session_id)
        if (current.configuration_version if current else 0) != expected_version:
            raise sel.SelectionRace()
        self.rows[selection.session_id] = selection


def _session():
    return m.FabricSession(
        session_id="s-1",
        tenant_id="t-1",
        user_id="u-1",
        agent_id="a-1",
        title="t",
        created_at=NOW,
        updated_at=NOW,
    )


def test_per_chat_selection_selection_conflict_BR6_6():
    svc = sel.ToolSelectionService(SelectionRepo(), clock=lambda: NOW)
    first = svc.get(_session())
    assert (first.configuration_version, first.enabled_server_ids) == (0, [])
    saved = svc.put(
        _session(),
        {"enabledServerIds": ["srv-t"], "disabledServerIds": []},
        if_match=0,
        policy_version=3,
    )
    assert (saved.configuration_version, saved.policy_version) == (1, 3)
    with pytest.raises(FabricError) as stale:
        svc.put(
            _session(),
            {"enabledServerIds": [], "disabledServerIds": ["srv-t"]},
            if_match=0,
            policy_version=3,
        )
    assert stale.value.code is FabricErrorCode.SELECTION_CONFLICT
    assert stale.value.details["current"]["configurationVersion"] == 1
    with pytest.raises(FabricError) as both:
        svc.put(
            _session(),
            {"enabledServerIds": ["srv-t"], "disabledServerIds": ["srv-t"]},
            if_match=1,
            policy_version=3,
        )
    assert both.value.http_status == 400
    with pytest.raises(FabricError):
        svc.put(
            _session(),
            {
                "enabledServerIds": [],
                "disabledServerIds": [],
                "enabledToolIds": ["x"],
                "disabledToolIds": ["x"],
            },
            if_match=1,
            policy_version=3,
        )


def test_next_run_effect_BR6_7():
    """A started run keeps the version it pinned; the next run pins the new one."""
    repo = SelectionRepo()
    svc = sel.ToolSelectionService(repo, clock=lambda: NOW)
    svc.put(
        _session(),
        {"enabledServerIds": ["srv-t"], "disabledServerIds": []},
        if_match=0,
        policy_version=0,
    )
    pinned_first = svc.pin(_session())
    svc.put(
        _session(),
        {"enabledServerIds": [], "disabledServerIds": ["srv-t"]},
        if_match=1,
        policy_version=0,
    )
    pinned_next = svc.pin(_session())
    assert (pinned_first.configuration_version, pinned_first.enabled_server_ids) == (1, ["srv-t"])
    assert (pinned_next.configuration_version, pinned_next.disabled_server_ids) == (2, ["srv-t"])
    # Another chat of the same user is untouched.
    other = _session().model_copy(update={"session_id": "s-2"})
    assert svc.pin(other).configuration_version == 0


def test_chat_options_servers_BR6_9():
    servers, tools = _world()
    servers["srv-susp"] = et.ServerFacts(
        server_id="srv-susp",
        owner_scope="tenant",
        owner_id="t-1",
        status="suspended",
        display_name="Paused",
    )
    tools.append(
        et.ToolFacts(tool_id="susp", server_id="srv-susp", gateway_tool_name="s-eeee6666___x")
    )
    inputs = _inputs(
        assigned_ids={"srv-t", "srv-sick", "srv-pend", "srv-susp"},
        selection=sel_state(enabled_servers=["srv-t"], disabled_tools=["ml-delete"]),
    )
    listed = {s["serverId"]: s for s in et.chat_servers(tools, servers, inputs)}
    # Approved and available or suspended, entitled and assigned; unapproved is not listed.
    assert set(listed) == {"medialake-api", "srv-t", "srv-u", "srv-sick", "srv-susp"}
    assert listed["srv-sick"]["availability"] == {"status": "unhealthy", "reason": None}
    assert listed["srv-susp"]["availability"] == {"status": "suspended", "reason": None}
    assert listed["srv-t"]["availability"]["status"] == "available"
    ml = listed["medialake-api"]
    assert ml["enabled"] is True  # mixed counts as on
    assert {t["toolId"]: t["enabled"] for t in ml["tools"]} == {
        "ml-delete": False,
        "ml-search": True,
    }
    assert [t["toolId"] for t in listed["srv-t"]["tools"]] == [
        "t-read"
    ]  # quarantined is not offered
    assert listed["srv-u"]["enabled"] is False  # a non-seeded server starts off
    # A tenant deny removes the tool from the options.
    denied = et.chat_servers(
        tools, servers, _inputs(tenant_denies=["srv-t"], assigned_ids={"srv-t"})
    )
    assert "srv-t" not in {s["serverId"] for s in denied}


# --------------------------------------------------------- externalClients


class Catalog:
    def entitled_tool_ids(self, tenant_id):
        return {"search_assets", "get_asset"}

    def available_agent_ids(self, tenant_id):
        return {"agent-1"}


def _ext_svc():
    return pol.PolicyService(Repo(), clock=lambda: NOW, models=Models(), external_catalog=Catalog())


def test_external_clients_save_BR3_7():
    saved = _ext_svc().save_policy(
        "t-1",
        {
            "external_clients": {
                "enabled": True,
                "allowed_tool_ids": ["search_assets"],
                "allowed_agent_ids": ["agent-1"],
                "permission_cap": ["assets:read"],
            }
        },
        if_match=0,
        permissions=ADMIN,
        updated_by="u",
    )
    assert saved.external_clients.enabled is True
    assert saved.external_clients.allowed_tool_ids == ["search_assets"]
    assert saved.external_clients.permission_cap == ["assets:read"]


@pytest.mark.parametrize(
    ("ext", "field"),
    [
        (
            {"enabled": True, "allowed_tool_ids": ["delete_everything"]},
            "externalClients.allowedToolIds",
        ),
        ({"enabled": True, "allowed_agent_ids": ["agent-9"]}, "externalClients.allowedAgentIds"),
        ({"enabled": True, "permission_cap": ["assets:fly"]}, "externalClients.permissionCap"),
        ({"enabled": "yes"}, "externalClients.enabled"),
    ],
)
def test_an_invalid_external_clients_save_is_refused_BR3_4(ext, field):
    with pytest.raises(pol.PolicyInvalid) as bad:
        _ext_svc().save_policy(
            "t-1", {"external_clients": ext}, if_match=0, permissions=ADMIN, updated_by="u"
        )
    assert bad.value.field == field


# ------------------------------------------------------------- (phase-3 open item)


def _facts(server_id, name, n):
    server = et.ServerFacts(
        server_id=server_id, owner_scope="tenant", owner_id="t-1", display_name=name
    )
    tools = [
        et.ToolFacts(
            tool_id=f"{server_id}-{i}", server_id=server_id, gateway_tool_name=f"{server_id}___t{i}"
        )
        for i in range(n)
    ]
    return server, tools


def test_more_than_128_tools_is_refused_naming_servers_NFR13_16():
    a, ta = _facts("srv-a", "Big A", 100)
    b, tb = _facts("srv-b", "Big B", 40)
    servers = {"srv-a": a, "srv-b": b}
    with pytest.raises(FabricError) as too_many:
        et.check_tool_limit(ta + tb, servers)
    assert too_many.value.code is FabricErrorCode.LIMIT_EXCEEDED
    assert too_many.value.details == {"count": 140, "max": 128, "servers": ["Big A", "Big B"]}
    et.check_tool_limit(ta + tb[:28], servers)  # 128 is allowed


def test_a_selection_save_over_the_bound_is_refused_and_not_stored_NFR13_16():
    repo = SelectionRepo()
    svc = sel.ToolSelectionService(repo, clock=lambda: NOW)

    def check(candidate):
        if "srv-big" in candidate.enabled_server_ids:
            raise FabricError(
                FabricErrorCode.LIMIT_EXCEEDED, "too many tools", details={"count": 200}
            )

    with pytest.raises(FabricError) as refused:
        svc.put(
            _session(),
            {"enabledServerIds": ["srv-big"], "disabledServerIds": []},
            if_match=0,
            policy_version=1,
            limit_check=check,
        )
    assert refused.value.code is FabricErrorCode.LIMIT_EXCEEDED
    assert svc.get(_session()).configuration_version == 0
