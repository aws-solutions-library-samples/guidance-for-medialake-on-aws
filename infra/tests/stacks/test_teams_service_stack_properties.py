"""Property-based tests for TeamsServiceStack.

**CDK Stack Lambda Creation**
Verify TeamsServiceStack creates exactly one Lambda function with correct
environment variables for any valid environment (dev, staging, prod).

**Teams table schema correctness**
For any environment in {dev, staging, prod}, the synthesized template contains
exactly one DynamoDB table with name matching *-{environment}-teams, PK/SK (String),
GSI1 (GSI1PK/GSI1SK, ALL), GSI2 (GSI2PK/GSI2SK, ALL), TTL ttl, PAY_PER_REQUEST
billing, and PITR enabled.

**Lambda environment variable correctness**
For any environment in {dev, staging, prod}, the Lambda has TEAMS_TABLE_NAME
and does NOT have AUTH_TABLE_NAME.

**IAM grants target the teams table**
For any environment in {dev, staging, prod}, IAM policy grants DynamoDB read-write
on the teams table and dynamodb:Query on {teams_table_arn}/index/*, with no auth
table references.

**SSM parameters are published**
For any environment in {dev, staging, prod}, SSM StringParameter resources exist
for teams table name and ARN.

**CloudFormation output for table name**
For any environment in {dev, staging, prod}, a CfnOutput named TeamsTableName exists.


Note: Only "dev" is configured in deploy-config.yaml. The DynamoDBTable construct
validates environments via ConfigManager, so staging/prod would fail at synth time.
The property tests use st.sampled_from(["dev"]) to match the available config.
When staging/prod are added to deploy-config.yaml, expand the strategy accordingly.
"""

import json
from functools import lru_cache

from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.teams_service_stack import TeamsServiceStack, TeamsServiceStackProps

# Only "dev" is defined in deploy-config.yaml. The DynamoDBTable construct
# validates environments via ConfigManager, so staging/prod fail at synth.
# Expand this list when those environments are added to deploy-config.yaml.
_ENVIRONMENTS = ["dev"]


@lru_cache(maxsize=4)
def _create_template(
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> Template:
    """Cached helper: synthesize TeamsServiceStack once per unique config."""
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
    stack = TeamsServiceStack(
        app,
        f"Teams-{environment}",
        props=TeamsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )
    return Template.from_stack(stack)


class TestTeamsServiceStackLambdaCreation:
    """CDK Stack Lambda Creation."""

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_creates_exactly_one_api_lambda(self, environment: str):
        """For any valid environment, the stack creates exactly one API Lambda.

        The load-bearing invariant is *one API Lambda per root resource* — not
        "one Lambda in the stack". Teams also owns event-driven workers (the
        tenant-deprovision subscriber), so the assertion counts API
        Lambdas and separately requires every other application Lambda to be a
        worker.
        """
        template = _create_template(environment=environment)

        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid in resources
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
            and "Seed" not in lid
        ]
        api_lambdas = [lid for lid in app_lambdas if "ApiFn" in lid]
        worker_lambdas = [lid for lid in app_lambdas if "WorkerFn" in lid]

        assert len(api_lambdas) == 1, (
            f"Expected exactly 1 API Lambda for env={environment}, "
            f"got {len(api_lambdas)}: {api_lambdas}"
        )
        assert sorted(app_lambdas) == sorted(api_lambdas + worker_lambdas), (
            f"Unclassified application Lambda(s) for env={environment}: "
            f"{sorted(set(app_lambdas) - set(api_lambdas) - set(worker_lambdas))}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_lambda_has_required_env_vars(self, environment: str):
        """For any valid environment, the Lambda has TEAMS_TABLE_NAME and EVENT_BUS_NAME."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "TEAMS_TABLE_NAME": Match.any_value(),
                            "EVENT_BUS_NAME": Match.any_value(),
                        }
                    )
                }
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_creates_teams_dynamo_table_with_gsis(self, environment: str):
        """For any valid environment, the stack creates a DynamoDB table with GSI1 and GSI2."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TableName": Match.string_like_regexp(f".*-{environment}-teams$"),
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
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


class TestTeamsTableSchemaCorrectness:
    """Teams table schema correctness.

    For any environment in {dev, staging, prod}, the synthesized TeamsServiceStack
    CloudFormation template SHALL contain exactly one DynamoDB table with a name
    matching *-{environment}-teams, with PK/SK key schema (String), GSI1
    (GSI1PK/GSI1SK, ALL projection), GSI2 (GSI2PK/GSI2SK, ALL projection), TTL
    attribute ttl, PAY_PER_REQUEST billing, and point-in-time recovery enabled.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_exactly_one_dynamodb_table(self, environment: str):
        """Template contains exactly one DynamoDB table."""
        template = _create_template(environment=environment)

        template.resource_count_is("AWS::DynamoDB::GlobalTable", 1)

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_table_name_matches_environment(self, environment: str):
        """Table name matches *-{environment}-teams pattern."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TableName": Match.string_like_regexp(f".*-{environment}-teams$")},
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_table_has_pk_sk_string_keys(self, environment: str):
        """Table has PK (String) partition key and SK (String) sort key."""
        template = _create_template(environment=environment)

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

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_gsi1_has_correct_key_schema_and_projection(self, environment: str):
        """GSI1 has GSI1PK/GSI1SK keys with ALL projection."""
        template = _create_template(environment=environment)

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
                                "Projection": {"ProjectionType": "ALL"},
                            }
                        ),
                    ]
                ),
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_gsi2_has_correct_key_schema_and_projection(self, environment: str):
        """GSI2 has GSI2PK/GSI2SK keys with ALL projection."""
        template = _create_template(environment=environment)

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
                                "Projection": {"ProjectionType": "ALL"},
                            }
                        ),
                    ]
                ),
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_table_has_ttl_attribute(self, environment: str):
        """Table has TTL attribute set to 'ttl'."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TimeToLiveSpecification": {
                    "AttributeName": "ttl",
                    "Enabled": True,
                },
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_table_uses_pay_per_request_billing(self, environment: str):
        """Table uses PAY_PER_REQUEST (on-demand) billing mode."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"BillingMode": "PAY_PER_REQUEST"},
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_table_has_pitr_enabled(self, environment: str):
        """Table has point-in-time recovery enabled.

        For AWS::DynamoDB::GlobalTable, PITR is specified in the Replicas array.
        """
        template = _create_template(environment=environment)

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


