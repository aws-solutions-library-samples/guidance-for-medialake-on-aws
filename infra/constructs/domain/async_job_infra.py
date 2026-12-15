"""Async Job Platform Infrastructure construct.

Creates shared infrastructure for the async job pipeline pattern:
- pending_jobs DynamoDB table (PK/SK + GSI1 for sweeper, TTL on timeout_at)
- SQS completion queue with dead-letter queue
- EventBridge rules on DEFAULT bus for AWS service completions
- EventBridge rule on custom app bus for media-lake.nodes completions
- AsyncJobCompletionRouter Lambda (SQS trigger, reserved concurrency 10)
- Stale Job Sweeper Lambda (15-minute schedule)

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_event_sources
from aws_cdk import aws_sqs as sqs

from constants import IAM, PipelinesService
from constructs._cdk import Construct
from constructs.compute import LambdaFactory
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.core import ManagedQueue, ManagedQueueProps, import_observability
from constructs.data.app_bus import AppBusTarget, app_bus_rule, aws_service_rule


@dataclass
class AsyncJobInfraProps:
    """Properties for AsyncJobInfra construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        resource_prefix: Resource prefix for naming (e.g., "mlake").
        event_bus_name: Name of the custom app EventBridge bus.
        runtime_data_bucket_arn: ARN of the pipeline data S3 bucket.
        runtime_data_bucket_name: Name of the pipeline data S3 bucket.
        factory: LambdaFactory instance for creating Lambda functions.
        removal_policy: Removal policy for resources (RETAIN for prod, DESTROY for dev).
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    runtime_data_bucket_arn: str
    runtime_data_bucket_name: str
    factory: LambdaFactory
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class AsyncJobInfra(Construct):
    """Async Job Platform Infrastructure.

    Creates all shared infrastructure for the async job pipeline pattern
    including the pending_jobs table, completion queue, EventBridge rules,
    router Lambda, and sweeper Lambda.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AsyncJobInfraProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._stack = cdk.Stack.of(self)

        # Create pending_jobs DynamoDB table
        self._create_pending_jobs_table()

        # Create SQS completion queue and DLQ
        self._create_completion_queue()

        # Create EventBridge rules
        self._create_eventbridge_rules()

        # Create AsyncJobCompletionRouter Lambda
        self._create_router_lambda()

        # Create Stale Job Sweeper Lambda
        self._create_sweeper_lambda()

    # -------------------------------------------------------------------------
    # pending_jobs DynamoDB table
    # -------------------------------------------------------------------------

    def _create_pending_jobs_table(self) -> None:
        """Create pending_jobs DynamoDB table with GSI1 for sweeper queries.

        Uses the shared ``DynamoDBTable`` construct (like the pipeline tables) so
        the table inherits platform best practices: modern PITR configuration,
        AWS-managed encryption, prod deletion protection, and consistent naming.
        GSI1's sort key is NUMBER so the sweeper can range-query on ``timeout_at``.

        """
        from constructs.data.tables import (
            DynamoDBTable,
            DynamoDBTableProps,
            GSIConfig,
            ProjectionType,
        )

        table_construct = DynamoDBTable(
            self,
            "PendingJobsTable",
            props=DynamoDBTableProps(
                table_name="pending-jobs",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name="GSI1",
                        sort_key_type=ddb.AttributeType.NUMBER,
                        # ALL, not KEYS_ONLY. The sweeper's whole job is to act
                        # on records it finds through this index: it needs
                        # ``task_token`` to call SendTaskHeartbeat /
                        # SendTaskFailure, ``timeout_at`` to decide which, and
                        # ``status`` / ``job_id`` / ``event_source`` to guard and
                        # log the decision. Under KEYS_ONLY the query returned
                        # only PK/SK/GSI1PK/GSI1SK, so every job raised
                        # ``KeyError: 'task_token'`` — swallowed by the
                        # per-job error counter. The sweeper sent zero
                        # heartbeats and failed zero stale jobs while reporting
                        # success, and long waits died at HeartbeatSeconds with
                        # States.HeartbeatTimeout.
                        #
                        # Deliberately ALL rather than an INCLUDE list: the
                        # outage was "the sweeper read an attribute the index
                        # does not carry", and an INCLUDE list keeps that
                        # failure mode one attribute away. Records here are
                        # transient (TTL on timeout_at), so the write
                        # amplification is immaterial.
                        projection_type=ProjectionType.ALL,
                    ),
                ],
                time_to_live_attribute="timeout_at",
                removal_policy=self._props.removal_policy,
            ),
        )
        self._pending_jobs_table = table_construct.table

    # -------------------------------------------------------------------------
    # SQS completion queue and DLQ
    # -------------------------------------------------------------------------

    def _create_completion_queue(self) -> None:
        """Create SQS completion queue with dead-letter queue."""
        props = self._props

        # Main completion queue + its alarmed, discoverable DLQ.
        observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._completion_mq = ManagedQueue(
            self,
            "Completion",
            ManagedQueueProps(
                name="async-job-completions",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.minutes(6),
            ),
        )
        self._completion_queue = self._completion_mq.queue
        self._completion_dlq = self._completion_mq.dlq

    # -------------------------------------------------------------------------
    # EventBridge rules
    # -------------------------------------------------------------------------

    def _create_eventbridge_rules(self) -> None:
        """Create EventBridge rules on DEFAULT bus for AWS services and app bus for custom events.

        CRITICAL: AWS services publish to the DEFAULT event bus, NOT the custom app bus.

        """
        props = self._props
        rule_prefix = f"{props.resource_prefix}-{props.environment}-async"

        # One target for every rule. AWS service completions come from the DEFAULT
        # bus, or from the EventsV2 bus's event sources where the Region runs it
        # (aws_service_rule); custom-node, model and webhook completions from the app
        # bus (app_bus_rule).
        app_bus_target = AppBusTarget.queue(self._completion_queue)

        # Rule 1: aws.mediaconvert completions on DEFAULT bus
        mc_rule = aws_service_rule(
            self,
            "MediaConvertCompletionRule",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            rule_name=f"{rule_prefix}-mediaconvert-completion",
            event_pattern=events.EventPattern(
                source=["aws.mediaconvert"],
                detail_type=["MediaConvert Job State Change"],
                detail={
                    "status": ["COMPLETE", "ERROR", "CANCELED"],
                    # Download segment clips route themselves to the downloads queue
                    # (AssetServiceStack). Without this the router would retry, then
                    # buffer to S3, every one of them as an unknown "early arrival".
                    "userMetadata": {"download_job_id": [{"exists": False}]},
                },
            ),
            description="Routes MediaConvert job completions to async job completion queue",
        )
        mc_rule.add_target(app_bus_target)

        # Rule 2: aws.transcribe completions on DEFAULT bus
        transcribe_rule = aws_service_rule(
            self,
            "TranscribeCompletionRule",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            rule_name=f"{rule_prefix}-transcribe-completion",
            event_pattern=events.EventPattern(
                source=["aws.transcribe"],
                detail_type=["Transcribe Job State Change"],
                detail={
                    "TranscriptionJobStatus": ["COMPLETED", "FAILED"],
                },
            ),
            description="Routes Transcribe job completions to async job completion queue",
        )
        transcribe_rule.add_target(app_bus_target)

        # Rule 3: aws.rekognition completions on DEFAULT bus
        rekognition_rule = aws_service_rule(
            self,
            "RekognitionCompletionRule",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            rule_name=f"{rule_prefix}-rekognition-completion",
            event_pattern=events.EventPattern(
                source=["aws.rekognition"],
                detail_type=["Rekognition Video Analysis Complete"],
            ),
            description="Routes Rekognition video analysis completions to async job completion queue",
        )
        rekognition_rule.add_target(app_bus_target)

        # Rule 4: aws.bedrock completions on DEFAULT bus
        bedrock_rule = aws_service_rule(
            self,
            "BedrockCompletionRule",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            rule_name=f"{rule_prefix}-bedrock-completion",
            event_pattern=events.EventPattern(
                source=["aws.bedrock"],
                detail_type=["Batch Inference Job State Change"],
            ),
            description="Routes Bedrock batch inference completions to async job completion queue",
        )
        bedrock_rule.add_target(app_bus_target)

        # Rule 5: media-lake.nodes completions on CUSTOM APP bus
        app_bus = events.EventBus.from_event_bus_name(self, "AppBus", props.event_bus_name)

        custom_nodes_rule = app_bus_rule(
            self,
            "CustomNodesCompletionRule",
            rule_name=f"{rule_prefix}-custom-nodes-completion",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.nodes"],
                detail_type=["NodeExternalJobCompleted"],
            ),
            description="Routes custom node completion events to async job completion queue",
        )
        custom_nodes_rule.add_target(app_bus_target)

        # Rule 6: media-lake.models async job completions on CUSTOM APP bus.
        # The Models Service publishes ModelJobCompleted when an async job
        # (embedding, image generation) reaches a terminal state. This is the
        # control signal that resumes an execution paused on wait-for-async-job;
        # ModelInvoked is deliberately NOT routed here because it is also emitted
        # for synchronous calls, which never paused anything.
        models_jobs_rule = app_bus_rule(
            self,
            "ModelsJobCompletionRule",
            rule_name=f"{rule_prefix}-models-job-completion",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["ModelJobCompleted"],
            ),
            description="Routes Models Service async job completions to async job completion queue",
        )
        models_jobs_rule.add_target(app_bus_target)

        # Rule 6b: media-lake.assets retrieval outcomes on the CUSTOM APP bus. The
        # Retrieve Offline Media node parks on a retrieval's request_id;
        # the asset service publishes
        # ArchiveRetrievalCompleted when the bytes are readable and
        # StorageTierRequestFailed when the Worker or the sweep gave up.
        assets_retrieval_rule = app_bus_rule(
            self,
            "AssetsRetrievalCompletionRule",
            rule_name=f"{rule_prefix}-assets-retrieval-completion",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                detail_type=["ArchiveRetrievalCompleted", "StorageTierRequestFailed"],
            ),
            description="Routes asset retrieval outcomes to async job completion queue",
        )
        assets_retrieval_rule.add_target(app_bus_target)

        # Rule 7: webhook CALLBACK deliveries on the CUSTOM APP bus. A parked step
        # that asked for a single-use callback URL is resumed when the webhooks
        # ingress publishes WebhookReceived(kind=callback); the router adapts it to
        # the media-lake.nodes completion shape (async_job_router/callback_adapter.py),
        # so it is correlated by the endpoint record's event_source + job_id.
        webhook_callback_rule = app_bus_rule(
            self,
            "WebhookCallbackCompletionRule",
            rule_name=f"{rule_prefix}-webhook-callback-completion",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.webhooks"],
                detail_type=["WebhookReceived"],
                # Pipeline-step callbacks only; Models Service job callbacks
                # (event_source media-lake.models) go to the Models wake worker.
                detail={"kind": ["callback"], "event_source": ["media-lake.nodes"]},
            ),
            description="Routes webhook callback deliveries to async job completion queue",
        )
        webhook_callback_rule.add_target(app_bus_target)

        # Rule 8: a connector's multipart upload completing or being aborted, on the
        # CUSTOM APP bus. Resumes (or fails) every run paused on that asset by the
        # wait-for-ingest node. One event can resume several runs, so the router fans
        # out over the pending rows keyed by asset id (correlation.FANOUT_SOURCES).
        connector_ingest_rule = app_bus_rule(
            self,
            "ConnectorIngestCompletionRule",
            rule_name=f"{rule_prefix}-connector-ingest-completion",
            event_bus=app_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"],
                detail_type=["ObjectIngestCompleted", "ObjectIngestAborted"],
            ),
            description="Routes connector upload completion/abort to async job completion queue",
        )
        connector_ingest_rule.add_target(app_bus_target)

    # -------------------------------------------------------------------------
    # AsyncJobCompletionRouter Lambda
    # -------------------------------------------------------------------------

    def _create_router_lambda(self) -> None:
        """Create AsyncJobCompletionRouter Lambda with SQS trigger."""
        props = self._props

        # Explicitly named execution role. The runtime-data bucket policy
        # exempts this role from its untagged-principal tenant-isolation deny
        # by EXACT ARN (see RuntimeDataBucket._attach_tenant_isolation_policy),
        # so the name must be deterministic. A CloudFormation auto-generated
        # role name gets truncated to IAM's 64-char cap, which silently broke
        # the previous glob-based exemption and caused the router's
        # terminal_event.json writes to fail with AccessDenied (surfacing as
        # HeartbeatTimeout on wait_for_job). Both sides derive the name from
        # PipelinesService.ResourceNaming.async_router_role_name so they
        # cannot drift.
        router_role = iam.Role(
            self,
            "AsyncRouterRole",
            role_name=PipelinesService.ResourceNaming.async_router_role_name(
                props.resource_prefix, props.environment
            ),
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(IAM.LAMBDA_BASIC_EXECUTION_POLICY)
            ],
            description="Execution role for the AsyncJobCompletionRouter Lambda "
            "(explicitly named for the runtime-data bucket policy exemption)",
        )

        # Use the complete router implementation (async_job_router) — the
        # async_job_completion_router/ TODO stub has been removed. The complete
        # impl parses the completion event, correlates via pending_jobs, and
        # resumes the paused execution with SendTaskSuccess/Failure.
        self._router_fn = props.factory.worker_function(
            "AsyncJobCompletionRouterFn",
            function_name="async-job-completion-router",
            execution_role=router_role,
            entry="backend/src/pipelines/workers/async_job_router",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            reserved_concurrent_executions=10,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PENDING_JOBS_TABLE": self._pending_jobs_table.table_name,
                "RUNTIME_DATA_BUCKET": props.runtime_data_bucket_name,
            },
            description="Processes async job completion events and resumes paused pipelines via SendTaskSuccess/Failure",
        )

        # Add SQS trigger (batch_size=10). The router reports per-record
        # batchItemFailures; the flag is what makes Lambda honour them.
        self._router_fn.function.add_event_source(
            lambda_event_sources.SqsEventSource(
                self._completion_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

        # Grant DynamoDB GetItem/UpdateItem/DeleteItem on pending_jobs table.
        # Query: a fan-out source (media-lake.connectors) resumes every run waiting
        # on one asset, found by an SK prefix within the tenant partition.
        self._pending_jobs_table.grant(
            self._router_fn.function,
            "dynamodb:Query",
            "dynamodb:GetItem",
            "dynamodb:UpdateItem",
            "dynamodb:DeleteItem",
        )

        # Grant SFN SendTaskSuccess/SendTaskFailure/SendTaskHeartbeat
        self._router_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "states:SendTaskSuccess",
                    "states:SendTaskFailure",
                    "states:SendTaskHeartbeat",
                ],
                resources=["*"],
            )
        )

        # S3 PutObject/GetObject on the two prefixes the router uses: the waiting node's
        # execution prefix (terminal_event.json, output.json) and the early-arrival
        # buffer. Not the whole bucket: agent runs, model output and webhook bodies live
        # there too.
        self._router_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "s3:PutObject",
                    "s3:GetObject",
                ],
                resources=[
                    f"{props.runtime_data_bucket_arn}/executions/*",
                    f"{props.runtime_data_bucket_arn}/completion-buffer/*",
                ],
            )
        )

        # The runtime-data bucket is SSE-KMS encrypted, so the router's
        # PutObject (terminal-event / output / completion-buffer JSON) and
        # GetObject need data-key access on the bucket CMK. The bucket is
        # referenced by name (no key object to grant), so scope to account keys —
        # matching the pattern used for the deploy worker in the stack.
        self._router_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "kms:GenerateDataKey",
                    "kms:Decrypt",
                    "kms:DescribeKey",
                ],
                resources=[f"arn:aws:kms:{self._stack.region}:{self._stack.account}:key/*"],
            )
        )

    # -------------------------------------------------------------------------
    # Stale Job Sweeper Lambda
    # -------------------------------------------------------------------------

    def _create_sweeper_lambda(self) -> None:
        """Create Stale Job Sweeper Lambda with 15-minute schedule."""
        props = self._props

        # Use the complete sweeper implementation (stale_job_sweeper) — the
        # async_job_stale_sweeper/ entry was a TODO stub (now removed). The
        # complete impl queries GSI1 for pending jobs, fails stale ones via
        # SendTaskFailure (conditional pending→timed_out transition), and
        # heartbeats active ones.
        self._sweeper_fn = props.factory.worker_function(
            "StaleJobSweeperFn",
            function_name="async-job-stale-sweeper",
            entry="backend/src/pipelines/workers/stale_job_sweeper",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PENDING_JOBS_TABLE": self._pending_jobs_table.table_name,
            },
            description="Detects timed-out pending jobs and fails them via SendTaskFailure",
        )

        # Create scheduled EventBridge rule running every 15 minutes
        sweeper_rule = events.Rule(
            self,
            "SweeperScheduleRule",
            rule_name=f"{props.resource_prefix}-{props.environment}-async-job-stale-sweeper",
            schedule=events.Schedule.rate(Duration.minutes(15)),
            description="Triggers stale job sweeper every 15 minutes",
        )
        sweeper_rule.add_target(events_targets.LambdaFunction(self._sweeper_fn.function))

        # Grant DynamoDB Query on GSI1, UpdateItem, DeleteItem. No GetItem: GSI1
        # projects ALL, so the index query alone carries every attribute the
        # sweeper reads and it never reads the base table directly.
        self._pending_jobs_table.grant(
            self._sweeper_fn.function,
            "dynamodb:Query",
            "dynamodb:UpdateItem",
            "dynamodb:DeleteItem",
        )

        # Grant index access for GSI1 queries
        self._sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[f"{self._pending_jobs_table.table_arn}/index/GSI1"],
            )
        )

        # Grant SFN SendTaskFailure and SendTaskHeartbeat
        self._sweeper_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "states:SendTaskFailure",
                    "states:SendTaskHeartbeat",
                ],
                resources=["*"],
            )
        )

    # -------------------------------------------------------------------------
    # Public properties
    # -------------------------------------------------------------------------

    @property
    def pending_jobs_table(self) -> ddb.ITable:
        """The pending_jobs DynamoDB table."""
        return self._pending_jobs_table

    @property
    def completion_queue(self) -> sqs.IQueue:
        """The SQS completion queue."""
        return self._completion_queue

    @property
    def completion_dlq(self) -> sqs.IQueue:
        """The SQS dead-letter queue."""
        return self._completion_dlq

    @property
    def router_function(self) -> lambda_.IFunction:
        """The AsyncJobCompletionRouter Lambda function."""
        return self._router_fn.function

    @property
    def sweeper_function(self) -> lambda_.IFunction:
        """The Stale Job Sweeper Lambda function."""
        return self._sweeper_fn.function
