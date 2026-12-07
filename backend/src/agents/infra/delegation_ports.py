"""Adapters for DelegationService: agents lookup and the wiring.

``delegation_service(tenant_id)`` builds the domain service over the Fabric
repositories and Router, as the routes, ingest and workers use it.
"""

from __future__ import annotations

import os
from typing import Any

from domain.agents_registry import AgentRegistryService
from domain.delegation import DelegationService
from domain.errors import FabricError, FabricErrorCode
from domain.router import Router
from infra.fabric_repositories import (
    AgentRegistryRepository,
    DelegationGrantRepository,
    InterruptRepository,
    RunRepository,
)


class _Clock:
    def now_iso(self) -> str:
        from datetime import UTC, datetime

        return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class _Ids:
    def new_id(self, prefix: str = "id") -> str:
        from shared_utilities import new_prefixed_id

        if prefix == "run":
            import uuid

            # Run ids are at least 33 characters (AgentCore session ids).
            return f"run_{uuid.uuid4()}"
        return new_prefixed_id(prefix)


class AgentLookup:
    def __init__(self, repo: AgentRegistryRepository, *, region: str) -> None:
        self._repo = repo
        self._service = AgentRegistryService(repo, clock=lambda: "", deployment_region=region)

    def resolve(self, capability: str) -> tuple[str, Any]:
        agent = self._service.resolve_capability(capability)
        version = self._repo.get_version(agent.agent_id, agent.default_version or "")
        if version is None:
            raise FabricError(FabricErrorCode.DELEGATION_DENIED, "the agent has no default version")
        return agent.agent_id, version

    def version(self, agent_id: str, version: str) -> Any:
        if not agent_id or not version:
            return None
        return self._repo.get_version(agent_id, version)


def delegation_service(tenant_id: str, *, table_name: str | None = None) -> DelegationService:
    table = table_name or os.environ.get("AGENTS_TABLE_NAME", "")
    tenant_id = tenant_id or "platform"
    agents = AgentRegistryRepository(table, tenant_id=tenant_id, runtime_profiles={})
    region = os.environ.get("AWS_REGION", "us-east-1")
    return DelegationService(
        runs=RunRepository(table),
        grants=DelegationGrantRepository(table),
        interrupts=InterruptRepository(table),
        agents=AgentLookup(agents, region=region),
        router=Router(agents, served_regions=[region]),
        clock=_Clock(),
        ids=_Ids(),
        stream_for=_stream_for(tenant_id, table),
        external_agents=_external_agents(table),
    )


def _external_agents(table: str):
    """ExternalClients.allowedAgentIds of the tenant's policy."""

    def allowed(tenant_id: str) -> list[str]:
        from infra.fabric_repositories import PolicyRepository

        policy = PolicyRepository(table).get_policy(tenant_id)
        return list(policy.external_clients.allowed_agent_ids) if policy is not None else []

    return allowed


def _stream_for(tenant_id: str, table: str):
    def build(deployment: Any) -> dict[str, Any] | None:
        from infra.run_catalog import RunCatalogAssembler

        return RunCatalogAssembler(tenant_id=tenant_id, table_name=table)._deployment_stream(
            deployment
        )

    return build
