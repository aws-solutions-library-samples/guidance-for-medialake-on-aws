"""CDK assertion tests for ModelsServiceStack.

Tests that the ModelsServiceStack correctly:
- Creates 2 DynamoDB tables (catalog with Streams, invocations with sparse SweepIndex+TTL)
- Creates 7 Node.js Lambdas (Node.js 24, ARM64, index.handler)
- Creates 1 Python Lambda (Python 3.13, ARM64, handler.handler, 1024 MB)
- Attaches Powertools layer on Node.js Lambdas
- Attaches OpenSearch + shared-utilities layers on Python Lambda
- Lambda code from S3 (Node.js) and from asset (Python)
- Environment variables on Lambdas
- Bedrock IAM policy statements
- FGAC role for search indexer
- DynamoDB Streams event source mapping for search indexer
- SQS queue with DLQ (maxReceiveCount=3, visibility timeout 960s)
- EventBridge scheduled rule (cron 03:00 UTC)
- API Gateway integration for models resource
- ApiDeploymentTrigger custom resource

"""

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.models_service_stack import ModelsServiceStack, ModelsServiceStackProps
from tests._consumer_routes import consumer_template


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> Template:
    """Synthesize a ModelsServiceStack and return its Template."""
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
    stack = ModelsServiceStack(
        app,
        f"Models-{environment}",
        props=ModelsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


# ---------------------------------------------------------------------------
# DynamoDB Tables
# ---------------------------------------------------------------------------


class TestDynamoDBTables:
    """Test DynamoDB table creation and configuration."""

    def test_two_tables_created(self, template):
        """Stack creates exactly 2 DynamoDB tables (catalog + invocations)."""
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 2)

    def test_catalog_table_has_pk_sk(self, template):
        """Catalog table has PK (HASH) and SK (RANGE) key schema."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
            },
        )

    def test_catalog_table_has_streams_new_and_old_images(self, template):
        """Catalog table has DynamoDB Streams with NEW_AND_OLD_IMAGES."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "StreamSpecification": {
                    "StreamViewType": "NEW_AND_OLD_IMAGES",
                },
            },
        )

    def test_invocations_table_has_sparse_sweep_index(self, template):
        """Invocations table has the sparse SweepIndex the stale-job sweeper Queries."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "IndexName": "SweepIndex",
                                "KeySchema": [
                                    {"AttributeName": "SWEEP_PK", "KeyType": "HASH"},
                                    {"AttributeName": "SWEEP_SK", "KeyType": "RANGE"},
                                ],
                                "Projection": Match.object_like(
                                    {
                                        "ProjectionType": "INCLUDE",
                                        "NonKeyAttributes": Match.array_with(
                                            ["tenantId", "jobId", "deadlineAt", "leaseUntil"]
                                        ),
                                    }
                                ),
                            }
                        )
                    ]
                ),
            },
        )

    def test_invocations_table_has_no_gsi1(self, template):
        """GSI1 is gone from both tables: the sweeper was its only reader."""
        for resource in template.find_resources("AWS::DynamoDB::GlobalTable").values():
            props = resource["Properties"]
            names = {g["IndexName"] for g in props.get("GlobalSecondaryIndexes", [])}
            assert "GSI1" not in names
            attrs = {a["AttributeName"] for a in props.get("AttributeDefinitions", [])}
            assert "GSI1PK" not in attrs
            assert "GSI1SK" not in attrs

    def test_async_job_wake_can_bump_poll_generation(self, template):
        """The wake worker may UpdateItem the invocations table (poll generation bump)."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for policy in policies.values():
            roles = json.dumps(policy["Properties"].get("Roles", []))
            if "AsyncJobWake" not in roles and "asyncjobwake" not in roles.lower():
                continue
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
                if "dynamodb:UpdateItem" in actions:
                    found = True
        assert found

    def test_invocations_table_has_ttl(self, template):
        """Invocations table has TTL enabled on 'ttl' attribute."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TimeToLiveSpecification": {
                    "AttributeName": "ttl",
                    "Enabled": True,
                },
            },
        )


# ---------------------------------------------------------------------------
# Lambda Functions
# ---------------------------------------------------------------------------


class TestLambdaFunctions:
    """Test Lambda function creation and configuration."""

    def _get_app_lambdas(self, template: Template) -> dict:
        """Return only application Lambda functions (exclude CDK internals)."""
        resources = template.find_resources("AWS::Lambda::Function")
        return {
            lid: res
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
        }

    #: The Python workers this stack owns, by role. Enumerated rather than counted so
    #: adding one is a deliberate edit that says WHAT was added, instead of bumping a
    #: number that records only that something changed.
    PYTHON_WORKER_ROLES = (
        "models search indexer",
        "invocations projector (Streams → buffer queue)",
        "invocations archiver (queue → Iceberg, batched MERGE)",
        "invocations indexer (Streams → OpenSearch fast tier)",
        "invocations archive reader (Athena over the export)",
        "invocations retention sweep (scheduled partition expiry)",
    )
    #: +1 for the runtime-model transfer broker.
    NODE_LAMBDA_COUNT = 8

    def test_the_lambda_inventory_is_what_it_should_be(self, template):
        """8 Node.js Lambdas plus one Python worker per role above."""
        app_lambdas = self._get_app_lambdas(template)
        expected = self.NODE_LAMBDA_COUNT + len(self.PYTHON_WORKER_ROLES)
        assert len(app_lambdas) == expected, (
            f"expected {expected} ({self.NODE_LAMBDA_COUNT} Node + "
            f"{len(self.PYTHON_WORKER_ROLES)} Python), found {len(app_lambdas)}"
        )

    def test_node_lambdas_use_nodejs_runtime(self, template):
        """8 Node.js Lambdas use the standardized nodejs24.x runtime."""
        app_lambdas = self._get_app_lambdas(template)
        node_lambdas = [
            lid
            for lid, res in app_lambdas.items()
            if res["Properties"].get("Runtime", "").startswith("nodejs")
        ]
        assert len(node_lambdas) == self.NODE_LAMBDA_COUNT

    def test_async_job_sweeper_created_and_scheduled(self, template):
        """A scheduled sweeper closes jobs nothing else will.

        The DLQ consumer cannot cover every case: the embedding re-drive sends a
        fresh message on each pickup, so its receive count never accumulates and it
        never reaches the DLQ by that route. Without this sweeper those jobs stay
        non-terminal and nothing waiting on them is ever told.
        """
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"FunctionName": "mlake-dev-models-async-job-sweeper"},
        )
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "mlake-dev-models-async-job-sweeper",
                "ScheduleExpression": "rate(5 minutes)",
                "State": "ENABLED",
            },
        )

    def test_async_job_wake_routes_only_models_callbacks(self, template):
        """Verified fal callbacks for Models jobs wake the job; nothing else does.

        The pattern must pin event_source=media-lake.models: pipeline-step callbacks
        (media-lake.nodes) belong to the async-job router, and matching them here too
        would deliver one callback to two consumers.
        """
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"FunctionName": "mlake-dev-models-async-job-wake"},
        )
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "mlake-dev-models-async-job-wake",
                "EventBusName": "mlake-dev-events",
                "EventPattern": {
                    "source": ["media-lake.webhooks"],
                    "detail-type": ["WebhookReceived"],
                    "detail": {"kind": ["callback"], "event_source": ["media-lake.models"]},
                },
            },
        )

    def test_async_job_dlq_consumer_created(self, template):
        """The DLQ has a consumer, so a dead job is finalised rather than stranded.

        Without it a worker that runs out of memory or time writes nothing, the
        message exhausts maxReceiveCount, and the job sits in `processing` for its
        whole 90-day TTL while anything waiting on it waits out its own timeout.
        """
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"FunctionName": "mlake-dev-models-async-job-dlq"},
        )

    def test_async_job_dlq_consumer_reports_partial_batch_failures(self, template):
        """One failed dead-letter record must not retry the other nine.

        The handler returns `batchItemFailures`; Lambda honours them only with
        `ReportBatchItemFailures` on the mapping.
        """
        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"FunctionName": "mlake-dev-models-async-job-dlq"}},
        )
        assert len(functions) == 1
        logical_id = next(iter(functions))
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        dlq_mappings = [
            m["Properties"]
            for m in mappings.values()
            if m["Properties"].get("FunctionName") == {"Ref": logical_id}
        ]
        assert len(dlq_mappings) == 1
        assert dlq_mappings[0].get("FunctionResponseTypes") == ["ReportBatchItemFailures"]

    def test_async_job_dlq_has_exactly_one_consumer_the_domain_one(self, template):
        """Two mappings on one queue split its messages between them.

        The generic DLQ escalator would take a share of dead-lettered jobs and
        never close them, so the domain consumer must be the only mapping that
        reads `models-async-jobs-dlq`.
        """
        queues = template.find_resources(
            "AWS::SQS::Queue",
            {"Properties": {"QueueName": "mlake-dev-models-async-jobs-dlq"}},
        )
        assert len(queues) == 1
        dlq_logical_id = next(iter(queues))
        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"FunctionName": "mlake-dev-models-async-job-dlq"}},
        )
        consumer_logical_id = next(iter(functions))

        dlq_arn = {"Fn::GetAtt": [dlq_logical_id, "Arn"]}
        consumers = [
            m["Properties"].get("FunctionName")
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if m["Properties"].get("EventSourceArn") == dlq_arn
        ]
        assert consumers == [{"Ref": consumer_logical_id}], consumers

    def test_catalog_sync_runs_one_at_a_time(self, template):
        """Overlapping syncs reconcile against stale snapshots; one is allowed at a time."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-models-catalog-sync",
                "ReservedConcurrentExecutions": 1,
            },
        )

    def test_catalog_sync_queue_sources_set_no_concurrency_cap(self, template):
        """Lambda rejects an SQS MaximumConcurrency below 2, and the function is
        reserved at 1 (the deploy on dev14 rolled back on exactly that), so the
        library queues feeding catalog-sync must leave ScalingConfig unset."""
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        sync_sources = [
            m["Properties"]
            for m in mappings.values()
            if "CatalogSync" in str(m["Properties"].get("FunctionName"))
        ]
        assert len(sync_sources) == 2, "two library queues feed catalog-sync"
        assert all("ScalingConfig" not in p for p in sync_sources)

    def test_node_lambdas_use_arm64(self, template):
        """Node.js Lambdas use ARM64 architecture."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            runtime = res["Properties"].get("Runtime", "")
            if runtime.startswith("nodejs"):
                architectures = res["Properties"].get("Architectures", [])
                assert "arm64" in architectures, f"{lid} should use ARM64"

    def test_node_lambdas_use_index_handler(self, template):
        """Node.js Lambdas use index.handler as handler."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            runtime = res["Properties"].get("Runtime", "")
            if runtime.startswith("nodejs"):
                assert res["Properties"]["Handler"] == "index.handler", (
                    f"{lid} should use index.handler"
                )

    def test_python_lambdas_use_python313(self, template):
        """Every Python Lambda uses the standardized 3.13 runtime.

        One per role in ``PYTHON_WORKER_ROLES``.
        """
        app_lambdas = self._get_app_lambdas(template)
        python_lambdas = [
            lid
            for lid, res in app_lambdas.items()
            if res["Properties"].get("Runtime", "").startswith("python")
        ]
        assert len(python_lambdas) == len(self.PYTHON_WORKER_ROLES)
        for lid in python_lambdas:
            assert app_lambdas[lid]["Properties"]["Runtime"] == "python3.13", lid

    def test_python_lambda_uses_arm64(self, template):
        """Python search indexer uses ARM64 architecture."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            if res["Properties"].get("Runtime", "").startswith("python"):
                architectures = res["Properties"].get("Architectures", [])
                assert "arm64" in architectures, f"{lid} should use ARM64"

    def test_python_lambda_handlers_are_module_dot_handler(self, template):
        """Every Python Lambda's handler is ``<module>.handler``.

        Not all ``handler.handler``: the retention sweep is ``retention.handler``,
        because it deliberately SHARES the archiver's bundle. Both need the same
        cold-store adapter and the same cold_mappings schema, and a second bundle
        would be a second copy of the schema that could drift from the table.
        """
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            if res["Properties"].get("Runtime", "").startswith("python"):
                handler = res["Properties"]["Handler"]
                assert handler.endswith(".handler"), f"{lid} has handler {handler}"

    def test_python_lambda_has_1024mb_memory(self, template):
        """Python search indexer has 1024 MB memory."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            if res["Properties"].get("Runtime", "").startswith("python"):
                assert res["Properties"]["MemorySize"] == 1024, f"{lid} should have 1024 MB memory"


