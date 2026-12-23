"""A tenant agent published through the agents API gets runnable deployments.

Found on an early deploy: publishing wrote the two auto-deployments with an
empty runtime profile and endpoint, because the route's registry repository
never loaded the platform's runtime profiles, and with the qualifier "LIVE"
instead of the endpoint name "live". A task run for that agent then failed on
a DynamoDB read with an empty key.
"""

from __future__ import annotations

from domain.models import DeploymentInbound, DeploymentProtocol, RuntimeProfile
from infra.fabric_repositories import AgentRegistryRepository, RuntimeProfileRepository

TENANT, USER = "t-1", "u-1"
ADMIN = "agents:read,agents:create,agents:edit,agents:deploy,agents:manage,agents:invoke"


def _seed_platform(table):
    from domain.models import ModelProfile
    from infra.fabric_repositories import ModelRegistryRepository

    profiles = RuntimeProfileRepository(table.name)
    for rp_id, inbound, protocol, ref in (
        (
            "rp-chat",
            DeploymentInbound.JWT,
            DeploymentProtocol.AGUI,
            "arn:aws:bedrock-agentcore:us-east-1:1:runtime/chat",
        ),
        (
            "rp-task",
            DeploymentInbound.IAM,
            DeploymentProtocol.HTTP,
            "arn:aws:bedrock-agentcore:us-east-1:1:runtime/task",
        ),
    ):
        profiles.put(
            RuntimeProfile(
                runtime_profile_id=rp_id,
                kind="agentcore",
                framework="strands",
                invocation_adapter="agui" if protocol is DeploymentProtocol.AGUI else "http",
                runtime_role_ref=f"{rp_id}-role",
                inbound=inbound,
                protocol=protocol,
                runtime_ref=ref,
                ready=True,
            )
        )
    ModelRegistryRepository(table.name).put_profile(
        ModelProfile(
            model_profile_id="mp-1",
            display_name="M",
            provider_model_id="m",
            modalities=["text"],
            chat=True,
        )
    )


def _publish(invoke, claims):
    c = claims(tenant=TENANT, user=USER, permissions=ADMIN)
    created = invoke(
        "POST",
        "/agents",
        claims=c,
        body={"ownerScope": "tenant", "displayName": "Tagger"},
        headers={"Idempotency-Key": "key-create-0001"},
    )
    assert created["statusCode"] == 201, created
    agent_id = created["body"]["data"]["id"]
    body = {
        "instructions": "Do it.",
        "defaultModelProfileId": "mp-1",
        "supportedModels": {"rule": "all-active-chat-profiles"},
        "limits": {"maxInvocations": 5, "maxDurationSeconds": 60, "maxDelegationDepth": 0},
    }
    published = invoke(
        "POST",
        f"/agents/{agent_id}/versions",
        claims=c,
        body=body,
        headers={"Idempotency-Key": "key-publish-0001"},
    )
    assert published["statusCode"] == 201, published
    return agent_id


def test_published_deployments_point_at_the_platform_runtimes(invoke, agents_backend, claims):
    _seed_platform(agents_backend)
    agent_id = _publish(invoke, claims)

    deps = AgentRegistryRepository(agents_backend.name, tenant_id=TENANT).list_deployments(agent_id)
    by_inbound = {getattr(d.inbound, "value", d.inbound): d for d in deps}
    assert set(by_inbound) == {"jwt", "iam"}
    assert by_inbound["jwt"].runtime_profile_id == "rp-chat"
    assert by_inbound["iam"].runtime_profile_id == "rp-task"
    assert by_inbound["iam"].endpoint_ref.endswith("runtime/task")
    assert {d.qualifier for d in deps} == {"live"}


def test_the_catalog_tolerates_a_deployment_without_a_profile(agents_backend):
    from infra.run_catalog import RunCatalogAssembler

    class _Dep:
        runtime_profile_id = ""
        endpoint_ref = ""
        qualifier = "live"
        inbound = "iam"
        region = "us-east-1"

    assembler = RunCatalogAssembler(tenant_id=TENANT, table_name=agents_backend.name)
    assert assembler._deployment_stream(_Dep()) is None


class _JwtDep:
    runtime_profile_id = "rp-unknown"
    endpoint_ref = "arn:aws:bedrock-agentcore:ca-central-1:1:runtime/chat"
    qualifier = "live"
    inbound = "jwt"
    region = "ca-central-1"


def test_a_jwt_stream_opens_on_the_regional_data_plane_by_default(agents_backend, monkeypatch):
    from infra.run_catalog import RunCatalogAssembler

    monkeypatch.delenv("AGENTS_RUNTIME_STREAM_ORIGIN", raising=False)
    assembler = RunCatalogAssembler(tenant_id=TENANT, table_name=agents_backend.name)
    stream = assembler._deployment_stream(_JwtDep())
    assert stream["runtimeUrl"] == (
        "https://bedrock-agentcore.ca-central-1.amazonaws.com/runtimes/"
        "arn%3Aaws%3Abedrock-agentcore%3Aca-central-1%3A1%3Aruntime%2Fchat/invocations"
    )


def test_a_private_site_streams_through_its_own_origin(agents_backend, monkeypatch):
    """network.private_deployment: the browser cannot reach the public data plane, so the
    stream goes to the site, whose load balancer forwards /runtimes/* in the VPC.
    The URL stays absolute: the frontend parses it with ``new URL``."""
    from infra.run_catalog import RunCatalogAssembler

    monkeypatch.setenv("AGENTS_RUNTIME_STREAM_ORIGIN", "https://medialake.example.com/")
    assembler = RunCatalogAssembler(tenant_id=TENANT, table_name=agents_backend.name)
    url = assembler._deployment_stream(_JwtDep())["runtimeUrl"]
    assert url.startswith("https://medialake.example.com/runtimes/arn%3Aaws%3A")
    assert url.endswith("/invocations")
