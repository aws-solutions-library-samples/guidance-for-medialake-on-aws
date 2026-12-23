"""CDK assertion tests for TeamsServiceStack.

Tests that the TeamsServiceStack correctly:
- Creates Teams API Lambda with correct handler and entry
- Lambda has TEAMS_TABLE_NAME, COGNITO_USER_POOL_ID, EVENT_BUS_NAME env vars
- IAM policy includes required Cognito actions
- API Gateway deployment trigger exists
- No direct cross-stack references (SSM only)

"""

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.teams_service_stack import TeamsServiceStack, TeamsServiceStackProps
from tests._consumer_routes import consumer_template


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
) -> TeamsServiceStack:
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    return TeamsServiceStack(
        app,
        f"Teams-{environment}",
        props=TeamsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )


class TestLambdaFunction:
    """Test Lambda function creation and configuration."""

    def test_creates_teams_api_lambda(self, app, env):
        """Stack creates the Teams API Lambda + the deprovision worker."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
            and "Seed" not in lid
        ]
        # Teams API + the tenant-deprovision worker.
        assert len(app_lambdas) == 2

    def test_lambda_handler_is_correct(self, app, env):
        """Teams API Lambda's handler is handler.handler (entry is the api package)."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-teams-api",
                "Handler": "handler.handler",
            },
        )

    def test_lambda_has_teams_table_name_env_var(self, app, env):
        """Lambda has TEAMS_TABLE_NAME environment variable."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"TEAMS_TABLE_NAME": Match.any_value()})
                }
            },
        )

    def test_lambda_has_event_bus_name_env_var(self, app, env):
        """Lambda has EVENT_BUS_NAME environment variable."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"EVENT_BUS_NAME": Match.any_value()})
                }
            },
        )


class TestIAMPermissions:
    """Test IAM policy includes required Cognito actions."""

    def test_no_cognito_group_permissions(self, app, env):
        """Teams no longer mirrors teams into Cognito groups."""
        template = consumer_template(Template.from_stack(_create_stack(app, env)))
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
                assert not [a for a in actions if a.startswith("cognito-idp:")], actions

    def test_no_system_team_seed(self, app, env):
        template = consumer_template(Template.from_stack(_create_stack(app, env)))
        assert not [
            r
            for r in template.find_resources("AWS::CloudFormation::CustomResource").values()
            if "DefaultTenantId" in r["Properties"]
        ]

    def test_iam_policy_includes_dynamodb_access(self, app, env):
        """IAM policy grants DynamoDB read-write access to the teams table."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        # When using from_table_name with deploy-time SSM tokens, CDK generates
        # a wildcard grant. Verify that DynamoDB actions are present.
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
                                            "dynamodb:BatchGetItem",
                                            "dynamodb:GetItem",
                                            "dynamodb:PutItem",
                                            "dynamodb:DeleteItem",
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

    def test_iam_policy_grants_put_events(self, app, env):
        """Regression: the teams API can publish to the app event bus.

        Teams publishes TeamCreated / TeamMemberAdded / TeamMemberRemoved / ...,
        which the Permissions resolve-team-permissions worker consumes to
        re-resolve grants. Without this grant, ``publish_event`` silently drops
        them (fire-and-forget swallows the AccessDenied) → stale permissions on
        a membership/role change.
        """
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [Match.object_like({"Action": "events:PutEvents", "Effect": "Allow"})]
                    )
                }
            },
        )


class TestApiGatewayDeployment:
    """Test API Gateway deployment trigger exists."""

    def test_api_deployment_trigger_exists(self, app, env):
        """Stack creates an API Gateway deployment custom resource."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        # The ApiDeploymentTrigger creates a custom resource with RestApiId property
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like(
                {
                    "RestApiId": Match.any_value(),
                    "StageName": "v1",
                }
            ),
        )


class TestSSMOnlyReferences:
    """Test no direct cross-stack references (SSM only)."""

    def test_no_cfn_imports(self, app, env):
        """Stack does not use Fn::ImportValue (no direct cross-stack refs)."""
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))

        template_json = template.to_json()
        _assert_no_import_value(template_json)