# ---------------------------------------------------------------------------
# Lambda Layers
# ---------------------------------------------------------------------------


class TestLambdaLayers:
    """Test Lambda layer attachments."""

    def _get_app_lambdas(self, template: Template) -> dict:
        resources = template.find_resources("AWS::Lambda::Function")
        return {
            lid: res
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
        }

    def test_node_lambdas_have_powertools_layer(self, template):
        """Node.js Lambdas include the Powertools TypeScript layer."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            runtime = res["Properties"].get("Runtime", "")
            if runtime.startswith("nodejs"):
                layers = res["Properties"].get("Layers", [])
                assert len(layers) >= 1, f"{lid} should have at least 1 layer (Powertools)"

    def test_python_lambda_has_layers(self, template):
        """Python search indexer has OpenSearch + shared-utilities layers."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            if res["Properties"].get("Runtime", "").startswith("python"):
                layers = res["Properties"].get("Layers", [])
                # Should have at least 2 layers: shared-utilities + opensearch-client
                assert len(layers) >= 2, (
                    f"{lid} should have at least 2 layers (shared-utilities + opensearch)"
                )


# ---------------------------------------------------------------------------
# Lambda Code Source
# ---------------------------------------------------------------------------


class TestLambdaCodeSource:
    """Test Lambda code packaging (S3 for Node.js, asset for Python)."""

    def _get_app_lambdas(self, template: Template) -> dict:
        resources = template.find_resources("AWS::Lambda::Function")
        return {
            lid: res
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
        }

    def test_node_lambdas_use_s3_code(self, template):
        """Node.js Lambdas load code from S3 bucket."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            runtime = res["Properties"].get("Runtime", "")
            if runtime.startswith("nodejs"):
                code = res["Properties"].get("Code", {})
                assert "S3Bucket" in code, f"{lid} should use S3 code source"
                assert "S3Key" in code, f"{lid} should have S3Key"

    def test_python_lambda_uses_asset_code(self, template):
        """Python search indexer loads code from local asset (Code.from_asset)."""
        app_lambdas = self._get_app_lambdas(template)
        for lid, res in app_lambdas.items():
            if res["Properties"].get("Runtime", "").startswith("python"):
                code = res["Properties"].get("Code", {})
                # Code.from_asset produces S3Bucket + S3Key pointing to CDK asset
                # but the S3Key is a CDK asset hash, not an SSM-resolved key
                assert "S3Bucket" in code or "ZipFile" in code, f"{lid} should have code source"


# ---------------------------------------------------------------------------
# Environment Variables
# ---------------------------------------------------------------------------


class TestEnvironmentVariables:
    """Test Lambda environment variables."""

    def test_node_lambda_has_catalog_table_env_var(self, template):
        """Node.js API Lambda has MODELS_CATALOG_TABLE_NAME env var."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "index.handler",
                "Environment": {
                    "Variables": Match.object_like({"MODELS_CATALOG_TABLE_NAME": Match.any_value()})
                },
            },
        )

    def test_node_lambda_has_invocations_table_env_var(self, template):
        """Node.js API Lambda has MODELS_INVOCATIONS_TABLE_NAME env var."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "index.handler",
                "Environment": {
                    "Variables": Match.object_like(
                        {"MODELS_INVOCATIONS_TABLE_NAME": Match.any_value()}
                    )
                },
            },
        )

    def test_python_lambda_has_opensearch_env_vars(self, template):
        """Python search indexer has OPENSEARCH_ENDPOINT and OPENSEARCH_INDEX env vars."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handler.handler",
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "OPENSEARCH_ENDPOINT": Match.any_value(),
                            "OPENSEARCH_INDEX": Match.any_value(),
                        }
                    )
                },
            },
        )


