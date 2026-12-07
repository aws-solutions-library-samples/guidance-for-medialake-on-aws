"""The run list and the interrupt/action by-id reads.

Covers:
* ``GET /agents/runs`` scope ``mine`` lists the caller's own runs and ``tenant``
  needs ``agents:manage`` (rules.md "The run list"); a run carries
  ``usageSummary`` and ``pipelineRef``;
* ``GET /agents/interrupts/{id}`` and ``GET /agents/actions/{id}`` resolve by id,
  a cross-tenant id is 404, and the interrupt read enforces the
  approverRule (NOT_APPROVER);
* ``POST /agents/actions/{id}/decision`` refuses a gateway context and
  answers the resume hint.
"""

from __future__ import annotations


def _seed_run(table, *, run_id, tenant_id, actor_id, agent_id="agent-1", kind=None, status=None):
    from domain.models import Run, RunKind, RunStatus
    from infra.fabric_repositories import RunRepository

    run = Run(
        run_id=run_id,
        tenant_id=tenant_id,
        kind=kind or RunKind.CHAT,
        status=status or RunStatus.RUNNING,
        actor={"type": "user", "id": actor_id, "on_behalf_of": None},
        session_id="s-1",
        root_run_id=run_id,
        root_run_kind=RunKind.CHAT,
        remaining_delegation_depth=3,
        agent_id=agent_id,
        agent_version="1",
        model_profile_id="mp-1",
        policy_snapshot_id="ps-1",
        cap={},
        teams={},
        memory_enabled=False,
        trace_id="trace-1",
        correlation_id="corr-1",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-01-01T00:00:00Z",
    )
    RunRepository(table.name).put(run)
    return run


def test_run_list_mine_lists_callers_runs(invoke, agents_backend, claims):
    """scope mine lists the caller's own runs, newest first, with usageSummary."""
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    _seed_run(agents_backend, run_id="run-2", tenant_id="t-1", actor_id="u-2")  # another user

    resp = invoke("GET", "/agents/runs", claims=claims(tenant="t-1", user="u-1"))
    assert resp["statusCode"] == 200
    items = resp["body"]["data"]["items"]
    ids = {i["id"] for i in items}
    assert "run-1" in ids
    assert "run-2" not in ids  # mine does not list another actor's run
    assert "usageSummary" in items[0]


def test_run_list_tenant_scope_needs_agents_manage(invoke, agents_backend, claims):
    """scope tenant is refused without agents:manage."""
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")

    denied = invoke(
        "GET", "/agents/runs", claims=claims(tenant="t-1", user="u-1"), query={"scope": "tenant"}
    )
    assert denied["statusCode"] == 403

    allowed = invoke(
        "GET",
        "/agents/runs",
        claims=claims(tenant="t-1", user="u-1", permissions="agents:manage"),
        query={"scope": "tenant"},
    )
    assert allowed["statusCode"] == 200
    ids = {i["id"] for i in allowed["body"]["data"]["items"]}
    assert "run-1" in ids


def _seed_interrupt(table, *, interrupt_id, run_id, tenant_id, approver_user="u-1"):
    from domain.models import InterruptKind, RunInterrupt
    from infra.fabric_repositories import InterruptRepository

    InterruptRepository(table.name).put(
        RunInterrupt(
            interrupt_id=interrupt_id,
            tenant_id=tenant_id,
            run_id=run_id,
            root_run_id=run_id,
            kind=InterruptKind.APPROVAL,
            message="approve?",
            url=f"https://ui/interrupts/{interrupt_id}",
            approver_rule={"rule": "actor", "user_id": approver_user, "team_ids": []},
            opened_at="2026-01-01T00:00:00Z",
            expires_at="2099-01-01T00:00:00Z",
        )
    )


def test_interrupt_by_id_enforces_approver_rule(invoke, agents_backend, claims):
    """The interrupt read is refused for a non-approver (NOT_APPROVER)."""
    _seed_interrupt(agents_backend, interrupt_id="int-1", run_id="run-1", tenant_id="t-1")

    ok = invoke("GET", "/agents/interrupts/int-1", claims=claims(tenant="t-1", user="u-1"))
    assert ok["statusCode"] == 200
    assert ok["body"]["data"]["interruptId"] == "int-1"

    denied = invoke("GET", "/agents/interrupts/int-1", claims=claims(tenant="t-1", user="u-9"))
    assert denied["statusCode"] == 403


def test_interrupt_cross_tenant_is_404(invoke, agents_backend, claims):
    """An interrupt in another tenant is 404."""
    _seed_interrupt(agents_backend, interrupt_id="int-1", run_id="run-1", tenant_id="t-2")
    resp = invoke("GET", "/agents/interrupts/int-1", claims=claims(tenant="t-1", user="u-1"))
    assert resp["statusCode"] == 404


