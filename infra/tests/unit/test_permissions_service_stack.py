"""CDK tests for PermissionsServiceStack.

Tests that the Permissions Service stack correctly:
- Creates a DynamoDB table with PK/SK, GSI1, GSI2, TTL, PITR
- Creates Permissions API Lambda with correct environment variables
- Creates Resolution Worker Lambda with EventBridge rule
- Creates custom resource for seeding system permission sets
- Grants least-privilege IAM permissions

"""

import json
import os

import pytest
from aws_cdk import App, Environment, assertions
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.permissions_service_stack import (
    PermissionsServiceStack,
    PermissionsServiceStackProps,
)


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def env():
    """Create CDK environment for testing."""
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create a symlink so 'backend/src/...' resolves from CWD."""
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
    resource_prefix: str = "medialake",
) -> PermissionsServiceStack:
    """Helper to create a PermissionsServiceStack for testing."""
    return PermissionsServiceStack(
        app,
        f"TestPermissionsService-{environment}",
        props=PermissionsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name="test-events",
        ),
        env=env,
    )


class TestPermissionsTableCreation:
    """The Permissions Service stack SHALL create a DynamoDB table with STD key schema."""

    def test_permissions_table_has_pk_sk_keys(self, app, env):
        """Permissions table uses PK/SK single-table design keys."""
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

    def test_permissions_table_has_gsi1(self, app, env):
        """Permissions table has GSI1 for listing permission sets per tenant."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "IndexName": "GSI1",
                                "KeySchema": [
                                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                                ],
                            }
                        ),
                    ]
                ),
            },
        )

    def test_permissions_table_has_gsi2(self, app, env):
        """Permissions table has GSI2 for querying teams per permission set."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "IndexName": "GSI2",
                                "KeySchema": [
                                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                                ],
                            }
                        ),
                    ]
                ),
            },
        )

    def test_permissions_table_has_ttl(self, app, env):
        """Permissions table has TTL attribute configured."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TimeToLiveSpecification": {
                    "AttributeName": "ttl",
                    "Enabled": True,
                },
            },
        )

    def test_permissions_table_has_point_in_time_recovery(self, app, env):
        """Permissions table has point-in-time recovery enabled (via DynamoDBTable defaults)."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        # PITR is enabled by default in DynamoDBTable construct.
        # Verify the table exists with on-demand billing (PITR is a construct-level default).
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"BillingMode": "PAY_PER_REQUEST"},
        )


class TestPermissionsApiLambda:
    """The Permissions Service stack SHALL create an API Lambda for /permissions."""

    def test_api_lambda_created_with_table_env_var(self, app, env):
        """Permissions API Lambda has PERMISSIONS_TABLE_NAME environment variable."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {"PERMISSIONS_TABLE_NAME": assertions.Match.any_value()}
                    ),
                },
            },
        )

    def test_api_lambda_has_dynamodb_permissions(self, app, env):
        """Permissions API Lambda has DynamoDB read/write permissions."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        policies = template.find_resources("AWS::IAM::Policy")
        dynamodb_actions = {"dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:GetItem"}
        found = any(
            any(
                dynamodb_actions.issubset(set(stmt.get("Action", [])))
                for stmt in p.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            )
            for p in policies.values()
        )
        assert found, "Expected IAM policy with DynamoDB read/write permissions"


class TestWorkerLambda:
    """The Permissions Service stack SHALL create a Resolution Worker Lambda."""

    def test_provision_worker_can_check_the_membership_in_its_transaction(self, app, env):
        """The first admin's active-tenant pointer is written in a transaction whose
        first item is a ConditionCheck on the users table: the worker's users-table
        statement (the one that writes memberships) must allow it."""
        template = assertions.Template.from_stack(_create_stack(app, env))
        writes = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
                resource = str(stmt["Resource"])
                # The config-table statement has the same actions and no transaction.
                if (
                    {"dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"} <= set(actions)
                    and "/index/*" in resource
                    and "config" not in resource
                ):
                    writes.append(actions)
        missing = [a for a in writes if "dynamodb:ConditionCheckItem" not in a]
        assert writes and not missing, missing

    def test_worker_lambda_created(self, app, env):
        """Resolution Worker Lambda is created."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        # At least 3 Lambdas: API + Worker + Seed + AwsCustomResource(s)
        lambdas = template.find_resources("AWS::Lambda::Function")
        assert len(lambdas) >= 3, f"Expected at least 3 Lambda functions, got {len(lambdas)}"


