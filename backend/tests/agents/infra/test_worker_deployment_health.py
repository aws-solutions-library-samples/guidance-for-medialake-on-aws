"""deployment_health worker — one cycle over the Fabric adapters.

The cycle records profile readiness, writes only the deployments whose health
changed, each with one AgentDeploymentChanged health-changed row in the same
transaction, and counts unhealthy deployments for the metric.
"""

from __future__ import annotations

import json
from pathlib import Path

import infra.fabric_repositories as fr  # noqa: E402
import jsonschema
from boto3.dynamodb.conditions import Key
from domain.models import HealthObservation, RuntimeProfile
from test_health_observations import _dep
from workers.deployment_health import handler as worker

_SCHEMA = (
    Path(__file__).resolve().parents[4]
    / "contracts"
    / "events"
    / "agent-deployment-changed.schema.json"
)
NOW = "2026-10-25T00:20:00Z"


def _profile(rp_id: str, ref: str, ready: bool = False) -> RuntimeProfile:
    from domain.models import DeploymentInbound, DeploymentProtocol

    return RuntimeProfile(
        runtime_profile_id=rp_id,
        kind="agentcore",
        framework="strands",
        inbound=DeploymentInbound.JWT,
        protocol=DeploymentProtocol.AGUI,
        invocation_adapter="agui",
        runtime_ref=ref,
        runtime_role_ref="role",
        ready=ready,
    )


def _outbox(table, tenant):
    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    return [r for r in rows if r["detail_type"] == "AgentDeploymentChanged"]


def test_one_cycle_writes_only_changes(aws):
    table = aws["agents_table"]
    profiles = fr.RuntimeProfileRepository()
    profiles.put(_profile("rp-up", "arn:aws:bedrock-agentcore:us-east-1:1:runtime/up"))
    profiles.put(
        _profile("rp-down", "arn:aws:bedrock-agentcore:us-east-1:1:runtime/down", ready=True)
    )
    tenant = fr.AgentRegistryRepository(None, tenant_id="t-1")
    tenant._owner_cache.update({"agent-t": "t-1"})
    platform = fr.AgentRegistryRepository(None, tenant_id="platform")
    platform._owner_cache.update({"agent-p": "platform"})
    tenant.put_deployment(_dep("dep-ok", "agent-t", runtime_profile_id="rp-up"))
    tenant.put_deployment(_dep("dep-failing", "agent-t", runtime_profile_id="rp-up"))
    platform.put_deployment(_dep("dep-down", "agent-p", runtime_profile_id="rp-down"))
    obs = fr.HealthObservationRepository()
    for i in range(5):
        obs.put(
            HealthObservation(
                subject_type="deployment",
                subject_id="dep-failing",
                source="run-start",
                outcome="failure",
                observed_at=f"2026-10-25T00:1{i}:00Z",
            )
        )
    ready = {"arn:aws:bedrock-agentcore:us-east-1:1:runtime/up": True}

    counts = worker.run_cycle(
        profiles=profiles,
        index=fr.DeploymentIndex(),
        observations=obs,
        ready=lambda ref: ready.get(ref, False),
        now=NOW,
    )
    assert counts == {"deployments": 3, "changed": 3, "unhealthy": 2}
    health = {d.deployment_id: d.health.value for _, d in fr.DeploymentIndex().all()}
    assert health == {"dep-ok": "healthy", "dep-failing": "unhealthy", "dep-down": "unhealthy"}
    assert profiles.get("rp-up").ready is True and profiles.get("rp-down").ready is False

    schema = json.loads(_SCHEMA.read_text())
    tenant_rows = _outbox(table, "t-1")
    platform_rows = _outbox(table, "SYSTEM")
    assert sorted(r["detail"]["deployment_id"] for r in tenant_rows) == ["dep-failing", "dep-ok"]
    assert [r["detail"]["health"] for r in platform_rows] == ["unhealthy"]
    for row in tenant_rows + platform_rows:
        jsonschema.Draft202012Validator(schema).validate(
            {
                "detail-type": row["detail_type"],
                "source": "media-lake.agents",
                "detail": json.loads(json.dumps(row["detail"], default=str)),
            }
        )

    # Nothing changed since: no writes, no events, the same count.
    again = worker.run_cycle(
        profiles=profiles,
        index=fr.DeploymentIndex(),
        observations=obs,
        ready=lambda ref: ready.get(ref, False),
        now=NOW,
    )
    assert again == {"deployments": 3, "changed": 0, "unhealthy": 2}
    assert len(_outbox(table, "t-1")) == 2


