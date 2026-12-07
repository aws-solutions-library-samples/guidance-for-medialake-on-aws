"""CDK tests for the slimmed-down ApiStack.

Tests that the API Gateway stack correctly:
- Creates a REGIONAL REST API with WAF
- Publishes SSM parameters (rest-api-id, root-resource-id, authorizer params)
- Creates no Lambda resources when custom authorizer is disabled
- Creates authorizer Lambda + CfnAuthorizer when enabled

"""

import pytest
from aws_cdk import App, Environment, assertions

from stacks.api_stack import ApiStack, ApiStackProps

# Static, test-only naming inputs (decoupled from the real deploy config); the
# same values feed the stack and the expected SSM parameter paths.
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


class TestApiStackGatewayOnly:
    """The ApiStack SHALL create only gateway infrastructure, no service Lambdas."""

    def test_creates_rest_api(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::ApiGateway::RestApi", 1)

    def test_creates_waf_when_enabled(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                enable_waf=True,
                deploy_api=True,
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::WAFv2::WebACL", 1)

    def test_no_service_lambdas(self, app, env):
        """ApiStack should have zero service Lambdas (no users/me/notifications)."""
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        # No service Lambdas. The only functions are the platform-wide API deployment
        # provider's (its createDeployment handler and the custom-resource provider
        # framework), which every service stack's deployment trigger uses via SSM.
        functions = template.find_resources("AWS::Lambda::Function")
        assert functions
        # Plus the LogRetention provider that keeps the execution log 90 days
        # (ApiGateway.EXECUTION_LOG_RETENTION_DAYS, Agent Fabric).
        assert all(
            logical_id.startswith(("ApiDeploymentProvider", "LogRetention"))
            for logical_id in functions
        ), sorted(functions)

    def test_no_dynamodb_tables_without_authorizer(self, app, env):
        """ApiStack without custom authorizer should have no DynamoDB tables."""
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::DynamoDB::Table", 0)
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 0)


class TestApiStackSsmParams:
    """The ApiStack SHALL publish SSM parameters for cross-stack references."""

    def test_publishes_rest_api_id(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/api-gateway/rest-api-id",
                "Type": "String",
            },
        )

    def test_publishes_root_resource_id(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/api-gateway/root-resource-id",
                "Type": "String",
            },
        )

    def test_publishes_authorizer_type_cognito(self, app, env):
        """When no custom authorizer, publishes COGNITO type."""
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/api-gateway/authorizer-type",
                "Type": "String",
            },
        )


class TestApiStackOutputs:
    """The ApiStack SHALL create CloudFormation outputs."""

    def test_outputs_rest_api_id(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.has_output("RestApiId", {"Description": "REST API ID"})

    def test_outputs_x_origin_verify_secret(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        template = assertions.Template.from_stack(stack)
        template.has_output(
            "XOriginVerifySecretArn",
            {"Description": "X-Origin-Verify secret ARN for CloudFront configuration"},
        )


class TestStageRedeployAfterUpdate:
    """An update to the Stage must not leave it on the stack's routeless deployment.

    The Stage references this stack's own Deployment, taken before any service stack
    added a route; updating the Stage re-applies it. Found on a test deployment: after the
    integrations data-trace settings shipped, every route failed until the stage was
    redeployed by hand. The trigger republishes the API after every update.
    """

    def _template(self, app, env):
        stack = ApiStack(
            app,
            "TestApiStack",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT, resource_prefix=TEST_RESOURCE_PREFIX, deploy_api=True
            ),
            env=env,
        )
        return assertions.Template.from_stack(stack)

    def test_a_deployment_trigger_runs_after_the_stage(self, app, env):
        template = self._template(app, env)
        triggers = {
            logical_id: resource
            for logical_id, resource in template.to_json()["Resources"].items()
            if resource["Type"] == "AWS::CloudFormation::CustomResource"
            and "StageRedeploy" in logical_id
        }
        assert len(triggers) == 1
        (trigger,) = triggers.values()
        stages = template.find_resources("AWS::ApiGateway::Stage")
        (stage_id,) = stages
        assert stage_id in trigger.get("DependsOn", [])
        assert trigger["Properties"]["StageName"] == "v1"
        # The API id comes straight from the RestApi, not from the SSM parameter
        # this same stack creates (which would not exist on a first deploy).
        assert "Ref" in trigger["Properties"]["RestApiId"]