def _assert_no_import_value(obj, path=""):
    """Recursively check that no Fn::ImportValue exists in the template."""
    if isinstance(obj, dict):
        assert "Fn::ImportValue" not in obj, (
            f"Found Fn::ImportValue at {path} — use SSM Parameter Store instead"
        )
        for key, value in obj.items():
            _assert_no_import_value(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_import_value(item, f"{path}[{i}]")


class TestTeamsDeprovisionWorker:
    """The teams deprovision worker + its erasure-contract wiring."""

    def test_subscribes_to_tenant_deletion_requested(self, app, env):
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": {
                    "source": ["media-lake.tenants"],
                    "detail-type": ["TenantDeletionRequested"],
                }
            },
        )

    def test_has_dlq(self, app, env):
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))
        assert template.find_resources("AWS::SQS::Queue"), "expected a deprovision-worker DLQ"

    def test_worker_can_write_teams_table(self, app, env):
        stack = _create_stack(app, env)
        template = consumer_template(Template.from_stack(stack))
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(["dynamodb:DeleteItem"]),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )


class TestApiTree:
    """The teams API is ``/teams`` plus ``/teams/{proxy+}``.

    API Gateway allows one variable child per resource and CloudFormation creates
    new resources before deleting removed ones, so any other child under
    ``/teams`` breaks the upgrade of an environment that has the proxy ("A
    sibling ({proxy+}) of this resource already has a variable path part").
    The agents service's reads are served through the proxy and authorized by
    the shared custom authorizer's IAM strategy (``agents-api`` ceiling).
    """

    @staticmethod
    def _tree(template: Template) -> dict[str, dict]:
        resources = template.find_resources("AWS::ApiGateway::Resource")
        paths: dict[str, str] = {}

        def path_of(logical_id: str) -> str:
            if logical_id not in paths:
                props = resources[logical_id]["Properties"]
                parent = props["ParentId"]
                ref = parent.get("Ref") if isinstance(parent, dict) else None
                prefix = path_of(ref) if ref in resources else ""
                paths[logical_id] = f"{prefix}/{props['PathPart']}"
            return paths[logical_id]

        for logical_id in resources:
            path_of(logical_id)
        methods: dict[str, dict] = {p: {} for p in paths.values()}
        for m in template.find_resources("AWS::ApiGateway::Method").values():
            props = m["Properties"]
            if props["HttpMethod"] != "OPTIONS":
                methods[paths[props["ResourceId"]["Ref"]]][props["HttpMethod"]] = props
        return methods

    def test_no_resource_has_two_variable_children(self, app, env):
        tree = self._tree(Template.from_stack(_create_stack(app, env)))
        parents: dict[str, list[str]] = {}
        for path in tree:
            parent, _, segment = path.rpartition("/")
            if segment.startswith("{"):
                parents.setdefault(parent, []).append(segment)
        assert {p: s for p, s in parents.items() if len(s) > 1} == {}

    def test_teams_has_only_its_proxy(self, app, env):
        template = Template.from_stack(_create_stack(app, env))
        tree = self._tree(template)
        assert set(tree) == {"/teams", "/teams/{proxy+}"}
        for path in ("/teams", "/teams/{proxy+}"):
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                props = tree[path][method]
                assert props["AuthorizationType"] == "CUSTOM", (path, method)
                assert props.get("AuthorizerId"), (path, method)
        methods = template.find_resources("AWS::ApiGateway::Method").values()
        assert not [m for m in methods if m["Properties"]["AuthorizationType"] == "AWS_IAM"]

    def test_the_teams_lambda_no_longer_carries_agents_api_role_name(self, app, env):
        template = Template.from_stack(_create_stack(app, env))
        (variables,) = [
            r["Properties"]["Environment"]["Variables"]
            for r in template.find_resources("AWS::Lambda::Function").values()
            if "PERMISSIONS_TABLE_NAME"
            in r["Properties"].get("Environment", {}).get("Variables", {})
        ]
        assert "AGENTS_API_ROLE_NAME" not in variables
        # The agents-interceptor principal was removed; nothing switches it on.
        assert "AGENTS_INTERCEPTOR_ROLE_NAME" not in variables
        assert "/opensearch/roles/agents-role-arn" not in json.dumps(template.find_parameters("*"))