# ---------------------------------------------------------------------------
# Bedrock IAM
# ---------------------------------------------------------------------------


class TestBedrockIAM:
    """Test Bedrock IAM policy statements."""

    def test_bedrock_invoke_model_policy(self, template):
        """IAM policy includes bedrock:InvokeModel action."""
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
                                            "bedrock:InvokeModel",
                                            "bedrock:InvokeModelWithResponseStream",
                                            "bedrock:ListFoundationModels",
                                            "bedrock:GetFoundationModel",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                    "Resource": "*",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_marketplace_subscription_policy(self, template):
        """IAM policy includes the AWS Marketplace actions Bedrock needs to
        auto-subscribe the account on first invocation of a 3P serverless model
        (per the Bedrock model-access docs)."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": [
                                        "aws-marketplace:Subscribe",
                                        "aws-marketplace:ViewSubscriptions",
                                    ],
                                    "Effect": "Allow",
                                    "Resource": "*",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_marketplace_policy_grants_no_unsubscribe(self, template):
        """Nothing in the service cancels a subscription, so the grant omits it."""
        policies = template.find_resources("AWS::IAM::Policy")
        assert "aws-marketplace:Unsubscribe" not in json.dumps(policies)

    # Accepted finding (Prowler iam_inline_policy_no_wildcard_marketplace_subscribe, AWS-010;
    # owner decision 2026-11-22). The only legitimate reason to hold aws-marketplace:Subscribe
    # is Bedrock's first-use subscription to a third-party model, which happens on the role
    # that invokes the model. Keyed by a substring of the holder's role logical id.
    ACCEPTED_MARKETPLACE_SUBSCRIBERS = {
        "ModelsApiNodeFn": "Bedrock third-party first-use subscription (model-test endpoint)",
        "AsyncJobWorker": "Bedrock third-party first-use subscription (async model jobs)",
    }

    def test_marketplace_subscribe_is_held_only_by_the_model_invokers(self, template):
        holders = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            props = policy["Properties"]
            allows = any(
                s.get("Effect") == "Allow"
                and "aws-marketplace:Subscribe"
                in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
                for s in props["PolicyDocument"]["Statement"]
            )
            if allows:
                holders.extend(r["Ref"] for r in props.get("Roles", []))
        assert holders, "no policy grants aws-marketplace:Subscribe; the check is vacuous"
        matched = set()
        for role in holders:
            keys = [k for k in self.ACCEPTED_MARKETPLACE_SUBSCRIBERS if k in role]
            assert len(keys) == 1, f"{role} holds aws-marketplace:Subscribe without an exemption"
            matched.update(keys)
        assert matched == set(self.ACCEPTED_MARKETPLACE_SUBSCRIBERS)


# ---------------------------------------------------------------------------
# DynamoDB Streams Event Source
# ---------------------------------------------------------------------------


class TestDynamoDBStreams:
    """Test DynamoDB Streams event source mapping for search indexer."""

    def test_event_source_mapping_exists(self, template):
        """DynamoDB Streams event source mapping is created."""
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            {
                "BatchSize": 25,
                "BisectBatchOnFunctionError": True,
                "FunctionResponseTypes": ["ReportBatchItemFailures"],
                "StartingPosition": "TRIM_HORIZON",
            },
        )


# ---------------------------------------------------------------------------
# SQS Queue with DLQ
# ---------------------------------------------------------------------------


class TestSQSQueue:
    """Test SQS queue with DLQ for async job processing."""

    def test_async_jobs_queue_created(self, template):
        """Async jobs SQS queue is created with correct name."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "mlake-dev-models-async-jobs",
            },
        )

    def test_async_jobs_dlq_created(self, template):
        """Async jobs DLQ is created with correct name."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "mlake-dev-models-async-jobs-dlq",
            },
        )

    def test_async_jobs_queue_has_dlq_redrive(self, template):
        """Async jobs queue has DLQ redrive policy with maxReceiveCount=3."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "mlake-dev-models-async-jobs",
                "RedrivePolicy": Match.object_like(
                    {
                        "maxReceiveCount": 3,
                    }
                ),
            },
        )

    def test_async_jobs_queue_visibility_timeout(self, template):
        """Async jobs queue has 960 second (16 min) visibility timeout."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "mlake-dev-models-async-jobs",
                "VisibilityTimeout": 960,
            },
        )

    def test_visibility_timeout_exceeds_worker_timeout(self, template):
        """Visibility timeout must exceed the worker's own timeout.

        This is the invariant, not the magic number above. The worker holds one
        slow synchronous provider call open for its whole invocation, so if the
        message became visible again first, SQS would hand it to a second worker
        while the first was still running it — invoking the provider twice and
        billing twice for one job. Asserted as a relationship so raising the
        function timeout without raising the queue's cannot pass.
        """
        queues = template.find_resources(
            "AWS::SQS::Queue",
            {"Properties": {"QueueName": "mlake-dev-models-async-jobs"}},
        )
        assert queues, "async jobs queue not found"
        visibility = next(iter(queues.values()))["Properties"]["VisibilityTimeout"]

        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"FunctionName": "mlake-dev-models-async-job-worker"}},
        )
        assert functions, "async job worker not found"
        worker_timeout = next(iter(functions.values()))["Properties"]["Timeout"]

        assert visibility > worker_timeout, (
            f"queue visibility ({visibility}s) must exceed worker timeout "
            f"({worker_timeout}s) or a message is redelivered mid-run"
        )

    def test_async_job_worker_has_long_io_timeout(self, template):
        """The worker gets the full 15 minutes, for models slower than 29s."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "FunctionName": "mlake-dev-models-async-job-worker",
                "Timeout": 900,
                # LONG_IO keeps BACKGROUND's memory: the time is spent idle on one
                # HTTPS request, so HEAVY's 4096 MB would bill 4x for nothing.
                "MemorySize": 1024,
            },
        )

    def test_async_job_worker_concurrency_is_bounded(self, template):
        """The worker cannot monopolise account concurrency for 15 minutes."""
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        scaling = [
            m["Properties"].get("ScalingConfig")
            for m in mappings.values()
            if m["Properties"].get("ScalingConfig")
        ]
        assert {"MaximumConcurrency": 500} in scaling, (
            "async job worker event source must bound concurrency (so a burst cannot "
            "take the whole account pool) while staying high enough that a diarization "
            "fan-out does not queue transcribe windows past their poll budget — at 20 "
            "every window behind the first 20 jobs timed out while the model Lambdas "
            "never throttled"
        )


