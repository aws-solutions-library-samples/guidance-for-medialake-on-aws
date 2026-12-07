"""Seed Fabric registry rows for route tests (not a test module)."""

from __future__ import annotations


def seed_startable_agent(table, *, tenant_id="t-1", agent_id="agent-1"):
    """Seed an active agent with a default version, deployments and a model."""
    from domain.models import (
        AgentDeployment,
        AgentLimits,
        AgentVersion,
        DeploymentInbound,
        DeploymentProtocol,
        DeploymentStatus,
        FabricAgent,
        FabricAgentStatus,
        Health,
        ModelProfile,
        RuntimeProfile,
    )
    from infra.fabric_repositories import (
        AgentRegistryRepository,
        ModelRegistryRepository,
        RuntimeProfileRepository,
    )

    agents = AgentRegistryRepository(table.name, tenant_id=tenant_id)
    models = ModelRegistryRepository(table.name)

    models.put_profile(
        ModelProfile(
            model_profile_id="mp-1",
            display_name="Sonnet",
            provider_model_id="anthropic.claude-sonnet",
            modalities=["text"],
            chat=True,
        )
    )
    agents.put_agent(
        FabricAgent(
            agent_id=agent_id,
            owner_scope="tenant",
            owner_tenant_id=tenant_id,
            display_name="Helper",
            status=FabricAgentStatus.ACTIVE,
            default_version="1",
        )
    )
    agents.put_version(
        AgentVersion(
            agent_id=agent_id,
            version="1",
            digest="sha256:abc",
            instructions="be helpful",
            supported_models={"rule": "all-active-chat-profiles"},
            default_model_profile_id="mp-1",
            direct_tool_ids=["s-tool"],
            limits=AgentLimits(
                max_invocations=10, max_duration_seconds=300, max_delegation_depth=3
            ),
            published_by="u-1",
            published_at="2026-01-01T00:00:00Z",
        )
    )
    profiles = RuntimeProfileRepository(table.name)
    for dep_id, inbound, protocol in (
        ("dep-chat", DeploymentInbound.JWT, DeploymentProtocol.AGUI),
        ("dep-task", DeploymentInbound.IAM, DeploymentProtocol.HTTP),
    ):
        profiles.put(
            RuntimeProfile(
                runtime_profile_id=f"rp-{dep_id}",
                kind="agentcore",
                framework="strands",
                inbound=inbound,
                protocol=protocol,
                invocation_adapter="agentcore",
                runtime_ref=f"arn:runtime/{dep_id}",
                runtime_role_ref=f"arn:aws:iam::123456789012:role/role-{dep_id}",
                ready=True,
            )
        )
    for dep_id, inbound, protocol in (
        ("dep-chat", DeploymentInbound.JWT, DeploymentProtocol.AGUI),
        ("dep-task", DeploymentInbound.IAM, DeploymentProtocol.HTTP),
    ):
        agents.put_deployment(
            AgentDeployment(
                deployment_id=dep_id,
                agent_id=agent_id,
                version="1",
                runtime_profile_id=f"rp-{dep_id}",
                framework="strands",
                inbound=inbound,
                protocol=protocol,
                qualifier="live",
                endpoint_ref=f"arn:runtime/{dep_id}",
                region="us-east-1",
                weight=100,
                health=Health.HEALTHY,
                status=DeploymentStatus.ACTIVE,
                origin="seeded",
            )
        )
    return agent_id
