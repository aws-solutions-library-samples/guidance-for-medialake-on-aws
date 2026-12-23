"""The AI assistant in a private deployment (network.private_deployment).

* The runtimes run in the VPC: they call the agents API themselves, and a private API
  answers only through its execute-api endpoint.
* The gateway's OpenAPI targets reach that API through VPC Lattice, with the endpoint's
  regional name as the routing domain.
* The agents API names the private site as the browser's stream origin.

Public mode is pinned by the shared ``agents_template`` fixture's own tests; this module
checks the private one.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from constructs.core import private_access as pa

from .conftest import _REPO_ROOT

PREFIX, NAME = "mlake", "pvt"
SITE = "medialake.corp.example.com"


@pytest.fixture(scope="module")
def private_agents():
    """(parent template, the LangGraph nested stack's template), built once."""
    import aws_cdk as cdk
    from aws_cdk import App, Environment
    from aws_cdk import aws_lambda as lambda_
    from aws_cdk.assertions import Template

    from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
    from stacks.core_stack import CoreStack, CoreStackProps

    real_from_asset = lambda_.Code.from_asset

    def _absolute(path: str, **kwargs):
        if not os.path.isabs(path):
            candidate = _REPO_ROOT / path
            if candidate.exists():
                return real_from_asset(str(candidate), **kwargs)
        return real_from_asset(path, **kwargs)

    saved = dict(pa._REGISTERED)
    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=True)
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{NAME}",
                props=CoreStackProps(
                    environment=NAME,
                    resource_prefix=PREFIX,
                    private_deployment=True,
                ),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{NAME}",
                props=AgentsServiceStackProps(
                    environment=NAME,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{NAME}-events",
                    private_site_domain=SITE,
                ),
                env=env,
            )
            parent = Template.from_stack(stack)
            nested = [
                Template.from_stack(child)
                for child in stack.node.find_all()
                if isinstance(child, cdk.NestedStack)
            ]
            yield parent, nested
    finally:
        os.chdir(previous)
        pa._REGISTERED.clear()
        pa._REGISTERED.update(saved)


def _all(private_agents, type_: str) -> list[dict]:
    parent, nested = private_agents
    found = list(parent.find_resources(type_).values())
    for template in nested:
        found.extend(template.find_resources(type_).values())
    return found


def test_every_runtime_runs_in_the_vpc(private_agents):
    runtimes = _all(private_agents, "AWS::BedrockAgentCore::Runtime")
    assert len(runtimes) >= 3  # interface, workflow, LangGraph specialist
    for runtime in runtimes:
        network = runtime["Properties"]["NetworkConfiguration"]
        assert network["NetworkMode"] == "VPC", network
        assert network["NetworkModeConfig"]["Subnets"]
        assert network["NetworkModeConfig"]["SecurityGroups"]


def test_every_openapi_target_reaches_the_api_through_the_endpoint(private_agents):
    targets = _all(private_agents, "AWS::BedrockAgentCore::GatewayTarget")
    assert targets
    with_endpoint = [t for t in targets if "PrivateEndpoint" in t["Properties"]]
    assert with_endpoint, "no gateway target has a private endpoint"
    for target in with_endpoint:
        managed = target["Properties"]["PrivateEndpoint"]["ManagedVpcResource"]
        assert managed["EndpointIpAddressType"] == "IPV4"
        assert managed["SubnetIds"]
        # Its own group: without one AgentCore takes the VPC's default group, which
        # has no outbound rule here, and every tool call hung (found live).
        assert managed["SecurityGroupIds"]
        # The routing domain is the execute-api endpoint's regional DNS name (the second
        # half of "<zone id>:<dns name>" in SSM).
        routing = str(managed["RoutingDomain"])
        assert "Fn::Split" in routing and "Fn::Select" in routing


def test_the_gateway_group_lets_https_out_and_nothing_in(private_agents):
    groups = [
        g["Properties"]
        for g in _all(private_agents, "AWS::EC2::SecurityGroup")
        if "agent gateway" in g["Properties"]["GroupDescription"]
    ]
    assert len(groups) == 1
    (egress,) = groups[0]["SecurityGroupEgress"]
    assert (egress["IpProtocol"], egress["FromPort"], egress["ToPort"]) == ("tcp", 443, 443)
    assert not groups[0].get("SecurityGroupIngress")


def test_the_browser_streams_through_the_private_site(private_agents):
    functions = _all(private_agents, "AWS::Lambda::Function")
    origins = {
        f["Properties"]["Environment"]["Variables"]["AGENTS_RUNTIME_STREAM_ORIGIN"]
        for f in functions
        if "AGENTS_RUNTIME_STREAM_ORIGIN"
        in f["Properties"].get("Environment", {}).get("Variables", {})
    }
    assert origins == {f"https://{SITE}"}


def test_public_mode_names_no_stream_origin(agents_template):
    for function in agents_template.find_resources("AWS::Lambda::Function").values():
        variables = function["Properties"].get("Environment", {}).get("Variables", {})
        assert "AGENTS_RUNTIME_STREAM_ORIGIN" not in variables