# ---------------------------------------------------------------------------
# EventBridge Scheduled Rule
# ---------------------------------------------------------------------------


class TestEventBridgeSchedule:
    """Test EventBridge scheduled rule for nightly catalog sync."""

    def test_scheduled_rule_created(self, template):
        """EventBridge scheduled rule is created for catalog sync."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "ScheduleExpression": "cron(0 3 * * ? *)",
            },
        )

    def test_scheduled_rule_has_lambda_target(self, template):
        """EventBridge rule targets the catalog sync Lambda."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "ScheduleExpression": "cron(0 3 * * ? *)",
                "Targets": Match.any_value(),
            },
        )


# ---------------------------------------------------------------------------
# API Gateway Integration
# ---------------------------------------------------------------------------


class TestApiGatewayIntegration:
    """Test API Gateway integration for models resource."""

    def test_api_resource_for_models(self, template):
        """API Gateway resource is created for 'models' path."""
        template.has_resource_properties(
            "AWS::ApiGateway::Resource",
            {
                "PathPart": "models",
            },
        )

    def test_api_proxy_resource(self, template):
        """API Gateway proxy resource {proxy+} is created under models."""
        template.has_resource_properties(
            "AWS::ApiGateway::Resource",
            {
                "PathPart": "{proxy+}",
            },
        )

    def test_api_deployment_trigger_exists(self, template):
        """Stack creates an ApiDeploymentTrigger custom resource."""
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like(
                {
                    "RestApiId": Match.any_value(),
                    "StageName": "v1",
                }
            ),
        )


