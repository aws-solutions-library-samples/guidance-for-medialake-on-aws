"""deployment and runtime-profile routes.

Operators (``platform.agents:manage``) list, add and change an agent's
deployments and list the runtime profiles a deployment can use. Everyone else
gets 403: callers never see a framework, endpoint or deployment. The
edge permission is ``agents:read`` for the reads and ``platform.agents:manage``
for the writes (route_permissions.py); the handler checks again.

Each change writes one AgentDeploymentChanged per change in the same
transaction as the deployment row, and a POST takes an
Idempotency-Key.
"""

from __future__ import annotations

from typing import Any

from domain.agents_registry import deployment_changes
from domain.models import AgentDeployment, OutboxRecord
from handler import app, tracer

from routes.registry import (
    _agents,
    _body,
    _event,
    _event_tenant,
    _idempotent,
    _permissions,
    _require_agent,
)
from shared_utilities import get_current_context, json_response, paginated_response
from shared_utilities.api_helpers import to_snake_case_dict


def _deployment_view(dep: AgentDeployment) -> dict[str, Any]:
    """AgentDeployment; never the endpoint reference."""
    return {
        "id": dep.deployment_id,
        "version": dep.version,
        "runtimeProfileId": dep.runtime_profile_id,
        "framework": dep.framework,
        "inbound": dep.inbound.value,
        "protocol": dep.protocol.value,
        "qualifier": dep.qualifier,
        "region": dep.region,
        "weight": dep.weight,
        "tenantRouting": list(dep.tenant_routing),
        "health": dep.health.value,
        "status": dep.status.value,
    }


def _changed(ctx: Any, agent: Any, dep: AgentDeployment, changes: list[str]) -> list[OutboxRecord]:
    tenant = _event_tenant(agent.owner_scope, ctx.tenant_id)
    return [
        _event(
            ctx,
            "AgentDeploymentChanged",
            tenant_id=tenant,
            agent_id=dep.agent_id,
            deployment_id=dep.deployment_id,
            change=change,
        )
        for change in changes
    ]


@app.get("/agents/<agent_id>/deployments")
@tracer.capture_method
def list_deployments(agent_id: str):
    ctx = get_current_context()
    repo, service = _agents(ctx)
    service._require_operator(_permissions(ctx))  # noqa: SLF001 — the same operator check
    _require_agent(repo, agent_id)
    deps = sorted(repo.list_deployments(agent_id), key=lambda d: (d.version, d.deployment_id))
    return paginated_response([_deployment_view(d) for d in deps], convert_case=False)


@app.post("/agents/<agent_id>/deployments")
@tracer.capture_method
def add_deployment(agent_id: str):
    ctx = get_current_context()
    body = _body()

    def produce():
        repo, service = _agents(ctx)
        agent = _require_agent(repo, agent_id)

        def created(item: dict[str, Any]) -> list[OutboxRecord]:
            dep = AgentDeployment.model_validate(item)
            return _changed(ctx, agent, dep, ["created"])

        with repo.emitting(created):
            dep, _ = service.add_deployment(
                agent_id, to_snake_case_dict(body), permissions=_permissions(ctx)
            )
        return _deployment_view(dep), 201

    answer, status = _idempotent(ctx, f"POST /agents/{agent_id}/deployments", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.patch("/agents/<agent_id>/deployments/<deployment_id>")
@tracer.capture_method
def change_deployment(agent_id: str, deployment_id: str):
    ctx = get_current_context()
    body = to_snake_case_dict(_body())
    repo, service = _agents(ctx)
    agent = _require_agent(repo, agent_id)
    before = next(
        (d for d in repo.list_deployments(agent_id) if d.deployment_id == deployment_id), None
    )

    def events(item: dict[str, Any]) -> list[OutboxRecord]:
        after = AgentDeployment.model_validate(item)
        return _changed(ctx, agent, after, deployment_changes(before, after))

    # The service writes only when something changed, so a no-op PATCH writes
    # neither the row nor an event.
    with repo.emitting(events):
        dep, _ = service.change_deployment(
            agent_id, deployment_id, body, permissions=_permissions(ctx)
        )
    return json_response(_deployment_view(dep), convert_case=False)


@app.get("/agents/runtime-profiles")
@tracer.capture_method
def list_runtime_profiles():
    """Operators only; no runtimeRef or runtimeRoleRef."""
    ctx = get_current_context()
    _, service = _agents(ctx)
    items = service.list_runtime_profiles(permissions=_permissions(ctx))
    view = [
        {
            "id": i["runtimeProfileId"],
            "kind": i["kind"],
            "framework": i["framework"],
            "inbound": i["inbound"],
            "protocol": i["protocol"],
            "ready": i["ready"],
            "features": i["features"],
        }
        for i in items
    ]
    return paginated_response(view, convert_case=False)
