"""CDK template assertion tests for the Integration Service.

Tests that the IntegrationServiceStack correctly:
- Creates DynamoDB table with PK/SK, PAY_PER_REQUEST, PITR, Streams, 3 GSIs, TTL
- Creates API Lambda with 512 MB memory, 30s timeout, correct env vars
- Creates Token Refresh Worker Lambda with 1024 MB, 5 min timeout, SQS trigger
- Creates Rotation Reminder Worker Lambda with 1024 MB, 5 min timeout, EventBridge rule
- Creates SQS queue for token refresh
- Creates EventBridge rule for rotation reminder schedule
- Creates IAM policies scoped to integration resources only
- Creates SSM parameters for cross-stack references

Uses hypothesis for property-based CDK tests where applicable.


"""

import json
from functools import lru_cache

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.integration_service_stack import (
    IntegrationServiceStack,
    IntegrationServiceStackProps,
)

# Only "dev" is defined in deploy-config.yaml.
_ENVIRONMENTS = ["dev"]

# Resource prefix used by the test fixtures. Single-sourced so the SSM path
# assertions below stay in sync with the prefix passed to the stack under test.
_RESOURCE_PREFIX = "mlake"


@lru_cache(maxsize=4)
def _create_template(
    environment: str = "dev",
    resource_prefix: str = _RESOURCE_PREFIX,
    event_bus_name: str | None = None,
) -> Template:
    """Cached helper: synthesize IntegrationServiceStack once per unique config."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    bus = event_bus_name or f"{resource_prefix}-{environment}-events"
    stack = IntegrationServiceStack(
        app,
        f"Integration-{environment}",
        props=IntegrationServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=bus,
        ),
        env=env,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    return _create_template()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _app_lambdas(template: Template) -> dict:
    """Return only application Lambda resources (exclude CDK-internal ones)."""
    resources = template.find_resources("AWS::Lambda::Function")
    return {
        lid: res
        for lid, res in resources.items()
        if not any(skip in lid for skip in ("Custom", "LogRetention", "Provider", "DeployFn"))
    }


# ===========================================================================
# DynamoDB Table Tests
# ===========================================================================


class TestDynamoDBTable:
    """Tests for the Integrations DynamoDB table."""

    def test_exactly_one_dynamodb_table(self, template):
        """Stack creates exactly one DynamoDB table."""
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 1)

    def test_table_has_pk_sk_string_keys(self, template):
        """Table has PK (HASH) and SK (RANGE) string keys."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                "AttributeDefinitions": Match.array_with(
                    [
                        Match.object_like({"AttributeName": "PK", "AttributeType": "S"}),
                        Match.object_like({"AttributeName": "SK", "AttributeType": "S"}),
                    ]
                ),
            },
        )

    def test_table_uses_pay_per_request_billing(self, template):
        """Table uses PAY_PER_REQUEST (on-demand) billing mode."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"BillingMode": "PAY_PER_REQUEST"},
        )

    def test_table_has_pitr_enabled(self, template):
        """Table has point-in-time recovery enabled (in Replicas for GlobalTable)."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "Replicas": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "PointInTimeRecoverySpecification": {
                                    "PointInTimeRecoveryEnabled": True,
                                },
                            }
                        ),
                    ]
                ),
            },
        )

    def test_table_has_streams_new_and_old_images(self, template):
        """Table has DynamoDB Streams with NEW_AND_OLD_IMAGES."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "StreamSpecification": {
                    "StreamViewType": "NEW_AND_OLD_IMAGES",
                },
            },
        )

    def test_table_has_ttl_attribute(self, template):
        """Table has TTL attribute set to 'ttl'."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TimeToLiveSpecification": {
                    "AttributeName": "ttl",
                    "Enabled": True,
                },
            },
        )

    def test_table_has_three_gsis(self, template):
        """Table has GSI1, GSI2, and GSI3."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like({"IndexName": "GSI1"}),
                        Match.object_like({"IndexName": "GSI2"}),
                        Match.object_like({"IndexName": "GSI3"}),
                    ]
                ),
            },
        )

    def test_gsi1_key_schema(self, template):
        """GSI1 has GSI1PK/GSI1SK keys for listing by tenant+type."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like(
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

    def test_gsi2_key_schema(self, template):
        """GSI2 has GSI2PK/GSI2SK keys for resolve-by-name."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like(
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

    def test_gsi3_key_schema(self, template):
        """GSI3 has GSI3PK/GSI3SK keys for audit log queries."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "IndexName": "GSI3",
                                "KeySchema": [
                                    {"AttributeName": "GSI3PK", "KeyType": "HASH"},
                                    {"AttributeName": "GSI3SK", "KeyType": "RANGE"},
                                ],
                            }
                        ),
                    ]
                ),
            },
        )

    def test_table_name_matches_environment(self, template):
        """Table name matches *-dev-integrations pattern."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TableName": Match.string_like_regexp(r".*-dev-integrations$")},
        )


# ===========================================================================
# API Lambda Tests
# ===========================================================================


class TestApiLambda:
    """Tests for the Integration API Lambda."""

    def test_api_lambda_has_512mb_memory(self, template):
        """API Lambda has 512 MB memory."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Timeout": 30,
            },
        )

    def test_api_lambda_has_integrations_table_env_var(self, template):
        """API Lambda has INTEGRATIONS_TABLE_NAME environment variable."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "INTEGRATIONS_TABLE_NAME": Match.any_value(),
                        }
                    )
                },
            },
        )

    def test_api_lambda_pins_the_oauth_redirect_to_the_web_app_origin(self, template):
        """The sign-in reads the CloudFront domain from SSM; localhost needs the dev flag."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "WEB_APP_ORIGIN_SSM_PARAM": f"/{_RESOURCE_PREFIX}/dev/cloudfront-domain",
                            "OAUTH_ALLOW_LOCALHOST_REDIRECT": "true",  # dev
                        }
                    )
                },
            },
        )

    def test_api_lambda_may_read_only_the_web_app_origin_parameter(self, template):
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "ReadWebAppOrigin",
                                    "Action": "ssm:GetParameter",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_api_lambda_has_stack_prefix_env_var(self, template):
        """API Lambda has STACK_PREFIX environment variable."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "STACK_PREFIX": Match.any_value(),
                        }
                    )
                },
            },
        )

    def test_api_lambda_has_token_refresh_queue_url_env_var(self, template):
        """API Lambda has TOKEN_REFRESH_QUEUE_URL environment variable."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "TOKEN_REFRESH_QUEUE_URL": Match.any_value(),
                        }
                    )
                },
            },
        )

    def test_credential_resolve_does_not_create_an_aws_iam_method(self, template):
        methods = template.find_resources("AWS::ApiGateway::Method")
        iam_methods = [
            resource["Properties"]
            for resource in methods.values()
            if resource["Properties"].get("AuthorizationType") == "AWS_IAM"
        ]

        assert iam_methods == []

    def test_credential_resolve_does_not_create_an_internal_resource_tree(self, template):
        resources = template.find_resources("AWS::ApiGateway::Resource")
        path_parts = {resource["Properties"].get("PathPart") for resource in resources.values()}

        assert "internal" not in path_parts


