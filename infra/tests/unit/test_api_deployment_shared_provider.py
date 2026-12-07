"""One API Gateway deployment provider for the whole platform.

27 stacks each built an identical createDeployment Lambda and Provider. Now
ApiStack hosts one and publishes its service token to SSM; every other trigger is
just a custom resource pointing at it.
"""

from __future__ import annotations

from aws_cdk import App, Environment, Stack
from aws_cdk.assertions import Template

from constants import SSMPaths
from constructs.edge.api_deployment import ApiDeploymentProvider, ApiDeploymentTrigger

_ENV = Environment(account="123456789012", region="us-east-1")


def test_a_service_stack_trigger_creates_no_lambda_and_reads_the_token_from_ssm():
    stack = Stack(App(), "ServiceStack", env=_ENV)
    ApiDeploymentTrigger(
        stack, "ApiDeployment", resource_prefix="ml2", environment="dev", stack_label="X"
    )
    template = Template.from_stack(stack)

    template.resource_count_is("AWS::Lambda::Function", 0)
    template.resource_count_is("AWS::IAM::Role", 0)
    (cr,) = template.find_resources("AWS::CloudFormation::CustomResource").values()
    token_param = cr["Properties"]["ServiceToken"]["Ref"]
    assert template.to_json()["Parameters"][token_param]["Default"] == (
        SSMPaths.api_gateway_deployment_service_token("ml2", "dev")
    )


def test_the_owning_stack_uses_its_provider_directly_and_publishes_the_token():
    stack = Stack(App(), "ApiStack", env=_ENV)
    ApiDeploymentProvider(
        stack, ApiDeploymentProvider.CONSTRUCT_ID, resource_prefix="ml2", environment="dev"
    )
    ApiDeploymentTrigger(
        stack,
        "StageRedeploy",
        resource_prefix="ml2",
        environment="dev",
        stack_label="ApiStack",
        rest_api_id="abc",
    )
    template = Template.from_stack(stack)

    (cr,) = template.find_resources("AWS::CloudFormation::CustomResource").values()
    assert "Fn::GetAtt" in cr["Properties"]["ServiceToken"]
    template.has_resource_properties(
        "AWS::SSM::Parameter", {"Name": SSMPaths.api_gateway_deployment_service_token("ml2", "dev")}
    )
    # The deploy handler plus one shared provider-framework role.
    template.resource_count_is("AWS::IAM::Role", 2)
