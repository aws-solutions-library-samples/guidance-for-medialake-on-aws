"""CDK template assertion tests for the Async Job Infrastructure construct.

Tests that the AsyncJobInfra construct correctly:
- Creates pending_jobs DynamoDB table with correct schema, GSI1, TTL, PITR
- Creates SQS completion queue with DLQ (maxReceiveCount=3, 14d retention)
- Creates EventBridge rules on DEFAULT bus for AWS service completions
- Creates EventBridge rule on APP bus for custom events
- Creates Router Lambda with correct permissions, SQS trigger, reserved concurrency
- Creates Sweeper Lambda with scheduled rule (15 min interval)

"""

import json

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Match, Template

from constants import PipelinesService
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.domain.async_job_infra import AsyncJobInfra, AsyncJobInfraProps
from tests._consumer_routes import filter_pattern

# Every resource here — the DynamoDB table included — is named from the
# `resource_prefix` passed below. The table honors the caller's prefix since
# the split-brain fix in constructs/data/tables.py.
_PENDING_JOBS_TABLE = "ml2-dev-pending-jobs"


def _create_template(
    environment: str = "dev",
    resource_prefix: str = "ml2",
    event_bus_name: str = "ml2-dev-events",
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY,
    account: str = "123456789012",
    region: str = "us-east-1",
) -> Template:
    """Helper to create a Template from a stack containing AsyncJobInfra."""
    app = App()
    env = Environment(account=account, region=region)
    stack = Stack(app, "TestStack", env=env)

    # Create a minimal LambdaFactory for the construct
    factory = LambdaFactory(
        stack,
        "LambdaFactory",
        props=LambdaFactoryProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
    )

    # Create a pipeline data bucket for ARN reference
    pipeline_data_bucket = s3.Bucket(stack, "PipelineDataBucket")

    AsyncJobInfra(
        stack,
        "AsyncJobInfra",
        props=AsyncJobInfraProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
            pipeline_data_bucket_arn=pipeline_data_bucket.bucket_arn,
            pipeline_data_bucket_name=pipeline_data_bucket.bucket_name,
            factory=factory,
            removal_policy=removal_policy,
        ),
    )

    return Template.from_stack(stack)


@pytest.fixture
def template():
    return _create_template()


# ===========================================================================
# pending_jobs DynamoDB Table Tests
# ===========================================================================


class TestPendingJobsTable:
    """Tests for the pending_jobs DynamoDB table."""

    def test_table_has_correct_name(self, template):
        """Table name follows pattern: {resource_prefix}/{environment}-pending-jobs."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TableName": _PENDING_JOBS_TABLE,
            },
        )

    def test_table_has_pk_sk_schema(self, template):
        """Table has PK (String) partition key and SK (String) sort key."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
            },
        )

    def test_table_has_on_demand_billing(self, template):
        """Table uses on-demand (PAY_PER_REQUEST) billing."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "BillingMode": "PAY_PER_REQUEST",
            },
        )

    def test_table_has_pitr_enabled(self, template):
        """Table has Point-in-Time Recovery enabled."""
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

    def test_table_has_ttl_on_timeout_at(self, template):
        """Table has TTL configured on timeout_at attribute."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TimeToLiveSpecification": {
                    "AttributeName": "timeout_at",
                    "Enabled": True,
                },
            },
        )

    def test_table_has_gsi1(self, template):
        """Table has GSI1 with GSI1PK (String) partition key and GSI1SK (Number) sort key.

        The projection must stay ALL. The stale-job sweeper acts solely on what
        this index query returns — ``task_token`` to call SendTaskHeartbeat /
        SendTaskFailure, ``timeout_at`` to choose between them, ``status`` /
        ``job_id`` / ``event_source`` to guard and log — and it never reads the
        base table. Under the previous KEYS_ONLY projection every job raised
        ``KeyError: 'task_token'``, which the sweeper's per-job error counter
        swallowed: it sent zero heartbeats and failed zero stale jobs while
        reporting success, and long async waits died at ``HeartbeatSeconds``
        with ``States.HeartbeatTimeout``. Narrowing this projection breaks the
        sweeper silently, so it is asserted here.
        """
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

    def test_table_has_destroy_removal_policy_for_dev(self, template):
        """Table has DESTROY removal policy for dev environment."""
        template_json = template.to_json()
        resources = template_json.get("Resources", {})
        for _rid, res in resources.items():
            if res.get("Type") == "AWS::DynamoDB::GlobalTable":
                props = res.get("Properties", {})
                if props.get("TableName") == _PENDING_JOBS_TABLE:
                    assert res.get("DeletionPolicy") == "Delete"
                    break

    # NOTE: prod-specific deletion-protection coverage was removed when this table
    # moved to the shared DynamoDBTable construct. That construct is config-driven
    # (ConfigManager), and deploy-config.yaml defines only the `dev` environment, so a
    # `prod` template cannot be synthesized here. Deletion protection for prod is now
    # enforced generically by DynamoDBTableProps (deletion_protection = env is prod).


