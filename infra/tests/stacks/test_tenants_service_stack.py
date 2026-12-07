"""CDK assertion tests for TenantsServiceStack.

Tests that the TenantsServiceStack correctly:
- Creates the Tenants API Lambda with the correct handler and entry
- Lambda has TENANTS_TABLE_NAME / USERS_TABLE_NAME / EVENT_BUS_NAME env vars
- IAM policy grants DynamoDB access to the config/users/teams tables
- **IAM policy grants events:PutEvents on the app event bus (regression guard)**
- API Gateway deployment trigger exists

The PutEvents grant is the important one: without it, ``publish_event`` (a
fire-and-forget helper that swallows the ``AccessDenied``) silently drops every
tenant domain event — so the provisioning worker never runs (a new
tenant is left permissionless) and the cross-domain
erasure contract never dispatches. The grant is invisible at runtime (the create
still returns 201), so only an infra-level assertion catches its removal.
"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.tenants_service_stack import TenantsServiceStack, TenantsServiceStackProps


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _create_stack(
    app: App,
    env: Environment,
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> TenantsServiceStack:
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    return TenantsServiceStack(
        app,
        f"Tenants-{environment}",
        props=TenantsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )


class TestLambdaFunction:
    """Test Lambda function creation and configuration."""

    def test_creates_tenants_api_lambda(self, app, env):
        """Stack creates exactly one Tenants API Lambda function."""
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
            and "Seed" not in lid
            # The activation worker (ContentIndexReconciled -> TenantActivated).
            and "ActivateTenant" not in lid
        ]
        assert len(app_lambdas) == 1

    def test_lambda_handler_is_correct(self, app, env):
        """Lambda handler is set to handler.handler."""
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Handler": "handler.handler"},
        )

    def test_lambda_has_tenants_table_name_env_var(self, app, env):
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"TENANTS_TABLE_NAME": Match.any_value()})
                }
            },
        )

    def test_lambda_has_event_bus_name_env_var(self, app, env):
        """The publisher must know which bus to publish to."""
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"EVENT_BUS_NAME": Match.any_value()})
                }
            },
        )

    def test_lambda_has_user_pool_id_env_var(self, app, env):
        """Adding a member reads the identity for the users-list row from this pool."""
        template = Template.from_stack(_create_stack(app, env))

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"COGNITO_USER_POOL_ID": Match.any_value()})
                }
            },
        )


class TestIAMPermissions:
    """Test IAM policy grants the tenants API needs."""

    def test_cognito_grant_is_read_only_and_scoped_to_the_pool(self, app, env):
        """The tenants API only reads identities; it never creates or changes them."""
        template = Template.from_stack(_create_stack(app, env))
        cognito_statements = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
                if any(a.startswith("cognito-idp:") for a in actions):
                    cognito_statements.append((sorted(actions), stmt["Resource"]))

        assert len(cognito_statements) == 1
        actions, resource = cognito_statements[0]
        assert actions == ["cognito-idp:AdminGetUser", "cognito-idp:ListUsers"]
        assert "*" not in actions and "cognito-idp:*" not in actions
        assert ":userpool/" in str(resource)
        assert not any(word in a for a in actions for word in ("Create", "Update", "Delete", "Set"))

    def test_iam_policy_includes_dynamodb_access(self, app, env):
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(
                                        [
                                            "dynamodb:GetItem",
                                            "dynamodb:PutItem",
                                            "dynamodb:UpdateItem",
                                            "dynamodb:DeleteItem",
                                            "dynamodb:Query",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_users_table_grant_covers_the_pointer_transaction(self, app, env):
        """Adding a member sets the active-tenant pointer in a transaction whose first
        item is a ConditionCheck on the membership. Without ConditionCheckItem on the
        users table, POST /tenants/{t}/members answered 403 (found live on a dev environment)."""
        template = Template.from_stack(_create_stack(app, env))
        found = False
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
                if "dynamodb:PutItem" in actions and "users" in str(stmt["Resource"]):
                    found = found or "dynamodb:ConditionCheckItem" in actions
        assert found, "the users-table statement must include dynamodb:ConditionCheckItem"

    def test_iam_policy_grants_describe_table_for_the_health_probe(self, app, env):
        """``GET /tenants/health`` probes the config table with ``describe_table``.

        Without this the domain reported ``error`` on a healthy deployment — the probe
        asked for a permission the hand-written action list had never included, and the
        post-deploy smoke check was what surfaced it. ``DescribeTable`` is metadata
        only: it reads no item, so it grants no access to tenant data.
        """
        template = Template.from_stack(_create_stack(app, env))

        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(["dynamodb:DescribeTable"]),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_iam_policy_grants_put_events(self, app, env):
        """Regression: the tenants API can publish to the app event bus.

        Without this grant, ``publish_event`` silently drops TenantCreated (and
        every other tenant event) → provisioning worker never runs and
        the cascade-delete erasure contract never dispatches.
        """
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "events:PutEvents",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )


class TestApiGatewayDeployment:
    """Test API Gateway deployment trigger exists."""

    def test_api_deployment_trigger_exists(self, app, env):
        stack = _create_stack(app, env)
        template = Template.from_stack(stack)

        # The ApiDeploymentTrigger creates a custom resource with a RestApiId.
        custom_resources = template.find_resources("AWS::CloudFormation::CustomResource")
        assert custom_resources, "expected an API-deployment custom resource"


class TestInvitationsRoute:
    """POST /invitations/accept must be reachable at API Gateway.

    The handler serves it at top level (the caller is not yet in any tenant),
    but only /tenants/* was routed to the Lambda, so every accept died at the
    gateway before any code ran — invitations were impossible to accept.
    """

    def test_invitations_resource_and_proxy_exist(self, app, env):
        template = Template.from_stack(_create_stack(app, env))
        parts = {
            r["Properties"]["PathPart"]
            for r in template.find_resources("AWS::ApiGateway::Resource").values()
        }
        assert {"tenants", "invitations", "{proxy+}"} <= parts

    def test_invitations_proxy_has_post_only_with_custom_authorizer(self, app, env):
        template = Template.from_stack(_create_stack(app, env))
        resources = template.find_resources("AWS::ApiGateway::Resource")
        inv_root = next(
            lid for lid, r in resources.items() if r["Properties"]["PathPart"] == "invitations"
        )
        inv_proxy = next(
            lid
            for lid, r in resources.items()
            if r["Properties"]["PathPart"] == "{proxy+}"
            and r["Properties"]["ParentId"] == {"Ref": inv_root}
        )
        methods = [
            m["Properties"]
            for m in template.find_resources("AWS::ApiGateway::Method").values()
            if m["Properties"].get("ResourceId") == {"Ref": inv_proxy}
        ]
        verbs = sorted(m["HttpMethod"] for m in methods)
        assert verbs == ["OPTIONS", "POST"], verbs
        post = next(m for m in methods if m["HttpMethod"] == "POST")
        assert post["AuthorizationType"] == "CUSTOM"
        assert post.get("AuthorizerId")
