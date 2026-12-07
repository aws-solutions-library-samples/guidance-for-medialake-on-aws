"""Router domain service (tests first).

Router picks a deployment by inbound, protocol, routing, health and weight:
chat runs want jwt+agui, task/child/external runs want iam+http.
Among candidates healthy beats degraded beats unknown, never unhealthy; within
a tier by weight, and a weight-0 deployment gets no new runs. With no usable
deployment, run start creates nothing: 503 NO_HEALTHY_DEPLOYMENT.

Tests first per the custom Testing Contract.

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

from domain import errors as e  # noqa: E402
from domain import models as m  # noqa: E402
from domain import router as rtr  # noqa: E402


class FakeDeploymentRepo:
    def __init__(self) -> None:
        self.deployments: list[m.AgentDeployment] = []

    def add(self, dep: m.AgentDeployment) -> None:
        self.deployments.append(dep)

    def list_active_for_version(self, agent_id: str, version: str) -> list[m.AgentDeployment]:
        return [
            d
            for d in self.deployments
            if d.agent_id == agent_id
            and d.version == version
            and d.status is m.DeploymentStatus.ACTIVE
        ]


def _dep(
    deployment_id: str,
    *,
    inbound: m.DeploymentInbound,
    protocol: m.DeploymentProtocol,
    health: m.Health = m.Health.HEALTHY,
    weight: int = 100,
    tenant_routing: list[str] | None = None,
    region: str = "us-east-1",
    status: m.DeploymentStatus = m.DeploymentStatus.ACTIVE,
) -> m.AgentDeployment:
    return m.AgentDeployment(
        deployment_id=deployment_id,
        agent_id="agent-1",
        version="1",
        runtime_profile_id="rt",
        framework="strands",
        inbound=inbound,
        protocol=protocol,
        qualifier="q",
        endpoint_ref="ep",
        region=region,
        weight=weight,
        tenant_routing=tenant_routing or [],
        health=health,
        status=status,
        origin="published",
    )


def _service(repo: FakeDeploymentRepo) -> rtr.Router:
    return rtr.Router(repo, served_regions=["us-east-1"])


# ---------------------------------------------------------------------------
# test_seeded_deployment_for_run_kind_BR15_4 — pick by kind/protocol/health/weight
# ---------------------------------------------------------------------------


def test_seeded_deployment_for_run_kind_BR15_4() -> None:
    repo = FakeDeploymentRepo()
    # The two seeded deployments: JWT+agui for chat, IAM+http for task.
    repo.add(_dep("dep-chat", inbound=m.DeploymentInbound.JWT, protocol=m.DeploymentProtocol.AGUI))
    repo.add(_dep("dep-task", inbound=m.DeploymentInbound.IAM, protocol=m.DeploymentProtocol.HTTP))
    svc = _service(repo)

    chat = svc.pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1")
    assert chat.deployment_id == "dep-chat"

    for kind in (m.RunKind.TASK, m.RunKind.CHILD, m.RunKind.EXTERNAL):
        picked = svc.pick("agent-1", "1", run_kind=kind, tenant_id="t-1")
        assert picked.deployment_id == "dep-task"

    # Health tiers: a healthy deployment beats a degraded one of the same kind.
    repo2 = FakeDeploymentRepo()
    repo2.add(
        _dep(
            "dep-degraded",
            inbound=m.DeploymentInbound.JWT,
            protocol=m.DeploymentProtocol.AGUI,
            health=m.Health.DEGRADED,
        )
    )
    repo2.add(
        _dep(
            "dep-healthy",
            inbound=m.DeploymentInbound.JWT,
            protocol=m.DeploymentProtocol.AGUI,
            health=m.Health.HEALTHY,
        )
    )
    assert (
        _service(repo2).pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1").deployment_id
        == "dep-healthy"
    )

    # tenantRouting that names another tenant excludes the deployment.
    repo3 = FakeDeploymentRepo()
    repo3.add(
        _dep(
            "dep-other",
            inbound=m.DeploymentInbound.JWT,
            protocol=m.DeploymentProtocol.AGUI,
            tenant_routing=["t-other"],
        )
    )
    with pytest.raises(e.FabricError):
        _service(repo3).pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1")


# ---------------------------------------------------------------------------
# test_no_healthy_deployment_503_BR15_5 — no candidate -> NO_HEALTHY_DEPLOYMENT, no run
# ---------------------------------------------------------------------------


def test_no_healthy_deployment_503_BR15_5() -> None:
    repo = FakeDeploymentRepo()
    # Only an unhealthy deployment of the right kind exists: never chosen.
    repo.add(
        _dep(
            "dep-unhealthy",
            inbound=m.DeploymentInbound.JWT,
            protocol=m.DeploymentProtocol.AGUI,
            health=m.Health.UNHEALTHY,
        )
    )
    svc = _service(repo)

    with pytest.raises(e.FabricError) as ei:
        svc.pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1")
    assert ei.value.code is e.FabricErrorCode.NO_HEALTHY_DEPLOYMENT

    # A weight-0 healthy deployment gets no new runs.
    repo2 = FakeDeploymentRepo()
    repo2.add(
        _dep(
            "dep-zero",
            inbound=m.DeploymentInbound.JWT,
            protocol=m.DeploymentProtocol.AGUI,
            weight=0,
        )
    )
    with pytest.raises(e.FabricError) as ei2:
        _service(repo2).pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1")
    assert ei2.value.code is e.FabricErrorCode.NO_HEALTHY_DEPLOYMENT

    # No deployment at all for the kind -> 503.
    repo3 = FakeDeploymentRepo()
    repo3.add(_dep("dep-task", inbound=m.DeploymentInbound.IAM, protocol=m.DeploymentProtocol.HTTP))
    with pytest.raises(e.FabricError) as ei3:
        _service(repo3).pick("agent-1", "1", run_kind=m.RunKind.CHAT, tenant_id="t-1")
    assert ei3.value.code is e.FabricErrorCode.NO_HEALTHY_DEPLOYMENT


# ---------------------------------------------------------------------------
# The framework is never an input
# ---------------------------------------------------------------------------


def test_router_honours_framework_BR15_6() -> None:
    """A capability moves to a deployment on another framework with no caller
    change: the router picks by inbound, protocol, health and weight only."""
    repo = FakeDeploymentRepo()
    strands = _dep(
        "dep-strands", inbound=m.DeploymentInbound.IAM, protocol=m.DeploymentProtocol.HTTP, weight=0
    )
    langgraph = _dep(
        "dep-langgraph", inbound=m.DeploymentInbound.IAM, protocol=m.DeploymentProtocol.HTTP
    )
    repo.add(strands)
    repo.add(
        langgraph.model_copy(
            update={"framework": "langgraph", "runtime_profile_id": "rt-langgraph"}
        )
    )
    picked = _service(repo).pick("agent-1", "1", run_kind=m.RunKind.TASK, tenant_id="t-1")
    assert (picked.deployment_id, picked.framework) == ("dep-langgraph", "langgraph")
    # Swapping the weights moves the traffic back; the same call, no other change.
    repo.deployments = [
        strands.model_copy(update={"weight": 100}),
        langgraph.model_copy(update={"framework": "langgraph", "weight": 0}),
    ]
    assert (
        _service(repo).pick("agent-1", "1", run_kind=m.RunKind.TASK, tenant_id="t-1").framework
        == "strands"
    )
    import inspect

    assert "framework" not in inspect.signature(rtr.Router.pick).parameters