def test_unreadable_runtime_is_unchecked(aws):
    class Boom:
        def get_agent_runtime(self, **_):
            raise RuntimeError("throttled")

    class Ready:
        def get_agent_runtime(self, **kw):
            assert kw == {"agentRuntimeId": "rt-1"}
            return {"status": "READY"}

    assert (
        worker.runtime_ready("arn:aws:bedrock-agentcore:us-east-1:1:runtime/rt-1", client=Boom())
        is None
    )
    assert (
        worker.runtime_ready("arn:aws:bedrock-agentcore:us-east-1:1:runtime/rt-1", client=Ready())
        is True
    )
    assert worker.runtime_ready("", client=Ready()) is None


def test_health_write_keeps_an_operator_change(aws):
    """An operator PATCH between the worker's read and write is kept."""
    tenant = fr.AgentRegistryRepository(None, tenant_id="t-1")
    tenant._owner_cache.update({"agent-t": "t-1"})
    tenant.put_deployment(_dep("dep-race", "agent-t", runtime_profile_id="rp-up"))
    ((_, read),) = fr.DeploymentIndex().all()
    # The operator moves the weight to 0 after the worker read the row.
    tenant.put_deployment(read.model_copy(update={"weight": 0}))
    from domain.models import Health

    newer = read.model_copy(update={"health": Health.HEALTHY, "health_checked_at": NOW})
    fr.DeploymentIndex().put_health("t-1", newer, worker.health_event("t-1", newer, now=NOW))
    ((_, stored),) = fr.DeploymentIndex().all()
    assert (stored.weight, stored.health.value, stored.health_checked_at) == (0, "healthy", NOW)


def test_the_scheduled_cycle_reaches_the_servers_without_a_request_tenant(aws, monkeypatch):
    """A McpServerRepository() that asks the request context for a tenant
    raises ValueError, so the 5-minute cycle would never probe a server."""
    from domain.models import McpServer

    fr.McpServerRepository(None, tenant_id="t-1").put_server(
        McpServer(
            server_id="srv-1",
            owner_scope="tenant",
            owner_id="t-1",
            tenant_id="t-1",
            display_name="Docs",
            endpoint="https://mcp.example.com/mcp",
            gateway_target_name="s-abcd2345",
            gateway_target_id="TGT0000001",
            status="available",
            created_by="u",
            created_at=NOW,
        )
    )
    seen = []

    class Aws:
        def list_target_tools(self, name, bearer):
            seen.append(name)
            return {"protocolVersion": "2025-06-18", "tools": []}

    monkeypatch.setattr(
        worker,
        "_server_ports",
        lambda table: {
            "repo_for": lambda t: fr.McpServerRepository(table, tenant_id=t),
            "service_for": lambda t: None,
            "aws_for": lambda t: Aws(),
            "token": lambda: "tok",
        },
    )
    monkeypatch.setattr(worker, "runtime_ready", lambda ref, client=None: None)
    from types import SimpleNamespace

    context = SimpleNamespace(
        function_name="m2-dev-agents-deployment-health",
        memory_limit_in_mb=256,
        invoked_function_arn="arn:aws:lambda:us-east-1:1:function:x",
        aws_request_id="req-1",
        function_version="$LATEST",
        log_group_name="lg",
        log_stream_name="ls",
        get_remaining_time_in_millis=lambda: 60000,
    )
    result = worker.handler({}, context)
    assert result["servers"]["servers"] == 1
    assert seen == ["s-abcd2345"]
