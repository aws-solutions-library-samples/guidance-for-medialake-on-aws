"""deployment_health worker — the per-deployment decision.

Every 5 minutes the handler reads each runtime profile's readiness, every
deployment that is not retired, and each deployment's recent run-start
observations. ``evaluate`` turns them into the deployments whose health
changed; the handler writes each one with an AgentDeploymentChanged
``health-changed`` event in the same transaction. A deployment whose health is
unchanged is not written, so an unchanged fleet emits nothing.

MCP server probes join this worker with the ToolRegistry in phase 3;
``domain.health.server_health`` already holds their thresholds.
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.health import deployment_health
from domain.models import AgentDeployment, DeploymentStatus, Health, HealthObservation


@dataclass(frozen=True)
class HealthChange:
    deployment: AgentDeployment
    previous: Health


def evaluate(
    deployments: list[AgentDeployment],
    *,
    readiness: dict[str, bool],
    starts: dict[str, list[HealthObservation]],
    now: str,
) -> list[HealthChange]:
    """The deployments whose health changed, with the new value and check time.

    ``readiness`` maps runtime profile id to the runtime's readiness; a profile
    missing from it was not checked, which leaves its deployments unknown.
    """
    changes: list[HealthChange] = []
    for dep in deployments:
        if dep.status is DeploymentStatus.RETIRED:
            continue
        health = deployment_health(
            runtime_ready=readiness.get(dep.runtime_profile_id),
            starts=starts.get(dep.deployment_id, []),
            now=now,
        )
        if health is dep.health:
            continue
        changes.append(
            HealthChange(
                deployment=dep.model_copy(update={"health": health, "health_checked_at": now}),
                previous=dep.health,
            )
        )
    return changes
