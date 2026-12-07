"""The agents API delegation routes, the child's history and grant, and the delegation worker (Step
51).

The gateway (agents-gateway, acting for a user) delegates from the user's open
run named by X-ML-Run-Id; a user token is refused. The child is queued
for the delegation worker, reads its task as history, and its terminal batch
lands on the grant for get_delegation_result. A failed child invoke
ends the child failed with runtime-not-started.
"""

from __future__ import annotations

import pytest
from test_published_deployments import ADMIN, TENANT, USER, _publish, _seed_platform


def _gateway(user=USER, permissions="agents:invoke,agents:read"):
    return {
        "principalType": "service",
        "principalId": "agents-gateway",
        "userId": user,
        "tenantId": TENANT,
        "permissions": permissions,
        "custom:tenant_id": TENANT,
        "sub": user,
        "custom:permissions": permissions,
    }


@pytest.fixture
def queued(monkeypatch):
    import routes.delegations as route

    sent = []
    monkeypatch.setattr(route, "_dispatch", lambda tenant, run_id: sent.append((tenant, run_id)))
    return sent


def _parent_run(table, agent_id):
    from domain.models import Run, RunKind, RunStatus
    from infra.fabric_repositories import RunRepository

    run = Run(
        run_id="run_parent_0000000000000000000000001",
        tenant_id=TENANT,
        kind=RunKind.CHAT,
        status=RunStatus.RUNNING,
        actor={"type": "user", "id": USER, "on_behalf_of": None},
        session_id="s-1",
        root_run_id="run_parent_0000000000000000000000001",
        root_run_kind=RunKind.CHAT,
        remaining_delegation_depth=1,
        agent_id=agent_id,
        agent_version="1",
        policy_snapshot_id="ps-1",
        cap={"permissions": None, "source": "none"},
        teams={"team_ids": [], "source": "token-claim", "taken_at": "t"},
        memory_enabled=False,
        trace_id="trace-p",
        correlation_id="corr-p",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-10-31T00:00:00Z",
    )
    RunRepository(table.name).put(run)
    return run


def _cap(invoke, claims, agent_id, cap):
    admin = claims(tenant=TENANT, user=USER, permissions=ADMIN)
    return invoke("PATCH", f"/agents/{agent_id}", claims=admin, body={"capabilities": [cap]})


def _delegate(invoke, claims_, run_id, body, key="key-dlg-00000001"):
    return invoke(
        "POST",
        "/agents/delegations",
        claims=claims_,
        body=body,
        headers={"Idempotency-Key": key, "X-ML-Run-Id": run_id},
    )


def test_gateway_delegates_from_the_users_open_run(invoke, agents_backend, claims, queued):
    _seed_platform(agents_backend)
    agent_id = _publish(invoke, claims)
    admin = claims(tenant=TENANT, user=USER, permissions=ADMIN)
    invoke("PUT", f"/agents/{agent_id}/default-version", claims=admin, body={"version": "1"})
    assert _cap(invoke, claims, agent_id, "tagging")["statusCode"] == 200
    parent = _parent_run(agents_backend, agent_id)

    body = {"capability": "tagging", "task": "Tag the clip", "inputs": {"assetId": "a-1"}}
    created = _delegate(invoke, _gateway(), parent.run_id, body)
    assert created["statusCode"] == 201, created["body"]
    data = created["body"]["data"]
    assert data["status"] == "started"
    assert queued == [(TENANT, data["childRunId"])]

    from infra.fabric_repositories import RunRepository
    from infra.run_catalog import RunCatalogAssembler

    child = RunRepository(agents_backend.name).get(data["childRunId"], tenant_id=TENANT)
    assert (child.parent_run_id, child.kind.value, child.stream["qualifier"]) == (
        parent.run_id,
        "child",
        "live",
    )
    history = RunCatalogAssembler(tenant_id=TENANT, table_name=agents_backend.name)._history(child)
    assert history["messages"][0]["parts"][0]["payload"]["text"] == "Tag the clip"

    read = invoke(
        "GET",
        f"/agents/delegations/{data['delegationId']}",
        claims=_gateway(),
        headers={"X-ML-Run-Id": parent.run_id},
    )
    assert read["statusCode"] == 200 and read["body"]["data"]["status"] == "started"
    other = invoke(
        "GET",
        f"/agents/delegations/{data['delegationId']}",
        claims=_gateway(),
        headers={"X-ML-Run-Id": "run_someone_else_000000000000000000"},
    )
    # A gateway caller gets refusals as tool errors in a 200.
    assert other["statusCode"] == 200
    assert other["body"]["data"]["error"]["code"] == "DELEGATION_DENIED"


def test_user_tokens_and_foreign_runs_are_refused(invoke, agents_backend, claims, queued):
    _seed_platform(agents_backend)
    agent_id = _publish(invoke, claims)
    parent = _parent_run(agents_backend, agent_id)
    body = {"capability": "tagging", "task": "x", "inputs": {}}
    user = claims(tenant=TENANT, user=USER, permissions="agents:invoke")
    assert _delegate(invoke, user, parent.run_id, body)["statusCode"] == 403
    # The gateway acting for another user cannot use this user's run.
    foreign = _delegate(invoke, _gateway(user="u-other"), parent.run_id, body, key="key-dlg-0002")
    assert foreign["statusCode"] == 200
    assert foreign["body"]["data"]["error"]["code"] == "DELEGATION_DENIED"
    # No agent offers the capability: refused, nothing queued. A gateway caller
    # gets 200 with the tool error, because the gateway turns a 4xx into a generic
    # "internal error" the model cannot act on.
    refused = _delegate(invoke, _gateway(), parent.run_id, body, key="key-dlg-0003")
    assert refused["statusCode"] == 200, refused["body"]
    assert refused["body"]["data"]["status"] == "refused"
    assert refused["body"]["data"]["error"]["code"] == "DELEGATION_DENIED"
    assert refused["body"]["data"]["error"]["message"]
    assert queued == []


