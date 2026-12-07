"""deployment_health worker Lambda entry point.

Scheduled every 5 minutes. Reads each runtime profile's readiness from
AgentCore (``GetAgentRuntime`` status ``READY``) and records it on the profile
row, lists every deployment through the deployment index, reads each one's
recent run starts, and writes the deployments whose health changed,
each with an AgentDeploymentChanged ``health-changed`` event in the same
transaction. It publishes ``UnhealthyDeployments`` every cycle for the
Agent Fabric dashboard and the ``unhealthy-deployments`` alarm.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    import servers
    from logic import evaluate
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from . import servers  # type: ignore[no-redef]
    from .logic import evaluate  # type: ignore[no-redef]

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

SCHEMA_VERSION = "2.0.0"
PERFORMED_BY = "system:deployment-health"
_control = None


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _agentcore_control() -> Any:
    global _control
    if _control is None:
        _control = boto3.client("bedrock-agentcore-control")
    return _control


def runtime_ready(runtime_ref: str, *, client: Any = None) -> bool | None:
    """True when the runtime is READY, False when it is not, None if unreadable.

    ``runtime_ref`` is the runtime ARN; its id is the last path segment.
    """
    if not runtime_ref or "/" not in runtime_ref:
        return None
    runtime_id = runtime_ref.rsplit("/", 1)[-1]
    try:
        resp = (client or _agentcore_control()).get_agent_runtime(agentRuntimeId=runtime_id)
    except Exception as exc:  # noqa: BLE001 — an unreadable runtime is unchecked, not down
        logger.warning("runtime readiness unreadable", extra={"error": type(exc).__name__})
        return None
    return resp.get("status") == "READY"


def health_event(owner: str, dep: Any, *, now: str) -> Any:
    """The AgentDeploymentChanged row for a health change."""
    from domain.models import OutboxRecord

    tenant = "SYSTEM" if owner == "platform" else owner
    event_id = str(uuid.uuid4())
    detail = {
        "tenant_id": tenant,
        "event_id": event_id,
        "correlation_id": event_id,
        "performed_by": PERFORMED_BY,
        "schema_version": SCHEMA_VERSION,
        "occurred_at": now,
        "agent_id": dep.agent_id,
        "deployment_id": dep.deployment_id,
        "change": "health-changed",
        "health": dep.health.value,
    }
    return OutboxRecord(
        event_id=event_id,
        tenant_id=tenant,
        detail_type="AgentDeploymentChanged",
        detail=detail,
        correlation_ids={"correlation_id": event_id},
        performed_by=PERFORMED_BY,
        created_at=now,
    )


def run_cycle(
    *, profiles: Any, index: Any, observations: Any, ready: Any, now: str
) -> dict[str, int]:
    """One health cycle over injected ports; returns counts for the log and metric."""
    from domain.models import DeploymentStatus, Health

    readiness: dict[str, bool] = {}
    for profile in profiles.list():
        value = ready(profile.runtime_ref)
        if value is None:
            continue
        readiness[profile.runtime_profile_id] = value
        if profile.ready != value:
            profiles.put(profile.model_copy(update={"ready": value}))

    owned = [(o, d) for o, d in index.all() if d.status is not DeploymentStatus.RETIRED]
    owners = {d.deployment_id: o for o, d in owned}
    deployments = [d for _, d in owned]
    starts = {d.deployment_id: observations.recent_starts(d.deployment_id) for d in deployments}
    changes = evaluate(deployments, readiness=readiness, starts=starts, now=now)
    for change in changes:
        owner = owners[change.deployment.deployment_id]
        try:
            index.put_health(
                owner, change.deployment, health_event(owner, change.deployment, now=now)
            )
        except Exception as exc:  # noqa: BLE001 — one row's conflict must not stop the cycle
            # Retired or deleted since the read: the next cycle sees the new row.
            logger.warning(
                "deployment health not written",
                extra={
                    "deployment_id": change.deployment.deployment_id,
                    "error": type(exc).__name__,
                },
            )
    current = {d.deployment_id: d.health for d in deployments}
    current.update({c.deployment.deployment_id: c.deployment.health for c in changes})
    unhealthy = sum(1 for h in current.values() if h is Health.UNHEALTHY)
    return {"deployments": len(deployments), "changed": len(changes), "unhealthy": unhealthy}


_token = None


def _server_ports(table: str) -> dict[str, Any]:
    """The MCP server half; see ``servers``."""
    global _token
    from infra import toolregistry_service
    from infra.fabric_repositories import McpServerRepository
    from infra.machine_token import MachineToken
    from infra.toolregistry_agentcore import ToolRegistryAgentCore

    if _token is None:
        _token = MachineToken()
    return {
        "repo_for": lambda tenant: McpServerRepository(table, tenant_id=tenant),
        "service_for": lambda tenant: toolregistry_service.build(tenant, table)[1],
        "aws_for": lambda tenant: ToolRegistryAgentCore(tenant_id=tenant),
        "token": _token,
    }


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    from infra.fabric_repositories import (
        DeploymentIndex,
        HealthObservationRepository,
        McpServerRepository,
        RuntimeProfileRepository,
    )

    table = os.environ.get("AGENTS_TABLE_NAME", "")
    if isinstance(event, dict) and event.get("serverId"):
        answer = servers.handle_one(event, now=_now(), **_server_ports(table))
        logger.info("server check", extra={"server_id": event.get("serverId"), **answer})
        return answer
    counts = run_cycle(
        profiles=RuntimeProfileRepository(table),
        index=DeploymentIndex(table),
        observations=HealthObservationRepository(table),
        ready=runtime_ready,
        now=_now(),
    )
    metrics.add_metric(
        name="UnhealthyDeployments", unit=MetricUnit.Count, value=counts["unhealthy"]
    )
    logger.info("deployment health cycle", extra=counts)
    try:
        server_counts = servers.run_cycle(
            # The index is deployment-wide; no request tenant exists here.
            servers=McpServerRepository(table, tenant_id="platform").all_servers(),
            now=_now(),
            **_server_ports(table),
        )
    except Exception as exc:  # noqa: BLE001 — the deployment half already ran
        logger.warning("server health cycle failed", extra={"error": type(exc).__name__})
        server_counts = {"servers": 0, "validated": 0, "unhealthy": 0}
    metrics.add_metric(
        name="UnhealthyServers", unit=MetricUnit.Count, value=server_counts["unhealthy"]
    )
    logger.info("server health cycle", extra=server_counts)
    return {"status": "ok", **counts, "servers": server_counts}