# ---------------------------------------------------------------------------
# SQS Event Source on Async Worker
# ---------------------------------------------------------------------------


class TestSQSEventSource:
    """Test SQS event source mapping on async job worker Lambda."""

    def test_sqs_event_source_mapping_exists(self, template):
        """SQS event source mapping is created for async job worker."""
        # Find SQS event source mappings (distinct from DynamoDB ones)
        esm_resources = template.find_resources("AWS::Lambda::EventSourceMapping")
        sqs_esms = [
            lid
            for lid, res in esm_resources.items()
            if "SQS" in str(res.get("Properties", {}).get("EventSourceArn", ""))
            or res.get("Properties", {}).get("BatchSize") == 1
        ]
        # At least one SQS event source mapping should exist
        assert len(sqs_esms) >= 1


# ---------------------------------------------------------------------------
# No Fn::ImportValue (SSM only)
# ---------------------------------------------------------------------------


class TestSSMOnlyReferences:
    """Test no direct cross-stack references (SSM only)."""

    def test_no_cfn_imports(self, template):
        """Stack does not use Fn::ImportValue (no direct cross-stack refs)."""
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


def test_end_user_salt_is_a_retained_secret_read_only_by_the_request_builders(template):
    models_template = template
    """The salt reaches the Lambdas as an ARN, is generated per deployment and retained."""
    from aws_cdk.assertions import Match

    secrets = models_template.find_resources(
        "AWS::SecretsManager::Secret",
        {"Properties": {"GenerateSecretString": {"GenerateStringKey": "salt"}}},
    )
    assert len(secrets) == 1
    ((logical_id, secret),) = secrets.items()
    assert secret["DeletionPolicy"] == "Retain"

    functions = models_template.find_resources("AWS::Lambda::Function")
    carrying = [
        name
        for name, fn in functions.items()
        if "END_USER_ID_SALT_ARN"
        in ((fn["Properties"].get("Environment") or {}).get("Variables") or {})
    ]
    assert len(carrying) >= 2
    for name in carrying:
        value = functions[name]["Properties"]["Environment"]["Variables"]["END_USER_ID_SALT_ARN"]
        assert value == {"Ref": logical_id}, "the ARN, never the value"

    policies = models_template.find_resources(
        "AWS::IAM::Policy",
        {
            "Properties": {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(["secretsmanager:GetSecretValue"]),
                                    "Resource": {"Ref": logical_id},
                                }
                            )
                        ]
                    )
                }
            }
        },
    )
    assert len(policies) == 2


class TestTheAsyncWorkerMayPollItself:
    """The worker polls long provider jobs by re-sending itself a delayed SQS message.

    Lambda's recursive-loop detection stopped that chain after ~16 hops
    (RecursiveInvocationsDropped): on a test deployment four MOSS jobs waiting behind one GPU stopped
    polling at their 16th pickup and were closed JOB_TIMEOUT after SageMaker had finished.
    """

    def test_recursive_loop_is_allowed_on_the_async_worker(self, template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        worker = [
            p
            for p in fns.values()
            if "models-async-job-worker" in str(p["Properties"].get("FunctionName"))
        ]
        assert len(worker) == 1
        assert worker[0]["Properties"].get("RecursiveLoop") == "Allow"