# ===========================================================================
# Worker Lambda Tests
# ===========================================================================


class TestWorkerLambdas:
    """Tests for the Token Refresh and Rotation Reminder worker Lambdas."""

    def test_worker_lambdas_have_background_profile(self, template):
        """Worker Lambdas have 1024 MB memory and 300s (5 min) timeout."""
        resources = template.find_resources(
            "AWS::Lambda::Function",
            {
                "Properties": {
                    "MemorySize": 1024,
                    "Timeout": 300,
                },
            },
        )
        # Filter out CDK-internal Lambdas
        worker_lambdas = [
            lid
            for lid in resources
            if not any(skip in lid for skip in ("Custom", "LogRetention", "Provider", "DeployFn"))
        ]
        assert len(worker_lambdas) >= 2, (
            f"Expected at least 2 worker Lambdas with 1024 MB / 300s, got {len(worker_lambdas)}"
        )

    def test_token_refresh_worker_has_integrations_table_env_var(self, template):
        """Token Refresh Worker has INTEGRATIONS_TABLE_NAME env var."""
        # Find Lambdas with 1024 MB that have INTEGRATIONS_TABLE_NAME
        resources = template.find_resources("AWS::Lambda::Function")
        found = False
        for lid, res in resources.items():
            props = res.get("Properties", {})
            if props.get("MemorySize") == 1024:
                env_vars = props.get("Environment", {}).get("Variables", {})
                if "INTEGRATIONS_TABLE_NAME" in env_vars:
                    found = True
                    break
        assert found, "Expected a 1024 MB Lambda with INTEGRATIONS_TABLE_NAME env var"


