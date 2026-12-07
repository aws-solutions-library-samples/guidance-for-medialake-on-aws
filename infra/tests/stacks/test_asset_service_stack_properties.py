"""Property-based CDK tests for AssetServiceStack.

Uses hypothesis to verify that the AssetServiceStack produces consistent
resource counts and configurations across parameterized inputs.

The deploy-config.yaml only defines "dev", so environment parameterization
uses prefix variations to verify stack synthesis is robust across different
naming configurations while keeping the environment as "dev".

**DynamoDB table is created for every prefix configuration**
For any valid prefix combination, the synthesized template SHALL contain
a DynamoDB GlobalTable resource.

**At least 5 Lambda functions exist for every configuration**
For any valid prefix combination, the synthesized template SHALL contain
at least 5 application Lambda functions (API + 4 workers).

**At least 4 SQS queues exist for every configuration**
For any valid prefix combination, the synthesized template SHALL contain
at least 4 SQS queues (2 main + 2 DLQ).

**At least 4 EventBridge rules exist for every configuration**
For any valid prefix combination, the synthesized template SHALL contain
at least 4 EventBridge rules (2 schedules + 2 event routes).

**Indexing worker has OpenSearch env vars for every configuration**
For any valid prefix combination, at least one Lambda function SHALL have
OPENSEARCH_ENDPOINT and INDEX_NAME environment variables.

"""

from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps

# Infrastructure Lambda logical ID fragments to exclude from app Lambda counts.
_INFRA_LAMBDA_FRAGMENTS = ("Custom", "LogRetention", "Provider", "DeployFn")

# Prefix configurations that exercise different naming paths.
# All use environment="dev" since that's the only one in deploy-config.yaml.
_PREFIX_CONFIGS = st.sampled_from(
    [
        ("medialake", "mlake"),
        ("testlake", "tlake"),
        ("datalake", "dlake"),
    ]
)


def _create_stack(
    resource_prefix: str = "mlake",
) -> AssetServiceStack:
    """Create an AssetServiceStack with the given prefix configuration.

    Each call creates a fresh App to avoid construct ID collisions
    across hypothesis examples.
    """
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    environment = "dev"

    CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    return AssetServiceStack(
        app,
        "Asset-dev",
        props=AssetServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )


def _find_app_lambdas(template: Template) -> dict[str, dict]:
    """Extract application Lambda functions, excluding CDK infrastructure Lambdas."""
    resources = template.find_resources("AWS::Lambda::Function")
    return {
        lid: res
        for lid, res in resources.items()
        if not any(frag in lid for frag in _INFRA_LAMBDA_FRAGMENTS)
    }


class TestDynamoDBTableProperty:
    """DynamoDB table is created for every prefix configuration."""

    @settings(max_examples=3, deadline=60000)
    @given(prefixes=_PREFIX_CONFIGS)
    def test_dynamodb_table_exists(self, prefixes: tuple[str, str]):
        """For any prefix config, the stack creates a DynamoDB GlobalTable."""
        resource_prefix, _ = prefixes
        stack = _create_stack(resource_prefix, resource_prefix)
        template = Template.from_stack(stack)

        resources = template.find_resources("AWS::DynamoDB::GlobalTable")
        assert len(resources) >= 1, (
            f"Expected at least 1 DynamoDB GlobalTable for prefix={resource_prefix}, "
            f"found {len(resources)}"
        )


class TestLambdaFunctionsProperty:
    """At least 5 Lambda functions exist for every configuration."""

    @settings(max_examples=3, deadline=60000)
    @given(prefixes=_PREFIX_CONFIGS)
    def test_at_least_five_app_lambdas(self, prefixes: tuple[str, str]):
        """For any prefix config, the stack creates at least 5 app Lambdas."""
        resource_prefix, _ = prefixes
        stack = _create_stack(resource_prefix, resource_prefix)
        template = Template.from_stack(stack)

        app_lambdas = _find_app_lambdas(template)
        assert len(app_lambdas) >= 5, (
            f"Expected >= 5 application Lambdas for prefix={resource_prefix}, "
            f"found {len(app_lambdas)}: {list(app_lambdas.keys())}"
        )


class TestSQSQueuesProperty:
    """At least 4 SQS queues exist for every configuration."""

    @settings(max_examples=3, deadline=60000)
    @given(prefixes=_PREFIX_CONFIGS)
    def test_at_least_four_sqs_queues(self, prefixes: tuple[str, str]):
        """For any prefix config, the stack creates at least 4 SQS queues."""
        resource_prefix, _ = prefixes
        stack = _create_stack(resource_prefix, resource_prefix)
        template = Template.from_stack(stack)

        all_queues = template.find_resources("AWS::SQS::Queue")
        assert len(all_queues) >= 4, (
            f"Expected >= 4 SQS queues for prefix={resource_prefix}, found {len(all_queues)}"
        )


class TestEventBridgeRulesProperty:
    """At least 4 EventBridge rules exist for every configuration."""

    @settings(max_examples=3, deadline=60000)
    @given(prefixes=_PREFIX_CONFIGS)
    def test_at_least_four_eventbridge_rules(self, prefixes: tuple[str, str]):
        """For any prefix config, the stack creates at least 4 EventBridge rules."""
        resource_prefix, _ = prefixes
        stack = _create_stack(resource_prefix, resource_prefix)
        template = Template.from_stack(stack)

        rules = template.find_resources("AWS::Events::Rule")
        assert len(rules) >= 4, (
            f"Expected >= 4 EventBridge rules for prefix={resource_prefix}, found {len(rules)}"
        )


class TestIndexingWorkerEnvVarsProperty:
    """Indexing worker has OpenSearch env vars for every configuration."""

    @settings(max_examples=3, deadline=60000)
    @given(prefixes=_PREFIX_CONFIGS)
    def test_indexing_worker_has_opensearch_env_vars(self, prefixes: tuple[str, str]):
        """For any prefix config, at least one Lambda has OPENSEARCH_ENDPOINT and INDEX_NAME."""
        resource_prefix, _ = prefixes
        stack = _create_stack(resource_prefix, resource_prefix)
        template = Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "OPENSEARCH_ENDPOINT": Match.any_value(),
                            "INDEX_NAME": Match.any_value(),
                        }
                    )
                }
            },
        )
