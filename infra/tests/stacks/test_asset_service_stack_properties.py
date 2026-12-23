"""Prefix-variation CDK tests for AssetServiceStack.

The deploy-config.yaml only defines "dev", so the stack is synthesized once
per resource prefix (three prefixes) and every check below runs against that
one template. The checks assert the stack keeps its shape whatever the naming:
a DynamoDB GlobalTable, at least 5 application Lambdas, at least 4 SQS queues,
at least 4 EventBridge rules, and an indexing Lambda carrying the OpenSearch
environment variables (OPENSEARCH_ENDPOINT and OPENSEARCH_REGION).

This was a hypothesis suite that re-synthesized the stack for every check and
every example. The input space is three fixed prefixes, so a parametrized,
module-cached synth gives the same coverage with one synth per prefix.
"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps

# Infrastructure Lambda logical ID fragments to exclude from app Lambda counts.
_INFRA_LAMBDA_FRAGMENTS = ("Custom", "LogRetention", "Provider", "DeployFn")

# Prefix configurations that exercise different naming paths.
# All use environment="dev" since that's the only one in deploy-config.yaml.
_PREFIXES = ["medialake", "testlake", "datalake"]

_TEMPLATES: dict[str, Template] = {}


def _template_for(resource_prefix: str) -> Template:
    """Synthesize the stack once per prefix and reuse it for every check."""
    if resource_prefix not in _TEMPLATES:
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        environment = "dev"
        CoreStack(
            app,
            "Core-dev",
            props=CoreStackProps(environment=environment, resource_prefix=resource_prefix),
            env=env,
        )
        stack = AssetServiceStack(
            app,
            "Asset-dev",
            props=AssetServiceStackProps(
                environment=environment,
                resource_prefix=resource_prefix,
                event_bus_name=f"{resource_prefix}-{environment}-events",
            ),
            env=env,
        )
        _TEMPLATES[resource_prefix] = Template.from_stack(stack)
    return _TEMPLATES[resource_prefix]


def _find_app_lambdas(template: Template) -> dict[str, dict]:
    """Extract application Lambda functions, excluding CDK infrastructure Lambdas."""
    resources = template.find_resources("AWS::Lambda::Function")
    return {
        lid: res
        for lid, res in resources.items()
        if not any(frag in lid for frag in _INFRA_LAMBDA_FRAGMENTS)
    }


@pytest.mark.parametrize("resource_prefix", _PREFIXES)
class TestAssetStackShapeAcrossPrefixes:
    def test_dynamodb_table_exists(self, resource_prefix: str):
        resources = _template_for(resource_prefix).find_resources("AWS::DynamoDB::GlobalTable")
        assert len(resources) >= 1

    def test_at_least_five_app_lambdas(self, resource_prefix: str):
        app_lambdas = _find_app_lambdas(_template_for(resource_prefix))
        assert len(app_lambdas) >= 5, list(app_lambdas)

    def test_at_least_four_sqs_queues(self, resource_prefix: str):
        queues = _template_for(resource_prefix).find_resources("AWS::SQS::Queue")
        assert len(queues) >= 4

    def test_at_least_four_eventbridge_rules(self, resource_prefix: str):
        rules = _template_for(resource_prefix).find_resources("AWS::Events::Rule")
        assert len(rules) >= 4

    def test_indexing_worker_has_opensearch_env_vars(self, resource_prefix: str):
        _template_for(resource_prefix).has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "OPENSEARCH_ENDPOINT": Match.any_value(),
                            "OPENSEARCH_REGION": Match.any_value(),
                        }
                    )
                }
            },
        )