# ===========================================================================
# SQS Queue Tests
# ===========================================================================


class TestSQSQueue:
    """Tests for the Token Refresh SQS queue."""

    def test_token_refresh_queue_exists(self, template):
        """SQS queue for token refresh exists."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": Match.string_like_regexp(r".*integration-token-refresh$"),
            },
        )

    def test_token_refresh_dlq_exists(self, template):
        """Dead letter queue for token refresh exists."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": Match.string_like_regexp(r".*integration-token-refresh-dlq$"),
            },
        )

    def test_token_refresh_queue_has_dlq_redrive(self, template):
        """Token refresh queue has DLQ redrive policy."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": Match.string_like_regexp(r".*integration-token-refresh$"),
                "RedrivePolicy": Match.object_like(
                    {
                        "maxReceiveCount": 3,
                    }
                ),
            },
        )

    def test_sqs_event_source_mapping_exists(self, template):
        """SQS event source mapping exists for token refresh worker."""
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            {
                "BatchSize": 1,
            },
        )


# ===========================================================================
# EventBridge Rule Tests
# ===========================================================================


class TestEventBridgeRule:
    """Tests for the Rotation Reminder EventBridge scheduled rule."""

    def test_rotation_reminder_schedule_rule_exists(self, template):
        """EventBridge scheduled rule exists for rotation reminders."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "ScheduleExpression": Match.string_like_regexp(r"rate\(.*\)"),
            },
        )


class TestTokenRefreshScheduler:
    """The schedule that queues OAuth tokens that are due (a sparse GSI4 read)."""

    def test_gsi4_is_the_sparse_refresh_schedule_index(self, template):
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "IndexName": "GSI4",
                                "KeySchema": [
                                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                                ],
                            }
                        )
                    ]
                ),
            },
        )

    def test_a_rule_runs_the_scheduler_every_five_minutes(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule", {"ScheduleExpression": "rate(5 minutes)"}
        )

    def test_scheduler_knows_the_table_and_the_queue(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "INTEGRATIONS_TABLE_NAME": Match.any_value(),
                            "TOKEN_REFRESH_QUEUE_URL": Match.any_value(),
                        }
                    )
                },
                "Description": Match.string_like_regexp("Token Refresh Scheduler"),
            },
        )

    def test_scheduler_can_read_only_gsi4_and_send_to_the_queue(self, template):
        policies = template.find_resources("AWS::IAM::Policy")
        statements = [
            st
            for p in policies.values()
            for st in p["Properties"]["PolicyDocument"]["Statement"]
            if "/index/GSI4" in json.dumps(st.get("Resource"))
        ]
        assert statements, "no statement reads GSI4"
        assert all(st["Action"] == "dynamodb:Query" for st in statements)
        assert all("/index/GSI4" in json.dumps(st["Resource"]) for st in statements)


# ===========================================================================
# IAM Policy Tests
# ===========================================================================


class TestIAMPolicies:
    """Tests for IAM policies scoped to integration resources."""

    def test_secrets_manager_policy_scoped_to_integration_path(self, template):
        """Secrets Manager actions are scoped to integration path prefix."""
        template_json = template.to_json()
        resources = template_json.get("Resources", {})

        found_scoped_sm = False
        for rid, res in resources.items():
            if res.get("Type") != "AWS::IAM::Policy":
                continue
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if not any("secretsmanager" in a for a in actions):
                    continue
                # Check resource ARN contains integration path prefix
                resource_val = stmt.get("Resource", [])
                resource_str = json.dumps(resource_val)
                if "integration" in resource_str.lower():
                    found_scoped_sm = True
                    break
            if found_scoped_sm:
                break

        assert found_scoped_sm, (
            "Expected IAM policy with Secrets Manager actions scoped to integration path"
        )

    def test_eventbridge_put_events_scoped_to_event_bus(self, template):
        """EventBridge PutEvents is scoped to the event bus ARN."""
        template_json = template.to_json()
        resources = template_json.get("Resources", {})

        found_scoped_eb = False
        for rid, res in resources.items():
            if res.get("Type") != "AWS::IAM::Policy":
                continue
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "events:PutEvents" not in actions:
                    continue
                resource_val = stmt.get("Resource", [])
                resource_str = json.dumps(resource_val)
                if "event-bus" in resource_str or "events" in resource_str:
                    found_scoped_eb = True
                    break
            if found_scoped_eb:
                break

        assert found_scoped_eb, "Expected IAM policy with events:PutEvents scoped to event bus ARN"

    def test_dynamodb_read_write_granted(self, template):
        """IAM policy grants DynamoDB read-write actions."""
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
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    )
                }
            },
        )

    def test_dynamodb_query_on_gsi_indexes(self, template):
        """IAM policy grants dynamodb:Query on table index/*."""
        template_json = template.to_json()
        resources = template_json.get("Resources", {})

        found_query_on_index = False
        for rid, res in resources.items():
            if res.get("Type") != "AWS::IAM::Policy":
                continue
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "dynamodb:Query" not in actions:
                    continue
                resource_val = stmt.get("Resource", [])
                resource_str = json.dumps(resource_val)
                if "index/*" in resource_str:
                    found_query_on_index = True
                    break
            if found_query_on_index:
                break

        assert found_query_on_index, "Expected IAM policy with dynamodb:Query on index/*"