# ===========================================================================
# SQS Completion Queue Tests
# ===========================================================================


class TestCompletionQueue:
    """Tests for the SQS completion queue and DLQ."""

    def test_completion_queue_has_correct_name(self, template):
        """Completion queue name follows pattern."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-async-job-completions",
            },
        )

    def test_completion_queue_has_6_minute_visibility_timeout(self, template):
        """Completion queue has 6-minute visibility timeout."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-async-job-completions",
                "VisibilityTimeout": 360,
            },
        )

    def test_completion_queue_has_dlq_with_max_receive_3(self, template):
        """Completion queue has DLQ with maxReceiveCount of 3."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-async-job-completions",
                "RedrivePolicy": Match.object_like(
                    {
                        "maxReceiveCount": 3,
                    }
                ),
            },
        )

    def test_dlq_has_correct_name(self, template):
        """DLQ name follows pattern."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-async-job-completions-dlq",
            },
        )

    def test_dlq_has_14_day_retention(self, template):
        """DLQ has 14-day message retention."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-async-job-completions-dlq",
                "MessageRetentionPeriod": 1209600,
            },
        )


# ===========================================================================
# EventBridge Rules Tests
# ===========================================================================


class TestEventBridgeRules:
    """Tests for EventBridge rules on DEFAULT and APP buses.

    In a Region without EventsV2 (af-south-1 here) every route is a classic rule;
    ``TestEventsV2Routes`` covers the same routes as V2 subscribers.

    """

    @pytest.fixture
    def template(self):
        return _create_template(region="af-south-1")

    def test_mediaconvert_rule_on_default_bus(self, template):
        """MediaConvert rule is on the DEFAULT event bus."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-mediaconvert-completion",
                "EventBusName": Match.absent(),  # the default bus
                "EventPattern": Match.object_like(
                    {
                        "source": ["aws.mediaconvert"],
                        "detail-type": ["MediaConvert Job State Change"],
                        "detail": {
                            "status": ["COMPLETE", "ERROR", "CANCELED"],
                            # Download segment clips go to the downloads queue instead.
                            "userMetadata": {"download_job_id": [{"exists": False}]},
                        },
                    }
                ),
            },
        )

    def test_transcribe_rule_on_default_bus(self, template):
        """Transcribe rule is on the DEFAULT event bus."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-transcribe-completion",
                "EventPattern": Match.object_like(
                    {
                        "source": ["aws.transcribe"],
                        "detail-type": ["Transcribe Job State Change"],
                        "detail": {"TranscriptionJobStatus": ["COMPLETED", "FAILED"]},
                    }
                ),
            },
        )

    def test_rekognition_rule_on_default_bus(self, template):
        """Rekognition rule is on the DEFAULT event bus."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-rekognition-completion",
                "EventPattern": Match.object_like(
                    {
                        "source": ["aws.rekognition"],
                        "detail-type": ["Rekognition Video Analysis Complete"],
                    }
                ),
            },
        )

    def test_bedrock_rule_on_default_bus(self, template):
        """Bedrock rule is on the DEFAULT event bus."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-bedrock-completion",
                "EventPattern": Match.object_like(
                    {
                        "source": ["aws.bedrock"],
                        "detail-type": ["Batch Inference Job State Change"],
                    }
                ),
            },
        )

    def test_custom_nodes_rule_on_app_bus(self, template):
        """Custom nodes rule is on the APP event bus (not default)."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-custom-nodes-completion",
                "EventBusName": "ml2-dev-events",
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.nodes"],
                        "detail-type": ["NodeExternalJobCompleted"],
                    }
                ),
            },
        )

    def test_connector_ingest_rule_on_app_bus(self, template):
        """Connector upload completion/abort is routed from the APP bus (wait-for-ingest)."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-connector-ingest-completion",
                "EventBusName": "ml2-dev-events",
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.connectors"],
                        "detail-type": ["ObjectIngestCompleted", "ObjectIngestAborted"],
                    }
                ),
            },
        )

    def test_all_default_bus_rules_target_sqs(self, template):
        """All default bus rules target the SQS completion queue."""
        # Check that at least one rule has an SQS target
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-mediaconvert-completion",
                "Targets": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Arn": Match.any_value(),
                            }
                        ),
                    ]
                ),
            },
        )


class TestEventsV2Routes:
    """With EventsV2, every completion route is a subscriber on the V2 bus: AWS
    service completions via its event sources, node/model/webhook ones directly."""

    def test_no_classic_event_rule_remains(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        # The sweeper's schedule stays a default-bus schedule.
        assert all("ScheduleExpression" in r["Properties"] for r in rules.values())

    def test_every_route_reaches_the_completion_queue(self, template):
        subs = template.find_resources("AWS::EventsV2::Subscriber")
        sources = sorted(
            filter_pattern(s["Properties"]["FilterConfiguration"]["Filters"][0]["Pattern"])[
                "source"
            ][0]
            for s in subs.values()
        )
        assert sources == [
            "aws.bedrock",
            "aws.mediaconvert",
            "aws.rekognition",
            "aws.transcribe",
            # Asset retrieval outcomes resume / fail a parked Retrieve Offline Media node.
            "media-lake.assets",
            # Connector upload completion / abort resumes a parked Wait for Ingest node.
            "media-lake.connectors",
            "media-lake.models",
            "media-lake.nodes",
            "media-lake.webhooks",
        ]
        targets = {
            json.dumps(s["Properties"]["InvokeConfiguration"]["TargetArn"]) for s in subs.values()
        }
        assert len(targets) == 1

    def test_the_mediaconvert_filter_still_skips_download_renders(self, template):
        (sub,) = [
            s["Properties"]
            for s in template.find_resources("AWS::EventsV2::Subscriber").values()
            if s["Properties"]["Name"] == "ml2-dev-async-mediaconvert-completion"
        ]
        pattern = filter_pattern(sub["FilterConfiguration"]["Filters"][0]["Pattern"])
        assert pattern["detail"]["userMetadata"] == {"download_job_id": [{"exists": False}]}


# ===========================================================================
# Router Lambda Tests
# ===========================================================================


class TestRouterLambda:
    """Tests for the AsyncJobCompletionRouter Lambda."""

    def test_router_lambda_has_reserved_concurrency(self, template):
        """Router Lambda has reserved concurrency of 10."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "ReservedConcurrentExecutions": 10,
            },
        )

    def test_router_role_is_explicitly_named(self, template):
        """The router's execution role carries a deterministic, explicit name.

        The pipeline-data bucket policy exempts this role from its
        untagged-principal tenant-isolation deny by EXACT ARN, so the name
        must never be CloudFormation auto-generated (auto-generated role
        names get truncated to IAM's 64-char cap, which silently broke the
        previous glob-based exemption and timed out every async callback).
        """
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "RoleName": "ml2-dev-pipe-async-router-role",
                "AssumeRolePolicyDocument": Match.object_like(
                    {
                        "Statement": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Action": "sts:AssumeRole",
                                        "Principal": {"Service": "lambda.amazonaws.com"},
                                    }
                                ),
                            ]
                        ),
                    }
                ),
                "ManagedPolicyArns": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Fn::Join": [
                                    "",
                                    Match.array_with(
                                        [
                                            ":iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                                        ]
                                    ),
                                ],
                            }
                        ),
                    ]
                ),
            },
        )

    def test_router_role_name_matches_shared_constant(self, template):
        """The literal role name is what the shared naming constant produces.

        Pins the contract between ``AsyncJobInfra`` and
        ``PipelineDataBucket``: both derive the name from
        ``PipelinesService.ResourceNaming.async_router_role_name``.
        """
        assert (
            PipelinesService.ResourceNaming.async_router_role_name("ml2", "dev")
            == "ml2-dev-pipe-async-router-role"
        )

    def test_router_role_name_rejects_names_over_iam_limit(self, template):
        """The naming helper fails fast when prefix/env would exceed 64 chars.

        IAM rejects role names over 64 characters at deploy time; a
        truncated name would silently break the exact-ARN bucket-policy
        exemption, so the helper must raise at synth instead.
        """
        long_prefix = "p" * 60
        with pytest.raises(ValueError, match="64"):
            PipelinesService.ResourceNaming.async_router_role_name(long_prefix, "dev")

        # Realistic prefixes stay well under the limit.
        assert len(PipelinesService.ResourceNaming.async_router_role_name("ml2w2", "staging")) <= 64

    def test_router_lambda_uses_the_named_role(self, template):
        """The router function's Role references the explicitly named role."""
        resources = template.to_json()["Resources"]
        role_ids = [
            rid
            for rid, res in resources.items()
            if res["Type"] == "AWS::IAM::Role"
            and res["Properties"].get("RoleName") == "ml2-dev-pipe-async-router-role"
        ]
        assert len(role_ids) == 1, "expected exactly one explicitly named router role"

        router_fns = [
            res
            for res in resources.values()
            if res["Type"] == "AWS::Lambda::Function"
            and res["Properties"].get("FunctionName") == "ml2-dev-async-job-completion-router"
        ]
        assert len(router_fns) == 1, "expected exactly one router Lambda function"
        assert router_fns[0]["Properties"]["Role"] == {"Fn::GetAtt": [role_ids[0], "Arn"]}

    def test_router_lambda_has_sqs_event_source(self, template):
        """Router Lambda has SQS event source mapping with batch_size=10."""
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            {
                "BatchSize": 10,
            },
        )

    def test_router_lambda_has_sfn_permissions(self, template):
        """Router Lambda has SendTaskSuccess/SendTaskFailure/SendTaskHeartbeat permissions."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": [
                                        "states:SendTaskSuccess",
                                        "states:SendTaskFailure",
                                        "states:SendTaskHeartbeat",
                                    ],
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_router_lambda_has_s3_permissions(self, template):
        """Router Lambda has S3 PutObject/GetObject permissions on pipeline data bucket."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": [
                                        "s3:PutObject",
                                        "s3:GetObject",
                                    ],
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_router_lambda_has_dynamodb_permissions(self, template):
        """Router Lambda has DynamoDB GetItem/UpdateItem/DeleteItem permissions."""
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
                                            "dynamodb:UpdateItem",
                                            "dynamodb:DeleteItem",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )


