"""Router domain service.

Router picks a deployment for a resolved agent version by inbound, protocol,
routing, health and weight. Current routing is the two seeded
deployments: chat runs want ``jwt`` + ``agui``, and task, child and
external-agent runs want ``iam`` + ``http``. Among candidates, healthy are used
before degraded before unknown, and unhealthy are never used; within the chosen
tier the pick is by weight, and a weight-0 deployment gets no new runs. With no
usable deployment, run start creates nothing: ``503 NO_HEALTHY_DEPLOYMENT``.

The pick within a tier is weighted at random, so an operator's canary
at weight 5 next to a deployment at 95 gets about 5 percent of new runs.
Regional routing is the served-region filter; tenant routing
is ``tenantRouting``. The framework is never an input, so a capability can move
to a deployment on another runtime profile with no caller change.

Pure domain service — a deployment repository and the served regions are
injected. Zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Protocol

from .errors import FabricError, FabricErrorCode
from .models import (
    AgentDeployment,
    DeploymentInbound,
    DeploymentProtocol,
    Health,
    RunKind,
)

# The inbound/protocol a run kind needs. Chat is jwt+agui; task, child
# and external-agent runs are iam+http.
_KIND_WIRE: dict[RunKind, tuple[DeploymentInbound, DeploymentProtocol]] = {
    RunKind.CHAT: (DeploymentInbound.JWT, DeploymentProtocol.AGUI),
    RunKind.TASK: (DeploymentInbound.IAM, DeploymentProtocol.HTTP),
    RunKind.CHILD: (DeploymentInbound.IAM, DeploymentProtocol.HTTP),
    RunKind.EXTERNAL: (DeploymentInbound.IAM, DeploymentProtocol.HTTP),
}

# Health tiers in preference order: healthy, then degraded, then
# unknown. Unhealthy is never a candidate.
_HEALTH_TIERS: tuple[Health, ...] = (Health.HEALTHY, Health.DEGRADED, Health.UNKNOWN)


class DeploymentRepository(Protocol):
    """The slice of persistence Router needs."""

    def list_active_for_version(self, agent_id: str, version: str) -> list[AgentDeployment]: ...


class Router:
    """Deployment selection for a run."""

    def __init__(
        self,
        repository: DeploymentRepository,
        *,
        served_regions: list[str],
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._repo = repository
        self._served = set(served_regions)
        # A draw in [0, 1); injected so tests can pin the weighted pick.
        self._rng = rng

    def pick(
        self,
        agent_id: str,
        version: str,
        *,
        run_kind: RunKind,
        tenant_id: str,
    ) -> AgentDeployment:
        """Pick a deployment, or raise NO_HEALTHY_DEPLOYMENT with no run."""
        inbound, protocol = _KIND_WIRE[run_kind]

        candidates = [
            d
            for d in self._repo.list_active_for_version(agent_id, version)
            if d.inbound is inbound
            and d.protocol is protocol
            and (not d.tenant_routing or tenant_id in d.tenant_routing)
            and d.region in self._served
            and d.weight > 0  # a weight of 0 gets no new runs
        ]

        for tier in _HEALTH_TIERS:
            tier_candidates = [d for d in candidates if d.health is tier]
            if tier_candidates:
                return self._weighted(tier_candidates)

        # No deployment qualifies (unhealthy-only, weight 0, wrong kind, wrong
        # tenant or region): create nothing, 503 NO_HEALTHY_DEPLOYMENT.
        raise FabricError(
            FabricErrorCode.NO_HEALTHY_DEPLOYMENT,
            "no healthy deployment for the resolved version",
        )

    def _weighted(self, candidates: list[AgentDeployment]) -> AgentDeployment:
        """Pick in proportion to weight, over the candidates in id order."""
        ordered = sorted(candidates, key=lambda d: d.deployment_id)
        total = sum(d.weight for d in ordered)
        point = self._rng() * total
        running = 0
        for dep in ordered:
            running += dep.weight
            if point < running:
                return dep
        return ordered[-1]
