"""CDK tests for DashboardServiceStack.

Tests that the Dashboard Service stack correctly:
- Creates a DynamoDB table with PAY_PER_REQUEST billing and PITR
- Creates Dashboard API Lambda with correct handler
- Creates API Gateway resources and proxy integration
- Publishes table name to SSM

"""

import os

import pytest
from aws_cdk import App, Environment, assertions

from stacks.dashboard_service_stack import DashboardServiceStack, DashboardServiceStackProps


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create symlink so 'backend/src/...' resolves from CWD.

    Tests run from infra/, but entry paths are relative to project root.
    """
    symlink_path = os.path.join(os.getcwd(), "backend")
    created = False
    if not os.path.exists(symlink_path):
        os.makedirs(symlink_path, exist_ok=True)
        src_symlink = os.path.join(symlink_path, "src")
        if not os.path.exists(src_symlink):
            os.symlink(os.path.join("..", "..", "backend", "src"), src_symlink)
            created = True
    yield
    if created:
        src_symlink = os.path.join(symlink_path, "src")
        if os.path.islink(src_symlink):
            os.unlink(src_symlink)
        if os.path.isdir(symlink_path) and not os.listdir(symlink_path):
            os.rmdir(symlink_path)


def _create_stack(
    app: App,
    env: Environment,
    environment: str = "dev",
    resource_prefix: str = "ml2",
) -> DashboardServiceStack:
    return DashboardServiceStack(
        app,
        f"TestDashboardService-{environment}",
        props=DashboardServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name="test-events",
        ),
        env=env,
    )


class TestDashboardTable:
    """The Dashboard Service stack SHALL create a DynamoDB table."""

    def test_table_has_pk_sk_keys(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                "BillingMode": "PAY_PER_REQUEST",
            },
        )

    def test_table_has_pitr(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        assert len(tables) >= 1, "No GlobalTable resources found"
        for table in tables.values():
            replicas = table.get("Properties", {}).get("Replicas", [])
            pitr_enabled = any(
                r.get("PointInTimeRecoverySpecification", {}).get(
                    "PointInTimeRecoveryEnabled", False
                )
                for r in replicas
            )
            assert pitr_enabled, "PITR not enabled on any replica"

    def test_table_has_no_gsis(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        for table in tables.values():
            props = table.get("Properties", {})
            gsis = props.get("GlobalSecondaryIndexes", [])
            assert gsis == [], f"Expected no GSIs, found {len(gsis)}"

    def test_table_name_follows_convention(self, app, env):
        """Table name is built from the prefix the STACK was given, not config."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TableName": "ml2-dev-dashboard"},
        )

    def test_table_name_ssm_parameter(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/dashboard/table-name",
                "Type": "String",
            },
        )


class TestDashboardApiLambda:
    """The Dashboard Service stack SHALL create a Lambda for /dashboards."""

    def test_lambda_created_with_dashboard_handler(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {"DASHBOARD_TABLE_NAME": assertions.Match.any_value()}
                    ),
                },
            },
        )

    def test_lambda_has_dynamodb_permissions(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        policies = template.find_resources("AWS::IAM::Policy")
        dynamodb_actions = {"dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Query"}
        found = any(
            any(
                dynamodb_actions.issubset(set(stmt.get("Action", [])))
                for stmt in p.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            )
            for p in policies.values()
        )
        assert found, "Expected IAM policy with DynamoDB read/write permissions"


class TestApiGatewayIntegration:
    """The Dashboard Service stack SHALL attach /dashboards to the shared API Gateway."""

    def test_api_gateway_resources_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        assert len(resources) >= 1, (
            f"Expected at least 1 API Gateway resource, got {len(resources)}"
        )

    def test_proxy_resource_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        proxy_resources = [
            r for r in resources.values() if r.get("Properties", {}).get("PathPart") == "{proxy+}"
        ]
        assert len(proxy_resources) == 1, f"Expected 1 proxy resource, got {len(proxy_resources)}"


class TestSeedCustomResource:
    """The Dashboard Service stack SHALL create a seed custom resource."""

    def test_seed_lambda_created(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        lambdas = template.find_resources("AWS::Lambda::Function")
        seed_fns = [
            fn
            for fn in lambdas.values()
            if "dashboard-seed" in fn.get("Properties", {}).get("FunctionName", "")
        ]
        assert len(seed_fns) == 1, "Expected exactly 1 seed Lambda function"

    def test_seed_custom_resource_has_definitions_hash(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        custom_resources = template.find_resources("AWS::CloudFormation::CustomResource")
        found_hash = any(
            "DefinitionsHash" in cr.get("Properties", {}) for cr in custom_resources.values()
        )
        assert found_hash, "Expected DefinitionsHash property on custom resource"


class TestOutputs:
    """The Dashboard Service stack SHALL create CloudFormation outputs."""

    def test_dashboard_table_name_output(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "DashboardTableName",
            {"Description": "Dashboard DynamoDB table name"},
        )

    def test_dashboard_api_function_arn_output(self, app, env):
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_output(
            "DashboardApiFunctionArn",
            {"Description": "Dashboard API Lambda function ARN"},
        )