def test_a_childs_terminal_batch_lands_on_its_grant(agents_backend):
    from domain.models import DelegationGrant, Run, RunKind, RunStatus
    from domain.runs import IngestBatch
    from infra.delegation_ports import delegation_service
    from infra.fabric_repositories import DelegationGrantRepository, RunRepository
    from routes import _factory

    child = Run(
        run_id="run_child_00000000000000000000000001",
        tenant_id=TENANT,
        kind=RunKind.CHILD,
        status=RunStatus.RUNNING,
        actor={"type": "user", "id": USER, "on_behalf_of": None},
        parent_run_id="run_parent_0000000000000000000000001",
        root_run_id="run_parent_0000000000000000000000001",
        root_run_kind=RunKind.CHAT,
        delegation_id="dlg-1",
        depth=1,
        remaining_delegation_depth=0,
        policy_snapshot_id="ps",
        cap={"permissions": None, "source": "parent"},
        teams={"team_ids": [], "source": "parent", "taken_at": "t"},
        memory_enabled=False,
        trace_id="t",
        correlation_id="c",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-10-31T00:00:00Z",
    )
    RunRepository(agents_backend.name).put(child)
    DelegationGrantRepository(agents_backend.name).put(
        DelegationGrant(
            delegation_id="dlg-1",
            tenant_id=TENANT,
            parent_run_id=child.parent_run_id,
            child_run_id=child.run_id,
            child_agent_id="a",
            task="t",
            max_depth=0,
            max_invocations=1,
            deadline="2099-01-01T00:00:00Z",
            created_at="2026-10-31T00:00:00Z",
        )
    )
    effects = _factory.ingest_effects(
        tenant_id=TENANT, pricing=object(), costs=object(), outputs=None
    )
    effects.apply(
        child.run_id,
        IngestBatch(
            batch_sequence=1,
            events=[],
            terminal={"status": "completed"},
            messages=[
                {
                    "role": "assistant",
                    "parts": [{"type": "text", "payload": {"text": "tags: a, b"}}],
                }
            ],
            usage=[],
        ),
    )
    grant = delegation_service(TENANT, table_name=agents_backend.name)._grants.get(TENANT, "dlg-1")
    assert grant.status.value == "completed"
    assert grant.parts == [{"type": "text", "payload": {"text": "tags: a, b"}}]


def test_worker_starts_once_and_records_a_failed_start(agents_backend):
    from types import SimpleNamespace

    from workers.delegation_worker import handler as worker

    starting = SimpleNamespace(
        status="starting", stream={"runtimeArn": "arn:rt", "qualifier": "live"}
    )
    calls, failed = [], []

    class Runs:
        def __init__(self, run):
            self.run = run

        def get(self, run_id, tenant_id=None):
            return self.run

    class Ok:
        def invoke_runtime(self, **kw):
            calls.append(kw)
            return {"response": SimpleNamespace(read=lambda: b"{}")}

    class Boom:
        def invoke_runtime(self, **kw):
            raise RuntimeError("throttled")

    assert (
        worker.start_child(
            TENANT, "run-1", runtime=Ok(), runs=Runs(starting), fail=lambda *a: failed.append(a)
        )
        == "started"
    )
    assert calls[0]["runtime_arn"] == "arn:rt" and calls[0]["qualifier"] == "live"
    running = SimpleNamespace(status="running", stream={})
    assert (
        worker.start_child(TENANT, "run-1", runtime=Ok(), runs=Runs(running), fail=None)
        == "skipped"
    )
    assert (
        worker.start_child(
            TENANT, "run-1", runtime=Boom(), runs=Runs(starting), fail=lambda *a: failed.append(a)
        )
        == "failed"
    )
    assert failed == [(TENANT, "run-1")]


def test_a_runs_children_are_listed_for_its_actor(invoke, agents_backend, claims):
    """GET /agents/runs/{runId}/children: users see a delegation as a
    child run, under the same rule as GET /agents/runs/{runId}: another
    tenant's run is not found."""
    from domain.models import Run, RunKind, RunStatus
    from infra.fabric_repositories import RunRepository

    parent = _parent_run(agents_backend, "agent-p")
    child = Run(
        run_id="run_child_00000000000000000000000009",
        tenant_id=TENANT,
        kind=RunKind.CHILD,
        status=RunStatus.COMPLETED,
        actor=parent.actor,
        parent_run_id=parent.run_id,
        root_run_id=parent.run_id,
        root_run_kind=RunKind.CHAT,
        delegation_id="dlg-9",
        depth=1,
        remaining_delegation_depth=0,
        agent_id="agent-c",
        policy_snapshot_id="ps",
        cap={"permissions": None, "source": "parent"},
        teams=parent.teams,
        memory_enabled=False,
        trace_id="t",
        correlation_id="c",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-10-31T00:00:01Z",
    )
    RunRepository(agents_backend.name).put(child)
    me = claims(tenant=TENANT, user=USER, permissions="agents:invoke")
    listed = invoke("GET", f"/agents/runs/{parent.run_id}/children", claims=me)
    assert listed["statusCode"] == 200, listed["body"]
    (item,) = listed["body"]["data"]["items"]
    assert (item["id"], item["kind"], item["delegationId"], item["parentRunId"]) == (
        child.run_id,
        "child",
        "dlg-9",
        parent.run_id,
    )
    other = claims(tenant="t-2", user="u-other", permissions="agents:invoke")
    assert (
        invoke("GET", f"/agents/runs/{parent.run_id}/children", claims=other)["statusCode"] == 404
    )