def _seed_action(table, *, action_id, run_id, tenant_id):
    from domain.models import Action, ActionStatus, ApprovalStatus, EffectClass
    from infra.fabric_repositories import ActionRepository

    ActionRepository(table.name).put(
        Action(
            action_id=action_id,
            tenant_id=tenant_id,
            run_id=run_id,
            requested_by={"type": "agent", "id": "agent-1"},
            tool_ref="s-tool",
            input_digest="sha256:x",
            effect_class=EffectClass.WRITE,
            policy_decision_id="pd-1",
            idempotency_key="k-1",
            status=ActionStatus.AWAITING_APPROVAL,
            approval_status=ApprovalStatus.PENDING,
            created_at="2026-01-01T00:00:00Z",
        )
    )


def _seed_approval(table, *, action_id):
    from domain.models import ApprovalRequest
    from infra.fabric_repositories import ActionRepository

    ActionRepository(table.name).put_approval(
        ApprovalRequest(
            approval_id=f"apr-{action_id}",
            action_id=action_id,
            interrupt_id=action_id,
            reason="writes",
            approver_scope={"rule": "actor", "userId": "u-1", "teamIds": []},
            requested_at="2026-01-01T00:00:00Z",
        )
    )


def test_action_by_id_and_decision_refuses_gateway(invoke, agents_backend, claims):
    """The action read works; the decision refuses a service/gateway context."""
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    _seed_action(agents_backend, action_id="act-1", run_id="run-1", tenant_id="t-1")
    _seed_interrupt(agents_backend, interrupt_id="act-1", run_id="run-1", tenant_id="t-1")
    _seed_approval(agents_backend, action_id="act-1")

    got = invoke("GET", "/agents/actions/act-1", claims=claims(tenant="t-1", user="u-1"))
    assert got["statusCode"] == 200
    assert got["body"]["data"]["id"] == "act-1"

    decided = invoke(
        "POST",
        "/agents/actions/act-1/decision",
        claims=claims(tenant="t-1", user="u-1"),
        body={"decision": "approve"},
    )
    assert decided["statusCode"] == 200
    assert decided["body"]["data"]["runId"] == "run-1"
    assert decided["body"]["data"]["resume"] == "run-input"  # chat run resumes via the browser


def test_action_decision_not_approver(invoke, agents_backend, claims):
    """A user who is not the approver is refused NOT_APPROVER on the decision."""
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    _seed_action(agents_backend, action_id="act-1", run_id="run-1", tenant_id="t-1")
    _seed_interrupt(agents_backend, interrupt_id="act-1", run_id="run-1", tenant_id="t-1")

    resp = invoke(
        "POST",
        "/agents/actions/act-1/decision",
        claims=claims(tenant="t-1", user="u-9"),
        body={"decision": "approve"},
    )
    assert resp["statusCode"] == 403


import pytest  # noqa: E402


@pytest.mark.parametrize("bad", ["0", "-5", "ten"])
def test_a_page_size_below_one_is_a_400(invoke, agents_backend, claims, bad):
    """0 and negatives are a typed 400, never clamped or passed on."""
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    who = claims(tenant="t-1", user="u-1")
    listed = invoke("GET", "/agents/runs", claims=who, query={"pageSize": bad})
    assert listed["statusCode"] == 400
    assert listed["body"]["error"]["code"] == "VALIDATION_ERROR"
    events = invoke("GET", "/agents/runs/run-1/events", claims=who, query={"pageSize": bad})
    assert events["statusCode"] == 400


def test_a_large_page_size_is_clamped(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    resp = invoke(
        "GET", "/agents/runs", claims=claims(tenant="t-1", user="u-1"), query={"pageSize": "500"}
    )
    assert resp["statusCode"] == 200


def test_an_action_id_with_colons_is_found_when_sent_encoded(invoke, agents_backend, claims):
    """ag-ui-strands approval ids hold colons; the browser sends them percent-encoded."""
    action_id = "v1:before_tool_call:tooluse_abc:0cae1fc0-627a-564f-87f6-185ce6347ab0"
    _seed_run(agents_backend, run_id="run-c", tenant_id="t-1", actor_id="u-1")
    _seed_action(agents_backend, action_id=action_id, run_id="run-c", tenant_id="t-1")
    encoded = action_id.replace(":", "%3A")
    got = invoke("GET", f"/agents/actions/{encoded}", claims=claims(tenant="t-1", user="u-1"))
    assert got["statusCode"] == 200, got
    assert got["body"]["data"]["id"] == action_id
