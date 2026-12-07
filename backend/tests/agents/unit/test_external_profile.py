"""External MCP clients: external runs and the interceptor's external profile.

Written test-first.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain import interceptor as ic
from domain.external_runs import (
    EXTERNAL_RUN_TOOLS,
    ExternalKey,
    ExternalRuns,
    external_expires_at,
)

TENANT, USER, CLIENT = "t-acme", "u-1", "ext-client"
KEY = ExternalKey(tenant_id=TENANT, user_id=USER, client_id=CLIENT)
T0 = "2026-11-03T00:00:00Z"


class Clock:
    def __init__(self, now: str = T0) -> None:
        self.now = now

    def now_iso(self) -> str:
        return self.now


class Ids:
    n = 0

    def new_id(self, prefix: str = "id") -> str:
        Ids.n += 1
        return f"{prefix}-{Ids.n}"


class Runs:
    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}
        self.current: dict[tuple, str] = {}

    def get(self, run_id: str) -> Any:
        return self.rows.get(run_id)

    def put(self, run: Any) -> None:
        self.rows[run.run_id] = run

    def children_of(self, run_id: str) -> list[Any]:
        return [r for r in self.rows.values() if r.parent_run_id == run_id]

    def current_external(self, key: ExternalKey) -> str | None:
        return self.current.get(key.as_tuple())

    def swap_current_external(self, key: ExternalKey, run_id: str, previous: str | None) -> bool:
        if self.current.get(key.as_tuple()) != previous:
            return False
        self.current[key.as_tuple()] = run_id
        return True

    def current_externals(self, tenant_id: str) -> list[str]:
        return [run_id for key, run_id in self.current.items() if key[0] == tenant_id]


def _service(clock: Clock, runs: Runs, *, tenant_teams=("team-a", "team-b"), lookup_fails=False):
    def keep(teams: list[str]) -> list[str]:
        if lookup_fails:
            raise RuntimeError("teams lookup failed")
        return [t for t in teams if t in tenant_teams]

    return ExternalRuns(
        runs=runs, clock=clock, ids=Ids(), keep_to_tenant_teams=keep, policy_snapshot_id="ps-1"
    )


def _child(runs: Runs, parent: Any, status: str = "running") -> Any:
    child = parent.model_copy(
        update={
            "run_id": f"child-of-{parent.run_id}",
            "parent_run_id": parent.run_id,
            "kind": "child",
            "status": status,
        }
    )
    runs.put(child)
    return child


# --------------------------------- one external run per tenant, user and client


def test_one_external_run_per_tenant_user_and_client_BR13_2():
    runs = Runs()
    svc = _service(Clock(), runs)
    first = svc.bind(KEY, token_teams=["team-a", "team-x"], permission_cap=None)
    again = svc.bind(KEY, token_teams=["team-a", "team-x"], permission_cap=None)
    assert first.run_id == again.run_id
    assert first.kind.value == "external" and first.root_run_id == first.run_id
    assert first.actor["id"] == USER
    assert first.external["client_id"] == CLIENT
    assert first.teams["team_ids"] == ["team-a"]
    other = svc.bind(
        ExternalKey(TENANT, USER, "another-client"), token_teams=[], permission_cap=None
    )
    assert other.run_id != first.run_id


def test_the_external_cap_is_the_tenant_permission_cap_BR7_5():
    run = _service(Clock(), Runs()).bind(KEY, token_teams=[], permission_cap=["assets:read"])
    assert run.cap == {"permissions": ["assets:read"], "source": "external-cap"}


# ------------------------------------------ expiry is the earlier of idle and lifetime


def test_expiry_is_the_earlier_of_idle_and_lifetime_BR13_3():
    assert (
        external_expires_at(T0, "2026-11-03T01:00:00Z", child_open=False) == "2026-11-03T09:00:00Z"
    )
    assert (
        external_expires_at(T0, "2026-11-09T23:00:00Z", child_open=False) == "2026-11-10T00:00:00Z"
    )
    # The idle timer stops while a child is open.
    assert (
        external_expires_at(T0, "2026-11-03T01:00:00Z", child_open=True) == "2026-11-10T00:00:00Z"
    )


def test_an_idle_external_run_completes_and_the_next_call_opens_another_BR13_3():
    clock, runs = Clock(), Runs()
    svc = _service(clock, runs)
    first = svc.bind(KEY, token_teams=[], permission_cap=None)
    clock.now = "2026-11-03T08:00:01Z"
    second = svc.bind(KEY, token_teams=[], permission_cap=None)
    assert second.run_id != first.run_id
    ended = runs.get(first.run_id)
    assert ended.status.value == "completed" and ended.terminal_reason == "idle-timeout"


def test_an_open_child_keeps_the_run_awake_until_the_lifetime_cap_BR13_3():
    clock, runs = Clock(), Runs()
    svc = _service(clock, runs)
    first = svc.bind(KEY, token_teams=[], permission_cap=None)
    child = _child(runs, first)
    clock.now = "2026-11-04T00:00:00Z"
    assert svc.bind(KEY, token_teams=[], permission_cap=None).run_id == first.run_id
    clock.now = "2026-11-10T00:00:01Z"
    nxt = svc.bind(KEY, token_teams=[], permission_cap=None)
    assert nxt.run_id != first.run_id
    assert runs.get(first.run_id).terminal_reason == "lifetime-cap"
    assert runs.get(child.run_id).status.value == "cancelled"
    assert runs.get(child.run_id).terminal_reason == "lifetime-cap"


# ---------------------------------------- children stay reachable across external runs


def test_children_stay_reachable_across_external_runs_BR13_4():
    clock, runs = Clock(), Runs()
    svc = _service(clock, runs)
    first = svc.bind(KEY, token_teams=[], permission_cap=None)
    child = _child(runs, first, status="completed")
    clock.now = "2026-11-03T09:00:00Z"
    svc.bind(KEY, token_teams=[], permission_cap=None)
    assert svc.child_reachable(KEY, child.run_id) is True
    assert svc.child_reachable(ExternalKey(TENANT, "u-2", CLIENT), child.run_id) is False
    assert svc.child_reachable(ExternalKey(TENANT, USER, "another"), child.run_id) is False


# ------------------------------------------- teams refresh only when the claim changes


def test_teams_refresh_only_when_the_claim_changes_BR13_6():
    runs = Runs()
    svc = _service(Clock(), runs)
    run = svc.bind(KEY, token_teams=["team-a"], permission_cap=None)
    assert svc.bind(KEY, token_teams=["team-a"], permission_cap=None).teams["team_ids"] == [
        "team-a"
    ]
    changed = svc.bind(KEY, token_teams=["team-b", "team-z"], permission_cap=None)
    assert changed.run_id == run.run_id and changed.teams["team_ids"] == ["team-b"]


def test_a_failed_team_refresh_refuses_the_call_BR13_6():
    runs = Runs()
    _service(Clock(), runs).bind(KEY, token_teams=["team-a"], permission_cap=None)
    with pytest.raises(RuntimeError):
        _service(Clock(), runs, lookup_fails=True).bind(
            KEY, token_teams=["team-b"], permission_cap=None
        )


# --------------------------------------------------------- the interceptor profile


EXT = ic.Caller(sub=USER, tenant_id=TENANT, client_id=CLIENT, machine=False)


def _ext_run(**kw) -> ic.RunFacts:
    base = {
        "run_id": "run-ext",
        "tenant_id": TENANT,
        "kind": "external",
        "status": "running",
        "actor_id": USER,
        "allowed_tools": ["medialake-api___search_assets", "medialake-api___start_agent_run"],
        "client_id": CLIENT,
    }
    base.update(kw)
    return ic.RunFacts(**base)


def test_an_external_run_binds_only_its_own_user_and_client_BR13_6():
    run = _ext_run()
    assert ic.bind(EXT, run) is None
    assert (
        ic.bind(ic.Caller(sub="u-2", tenant_id=TENANT, client_id=CLIENT, machine=False), run).code
        == "ACTOR_MISMATCH"
    )
    assert (
        ic.bind(ic.Caller(sub=USER, tenant_id=TENANT, client_id="web", machine=False), run).code
        == "ACTOR_MISMATCH"
    )


def test_an_external_tool_call_gets_a_minted_idempotency_key_C13():
    req = ic.Request(
        method="tools/call",
        rpc_id=1,
        params={"name": "medialake-api___search_assets"},
        protocol_version="2025-06-18",
        run_id="run-ext",
        action_id=None,
        idempotency_key=None,
        ambiguous=False,
    )
    live = {"medialake-api___search_assets": ic.ToolLive()}
    out = ic.decide(req, EXT, _ext_run(), live, new_uuid=lambda: "u-uuid")
    assert out.allow and out.minted_key == "run-ext:u-uuid"
    assert out.headers[ic.IDEMPOTENCY_KEY] == "run-ext:u-uuid"


def test_allowed_tool_ids_filter_the_external_listing_BR13_5():
    names = [
        "medialake-api___search_assets",
        "medialake-api___delete_asset",
        "medialake-api___start_agent_run",
        "medialake-api___get_agent_run",
        "medialake-api___respond_to_agent_run",
        "s-acme___lookup",
    ]
    kept = ic.external_listing(names, allowed_tool_ids=["medialake-api___search_assets"])
    assert kept == [
        "medialake-api___search_assets",
        "medialake-api___start_agent_run",
        "medialake-api___get_agent_run",
        "medialake-api___respond_to_agent_run",
    ]
    assert set(EXTERNAL_RUN_TOOLS) == {"start_agent_run", "get_agent_run", "respond_to_agent_run"}


def test_an_external_run_is_never_paused_BR10_9():
    from domain.external_runs import pauses_run

    assert pauses_run("external") is False
    assert pauses_run("chat") is True


def test_a_browser_token_is_refused_on_the_external_gateway_NFR2_2():
    web = ic.Caller(sub=USER, tenant_id=TENANT, client_id="web", machine=False)
    assert (
        ic.external_caller_refusal(web, external_client_id=CLIENT, enabled=True).code
        == "ACTOR_MISMATCH"
    )
    assert (
        ic.external_caller_refusal(EXT, external_client_id=CLIENT, enabled=False).code
        == "POLICY_DENIED"
    )
    assert ic.external_caller_refusal(EXT, external_client_id=CLIENT, enabled=True) is None


# ---------------------------------------------------------------------


def _key(n: int) -> ExternalKey:
    return ExternalKey(tenant_id=TENANT, user_id=f"u-{n}", client_id=CLIENT)


def test_at_most_20_open_external_runs_per_tenant_NFR3_8():
    from domain.errors import FabricError
    from domain.external_runs import MAX_OPEN_EXTERNAL_RUNS

    assert MAX_OPEN_EXTERNAL_RUNS == 20
    clock, runs = Clock(), Runs()
    svc = _service(clock, runs)
    opened = [svc.bind(_key(n), token_teams=[], permission_cap=None) for n in range(20)]
    written = len(runs.rows)
    try:
        svc.bind(_key(99), token_teams=[], permission_cap=None)
    except FabricError as exc:
        assert exc.code.value == "LIMIT_EXCEEDED"
        assert "20" in str(exc)
    else:
        raise AssertionError("the 21st external run opened")
    assert len(runs.rows) == written  # no run row written
    # The 20 open runs keep working.
    assert svc.bind(_key(3), token_teams=[], permission_cap=None).run_id == opened[3].run_id


def test_a_run_that_ends_frees_a_slot_NFR3_8():
    clock, runs = Clock(), Runs()
    svc = _service(clock, runs)
    first = svc.bind(_key(0), token_teams=[], permission_cap=None)
    clock.now = "2026-11-03T07:59:00Z"
    for n in range(1, 20):
        svc.bind(_key(n), token_teams=[], permission_cap=None)
    clock.now = "2026-11-03T08:00:01Z"  # the first run is idle past its 8 hours
    fresh = svc.bind(_key(99), token_teams=[], permission_cap=None)
    assert fresh.run_id != first.run_id
    assert runs.get(first.run_id).status.value == "completed"


def test_mcp_client_families_are_external_clients_C13():
    """The OAuth front's per-family Cognito clients
    (Claude Desktop, Claude Code, Quick) sign in to the external gateway too."""
    ids = ic.external_client_ids(CLIENT, '{"claude": "fam-claude", "quick": "fam-quick"}')
    assert ids == frozenset({CLIENT, "fam-claude", "fam-quick"})
    claude = ic.Caller(sub=USER, tenant_id=TENANT, client_id="fam-claude", machine=False)
    assert ic.external_caller_refusal(claude, external_client_id=ids, enabled=True) is None
    web = ic.Caller(sub=USER, tenant_id=TENANT, client_id="web", machine=False)
    assert (
        ic.external_caller_refusal(web, external_client_id=ids, enabled=True).code
        == "ACTOR_MISMATCH"
    )
    # Bad or empty config admits only the external public client.
    assert ic.external_client_ids(CLIENT, "not json") == frozenset({CLIENT})
    assert ic.external_client_ids("", "") == frozenset()
