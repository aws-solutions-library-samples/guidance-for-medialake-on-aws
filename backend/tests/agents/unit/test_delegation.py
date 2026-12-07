"""Delegation (tests first).

Deny by default, narrowed tools, depth,
invocations and deadline (840 s cap), copied identity, budgets recorded but not
enforced, and only the parent reads the result. A child's interrupt is
relayed through the parent's own pause, and one decision resolves the chain.
A run that ends holding an open interrupt cancels the runs
paused on a relayed copy above it.

"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import delegation as dl  # noqa: E402
from domain import models as m  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


class Clock:
    def __init__(self):
        self.now = NOW

    def now_iso(self):
        return _iso(self.now)


class Ids:
    def __init__(self):
        self.n = 0

    def new_id(self, prefix="id"):
        self.n += 1
        return f"{prefix}-{self.n}"


class Runs:
    def __init__(self):
        self.rows: dict[str, m.Run] = {}

    def get(self, run_id, tenant_id=None):
        run = self.rows.get(run_id)
        if run is not None and tenant_id is not None and run.tenant_id != tenant_id:
            return None
        return run

    def put(self, run):
        self.rows[run.run_id] = run

    def children_of(self, run_id):
        return [r for r in self.rows.values() if r.parent_run_id == run_id]


class Grants:
    def __init__(self):
        self.rows: dict[str, m.DelegationGrant] = {}

    def get(self, tenant_id, delegation_id):
        g = self.rows.get(delegation_id)
        return g if g is not None and g.tenant_id == tenant_id else None

    def put(self, grant):
        self.rows[grant.delegation_id] = grant

    def for_child(self, tenant_id, child_run_id):
        return next((g for g in self.rows.values() if g.child_run_id == child_run_id), None)


class Interrupts:
    def __init__(self):
        self.rows: dict[str, m.RunInterrupt] = {}

    def get_by_id(self, tenant_id, interrupt_id):
        return self.rows.get(interrupt_id)

    def put(self, i):
        self.rows[i.interrupt_id] = i


def _version(agent_id, *, tools, inv=10, dur=300, depth=2):
    return m.AgentVersion(
        agent_id=agent_id,
        version="1",
        digest="d",
        instructions="x",
        supported_models={"rule": "all-active-chat-profiles"},
        default_model_profile_id="mp-1",
        direct_tool_ids=tools,
        limits=m.AgentLimits(
            max_invocations=inv, max_duration_seconds=dur, max_delegation_depth=depth
        ),
        published_by="u",
        published_at="2026-01-01T00:00:00Z",
    )


class Agents:
    """The capability resolution and version lookup DelegationService needs."""

    def __init__(self):
        self.by_cap = {
            "summarise": ("agent-child", _version("agent-child", tools=["t-a", "t-b", "t-c"]))
        }
        self.parent = _version("agent-parent", tools=["t-a", "t-b", "t-x"], depth=2)

    def resolve(self, capability):
        if capability not in self.by_cap:
            raise FabricError(FabricErrorCode.DELEGATION_DENIED, "no agent offers it")
        return self.by_cap[capability]

    def version(self, agent_id, version):
        return self.parent if agent_id == "agent-parent" else self.by_cap["summarise"][1]


class Router:
    def __init__(self, healthy=True):
        self.healthy = healthy
        self.asked = []

    def pick(self, agent_id, version, *, run_kind, tenant_id):
        self.asked.append((agent_id, run_kind))
        if not self.healthy:
            raise FabricError(FabricErrorCode.NO_HEALTHY_DEPLOYMENT, "none")
        return m.AgentDeployment(
            deployment_id="dep-iam",
            agent_id=agent_id,
            version=version,
            runtime_profile_id="rp-task",
            framework="strands",
            inbound=m.DeploymentInbound.IAM,
            protocol=m.DeploymentProtocol.HTTP,
            qualifier="live",
            endpoint_ref="arn:rt/task",
            region="us-east-1",
            origin="published",
        )


def _parent(runs, **kw):
    base = {
        "run_id": "run-p",
        "tenant_id": "t-1",
        "kind": m.RunKind.CHAT,
        "status": m.RunStatus.RUNNING,
        "actor": {"type": "user", "id": "u-1", "on_behalf_of": None},
        "session_id": "s-1",
        "root_run_id": "run-p",
        "root_run_kind": m.RunKind.CHAT,
        "depth": 0,
        "remaining_delegation_depth": 2,
        "agent_id": "agent-parent",
        "agent_version": "1",
        "policy_snapshot_id": "ps-1",
        "cap": {"permissions": None, "source": "none"},
        "teams": {"team_ids": ["team-a"], "source": "token-claim", "taken_at": "t"},
        "memory_enabled": True,
        "trace_id": "trace-p",
        "correlation_id": "corr-p",
        "expires_at": _iso(NOW + timedelta(seconds=600)),
        "started_at": _iso(NOW),
    }

    base.update(kw)
    run = m.Run(**base)
    runs.put(run)
    return run


def _svc(router=None):
    runs, grants, interrupts = Runs(), Grants(), Interrupts()
    svc = dl.DelegationService(
        runs=runs,
        grants=grants,
        interrupts=interrupts,
        agents=Agents(),
        router=router or Router(),
        clock=Clock(),
        ids=Ids(),
    )
    return svc, runs, grants, interrupts


INVOKE = {"agents:invoke"}


def _ask(svc, **body):
    req = {
        "capability": "summarise",
        "task": "Summarise the clip",
        "inputs": {"assetId": "a-1"},
        **body,
    }
    return svc.request(
        tenant_id="t-1", parent_run_id="run-p", actor_id="u-1", permissions=INVOKE, body=req
    )


# ------------------------------------------------------------------ deny by default


def test_deny_without_a_bound_open_parent_or_agents_invoke_BR12_1():
    svc, runs, *_ = _svc()
    with pytest.raises(FabricError) as exc:
        _ask(svc)  # no parent run
    assert exc.value.code is FabricErrorCode.DELEGATION_DENIED
    _parent(runs)
    for kwargs in ({"actor_id": "u-2"}, {"permissions": set()}, {"tenant_id": "t-2"}):
        args = {
            "tenant_id": "t-1",
            "parent_run_id": "run-p",
            "actor_id": "u-1",
            "permissions": INVOKE,
            **kwargs,
        }
        with pytest.raises(FabricError) as exc:
            svc.request(body={"capability": "summarise", "task": "x", "inputs": {}}, **args)
        assert exc.value.code is FabricErrorCode.DELEGATION_DENIED, kwargs
    runs.rows["run-p"] = runs.rows["run-p"].model_copy(update={"status": m.RunStatus.COMPLETED})
    with pytest.raises(FabricError) as exc:
        _ask(svc)
    assert exc.value.code is FabricErrorCode.DELEGATION_DENIED


def test_unknown_capability_is_denied_BR12_2():
    svc, runs, *_ = _svc()
    _parent(runs)
    with pytest.raises(FabricError) as exc:
        _ask(svc, capability="nothing")
    assert exc.value.code is FabricErrorCode.DELEGATION_DENIED


def test_task_is_required():
    svc, runs, *_ = _svc()
    _parent(runs)
    with pytest.raises(FabricError):
        _ask(svc, task="  ")


# ------------------------------------------------------------------ the grant


def test_tools_are_narrowed_never_inherited_BR12_3():
    svc, runs, grants, _ = _svc()
    _parent(runs)
    grant, _child = _ask(svc)
    assert grant.allowed_tool_ids == ["t-a", "t-b"]  # parent ∩ child
    grant, _child = _ask(svc, requestedToolIds=["t-b", "t-x", "t-c"])
    assert grant.allowed_tool_ids == ["t-b"]  # ∩ requested


def test_depth_is_limited_BR12_4():
    svc, runs, *_ = _svc()
    _parent(runs, remaining_delegation_depth=0)
    with pytest.raises(FabricError) as exc:
        _ask(svc)
    assert exc.value.code is FabricErrorCode.LIMIT_EXCEEDED
    runs.rows["run-p"] = runs.rows["run-p"].model_copy(
        update={"remaining_delegation_depth": 3, "depth": 1}
    )
    _grant, child = _ask(svc)
    # min(parent remaining - 1, child version maxDelegationDepth) = min(2, 2)
    assert (child.depth, child.remaining_delegation_depth) == (2, 2)


def test_invocations_and_deadline_are_bounded_BR12_5_BR12_6():
    svc, runs, *_ = _svc()
    _parent(runs)
    grant, child = _ask(svc)
    # Child version: 10 invocations, 300 s; parent expires at +600 s.
    assert grant.max_invocations == 10 and child.max_invocations == 10
    assert grant.deadline == _iso(NOW + timedelta(seconds=300)) == child.deadline
    grant, _ = _ask(svc, deadlineSeconds=60)
    assert grant.deadline == _iso(NOW + timedelta(seconds=60))
    # The parent's deadline wins when earlier; the worker cap is 840 s.
    runs.rows["run-p"] = runs.rows["run-p"].model_copy(
        update={"deadline": _iso(NOW + timedelta(seconds=30))}
    )
    grant, _ = _ask(svc, deadlineSeconds=5000)
    assert grant.deadline == _iso(NOW + timedelta(seconds=30))
    runs.rows["run-p"] = runs.rows["run-p"].model_copy(
        update={"deadline": None, "expires_at": _iso(NOW + timedelta(days=1))}
    )
    svc._agents.by_cap["summarise"] = (
        "agent-child",
        _version("agent-child", tools=["t-a"], dur=5000),
    )
    grant, _ = _ask(svc)
    assert grant.deadline == _iso(NOW + timedelta(seconds=dl.MAX_DELEGATION_SECONDS))


def test_a_child_parent_narrows_its_childs_invocations_BR12_5():
    svc, runs, grants, _ = _svc()
    _parent(runs)
    grant, child = _ask(svc)
    grants.put(grant.model_copy(update={"max_invocations": 4}))
    runs.put(child.model_copy(update={"status": m.RunStatus.RUNNING}))
    nested, _ = svc.request(
        tenant_id="t-1",
        parent_run_id=child.run_id,
        actor_id="u-1",
        permissions=INVOKE,
        body={"capability": "summarise", "task": "deeper", "inputs": {}},
    )
    assert nested.max_invocations == 4


def test_child_copies_identity_and_runs_on_iam_BR12_7():
    router = Router()
    svc, runs, grants, _ = _svc(router)
    parent = _parent(runs)
    grant, child = _ask(svc)
    assert (
        child.kind,
        child.status,
        child.parent_run_id,
        child.root_run_id,
        child.root_run_kind,
    ) == (m.RunKind.CHILD, m.RunStatus.STARTING, "run-p", "run-p", m.RunKind.CHAT)
    assert (child.tenant_id, child.actor, child.teams, child.cap) == (
        parent.tenant_id,
        parent.actor,
        parent.teams,
        {"permissions": None, "source": "parent"},
    )
    assert (child.trace_id, child.delegation_id, child.agent_id, child.deployment_id) == (
        "trace-p",
        grant.delegation_id,
        "agent-child",
        "dep-iam",
    )
    assert router.asked == [("agent-child", m.RunKind.CHILD)]
    assert child.task == {
        "instructions": "Summarise the clip",
        "content": '{"assetId": "a-1"}',
        "toolsAllowed": ["t-a", "t-b"],
    }
    assert child.runtime_expected_by is not None
    assert grants.get("t-1", grant.delegation_id) == grant
    assert runs.get(child.run_id) == child


def test_no_healthy_deployment_creates_nothing_BR15_4():
    svc, runs, grants, _ = _svc(Router(healthy=False))
    _parent(runs)
    with pytest.raises(FabricError) as exc:
        _ask(svc)
    assert exc.value.code is FabricErrorCode.NO_HEALTHY_DEPLOYMENT
    assert grants.rows == {} and list(runs.rows) == ["run-p"]


def test_budgets_are_recorded_not_enforced_BR12_8():
    svc, runs, *_ = _svc()
    _parent(runs)
    grant, _ = _ask(svc, maxTokens=1000, maxCost="0.50")
    assert (grant.max_tokens, str(grant.max_cost)) == (1000, "0.50")
    ended = svc.record_child_end(
        grant.child_run_id,
        tenant_id="t-1",
        status=m.RunStatus.COMPLETED,
        parts=[{"type": "text", "payload": {"text": "done"}}],
        usage={"input_tokens": 9000, "output_tokens": 10, "cost": None},
    )
    assert ended.status is m.RunStatus.COMPLETED and ended.usage["input_tokens"] == 9000


# ------------------------------------------------------------------ the result


def test_only_the_parent_reads_the_result_BR12_9():
    svc, runs, _, interrupts = _svc()
    _parent(runs)
    _parent(runs, run_id="run-other", root_run_id="run-other")
    grant, child = _ask(svc)
    with pytest.raises(FabricError) as exc:
        svc.result(tenant_id="t-1", bound_run_id="run-other", delegation_id=grant.delegation_id)
    assert exc.value.http_status == 403
    with pytest.raises(FabricError) as exc:
        svc.result(tenant_id="t-2", bound_run_id="run-p", delegation_id=grant.delegation_id)
    assert exc.value.http_status == 404

    view = svc.result(tenant_id="t-1", bound_run_id="run-p", delegation_id=grant.delegation_id)
    assert view == {
        "delegationId": grant.delegation_id,
        "childRunId": child.run_id,
        "status": "started",
        "interrupt": None,
    }

    interrupts.put(
        m.RunInterrupt(
            interrupt_id="int-c",
            tenant_id="t-1",
            run_id=child.run_id,
            root_run_id="run-p",
            kind=m.InterruptKind.APPROVAL,
            action_id="int-c",
            message="Delete?",
            url="https://ui/interrupts/int-c",
            approver_rule={"type": "actor"},
            opened_at=_iso(NOW),
            expires_at=_iso(NOW + timedelta(hours=1)),
        )
    )
    runs.put(
        child.model_copy(
            update={"status": m.RunStatus.AWAITING_APPROVAL, "open_interrupt_id": "int-c"}
        )
    )
    view = svc.result(tenant_id="t-1", bound_run_id="run-p", delegation_id=grant.delegation_id)
    assert view["status"] == "awaiting-approval"
    assert view["interrupt"] == {
        "interruptId": "int-c",
        "kind": "approval",
        "message": "Delete?",
        "responseSchema": None,
        "url": "https://ui/interrupts/int-c",
        "expiresAt": _iso(NOW + timedelta(hours=1)),
        "actionId": "int-c",
    }

    svc.record_child_end(
        child.run_id,
        tenant_id="t-1",
        status=m.RunStatus.COMPLETED,
        parts=[{"type": "text", "payload": {"text": "ok"}}],
        usage={"input_tokens": 5, "output_tokens": 2, "cost": None},
    )
    runs.put(
        runs.get(child.run_id).model_copy(
            update={"status": m.RunStatus.COMPLETED, "open_interrupt_id": None}
        )
    )
    view = svc.result(tenant_id="t-1", bound_run_id="run-p", delegation_id=grant.delegation_id)
    assert view["status"] == "completed"
    assert view["parts"] == [{"type": "text", "payload": {"text": "ok"}}]
    assert view["usage"] == {"inputTokens": 5, "outputTokens": 2}


# ------------------------------------------------------------------ relay and upward cancel


def _interrupt(iid, run_id, *, relayed_from=None, status=m.InterruptStatus.OPEN):
    return m.RunInterrupt(
        interrupt_id=iid,
        tenant_id="t-1",
        run_id=run_id,
        root_run_id="run-p",
        kind=m.InterruptKind.APPROVAL,
        action_id=None if relayed_from else iid,
        message="m",
        url="u",
        approver_rule={"type": "actor"},
        relayed_from=relayed_from,
        opened_at=_iso(NOW),
        expires_at=_iso(NOW + timedelta(hours=1)),
        status=status,
    )


def _relayed_pair(svc, runs, interrupts):
    _parent(runs)
    _grant, child = _ask(svc)
    runs.put(
        child.model_copy(
            update={"status": m.RunStatus.AWAITING_APPROVAL, "open_interrupt_id": "int-c"}
        )
    )
    interrupts.put(_interrupt("int-c", child.run_id))
    interrupts.put(
        _interrupt("int-p", "run-p", relayed_from={"runId": child.run_id, "interruptId": "int-c"})
    )
    runs.put(
        runs.get("run-p").model_copy(
            update={"status": m.RunStatus.AWAITING_APPROVAL, "open_interrupt_id": "int-p"}
        )
    )
    return child


def test_either_id_resolves_the_whole_chain_BR10_6():
    svc, runs, _, interrupts = _svc()
    child = _relayed_pair(svc, runs, interrupts)
    for named in ("int-p", "int-c"):
        bottom, chain = svc.relay_chain(tenant_id="t-1", interrupt_id=named)
        assert bottom.interrupt_id == "int-c"
        assert [i.interrupt_id for i in chain] == ["int-c", "int-p"]
    svc.resolve_chain(tenant_id="t-1", interrupt_id="int-p", outcome="approved", answered_by="u-1")
    assert {i.interrupt_id: (i.status, i.outcome) for i in interrupts.rows.values()} == {
        "int-c": (m.InterruptStatus.ANSWERED, "approved"),
        "int-p": (m.InterruptStatus.ANSWERED, "approved"),
    }
    # Resume goes bottom up: the child first, then the parent.
    assert [r.run_id for r in svc.runs_to_resume(tenant_id="t-1", interrupt_id="int-p")] == [
        child.run_id,
        "run-p",
    ]


def test_a_child_that_ends_paused_cancels_the_parent_above_BR7_9():
    svc, runs, _, interrupts = _svc()
    child = _relayed_pair(svc, runs, interrupts)
    cancelled = svc.cancel_upward(tenant_id="t-1", run_id=child.run_id)
    parent = runs.get("run-p")
    assert [r.run_id for r in cancelled] == ["run-p"]
    assert (parent.status, parent.terminal_reason) == (m.RunStatus.CANCELLED, "cancelled")
    # Both interrupts of the chain are abandoned in the same pass.
    assert {i.status for i in interrupts.rows.values()} == {m.InterruptStatus.ABANDONED}


def test_upward_cancel_ignores_a_parent_not_paused_on_the_copy():
    svc, runs, _, interrupts = _svc()
    _parent(runs)
    _grant, child = _ask(svc)
    runs.put(
        child.model_copy(
            update={"status": m.RunStatus.AWAITING_APPROVAL, "open_interrupt_id": "int-c"}
        )
    )
    interrupts.put(_interrupt("int-c", child.run_id))
    assert svc.cancel_upward(tenant_id="t-1", run_id=child.run_id) == []
    assert runs.get("run-p").status is m.RunStatus.RUNNING


# ------------------------------------------------------------------ external runs


def test_an_external_run_starts_only_allowed_agents_C13():
    """start_agent_run: the agent must be in externalClients.allowedAgentIds."""
    svc, runs, *_ = _svc()
    _parent(runs, kind=m.RunKind.EXTERNAL, root_run_kind=m.RunKind.EXTERNAL, session_id=None)
    svc._external_agents = lambda tenant_id: []
    with pytest.raises(FabricError) as exc:
        _ask(svc)
    assert exc.value.code is FabricErrorCode.DELEGATION_DENIED
    svc._external_agents = lambda tenant_id: ["agent-child"]
    grant, child = _ask(svc)
    assert child.parent_run_id == "run-p" and child.root_run_kind is m.RunKind.EXTERNAL