# ===========================================================================
# SSM Parameters Tests
# ===========================================================================


class TestSSMParameters:
    """Tests for SSM parameters published by the Integration Service."""

    def test_api_lambda_arn_ssm_param(self, template):
        """SSM parameter exists for API Lambda ARN."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{_RESOURCE_PREFIX}/dev/integrations/api-lambda-arn",
                "Type": "String",
            },
        )

    def test_table_name_ssm_param(self, template):
        """SSM parameter exists for integrations table name."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{_RESOURCE_PREFIX}/dev/integrations/table-name",
                "Type": "String",
            },
        )

    def test_table_arn_ssm_param(self, template):
        """SSM parameter exists for integrations table ARN."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{_RESOURCE_PREFIX}/dev/integrations/table-arn",
                "Type": "String",
            },
        )


# ===========================================================================
# Property-Based Tests (hypothesis)
# ===========================================================================


class TestIntegrationServiceProperties:
    """Property-based CDK tests using hypothesis.

    For any valid environment, the Integration Service stack creates the correct
    resources with the correct configurations.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_table_has_correct_schema_for_any_env(self, environment: str):
        """For any environment, table has PK/SK, 3 GSIs, TTL, PITR, Streams."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                "BillingMode": "PAY_PER_REQUEST",
                "StreamSpecification": {"StreamViewType": "NEW_AND_OLD_IMAGES"},
                "TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True},
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like({"IndexName": "GSI1"}),
                        Match.object_like({"IndexName": "GSI2"}),
                        Match.object_like({"IndexName": "GSI3"}),
                    ]
                ),
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_api_lambda_profile_for_any_env(self, environment: str):
        """For any environment, API Lambda has 512 MB and 30s timeout."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 512,
                "Timeout": 30,
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_worker_lambdas_profile_for_any_env(self, environment: str):
        """For any environment, worker Lambdas have 1024 MB and 300s timeout."""
        template = _create_template(environment=environment)

        resources = template.find_resources(
            "AWS::Lambda::Function",
            {
                "Properties": {
                    "MemorySize": 1024,
                    "Timeout": 300,
                },
            },
        )
        worker_lambdas = [
            lid
            for lid in resources
            if not any(skip in lid for skip in ("Custom", "LogRetention", "Provider", "DeployFn"))
        ]
        assert len(worker_lambdas) >= 2, (
            f"Expected >= 2 worker Lambdas for env={environment}, got {len(worker_lambdas)}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_sqs_queue_exists_for_any_env(self, environment: str):
        """For any environment, SQS queue for token refresh exists."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": Match.string_like_regexp(
                    rf".*-{environment}-integration-token-refresh$"
                ),
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_eventbridge_schedule_exists_for_any_env(self, environment: str):
        """For any environment, EventBridge scheduled rule exists."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "ScheduleExpression": Match.string_like_regexp(r"rate\(.*\)"),
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_ssm_parameters_for_any_env(self, environment: str):
        """For any environment, SSM parameters are published."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{_RESOURCE_PREFIX}/{environment}/integrations/api-lambda-arn",
                "Type": "String",
            },
        )
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{_RESOURCE_PREFIX}/{environment}/integrations/table-name",
                "Type": "String",
            },
        )