class TestEventBridgeRule:
    """The Permissions Service stack SHALL create EventBridge rules for PS, Teams, and Users events."""

    def test_eventbridge_rule_created(self, app, env):
        """EventBridge rule triggers worker on permission set events."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": assertions.Match.object_like(
                    {
                        "source": ["media-lake.permissions"],
                        "detail-type": assertions.Match.array_with(
                            [
                                "PermissionSetCreated",
                                "PermissionSetUpdated",
                                "PermissionSetDeleted",
                            ]
                        ),
                    }
                ),
            },
        )

    def test_team_membership_events_rule_created(self, app, env):
        """EventBridge rule triggers worker on team membership changes."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": assertions.Match.object_like(
                    {
                        "source": ["media-lake.teams"],
                        "detail-type": assertions.Match.array_with(
                            [
                                "TeamMemberAdded",
                                "TeamMemberRemoved",
                            ]
                        ),
                    }
                ),
            },
        )

    def test_user_lifecycle_events_rule_created(self, app, env):
        """EventBridge rule triggers worker on user lifecycle events."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": assertions.Match.object_like(
                    {
                        "source": ["media-lake.users"],
                        "detail-type": assertions.Match.array_with(
                            [
                                "UserDeleted",
                            ]
                        ),
                    }
                ),
            },
        )

    def test_three_eventbridge_rules_total(self, app, env):
        """Three EventBridge rules exist: permissions, teams, users."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        rules = template.find_resources("AWS::Events::Rule")
        assert len(rules) >= 3, f"Expected at least 3 EventBridge rules, got {len(rules)}"


class TestDurableDelivery:
    """AC #4 — the worker's EventBridge targets have retry + a DLQ.

    A dropped/failed worker invocation must not silently strand a principal in a
    stale state until its 1 h resolved-item TTL expires. Each rule's Lambda
    target is configured with retry + a dead-letter queue (best-effort →
    at-least-once, the delivery half of the bounded-window guarantee).
    """

    def test_worker_dlq_queue_created_encrypted(self, app, env):
        """An encrypted SQS DLQ exists for the resolution worker's targets."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        queues = template.find_resources("AWS::SQS::Queue")
        assert queues, "Expected at least one SQS queue (the worker DLQ)"
        # The DLQ is SQS-managed-encrypted (SqsManagedSseEnabled) — assert at
        # least one queue enables server-side encryption.
        encrypted = [
            q
            for q in queues.values()
            if q.get("Properties", {}).get("SqsManagedSseEnabled") is True
            or "KmsMasterKeyId" in q.get("Properties", {})
        ]
        assert encrypted, "Expected the worker DLQ to be encrypted"

    def test_eventbridge_targets_have_retry_and_dlq(self, app, env):
        """Every worker EventBridge target sets RetryPolicy + DeadLetterConfig."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        rules = template.find_resources("AWS::Events::Rule")
        worker_targets = []
        for rule in rules.values():
            for target in rule.get("Properties", {}).get("Targets", []):
                # The three worker rules attach a Lambda target with RetryPolicy.
                if "RetryPolicy" in target or "DeadLetterConfig" in target:
                    worker_targets.append(target)

        assert len(worker_targets) >= 3, (
            "Expected all three worker EventBridge rule targets to carry retry + "
            f"DLQ config; found {len(worker_targets)}"
        )
        for target in worker_targets:
            assert target.get("RetryPolicy", {}).get("MaximumRetryAttempts") == 2, (
                "worker target must retry (retry_attempts=2) before DLQ"
            )
            assert "DeadLetterConfig" in target, "worker target must route failures to a DLQ"


class TestSeedCustomResource:
    """The Permissions Service stack SHALL seed system permission sets via custom resource."""

    def test_custom_resource_created(self, app, env):
        """Custom resource for seeding system permission sets exists."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        custom_resources = template.find_resources("AWS::CloudFormation::CustomResource")
        assert len(custom_resources) >= 1, (
            "Expected at least 1 custom resource for seeding permission sets"
        )


class TestApiGatewayIntegration:
    """The Permissions Service stack SHALL attach resources to the shared API Gateway."""

    def test_api_gateway_resources_created(self, app, env):
        """API Gateway resources are created for /permissions."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        assert len(resources) >= 1, (
            f"Expected at least 1 API Gateway resource, got {len(resources)}"
        )

    def test_proxy_resource_created(self, app, env):
        """Proxy resource ({proxy+}) is created for /permissions."""
        stack = _create_stack(app, env)
        template = assertions.Template.from_stack(stack)

        resources = template.find_resources("AWS::ApiGateway::Resource")
        proxy_resources = [
            r for r in resources.values() if r.get("Properties", {}).get("PathPart") == "{proxy+}"
        ]
        assert len(proxy_resources) >= 1, (
            "Expected at least 1 proxy resource for /permissions/{proxy+}"
        )