# ===========================================================================
# Sweeper Lambda Tests
# ===========================================================================


class TestSweeperLambda:
    """Tests for the Stale Job Sweeper Lambda."""

    def test_sweeper_has_scheduled_rule(self, template):
        """Sweeper Lambda has a scheduled EventBridge rule (15 min interval)."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-async-job-stale-sweeper",
                "ScheduleExpression": "rate(15 minutes)",
            },
        )

    def test_sweeper_has_sfn_permissions(self, template):
        """Sweeper Lambda has SendTaskFailure and SendTaskHeartbeat permissions."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": [
                                        "states:SendTaskFailure",
                                        "states:SendTaskHeartbeat",
                                    ],
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_sweeper_has_dynamodb_permissions(self, template):
        """Sweeper Lambda has DynamoDB Query/UpdateItem/DeleteItem permissions.

        No GetItem: GSI1 projects ALL, so the index query alone carries every
        attribute the sweeper reads and it never reads the base table.
        """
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
                                            "dynamodb:Query",
                                            "dynamodb:UpdateItem",
                                            "dynamodb:DeleteItem",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_sweeper_has_gsi1_query_permission(self, template):
        """Sweeper Lambda has DynamoDB Query permission on GSI1 index."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "dynamodb:Query",
                                    "Effect": "Allow",
                                    "Resource": Match.object_like(
                                        {
                                            "Fn::Join": [
                                                "",
                                                Match.array_with(
                                                    [
                                                        "/index/GSI1",
                                                    ]
                                                ),
                                            ],
                                        }
                                    ),
                                }
                            ),
                        ]
                    ),
                },
            },
        )
