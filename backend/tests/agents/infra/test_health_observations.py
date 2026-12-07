"""Health observations and the deployment index (adapter tests).

A run that leaves starting writes its run-start observation in the same
TransactWriteItems as the run row. The health worker reads a
deployment's recent starts newest first, and lists every deployment through a
GSI1 index entry the deployment row carries, never a scan.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402
from test_run_repository import _outbox, _run  # noqa: E402


def _dep(dep_id: str, agent_id: str = "agent-1", **kw):
    from domain.models import AgentDeployment, DeploymentInbound, DeploymentProtocol

    base = {
        "deployment_id": dep_id,
        "agent_id": agent_id,
        "version": "1",
        "runtime_profile_id": "rp-interface-chat",
        "framework": "strands",
        "inbound": DeploymentInbound.JWT,
        "protocol": DeploymentProtocol.AGUI,
        "qualifier": "live",
        "endpoint_ref": "arn:rt",
        "region": "us-east-1",
        "origin": "published",
    }
    base.update(kw)
    return AgentDeployment(**base)


def test_run_start_observation_lands_with_the_run(aws):
    runs = fr.RunRepository()
    run = _run(deployment_id="dep-1")
    run.run_start_observation = {
        "deployment_id": "dep-1",
        "outcome": "success",
        "observed_at": "2026-10-25T00:00:05Z",
    }
    calls = []
    real = runs.client.transact_write_items

    def spy(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    runs.client.transact_write_items = spy
    runs.put(run)
    assert len(calls) == 1 and len(_state(calls[0]["TransactItems"])) == 2
    # The field is written as an observation, not kept on the run row.
    stored = runs.get("run-1", tenant_id="t-1")
    assert stored.run_start_observation is None
    obs = fr.HealthObservationRepository().recent_starts("dep-1")
    assert [(o.outcome, o.observed_at, o.source) for o in obs] == [
        ("success", "2026-10-25T00:00:05Z", "run-start")
    ]


def test_run_start_observation_joins_a_pending_outbox(aws):

    runs = fr.RunRepository()
    run = _run(deployment_id="dep-1")
    run.run_start_observation = {
        "deployment_id": "dep-1",
        "outcome": "failure",
        "observed_at": "2026-10-25T00:02:05Z",
    }
    calls = []
    real = runs.client.transact_write_items
    runs.client.transact_write_items = lambda **kw: (calls.append(kw), real(**kw))[1]
    with runs.emitting(_outbox()):
        runs.put(run)
    assert len(calls) == 1 and len(_state(calls[0]["TransactItems"])) == 3


def test_recent_starts_newest_first_and_bounded(aws):
    repo = fr.HealthObservationRepository()
    from domain.models import HealthObservation

    for i in range(8):
        repo.put(
            HealthObservation(
                subject_type="deployment",
                subject_id="dep-2",
                source="run-start",
                outcome="failure" if i % 2 else "success",
                observed_at=f"2026-10-25T00:0{i}:00Z",
            )
        )
    got = repo.recent_starts("dep-2", limit=5)
    assert [o.observed_at for o in got] == [f"2026-10-25T00:0{i}:00Z" for i in (7, 6, 5, 4, 3)]
    assert repo.recent_starts("dep-none") == []


def test_every_deployment_is_listed_through_the_index(aws):
    tenant = fr.AgentRegistryRepository(None, tenant_id="t-1")
    platform = fr.AgentRegistryRepository(None, tenant_id="platform")
    tenant._owner_cache["agent-t"] = "t-1"
    platform._owner_cache["agent-p"] = "platform"
    tenant.put_deployment(_dep("dep-t", "agent-t"))
    platform.put_deployment(_dep("dep-p", "agent-p"))
    every = fr.DeploymentIndex().all()
    assert sorted((owner, d.deployment_id) for owner, d in every) == [
        ("platform", "dep-p"),
        ("t-1", "dep-t"),
    ]


def _state(entries):
    """The entries that are not the audit records the rows imply (Gap 1)."""
    return [
        e
        for e in entries
        if (e.get("Put") or {}).get("Item", {}).get("detail_type") != "AgentAuditRecorded"
    ]