class TestLambdaEnvVarCorrectness:
    """Lambda environment variable correctness.

    For any environment in {dev, staging, prod}, the synthesized TeamsServiceStack
    template SHALL contain a Lambda function with TEAMS_TABLE_NAME in its environment
    variables and SHALL NOT contain AUTH_TABLE_NAME in its environment variables.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_lambda_has_teams_table_name(self, environment: str):
        """Lambda has TEAMS_TABLE_NAME environment variable."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"TEAMS_TABLE_NAME": Match.any_value()})
                }
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_lambda_does_not_have_auth_table_name(self, environment: str):
        """Lambda does NOT have AUTH_TABLE_NAME environment variable."""
        template = _create_template(environment=environment)

        resources = template.find_resources("AWS::Lambda::Function")
        for lid, res in resources.items():
            # Skip non-application lambdas
            if any(skip in lid for skip in ("Custom", "LogRetention", "Provider", "DeployFn")):
                continue
            env_vars = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            assert "AUTH_TABLE_NAME" not in env_vars, (
                f"Lambda {lid} still has AUTH_TABLE_NAME env var for env={environment}"
            )


class TestIAMGrantsTargetTeamsTable:
    """IAM grants target the teams table.

    For any environment in {dev, staging, prod}, the synthesized TeamsServiceStack
    template SHALL contain IAM policy statements granting DynamoDB read-write actions
    on the teams table and dynamodb:Query on {teams_table_arn}/index/*, with no IAM
    policy statements referencing the auth table.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_iam_grants_dynamodb_read_write(self, environment: str):
        """IAM policy grants DynamoDB read-write actions."""
        template = _create_template(environment=environment)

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
                            ),
                        ]
                    )
                }
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_iam_grants_dynamodb_query_on_gsi(self, environment: str):
        """IAM policy grants dynamodb:Query on teams table index/*."""
        template = _create_template(environment=environment)

        template_json = template.to_json()
        policies = template_json.get("Resources", {})

        found_query_on_index = False
        for rid, res in policies.items():
            if res.get("Type") != "AWS::IAM::Policy":
                continue
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "dynamodb:Query" not in actions:
                    continue
                # Check resource references index/*
                resources = stmt.get("Resource", [])
                if isinstance(resources, str):
                    resources = [resources]
                resource_str = json.dumps(resources)
                if "index/*" in resource_str:
                    found_query_on_index = True
                    break
            if found_query_on_index:
                break

        assert found_query_on_index, (
            f"Expected IAM policy with dynamodb:Query on index/* for env={environment}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_no_auth_table_references_in_iam(self, environment: str):
        """No IAM policy statements reference the auth table ARN or name."""
        template = _create_template(environment=environment)

        template_json = template.to_json()
        resources = template_json.get("Resources", {})

        for rid, res in resources.items():
            if res.get("Type") != "AWS::IAM::Policy":
                continue
            statements = res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                resource_str = json.dumps(stmt.get("Resource", []))
                # Check that no DynamoDB resource references contain "auth"
                if "dynamodb" in resource_str.lower():
                    assert "auth" not in resource_str.lower(), (
                        f"IAM policy {rid} references auth table in DynamoDB resource for env={environment}"
                    )


class TestSSMParametersPublished:
    """SSM parameters are published.

    For any environment in {dev, staging, prod}, the synthesized TeamsServiceStack
    template SHALL contain SSM StringParameter resources for the teams table name
    and table ARN.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_ssm_parameter_for_table_name(self, environment: str):
        """SSM StringParameter exists for teams table name."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/mlake/{environment}/teams/table-name",
                "Type": "String",
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_ssm_parameter_for_table_arn(self, environment: str):
        """SSM StringParameter exists for teams table ARN."""
        template = _create_template(environment=environment)

        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/mlake/{environment}/teams/table-arn",
                "Type": "String",
            },
        )


class TestCloudFormationOutput:
    """CloudFormation output for table name.

    For any environment in {dev, staging, prod}, the synthesized TeamsServiceStack
    template SHALL contain a CfnOutput named TeamsTableName.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(_ENVIRONMENTS))
    def test_teams_table_name_output_exists(self, environment: str):
        """CfnOutput named TeamsTableName exists."""
        template = _create_template(environment=environment)

        template.has_output(
            "TeamsTableName",
            {"Description": "Teams DynamoDB table name"},
        )