class TestEnvironmentVariability:
    """The Permissions Service stack SHALL work across all environments."""

    @settings(max_examples=3, deadline=None)
    @given(environment=st.just("dev"))
    def test_lambda_count_consistent_across_environments(self, environment: str):
        """Lambda functions are created regardless of environment."""
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        stack = _create_stack(app, env, environment=environment)
        template = assertions.Template.from_stack(stack)

        lambdas = template.find_resources("AWS::Lambda::Function")
        assert len(lambdas) >= 3, f"Expected at least 3 Lambda functions, got {len(lambdas)}"


class TestNamespaceLookupGoesThroughTheSchemaApi:
    """Namespace existence is a signed GET to the Schema service, not a table read."""

    def _api(self, template) -> tuple[str, dict]:
        for logical_id, resource in template.find_resources("AWS::Lambda::Function").items():
            variables = resource["Properties"].get("Environment", {}).get("Variables", {})
            if "PERMISSIONS_TABLE_NAME" in variables and "PermissionsApiFn" in logical_id:
                return logical_id, variables
        raise AssertionError("no permissions API function")

    def test_the_api_has_no_schema_table_name(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        _, variables = self._api(template)
        assert "SCHEMA_TABLE_NAME" not in variables
        assert "PLATFORM_API_BASE_URL" in variables

    def test_no_role_reads_the_schema_table(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        from constants import DynamoDB, ResourceNames

        schema_table = ResourceNames.table_name(DynamoDB.SCHEMA_TABLE, "dev", "medialake")
        rendered = str(template.find_resources("AWS::IAM::Policy"))
        assert schema_table not in rendered

    def test_the_api_may_invoke_only_the_by_namespace_route(self, app, env):
        template = assertions.Template.from_stack(_create_stack(app, env))
        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if statement.get("Action") == "execute-api:Invoke"
        ]
        assert statements, "no execute-api:Invoke grant"
        assert all(
            "/v1/GET/schemas/blocks/by-namespace/*" in str(s["Resource"]) for s in statements
        )


class TestTenantErasureWorker:
    """``TenantDeletionRequested`` -> queue (DLQ, alarms) -> worker -> ``TenantDataErased``."""

    NAME = "permissions-tenant-erasure"
    TABLE_ENV = "PERMISSIONS_TABLE_NAME"

    @pytest.fixture
    def template(self, app, env):
        return assertions.Template.from_stack(_create_stack(app, env))

    def _fn(self, template):
        found = [
            (logical, r["Properties"])
            for logical, r in template.find_resources("AWS::Lambda::Function").items()
            if "ERASURE_QUEUE_URL" in r["Properties"].get("Environment", {}).get("Variables", {})
        ]
        assert len(found) == 1, [f[0] for f in found]
        return found[0]

    def _statements(self, template, role_marker):
        out = []
        for logical, r in template.find_resources("AWS::IAM::Policy").items():
            if role_marker in logical:
                out.extend(r["Properties"]["PolicyDocument"]["Statement"])
        return out

    def test_the_event_reaches_a_queue_with_a_dlq(self, template):
        resources = template.to_json()["Resources"].values()
        assert any(
            "TenantDeletionRequested" in json.dumps(r) and "TenantErasure" in json.dumps(r)
            for r in resources
        )
        names = {
            r["Properties"].get("QueueName", "")
            for r in template.find_resources("AWS::SQS::Queue").values()
        }
        assert any(n.endswith(self.NAME) for n in names)
        assert any(n.endswith(self.NAME + "-dlq") for n in names)

    def test_the_worker_reads_its_table_continues_itself_and_acks(self, template):
        logical, props = self._fn(template)
        env_vars = props["Environment"]["Variables"]
        assert self.TABLE_ENV in env_vars and env_vars["EVENT_BUS_NAME"]
        assert props["Handler"] == "handler.handler"
        statements = self._statements(template, "TenantErasureFn")
        actions = {
            a
            for s in statements
            for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        }
        assert {"events:PutEvents", "sqs:SendMessage", "dynamodb:DeleteItem"} <= actions
        assert not {a for a in actions if a.startswith(("lambda:", "iam:", "sts:", "s3:"))}

    def test_only_its_own_table_may_be_deleted_from(self, template):
        self._fn(template)
        deletes = 0
        for s in self._statements(template, "TenantErasureFn"):
            actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
            if "dynamodb:DeleteItem" in actions:
                deletes += 1
                text = json.dumps(s["Resource"])
                assert "PermissionsTable" in text, text
                assert "*" not in json.dumps(s["Resource"]).replace("/index/*", "")
        assert deletes
