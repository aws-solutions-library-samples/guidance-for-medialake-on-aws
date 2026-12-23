"""CDK stack for the Connector Service.

Deploys:
- Connectors DynamoDB table (single-table design)
- Human Review DynamoDB table
- Connectors API Lambda (CRUD + sync + version + DLQ management)
- API Gateway deployment trigger

Follows the same pattern as ConfigServiceStack and UsersServiceStack
for authorizer creation and API Gateway deployment.

"""

from dataclasses import dataclass, field
from pathlib import Path

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_sns_subscriptions as sns_subs
from aws_cdk import aws_ssm as ssm

from config.models.yaml_models import ConnectorsConfig, ConnectorSyncConfig
from constants import (
    ArtifactsBucket,
    CloudWatch,
    ConnectorBuild,
    ConnectorService,
    EnvVars,
    EventsV2,
    LambdaLayers,
    PlatformBuckets,
    PlatformObservability,
    Reports,
    ResourceNames,
    SSMPaths,
    WebhooksService,
)
from constants import Lambda as LambdaConstants
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.lambda_eventbridge import ScheduledLambdaConstruct, ScheduledLambdaProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    EncryptedTopic,
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    import_observability,
)
from constructs.core.boundary_template import render_boundary_document
from constructs.core.private_access import (
    RUNTIME_VPC_CREATOR_ACTIONS,
    private_api_vpc_config,
    private_deployment,
    runtime_network_environment,
)
from constructs.core.s3_grants import outside_platform_buckets
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps
from constructs.data.connector_table import ConnectorTableConstruct, ConnectorTableProps
from constructs.data.event_outbox import EventOutbox, EventOutboxProps
from constructs.data.eventsv2 import event_bus_env
from constructs.data.sync_job_table import SyncJobTableConstruct, SyncJobTableProps
from constructs.data.uploads_bucket import UploadsBucket
from constructs.edge.rest_api import BaseApiGateway

#: The connector outbox sweep's metrics dimension
#: (``backend/src/connectors/workers/outbox_sweep``).
CONNECTOR_OUTBOX_SWEEP_SERVICE = "connector-outbox-sweep"


@dataclass
class ConnectorServiceStackProps:
    """Properties for ConnectorServiceStack."""

    environment: str
    event_bus_name: str
    resource_prefix: str
    log_retention: logs.RetentionDays | None = None
    deploy_api: bool = True
    #: Optional KMS key encrypting Integration Service secrets. A ``poll``
    #: connector's role is granted ``kms:Decrypt`` on it (via Secrets Manager) for
    #: the integration its settings name; "" when the secrets use the AWS-managed key.
    integrations_cmk_arn: str = ""
    #: deploy-config ``connector_sync``: the per-sync intake reservation and how
    #: fast the shared consumer feeds the backlog downstream.
    connector_sync: ConnectorSyncConfig = field(default_factory=ConnectorSyncConfig)
    #: deploy-config ``connectors``: ``outbound_identity_federation`` (default off) turns on
    #: AWS outbound identity federation for the account and gives the API its issuer address.
    connectors: ConnectorsConfig = field(default_factory=ConnectorsConfig)
    #: ``AssetVersionsConfig.lambda_env()``: the version retention default connectors
    #: inherit.
    asset_versions_env: dict[str, str] = field(default_factory=dict)


class ConnectorServiceStack(Stack):
    """Stack for the Connector Service.

    Follows the same pattern as ConfigServiceStack:
    1. Import shared REST API from SSM
    2. Create authorizer from shared Lambda ARN in SSM
    3. Create API Lambda with authorizer
    4. Trigger API Gateway deployment

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        # Wildcard stem for the per-connector resources the connector Lambdas
        # provision and access at runtime. MUST match
        # ConnectorResourceNames.service_prefix
        # ({resource_prefix}-{environment}-connector) in
        # backend/src/connectors/domain/naming.py so the IAM grants below cover
        # the names the runtime provisioner actually creates.
        connector_resource_prefix = f"{props.resource_prefix}-{props.environment}-connector"

        # Shared by every managed queue in this stack, so the dead-letter alarms all
        # land on the one platform topic. Imported from SSM rather than passed from
        # CoreStack to avoid making CoreStack a build-time dependency of every
        # service stack.
        observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Create DynamoDB tables
        self._tables = ConnectorTableConstruct(
            self,
            "ConnectorTables",
            props=ConnectorTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Create Sync Job table
        self._sync_job_table = SyncJobTableConstruct(
            self,
            "SyncJobTable",
            props=SyncJobTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Create Sync Relay Queue + DLQ
        self._sync_relay_mq = ManagedQueue(
            self,
            "SyncRelay",
            ManagedQueueProps(
                name="sync-relay",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=5,
                visibility_timeout=Duration.seconds(60),
                retention_period=Duration.days(14),
            ),
        )
        self._sync_relay_queue = self._sync_relay_mq.queue

        # Sync work queue: in generated-manifest mode S3 Batch puts each object here
        # and the processor's event source on it does the work. Visibility is six
        # times the processor's 5-minute timeout, as Lambda recommends for SQS.
        self._sync_work_mq = ManagedQueue(
            self,
            "SyncWork",
            ManagedQueueProps(
                name="sync-work",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=3,
                visibility_timeout=Duration.minutes(30),
                retention_period=Duration.days(14),
            ),
        )
        self._sync_work_queue = self._sync_work_mq.queue

        # SSM params for relay queue
        ssm.StringParameter(
            self,
            "SyncRelayQueueUrlParam",
            parameter_name=ConnectorService.SSMPaths.sync_relay_queue_url(
                props.resource_prefix, props.environment
            ),
            string_value=self._sync_relay_queue.queue_url,
        )
        ssm.StringParameter(
            self,
            "SyncRelayQueueArnParam",
            parameter_name=ConnectorService.SSMPaths.sync_relay_queue_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._sync_relay_queue.queue_arn,
        )

        # Connector buckets are named at run time, so S3 grants on them are wildcards.
        # A wildcard excludes every platform bucket (``outside_platform_buckets``); the
        # one platform bucket connectors really use is the uploads bucket, watched by the
        # managed intake connector, and each role gets it by name and only for what it does.
        self._uploads_bucket_name = ResourceNames.bucket_name(
            "uploads",
            props.environment,
            props.resource_prefix,
            account_id=self.account,
            region=self.region,
        )

        def any_connector_bucket(actions, *, conditions=None, sid=None):
            return outside_platform_buckets(
                actions,
                resource_prefix=props.resource_prefix,
                environment=props.environment,
                account_id=self.account,
                conditions=conditions,
                sid=sid,
            )

        def managed_intake(*, bucket_actions=(), object_actions=(), conditions=None, sid):
            """The managed intake connector's bucket, by name."""
            arn = f"arn:aws:s3:::{self._uploads_bucket_name}"
            statements = []
            if bucket_actions:
                statements.append(
                    iam.PolicyStatement(
                        sid=f"{sid}Bucket",
                        actions=list(bucket_actions),
                        resources=[arn],
                        conditions=conditions,
                    )
                )
            if object_actions:
                # By root, never ``/*``: ``scratch/`` holds agent scratch files that are
                # not assets, and the managed intake connector excludes it.
                statements.append(
                    iam.PolicyStatement(
                        sid=f"{sid}Objects",
                        actions=list(object_actions),
                        resources=[
                            f"{arn}/{UploadsBucket.USER_PREFIX}*",
                            f"{arn}/{UploadsBucket.SHARED_PREFIX}*",
                        ],
                    )
                )
            return statements

        # Sync manifests, chunk files and S3 Batch completion reports live under
        # ``connector-sync/`` in the shared reports bucket (DataPlaneStack), resolved by
        # its deterministic name like every other cross-stack bucket. Each role below
        # gets only the prefixes it uses; none gets the bucket. Everything there is
        # regenerable operational output and expires after 30 days.
        reports_bucket_name = Reports.bucket_name(
            props.resource_prefix, props.environment, self.account, self.region
        )
        manifests_prefix = f"{Reports.CONNECTOR_SYNC_MANIFESTS_PREFIX}*"
        reports_prefix = f"{Reports.CONNECTOR_SYNC_REPORTS_PREFIX}*"
        # S3 Batch Operations execution role: assumed by
        # batchoperations.s3.amazonaws.com to read the job manifest, invoke the
        # sync processor per object, and write the generated manifest and the
        # completion report.
        self._batch_ops_role = iam.Role(
            self,
            "SyncBatchOperationsRole",
            role_name=f"{props.resource_prefix}-{props.environment}-connector-sync-batch-role",
            assumed_by=iam.ServicePrincipal("batchoperations.s3.amazonaws.com"),
        )
        # Reads the manifest and chunk files, writes the generated manifest under
        # sync-manifests/, and writes only the completion report under sync-reports/.
        self._batch_ops_role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadWriteSyncManifests",
                actions=["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject"],
                resources=[f"arn:aws:s3:::{reports_bucket_name}/{manifests_prefix}"],
            )
        )
        self._batch_ops_role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteSyncReports",
                actions=["s3:PutObject"],
                resources=[f"arn:aws:s3:::{reports_bucket_name}/{reports_prefix}"],
            )
        )
        # Batch generates each sync's object list itself (ManifestGenerator), which
        # needs these on the connector's bucket. Any bucket name, because connectors
        # name their buckets at runtime; bucket-level actions only (no object reads);
        # and only buckets this account owns. Only S3 Batch can assume this role, and
        # only the sync engine may pass it.
        batch_bucket_actions = [
            "s3:ListBucket",
            "s3:GetBucketLocation",
            "s3:PutInventoryConfiguration",
        ]
        batch_account_only = {"StringEquals": {"s3:ResourceAccount": self.account}}
        self._batch_ops_role.add_to_policy(
            any_connector_bucket(batch_bucket_actions, conditions=batch_account_only)
        )
        for statement in managed_intake(
            bucket_actions=batch_bucket_actions,
            conditions=batch_account_only,
            sid="BatchManagedIntake",
        ):
            self._batch_ops_role.add_to_policy(statement)
        sync_cfg = props.connector_sync
        # Per-sync intake Lambda (S3 Batch's target in generated-manifest mode). The
        # engine creates one per sync from this code package, on this role and into
        # this one log group, with connector_sync.intake_reserved_concurrency
        # reserved; the completion monitor deletes it. Confined by name.
        intake_prefix = f"{props.resource_prefix}-{props.environment}-sync-intake-"
        intake_arns = [
            f"arn:aws:lambda:{self.region}:{self.account}:function:{intake_prefix}*",
        ]
        self._sync_intake_code = s3_assets.Asset(
            self,
            "SyncIntakeCode",
            path=str(
                Path(__file__).resolve().parents[2] / "backend/src/connectors/workers/sync/intake"
            ),
            exclude=["__pycache__", "*.pyc", "__init__.py"],
        )
        self._sync_intake_log_group = logs.LogGroup(
            self,
            "SyncIntakeLogGroup",
            log_group_name=f"/aws/lambda/{props.resource_prefix}-{props.environment}-connector-sync-intake",
            retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            removal_policy=RemovalPolicy.DESTROY,
        )
        self._sync_intake_role = iam.Role(
            self,
            "SyncIntakeRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Per-sync intake Lambdas: queue objects, count skipped ones",
        )
        self._sync_intake_log_group.grant_write(self._sync_intake_role)
        self._sync_work_queue.grant_send_messages(self._sync_intake_role)
        # Folder placeholders are counted on the job row (UpdateItem only).
        self._sync_intake_role.add_to_policy(
            iam.PolicyStatement(
                actions=["dynamodb:UpdateItem"],
                resources=[self._sync_job_table.table.table_arn],
            )
        )
        self._batch_ops_role.add_to_policy(
            iam.PolicyStatement(actions=["lambda:InvokeFunction"], resources=intake_arns)
        )

        # Instantiate LambdaFactory for all Lambda creation
        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            ),
        )

        # Look up domain layer for connectors (shared domain/ + infra/ code)
        connectors_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="connectors",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # Create Health SNS Topic. Connector CloudWatch alarms publish to it, so it
        # is encrypted with the core key, whose policy lets CloudWatch use it.
        core_kms_key = kms.Key.from_key_arn(
            self,
            "CoreKmsKey",
            ssm.StringParameter.value_for_string_parameter(
                self, SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment)
            ),
        )
        # cdk-nag AwsSolutions-SNS3: EncryptedTopic denies non-HTTPS
        # (aws:SecureTransport) publish.
        self._health_sns_topic = EncryptedTopic(
            self,
            "HealthSNSTopic",
            topic_name=f"{props.resource_prefix}-{props.environment}-connector-health",
            master_key=core_kms_key,
            allow_cloudwatch_alarms=True,
        )
        ssm.StringParameter(
            self,
            "HealthSNSTopicArnParam",
            parameter_name=ConnectorService.SSMPaths.health_sns_topic_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._health_sns_topic.topic_arn,
        )

        # Create Sync Engine Lambda (HEAVY profile — 15 min timeout for large buckets)
        self._sync_engine = factory.worker_function(
            "SyncEngine",
            function_name="connector-sync-engine",
            entry="backend/src/connectors/workers/sync/engine",
            handler="handler.handler",
            profile=LambdaProfiles.HEAVY,
            description="Connector sync engine — discovers objects for full sync",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
                "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
                "RELAY_QUEUE_URL": self._sync_relay_queue.queue_url,
                "ACCOUNT_ID": self.account,
                "REPORTS_BUCKET": reports_bucket_name,
                "BATCH_ROLE_ARN": self._batch_ops_role.role_arn,
                "PROCESSOR_LAMBDA_ARN": "",  # Wired after processor creation
                # S3 Batch lists the bucket and calls this sync's intake Lambda per
                # object; "chunks" keeps the engine-listed, 100-per-call mode.
                "SYNC_MANIFEST_MODE": "generated",
                "RESOURCE_PREFIX": props.resource_prefix,
                "SYNC_INTAKE_ROLE_ARN": self._sync_intake_role.role_arn,
                "SYNC_INTAKE_CODE_BUCKET": self._sync_intake_code.s3_bucket_name,
                "SYNC_INTAKE_CODE_KEY": self._sync_intake_code.s3_object_key,
                "SYNC_INTAKE_LOG_GROUP": self._sync_intake_log_group.log_group_name,
                "SYNC_INTAKE_RESERVED_CONCURRENCY": str(sync_cfg.intake_reserved_concurrency),
                "SYNC_WORK_QUEUE_URL": self._sync_work_queue.queue_url,
            },
        )
        self._sync_job_table.table.grant_read_write_data(self._sync_engine.function)
        self._tables.connectors_table.grant_read_write_data(self._sync_engine.function)
        self._sync_relay_queue.grant_send_messages(self._sync_engine.function)
        # Writes each sync's chunk files and manifest; reads nothing back.
        self._sync_engine.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteSyncManifests",
                actions=["s3:PutObject"],
                resources=[f"arn:aws:s3:::{reports_bucket_name}/{manifests_prefix}"],
            )
        )
        # PassRole for the concrete batch-ops role (the wildcard *batch* grant below
        # remains for backward-compat with pre-existing roles).
        self._batch_ops_role.grant_pass_role(self._sync_engine.function)
        # S3 ListObjectsV2 / ListObjectVersions for the bounded manifest enumeration (any
        # connected bucket), and the bucket's versioning and lifecycle configuration for
        # the effective version retention.
        engine_bucket_actions = [
            "s3:ListBucket",
            "s3:ListBucketVersions",
            "s3:GetBucketVersioning",
            "s3:GetLifecycleConfiguration",
        ]
        engine_object_actions = ["s3:GetObject", "s3:HeadObject"]
        self._sync_engine.function.add_to_role_policy(
            any_connector_bucket(engine_bucket_actions + engine_object_actions)
        )
        for statement in managed_intake(
            bucket_actions=engine_bucket_actions,
            object_actions=engine_object_actions,
            sid="SyncEngineManagedIntake",
        ):
            self._sync_engine.function.add_to_role_policy(statement)
        # A sync re-evaluates the version retention first; a change is pushed
        # into the connector Worker's VERSION_RETENTION, as the liveness probe does.
        self._sync_engine.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:GetFunctionConfiguration", "lambda:UpdateFunctionConfiguration"],
                # The connector Worker only (``-<short id>-ingest``), never a CDK function
                # under the same prefix, which would step around the role boundary.
                resources=[
                    f"arn:aws:lambda:*:{self.account}:function:"
                    f"{connector_resource_prefix}-????????-ingest"
                ],
            )
        )
        # S3 Batch Operations permissions. PutJobTagging is required because create_job
        # is called WITH Tags (ConnectorId/SyncJobId/ManagedBy) — without it CreateJob
        # itself is denied.
        self._sync_engine.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "s3:CreateJob",
                    "s3:DescribeJob",
                    "s3:UpdateJobStatus",
                    "s3:PutJobTagging",
                ],
                resources=["*"],
            )
        )
        # IAM PassRole for S3 Batch Operations
        self._sync_engine.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["iam:PassRole"],
                resources=[f"arn:aws:iam::{self.account}:role/*batch*"],
            )
        )
        # Per-sync intake functions: create, reserve, reuse, delete; by name only.
        self._sync_engine.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:CreateFunction",
                    "lambda:PutFunctionConcurrency",
                    "lambda:GetFunction",
                    "lambda:GetFunctionConfiguration",
                    "lambda:DeleteFunction",
                    "lambda:TagResource",
                ],
                resources=intake_arns,
            )
        )
        self._sync_engine.function.add_to_role_policy(
            iam.PolicyStatement(actions=["lambda:GetAccountSettings"], resources=["*"])
        )
        self._sync_intake_role.grant_pass_role(self._sync_engine.function)
        self._sync_intake_code.grant_read(self._sync_engine.function)

        # SSM param for sync engine ARN
        ssm.StringParameter(
            self,
            "SyncEngineLambdaArnParam",
            parameter_name=ConnectorService.SSMPaths.sync_engine_lambda_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._sync_engine.function.function_arn,
        )

        # Create Sync Relay Lambda (rate limiter)
        self._sync_relay = factory.worker_function(
            "SyncRelay",
            execution_role=factory.role_class("connector-sync"),
            function_name="connector-sync-relay",
            entry="backend/src/connectors/workers/sync/relay",
            handler="handler.handler",
            # NOT an API profile — this is SQS-triggered, so API Gateway's 29 s
            # limit is irrelevant. But the deadline still cannot simply become
            # BACKGROUND's 300 s: the sync-relay queue's visibility timeout is
            # 60 s, and a function that outruns visibility gets its message
            # redelivered while it is still working on it. So the timeout is
            # pinned under visibility and only the CPU moves (512 -> 1769 MB,
            # 0.29 -> 1.0 vCPU).
            profile=LambdaProfiles.custom(
                "sync-relay",
                memory_size_mb=1769,
                timeout_seconds=35,
                description="SQS worker pinned under its queue's 60s visibility timeout",
            ),
            description="Sync relay — rate-limited forwarder to connector queues",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            reserved_concurrent_executions=5,
            environment_variables={
                "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
                "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
            },
        )
        self._sync_job_table.table.grant_read_write_data(self._sync_relay.function)
        self._tables.connectors_table.grant_read_data(self._sync_relay.function)
        # SQS send to any connector ingestion queue
        self._sync_relay.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sqs:SendMessage"],
                resources=[f"arn:aws:sqs:*:{self.account}:{connector_resource_prefix}-*"],
            )
        )
        # Wire SQS event source
        self._sync_relay.function.add_event_source(
            lambda_events.SqsEventSource(
                self._sync_relay_queue,
                batch_size=10,
                max_batching_window=Duration.seconds(5),
                report_batch_item_failures=True,
            )
        )

        # Create Sync Processor Lambda
        # Resolve shared API Gateway endpoint for asset lookups
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )

        self._sync_processor = factory.worker_function(
            "SyncProcessor",
            execution_role=factory.role_class("connector-sync"),
            function_name="connector-sync-processor",
            entry="backend/src/connectors/workers/sync/processor",
            handler="handler.handler",
            # Latency-bound on the Asset Service, not compute-bound: it compares
            # a batch of objects against it, so a full vCPU stops the concurrent
            # calls time-slicing against each other. Invoked directly (sync
            # engine, S3 Batch Operations) rather than off a queue, so there is
            # no visibility timeout to stay under and the API-derived 35 s
            # deadline was a straight liability — a batch needing 36 s died.
            profile=LambdaProfiles.VCPU_1,
            description="Sync processor — compares objects against Asset Service",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                "RELAY_QUEUE_URL": self._sync_relay_queue.queue_url,
                # Each S3 Batch task names a chunk file of object keys the engine
                # wrote here; the processor refuses a chunk on any other bucket.
                "REPORTS_BUCKET": reports_bucket_name,
                "SYNC_WORK_QUEUE_URL": self._sync_work_queue.queue_url,
                "SYNC_CHUNK_CONCURRENCY": str(sync_cfg.lookup_concurrency),
            },
            reserved_concurrent_executions=sync_cfg.consumer_reserved_concurrency,
        )
        self._sync_job_table.table.grant_read_write_data(self._sync_processor.function)
        self._sync_relay_queue.grant_send_messages(self._sync_processor.function)
        self._sync_work_queue.grant_send_messages(self._sync_processor.function)
        # The sync's concurrency limit. S3 Batch has no concurrency setting, and a
        # reserved-concurrency cap below Batch's pace made it back off ~6 minutes at
        # a time (93 s uncapped, 13 min at 100 in a test run). The event source's
        # MaximumConcurrency holds messages on the queue instead of throttling.
        self._sync_consumer_source = lambda_events.SqsEventSource(
            self._sync_work_queue,
            # deploy-config connector_sync: how fast the backlog reaches the
            # connector worker and the pipelines.
            batch_size=sync_cfg.consumer_batch_size,
            max_batching_window=Duration.seconds(sync_cfg.consumer_batching_window_seconds),
            report_batch_item_failures=True,
            max_concurrency=sync_cfg.consumer_max_concurrency,
        )
        self._sync_processor.function.add_event_source(self._sync_consumer_source)
        # Every SQS message is deleted 14 days after it was first sent. Alarm at 10
        # days of waiting, so a stalled backlog is seen while it can still drain.
        old_work = cloudwatch.Alarm(
            self,
            "SyncWorkOldestMessageAlarm",
            alarm_name=f"{props.resource_prefix}-{props.environment}-sync-work-oldest-message",
            alarm_description=(
                "A sync work-queue message has waited 10 days; SQS deletes it at 14. "
                "Raise the sync consumer's MaximumConcurrency (Sync History, live view) "
                "or the downstream pipelines' capacity."
            ),
            metric=self._sync_work_queue.metric_approximate_age_of_oldest_message(
                period=Duration.minutes(15), statistic="Maximum"
            ),
            threshold=10 * 86400,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        if observability.alarm_topic is not None:
            old_work.add_alarm_action(cloudwatch_actions.SnsAction(observability.alarm_topic))
        # Read-only, and only the manifests and chunk files (not the reports).
        self._sync_processor.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadSyncManifests",
                actions=["s3:GetObject"],
                resources=[f"arn:aws:s3:::{reports_bucket_name}/{manifests_prefix}"],
            )
        )
        # History import lists one new object's older versions .
        self._sync_processor.function.add_to_role_policy(
            any_connector_bucket(["s3:ListBucketVersions"])
        )
        for statement in managed_intake(
            bucket_actions=["s3:ListBucketVersions"], sid="SyncProcessorManagedIntake"
        ):
            self._sync_processor.function.add_to_role_policy(statement)

        # Background retry of a sync's failed objects (all, by reason, by prefix).
        # Continues itself with a cursor before its 15 minutes run out. Its own
        # role: lambda:InvokeFunction (on itself) may not sit on a shared role.
        retry_name = f"{props.resource_prefix}-{props.environment}-connector-sync-retry"
        self._sync_retry = factory.worker_function(
            "SyncRetry",
            function_name="connector-sync-retry",
            entry="backend/src/connectors/workers/sync/retry",
            handler="handler.handler",
            profile=LambdaProfiles.HEAVY,
            description="Sync retry: re-queues a sync's failed objects in the background",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
                "SYNC_WORK_QUEUE_URL": self._sync_work_queue.queue_url,
            },
        )
        self._sync_job_table.table.grant_read_write_data(self._sync_retry.function)
        self._sync_work_queue.grant_send_messages(self._sync_retry.function)
        self._sync_retry.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[f"arn:aws:lambda:{self.region}:{self.account}:function:{retry_name}"],
            )
        )

        # Wire processor ARN back to sync engine (created before processor)
        self._sync_engine.function.add_environment(
            "PROCESSOR_LAMBDA_ARN", self._sync_processor.function.function_arn
        )
        # Grant sync engine permission to invoke processor via S3 Batch Operations
        self._sync_processor.function.grant_invoke(self._sync_engine.function)
        # S3 Batch Operations invokes the processor per manifest object.
        self._sync_processor.function.grant_invoke(self._batch_ops_role)

        # Create Sync Completion Monitor Lambda
        self._sync_completion = ScheduledLambdaConstruct(
            self,
            "SyncCompletion",
            props=ScheduledLambdaProps(
                function_name="connector-sync-completion",
                entry="backend/src/connectors/workers/sync/completion",
                environment=props.environment,
                metrics_namespace="MediaLake",
                resource_prefix=props.resource_prefix,
                description="Sync completion monitor — checks active jobs for completion",
                handler="handler.handler",
                schedule=events.Schedule.rate(Duration.minutes(1)),
                additional_layers=[connectors_domain_layer],
                exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
                environment_variables={
                    "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
                    "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
                    "ACCOUNT_ID": self.account,
                    "RESOURCE_PREFIX": props.resource_prefix,
                    "SYNC_FAILED_RETENTION_DAYS": str(sync_cfg.failed_sync_retention_days),
                },
                log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            ),
        )
        self._sync_job_table.table.grant_read_write_data(self._sync_completion.function)
        self._tables.connectors_table.grant_read_write_data(self._sync_completion.function)
        # S3 Batch Operations status checking
        self._sync_completion.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:DescribeJob"],
                resources=["*"],
            )
        )
        # Deletes a sync's intake function when the sync succeeds or its kept
        # function expires; never creates one.
        self._sync_completion.function.add_to_role_policy(
            iam.PolicyStatement(actions=["lambda:DeleteFunction"], resources=intake_arns)
        )

        # Create Health Transition Lambda
        self._health_transition = factory.worker_function(
            "HealthTransition",
            function_name="connector-health-transition",
            entry="backend/src/connectors/workers/health",
            profile=LambdaProfiles.BACKGROUND,
            description="Health transition — updates connector status from alarms",
            handler="handler.handler",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
            },
        )
        self._tables.connectors_table.grant_read_write_data(self._health_transition.function)
        self._health_transition.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )
        # Subscribe health Lambda to SNS topic
        self._health_sns_topic.add_subscription(
            sns_subs.LambdaSubscription(self._health_transition.function)
        )

        # Per-connector Worker Lambdas are provisioned AT RUNTIME by the Connectors API
        # Lambda, each on its OWN least-privilege scoped role created by the
        # provisioner. There is NO shared ConnectorLambdaRole and NO shared-Lambda
        # fallback (removed — no backward compatibility). We resolve the Asset Service
        # execute-api ARN here and hand it to the provisioner (ASSET_API_EXECUTE_ARN) so
        # each scoped role can invoke the Asset Service (SigV4-signed) itself.
        rest_api_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_id(props.resource_prefix, props.environment),
        )
        self._rest_api_id = rest_api_id
        self._asset_api_execute_arn = (
            f"arn:aws:execute-api:{self.region}:{self.account}:{rest_api_id}/v1/*/assets*"
        )

        # There is deliberately NO connector redrive poller. Each per-connector Tier-1
        # DLQ is subscribed to the platform DLQ escalator by the runtime provisioner
        # (see ConnectorProvisioner._attach_dlq_escalator) — CDK cannot wire it, because
        # the queue does not exist until a connector is created. Arrival on the DLQ, not
        # a schedule, drives the write into the failed-message inbox, and the queue
        # carries the discovery + replay-target tags that inbox needs.

        # Create Liveness Probe Lambda — scheduled fleet-wide sweep that
        # re-verifies each connector's delivery config (flags config failure, NOT event silence),
        # stamps last_successful_ingest from the ObjectsIngested metric, and emits the
        # HumanReviewBacklog gauge time-series. Shared across all connectors.
        self._liveness_probe = ScheduledLambdaConstruct(
            self,
            "LivenessProbe",
            props=ScheduledLambdaProps(
                function_name="connector-liveness-probe",
                entry="backend/src/connectors/workers/liveness_probe",
                vpc_config=private_api_vpc_config(
                    self, resource_prefix=props.resource_prefix, environment=props.environment
                ),
                environment=props.environment,
                metrics_namespace="MediaLake",
                resource_prefix=props.resource_prefix,
                description="Connector liveness probe — config verification + liveness signals",
                handler="handler.handler",
                schedule=events.Schedule.rate(Duration.minutes(5)),
                additional_layers=[connectors_domain_layer],
                exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
                environment_variables={
                    "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
                    "HUMAN_REVIEW_TABLE": self._tables.human_review_table.table_name,
                    # Satellite directory read (GET /config/settings/regions).
                    EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                    # REQUIRED by ConnectorResourceNames.from_env() (no fallback):
                    # the probe reconstructs per-connector rule names as
                    # {RESOURCE_PREFIX}-{ENVIRONMENT}-connector-{id8}-rule.
                    # ENVIRONMENT is auto-injected by BaseLambda.
                    "RESOURCE_PREFIX": props.resource_prefix,
                    # Queue-stats floor publishes realtime gauges (ScheduledLambdaConstruct
                    # does not auto-inject the bus name the way LambdaFactory does).
                    **event_bus_env(
                        self,
                        resource_prefix=props.resource_prefix,
                        environment=props.environment,
                        event_bus_name=props.event_bus_name,
                    ),
                },
                log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            ),
        )
        # Scan + stamp signals on connector records; read the Human Review backlog count.
        self._tables.connectors_table.grant_read_write_data(self._liveness_probe.function)
        self._tables.human_review_table.grant_read_data(self._liveness_probe.function)
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                # Re-verify the connector EventBridge rule state.
                actions=["events:DescribeRule"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:rule/{connector_resource_prefix}-*"
                ],
            )
        )
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                # Push a changed match_s3 version retention into the connector Worker's
                # VERSION_RETENTION.
                actions=["lambda:GetFunctionConfiguration", "lambda:UpdateFunctionConfiguration"],
                # The connector Worker only (``-<short id>-ingest``), never a CDK function
                # under the same prefix, which would step around the role boundary.
                resources=[
                    f"arn:aws:lambda:*:{self.account}:function:"
                    f"{connector_resource_prefix}-????????-ingest"
                ],
            )
        )
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                # Re-filter a connector's classic rule when the shared S3 event pattern
                # changes (connectors/domain/route_refilter.py, ROUTE_PATTERN_VERSION).
                # Any Region: a same-account connector in another Region keeps its rule
                # on that Region's default bus.
                actions=["events:PutRule"],
                resources=[f"arn:aws:events:*:{self.account}:rule/{connector_resource_prefix}-*"],
            )
        )
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                # Re-filter routes that live in satellite / customer accounts: assume the
                # satellite's role (ExternalId-gated) and put the rule there. Same ARN
                # patterns as the API Lambda's cross-account assume grant below.
                actions=["sts:AssumeRole"],
                resources=[
                    "arn:aws:iam::*:role/*MediaLakeExecutionRole",
                    "arn:aws:iam::*:role/*MediaLakeTrustRole",
                ],
            )
        )
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                # Satellites are the config domain's: the role and external id to assume
                # come from GET /config/settings/regions (identity connectors-service).
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    f"{self._rest_api_id}/v1/GET/config/settings/regions"
                ],
            )
        )
        if EventsV2.supported(self.region):
            self._liveness_probe.function.add_to_role_policy(
                iam.PolicyStatement(
                    # Re-verify the connector's EventsV2 subscribers (V2-routed
                    # connectors have no classic rule), and re-filter them when the
                    # shared S3 event pattern changes. A subscriber's ARN sits under its
                    # bus (``event-busv2/<bus>/...``), so a grant on ``subscriber/...``
                    # alone was denied on every sweep and the route stayed stale. Same
                    # pair of resources as ``_grant_connector_route_management``.
                    actions=["events:DescribeSubscriber", "events:UpdateSubscriber"],
                    resources=[
                        EventsV2.bus_arn_pattern(
                            partition=self.partition,
                            region=self.region,
                            account=self.account,
                            bus_name=EventsV2.bus_name(props.resource_prefix, props.environment),
                        ),
                        EventsV2.subscriber_arn_pattern(
                            partition=self.partition,
                            region=self.region,
                            account=self.account,
                            name_prefix=f"{connector_resource_prefix}-",
                        ),
                    ],
                )
            )
        # Verify S3 notification config + bucket reachability (best-effort; cross-account
        # buckets may deny — the probe never false-flags on AccessDenied).
        # GetBucketVersioning / GetLifecycleConfiguration: daily re-evaluation
        # of match_s3 version retention.
        probe_bucket_actions = [
            "s3:GetBucketNotificationConfiguration",
            "s3:ListBucket",
            "s3:GetBucketVersioning",
            "s3:GetLifecycleConfiguration",
        ]
        self._liveness_probe.function.add_to_role_policy(any_connector_bucket(probe_bucket_actions))
        for statement in managed_intake(
            bucket_actions=probe_bucket_actions, sid="LivenessManagedIntake"
        ):
            self._liveness_probe.function.add_to_role_policy(statement)
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                # Read ObjectsIngested for last-ingest + emit the HumanReviewBacklog gauge.
                # GetMetricData + ListMetrics: last-ingest is a SEARCH expression,
                # because the Worker's metric carries more dimensions than the probe names.
                actions=[
                    "cloudwatch:GetMetricStatistics",
                    "cloudwatch:GetMetricData",
                    "cloudwatch:ListMetrics",
                    "cloudwatch:PutMetricData",
                ],
                resources=["*"],
            )
        )
        # Queue-stats convergence floor: the probe re-samples queue/DLQ depths on its
        # 5-minute sweep (paused/quiet connectors emit no events) and publishes the
        # same realtime gauge as the event-driven sampler below.
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sqs:GetQueueAttributes"],
                resources=[f"arn:aws:sqs:*:{self.account}:{connector_resource_prefix}-*"],
            )
        )
        self._liveness_probe.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )

        # ------------------------------------------------------------------
        # Queue-stats sampler (event-driven, debounced): connector activity
        # events (ObjectIngested, DLQ mutations, sync lifecycle) route through
        # an SQS buffer into a sampler that reads live queue/DLQ depths (at
        # most ~1/s per connector via a DynamoDB debounce slot) and publishes
        # a ``RealtimePublishRequested`` gauge on ``connectors:tenant:{id}``.
        # The buffer batches (≤1s window) so an ingest storm becomes a few
        # batched invocations, and in-batch dedupe collapses them to one
        # sample per connector.
        # ------------------------------------------------------------------
        self._queue_stats_mq = ManagedQueue(
            self,
            "QueueStats",
            ManagedQueueProps(
                name="connector-queue-stats",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                visibility_timeout=Duration.seconds(60),
                # Gauges are only worth delivering fresh — the 5-minute liveness
                # floor supersedes anything older, so expire instead of piling up.
                # The DLQ keeps the full 14 days: a *failed* sample is evidence
                # even though a stale successful one is worthless.
                retention_period=Duration.minutes(10),
            ),
        )
        self._queue_stats_queue = self._queue_stats_mq.queue

        # Runtime-provisioned per-connector EventBridge rules add this queue as
        # a second target (the arrival-side sampler nudge — see
        # provisioner.provision_connector step 5). CDK-declared rules get their
        # send-permission auto-wired by events_targets.SqsQueue below, but rules
        # that do not exist until a connector is created need a standing
        # resource policy scoped to the per-connector rule name pattern.
        self._queue_stats_queue.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowConnectorRuleArrivalNudge",
                effect=iam.Effect.ALLOW,
                principals=[iam.ServicePrincipal("events.amazonaws.com")],
                actions=["sqs:SendMessage"],
                resources=[self._queue_stats_queue.queue_arn],
                conditions={
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:aws:events:{self.region}:{self.account}:rule/"
                            f"{connector_resource_prefix}-*"
                        )
                    }
                },
            )
        )

        self._queue_stats_sampler = factory.worker_function(
            "QueueStatsSampler",
            function_name="connector-queue-stats",
            entry="backend/src/connectors/workers/queue_stats",
            handler="handler.handler",
            # Same reasoning as SyncRelay: SQS-triggered, so the API profile's
            # 35 s had nothing to do with API Gateway, but the queue-stats queue's
            # visibility timeout is 60 s and the deadline must stay under it or a
            # sample is redelivered mid-flight. Raising visibility instead would
            # fight this queue's design — its gauges are deliberately allowed to
            # expire, because the 5-minute liveness floor supersedes anything
            # older. So only the CPU moves (512 -> 1024 MB).
            profile=LambdaProfiles.custom(
                "queue-stats-sampler",
                memory_size_mb=1024,
                timeout_seconds=35,
                description="SQS worker pinned under its queue's 60s visibility timeout",
            ),
            description="Connector queue-stats sampler — debounced realtime queue/DLQ gauges",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
                "HUMAN_REVIEW_TABLE": self._tables.human_review_table.table_name,
                "TRIGGER_QUEUE_URL": self._queue_stats_queue.queue_url,
            },
        )
        # Debounce slot + stats stamp on the connector item; HR backlog count.
        self._tables.connectors_table.grant_read_write_data(self._queue_stats_sampler.function)
        self._tables.human_review_table.grant_read_data(self._queue_stats_sampler.function)
        # Consume triggers + self-requeue the delayed trailing resample marker.
        self._queue_stats_queue.grant_consume_messages(self._queue_stats_sampler.function)
        self._queue_stats_queue.grant_send_messages(self._queue_stats_sampler.function)
        # Read live depths from any per-connector ingestion/DLQ queue (region *
        # because satellite connectors deploy cross-region, mirroring sync relay).
        self._queue_stats_sampler.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sqs:GetQueueAttributes"],
                resources=[f"arn:aws:sqs:*:{self.account}:{connector_resource_prefix}-*"],
            )
        )
        # Publish the realtime gauge envelope to the central bus.
        self._queue_stats_sampler.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )
        self._queue_stats_sampler.function.add_event_source(
            lambda_events.SqsEventSource(
                self._queue_stats_queue,
                batch_size=25,
                max_batching_window=Duration.seconds(1),
                # The handler returns batchItemFailures for connectors whose sample
                # raised; without this flag Lambda ignores them and deletes the batch.
                report_batch_item_failures=True,
            )
        )

        # Route connector activity events into the sampler's buffer. ObjectIngested
        # is the high-frequency drain signal (one per ingested object); sync
        # lifecycle events cover the remaining depth changes.
        central_bus = events.EventBus.from_event_bus_name(
            self, "CentralEventBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "QueueStatsTriggerRule",
            rule_name=f"{props.resource_prefix}-{props.environment}-connector-queue-stats-trigger",
            event_bus=central_bus,
            description="Connector activity events → queue-stats sampler buffer",
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"],
                detail_type=[
                    "ObjectIngested",
                    "ConnectorSyncStarted",
                    "ConnectorSyncCompleted",
                    "ConnectorSyncFailed",
                    "ConnectorSyncCancelled",
                ],
            ),
            targets=[AppBusTarget.queue(self._queue_stats_queue)],
        )

        # The DLQ half of that signal, on its own rule because it now comes from a
        # different source.
        #
        # This rule used to carry four connector-scoped detail-types —
        # ``DLQEventReplayed``, ``DLQEventModifiedAndReplayed``, ``DLQEventDiscarded``
        # and ``DLQBulkActionCompleted``. Nothing emits them any more: the per-connector
        # dead-letter API was replaced by the platform failed-message inbox, which
        # publishes ``DlqEvent*`` (note the casing) on ``media-lake.platform``. The
        # A conformance check is what surfaced it — the rule was subscribing to
        # nothing, so a replay silently stopped waking the sampler and queue depth went
        # stale until the next ingest.
        #
        # Kept as a second rule rather than folded into the one above: combining them
        # would mean a pattern whose source and detail-type lists cross-multiply into
        # pairs nobody emits, which is the same defect in a subtler form.
        app_bus_rule(
            self,
            "QueueStatsDlqTriggerRule",
            rule_name=(f"{props.resource_prefix}-{props.environment}-connector-queue-stats-dlq"),
            event_bus=central_bus,
            description="Platform dead-letter mutations → queue-stats sampler buffer",
            event_pattern=events.EventPattern(
                source=[PlatformObservability.EVENT_SOURCE],
                detail_type=[
                    PlatformObservability.EVENT_TYPE_DLQ_ESCALATED,
                    PlatformObservability.EVENT_TYPE_DLQ_REPLAYED,
                    PlatformObservability.EVENT_TYPE_DLQ_DISCARDED,
                ],
            ),
            targets=[AppBusTarget.queue(self._queue_stats_queue)],
        )

        # An integration's sign-in lost or restored → "reconnect" on the connectors that
        # name it.
        self._integration_authorization = factory.worker_function(
            "IntegrationAuthorization",
            function_name="connector-integration-authorization",
            entry="backend/src/connectors/workers/integration_authorization",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            description="Marks connectors whose integration needs a new sign-in (or clears it)",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
            },
        )
        self._tables.connectors_table.grant_read_write_data(
            self._integration_authorization.function
        )
        self._integration_authorization.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )
        # Durable: a lost event would leave a connector without its "reconnect" until the
        # next sign-in. One subscription: the reasons are the lost event's two and the
        # sign-in's; the refresh worker's own CredentialRotated carries none.
        BufferedSubscription(
            self,
            "IntegrationAuthorizationSubscription",
            BufferedSubscriptionProps(
                name="connector-integration-authorization",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                event_bus=central_bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.integrations"],
                    detail_type=["IntegrationAuthorizationLost", "CredentialRotated"],
                    detail={"reason": ["invalid_grant", "token_storage_failed", "oauth_sign_in"]},
                ),
                function=self._integration_authorization.function,
                observability=observability,
                max_concurrency=5,
            ),
        )

        if not props.deploy_api:
            return

        # Import shared REST API from SSM (deploy-time resolution for fresh deploy support)
        self._rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        # Create authorizer (same pattern as ConfigServiceStack)
        self._authorizer_id = self._create_authorizer()

        # Deterministic resolution for version catalog resources
        version_table_name = ResourceNames.table_name(
            "connector-versions", props.environment, props.resource_prefix
        )
        artifact_bucket_name = ArtifactsBucket.bucket_name_for(
            props.environment,
            props.resource_prefix,
            account_id=self.account,
            region=self.region,
        )

        # Resolve layer ARNs for per-connector Lambda provisioning
        powertools_layer_arn = LambdaConstants.powertools_layer_arn(Stack.of(self).region, "arm64")
        shared_utils_layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            LambdaLayers.SSMPaths.layer_arn(
                props.resource_prefix, "shared-utilities", "3.13", "arm64", props.environment
            ),
        )

        # Resolve shared API Gateway endpoint for per-connector Lambdas
        # (api_gateway_endpoint already resolved above for sync processor)

        # ---- Async CRC64NVME compute worker ----
        # When an object has no native ChecksumCRC64NVME, the per-connector Worker enqueues a
        # compute request here; this heavy-profile worker streams the object, computes the
        # digest, and re-registers it with the checksum. Non-blocking to ingestion.
        self._checksum_compute_mq = ManagedQueue(
            self,
            "ChecksumCompute",
            ManagedQueueProps(
                name="checksum-compute",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=5,
                # Longer than the HEAVY 15-min timeout so a slow large-object hash is
                # not redelivered mid-flight.
                visibility_timeout=Duration.minutes(16),
                retention_period=Duration.days(14),
            ),
        )
        self._checksum_compute_queue = self._checksum_compute_mq.queue
        self._checksum_compute = factory.worker_function(
            "ChecksumCompute",
            function_name="connector-checksum-compute",
            entry="backend/src/connectors/workers/checksum_compute",
            handler="handler.handler",
            profile=LambdaProfiles.HEAVY,
            description="Async CRC64NVME compute — streams objects, computes the digest, re-registers",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
                # Its own queue: a hash about to outrun the invocation continues in a
                # new one from the saved offset, so no object is too large to hash.
                "CHECKSUM_COMPUTE_QUEUE_URL": self._checksum_compute_queue.queue_url,
            },
        )
        self._checksum_compute.function.add_event_source(
            lambda_events.SqsEventSource(self._checksum_compute_queue, batch_size=1)
        )
        self._checksum_compute_queue.grant_send_messages(self._checksum_compute.function)
        # A version the Asset Service holds until its checksum is known (hash_pending)
        # goes back to the connector Worker's own queue with the checksum, the way the
        # sync relay forwards to it.
        self._checksum_compute.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReturnHeldVersionsToConnectors",
                actions=["sqs:SendMessage"],
                resources=[f"arn:aws:sqs:*:{self.account}:{connector_resource_prefix}-*"],
            )
        )
        # Stream/read customer objects to hash them.
        # GetObjectVersion: the compute hashes the S3 version the Worker
        # registered, not the latest.
        checksum_read = ["s3:GetObject", "s3:GetObjectVersion"]
        self._checksum_compute.function.add_to_role_policy(any_connector_bucket(checksum_read))
        for statement in managed_intake(object_actions=checksum_read, sid="ChecksumManagedIntake"):
            self._checksum_compute.function.add_to_role_policy(statement)
        # ...and DECRYPT them. GetObject on an SSE-KMS object needs kms:Decrypt on the
        # object's key, and this role had none: every object in the platform's own
        # uploads bucket (encrypted with the core CMK) failed with AccessDenied
        # "no identity-based policy allows the kms:Decrypt action" and never got its
        # CRC64NVME (observed on a test deployment). Decrypt only — the worker never writes — and
        # only through S3, the same shape the pipelines stack grants its bucket
        # readers. A customer CMK in another account still needs its own key policy.
        self._checksum_compute.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DecryptObjectsBeingHashed",
                actions=["kms:Decrypt"],
                resources=[f"arn:aws:kms:{self.region}:{self.account}:key/*"],
                conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
            )
        )
        # Re-register via the Asset Service (SigV4/execute-api).
        self._checksum_compute.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"], resources=[self._asset_api_execute_arn]
            )
        )

        # A connector's ``fullSyncSchedule`` is a Scheduler schedule that starts the sync
        # engine (``provision_scheduled_sync``), and Scheduler invokes its target through
        # a role it is passed. None existed — SCHEDULER_ROLE_ARN was left empty — so
        # every schedule was refused. Trusted by Scheduler in this account's default
        # group (where the schedules are created) and allowed to start the sync engine
        # and nothing else. The API's ``{prefix}-scheduler-*`` PassRole grant covers
        # handing it to Scheduler.
        self._connector_sync_scheduler_role = iam.Role(
            self,
            "ConnectorSyncSchedulerRole",
            role_name=f"{connector_resource_prefix}-scheduler-sync",
            assumed_by=iam.ServicePrincipal(
                "scheduler.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnEquals": {
                        "aws:SourceArn": (
                            f"arn:aws:scheduler:{self.region}:{self.account}:schedule-group/default"
                        )
                    },
                },
            ),
            description="EventBridge Scheduler starts scheduled connector full syncs",
        )
        self._connector_sync_scheduler_role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[self._sync_engine.function.function_arn],
            )
        )

        # A ``poll`` connector (a live-source type) has no queue: a
        # Scheduler schedule (``{prefix}-{env}-connector-{id}-tick``, rate(1 minute))
        # invokes its worker with ``{"action": "tick"}`` through this role. One role
        # for every poll connector, trusted by Scheduler in this account's default
        # group only (like the sync role above) and allowed to invoke connector
        # functions and nothing else. The API's ``{prefix}-scheduler-*`` PassRole
        # grant covers handing it to Scheduler.
        self._connector_tick_scheduler_role = iam.Role(
            self,
            "ConnectorTickSchedulerRole",
            role_name=f"{connector_resource_prefix}-scheduler-tick",
            assumed_by=iam.ServicePrincipal(
                "scheduler.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnEquals": {
                        "aws:SourceArn": (
                            f"arn:aws:scheduler:{self.region}:{self.account}:schedule-group/default"
                        )
                    },
                },
            ),
            description="EventBridge Scheduler ticks poll connector workers",
        )
        self._connector_tick_scheduler_role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{connector_resource_prefix}-*"
                ],
            )
        )

        # Permissions boundary on every per-connector role (runtime-role-boundaries
        # spec). The document lives beside the provisioner that creates the roles,
        # so backend tests check every inline policy it writes against this file.
        stem = f"{props.resource_prefix}-{props.environment}"
        self._connector_role_boundary = iam.ManagedPolicy(
            self,
            "ConnectorRoleBoundary",
            managed_policy_name=ConnectorService.role_boundary_name(
                props.resource_prefix, props.environment
            ),
            description=(
                "Permissions boundary for per-connector ingest roles created by the "
                "connectors API: caps them at connector object, queue, event, logging "
                "and Asset Service access, whatever their inline policy says."
            ),
            document=render_boundary_document(
                ConnectorService.ROLE_BOUNDARY_TEMPLATE,
                {
                    "Account": self.account,
                    "Stem": stem,
                    "EventBusName": props.event_bus_name,
                    "ChecksumComputeQueueArn": self._checksum_compute_queue.queue_arn,
                    "HumanReviewTableArn": self._tables.human_review_table.table_arn,
                    "ManagedIntakeBucket": self._uploads_bucket_name,
                    # The wildcard statement excludes every platform bucket; the managed
                    # intake bucket is the one named statement.
                    "PlatformBucketArnPatterns": PlatformBuckets.arn_patterns(
                        props.resource_prefix, props.environment, self.account
                    ),
                },
            ),
        )

        # Environment shared by the API Lambda and the asynchronous provisioning
        # worker. They are two entry points into ONE bundle, so provisioning reads
        # the same variables either way — a second literal here is how the two
        # would quietly start to disagree.
        connectors_api_env = {
            # The version retention default a connector inherits.
            **props.asset_versions_env,
            # NOT here, on purpose: the landing bucket key, the outbound OIDC issuer and the
            # template repository and ref (ConnectorService.LANDING_BUCKET_KMS_KEY_ENV and
            # the three names beside it). This environment is at Lambda's 4 KB limit; the
            # service reads the first two from SSM and has defaults for the others.
            # network.private_deployment: where the per-connector functions join the VPC
            # (empty while the API is public).
            **runtime_network_environment(
                self, resource_prefix=props.resource_prefix, environment=props.environment
            ),
            "CONNECTORS_TABLE": self._tables.connectors_table.table_name,
            # Every same-account connector role must carry this boundary; IAM
            # refuses the API's role writes otherwise (backend provisioner.py).
            ConnectorService.ROLE_BOUNDARY_ENV: self._connector_role_boundary.managed_policy_arn,
            # The provisioner refuses a connector on a platform bucket other than the
            # managed intake bucket. The compact form (two patterns), not the exact
            # per-bucket list the boundary excludes: the exact list is about 620
            # characters, and this function's environment is already near Lambda's
            # 4 KB limit, which is enforced at deploy time only. The compact pattern
            # is also the one per-pipeline roles exclude, so a bucket refused here is
            # exactly a bucket no pipeline could read.
            ConnectorService.PLATFORM_BUCKET_PATTERNS_ENV: ",".join(
                PlatformBuckets.compact_arn_patterns(
                    props.resource_prefix, props.environment, self.account
                )
            ),
            ConnectorService.MANAGED_INTAKE_BUCKET_ENV: self._uploads_bucket_name,
            "HUMAN_REVIEW_TABLE": self._tables.human_review_table.table_name,
            "VERSION_TABLE": version_table_name,
            "ARTIFACT_BUCKET": artifact_bucket_name,
            # Asset Service execute-api ARN granted to each per-connector scoped role
            # (there is no shared ConnectorLambdaRole).
            "ASSET_API_EXECUTE_ARN": self._asset_api_execute_arn,
            # Async CRC64NVME compute queue — passed to per-connector Workers.
            "CHECKSUM_COMPUTE_QUEUE_URL": self._checksum_compute_queue.queue_url,
            "CHECKSUM_COMPUTE_QUEUE_ARN": self._checksum_compute_queue.queue_arn,
            "CONNECTOR_LAMBDA_LAYERS": self._resolve_connector_layers(),
            "POWERTOOLS_LAYER_ARN": powertools_layer_arn,
            "SHARED_UTILITIES_LAYER_ARN": shared_utils_layer_arn,
            "SYNC_LAMBDA_ARN": self._sync_engine.function.function_arn,
            "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
            EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
            # The role a connector's full-sync schedule invokes the sync engine with.
            "SCHEDULER_ROLE_ARN": self._connector_sync_scheduler_role.role_arn,
            # The role a poll connector's tick schedule invokes its worker with.
            "CONNECTOR_TICK_ROLE_ARN": self._connector_tick_scheduler_role.role_arn,
            # The platform route a poll connector's worker resolves its integration
            # through (POST /integrations/{id}/resolve), granted on its scoped role
            # beside ASSET_API_EXECUTE_ARN.
            "INTEGRATION_API_EXECUTE_ARN": (
                f"arn:aws:execute-api:{self.region}:{self.account}:"
                f"{rest_api_id}/v1/POST/integrations/*/resolve"
            ),
            # Decrypt for a poll connector's integration secret, when the
            # deployment encrypts integration secrets with its own key.
            "INTEGRATIONS_CMK_ARN": props.integrations_cmk_arn,
            "HEALTH_SNS_TOPIC_ARN": self._health_sns_topic.topic_arn,
            "AWS_ACCOUNT_ID": self.account,
            # The runtime provisioner subscribes each per-connector Tier-1 DLQ to
            # the platform escalator, so a connector's exhausted messages reach the
            # same failed-message inbox as every CDK-declared queue's. CDK cannot
            # wire these: the queues do not exist until a connector is created.
            "ESCALATOR_FUNCTION_ARN": observability.escalator_function_arn,
            # RESOURCE_PREFIX lets the runtime provisioner name per-connector
            # resources as {resource_prefix}-{environment}-connector-* (ENVIRONMENT
            # is auto-injected by LambdaFactory). Must match the IAM grants below.
            "RESOURCE_PREFIX": self._props.resource_prefix,
            # Arrival-side queue-stats nudge: the provisioner adds this queue as a
            # second target on each per-connector EventBridge rule so the live
            # gauge samples when objects ARRIVE, not only when the Worker drains.
            "QUEUE_STATS_TRIGGER_QUEUE_ARN": self._queue_stats_queue.queue_arn,
            # Webhook mode (live TAMS sources): a connector's key secret admits the
            # hooks ingress by this stable role name in its resource policy. One
            # constant, so the policy and the role WebhooksServiceStack creates agree.
            "WEBHOOKS_INGRESS_ROLE_NAME": WebhooksService.ingress_role_name(
                self._props.resource_prefix, self._props.environment
            ),
            # Webhook mode needs the hooks API: its base-URL parameter exists only when
            # the webhooks service is deployed, and webhook mode is refused (503) without it.
            "WEBHOOKS_BASE_URL_PARAMETER": WebhooksService.SSMPaths.base_url(
                self._props.resource_prefix, self._props.environment
            ),
            # Where the API dispatches webhook activation and deactivation (by name, as
            # the worker below is created after this environment).
            "CONNECTOR_PROVISIONING_FUNCTION": ConnectorService.provisioning_worker_function_name(
                self._props.resource_prefix, self._props.environment
            ),
            **self._create_connector_route_wiring(props, observability),
        }

        # Transactional outbox: connector lifecycle events are recorded with the change
        # (backend/src/connectors/infra/connector_outbox.py).
        self._outbox = EventOutbox(
            self,
            "ConnectorOutbox",
            props=EventOutboxProps(
                name="connector-outbox",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                encryption_key=None,
                removal_policy=RemovalPolicy.DESTROY,
                factory=factory,
                sweep_entry="backend/src/connectors/workers/outbox_sweep",
                domain_layer=connectors_domain_layer,
                metrics_service=CONNECTOR_OUTBOX_SWEEP_SERVICE,
                event_bus_name=props.event_bus_name,
                alarm_topic=observability.alarm_topic,
                sweep_exclude=["**/__pycache__", "**/*.pyc", "**/tests/**"],
                # The sync workers' shared role (they publish connector events too): the
                # stack's role ceiling counts every role.
                sweep_role=factory.role_class("connector-sync"),
            ),
        )
        connectors_api_env["OUTBOX_TABLE_NAME"] = self._outbox.table.table_name

        # Create Connectors API Lambda
        self._api_lambda = factory.api_function(
            "ConnectorsApi",
            entry="backend/src/connectors/api",
            handler="handler.handler",
            resource_path="connectors",
            rest_api=self._rest_api,
            authorizer_id=self._authorizer_id,
            description="Connector Service API",
            domain_layer=connectors_domain_layer,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables=connectors_api_env,
        )

        self._grant_connector_route_management(props, self._api_lambda.function)
        self._grant_sync_live_view(props, self._api_lambda.function)

        # Grant DynamoDB permissions to own tables
        self._tables.connectors_table.grant_read_write_data(self._api_lambda.function)
        # The API records lifecycle events with its writes; the provisioning worker
        # shares this role.
        self._outbox.grant_writer(self._api_lambda.function)
        self._tables.human_review_table.grant_read_write_data(self._api_lambda.function)
        self._sync_job_table.table.grant_read_data(self._api_lambda.function)
        # Allow the API to invoke the Sync Engine (manual + scheduled sync). The
        # SYNC_LAMBDA_ARN env var above tells trigger_sync which function to start;
        # without this grant the invoke is denied and the connector would stick in
        # "syncing" (no JOB row, so the completion monitor never releases the lock).
        self._sync_engine.function.grant_invoke(self._api_lambda.function)

        # Satellites are the config domain's: the API reads them through
        # GET /config/settings/regions (registry identity connectors-service,
        # config:read), never from the config table. The Explorer and Debug Console
        # look assets up through GET /assets/by-location on the same identity.
        self._api_lambda.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    f"{self._rest_api_id}/v1/GET/config/settings/regions",
                    f"arn:aws:execute-api:{self.region}:{self.account}:"
                    f"{self._rest_api_id}/v1/GET/assets/by-location",
                ],
            )
        )

        # Grant STS AssumeRole for cross-account bucket discovery and provisioning
        self._api_lambda.lambda_construct.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sts:AssumeRole"],
                resources=[
                    "arn:aws:iam::*:role/*MediaLakeExecutionRole",
                    "arn:aws:iam::*:role/*MediaLakeTrustRole",
                ],
            )
        )

        # Grant invoke permission for sync engine Lambda
        self._sync_engine.function.grant_invoke(self._api_lambda.function)

        # Live-source connectors: the sources API and the read route call the
        # connector's own worker (``list_available_sources`` / ``read_range``
        # synchronously, ``observe`` asynchronously). Scoped to connector functions.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{connector_resource_prefix}-*"
                ],
            )
        )
        # Poll provisioning: a poll worker's asynchronous invoke config (no retries,
        # a short event age — the next tick re-observes) and its optional reserved
        # concurrency. Deleting the function removes both.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:PutFunctionEventInvokeConfig",
                    "lambda:DeleteFunctionEventInvokeConfig",
                    "lambda:PutFunctionConcurrency",
                ],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{connector_resource_prefix}-*"
                ],
            )
        )

        # Grant IAM role management for per-connector roles
        # Per-connector roles: create and widen only under the boundary. For
        # PutRolePolicy IAM checks the boundary the role already carries, so a role
        # made before the boundary cannot be widened until the refresh sets it. The
        # ????????-role pattern keeps CDK roles (connector-sync-batch-role) out of
        # reach; no iam:DeleteRolePermissionsBoundary is granted.
        connector_role_arn_pattern = (
            f"arn:aws:iam::{self.account}:role/"
            f"{ConnectorService.runtime_role_name_pattern(props.resource_prefix, props.environment)}"
        )
        connector_function_arn_pattern = (
            f"arn:aws:lambda:*:{self.account}:function:"
            f"{ConnectorService.runtime_function_name_pattern(props.resource_prefix, props.environment)}"
        )
        # A poll connector's worker (a live-source type) is ``…-????????-poll``.
        connector_poll_function_arn_pattern = (
            f"arn:aws:lambda:*:{self.account}:function:"
            f"{ConnectorService.runtime_poll_function_name_pattern(props.resource_prefix, props.environment)}"
        )
        # The extra worker functions a type declares are ``…-????????-fn-*``.
        connector_worker_function_arn_pattern = (
            f"arn:aws:lambda:*:{self.account}:function:"
            f"{ConnectorService.runtime_worker_function_name_pattern(props.resource_prefix, props.environment)}"
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="CreateBoundedConnectorRole",
                actions=[
                    "iam:CreateRole",
                    "iam:PutRolePermissionsBoundary",
                    "iam:PutRolePolicy",
                ],
                resources=[connector_role_arn_pattern],
                conditions={
                    "StringEquals": {
                        "iam:PermissionsBoundary": self._connector_role_boundary.managed_policy_arn
                    }
                },
            )
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadAndRemoveConnectorRole",
                actions=[
                    "iam:GetRole",
                    "iam:TagRole",
                    "iam:ListRolePolicies",
                    "iam:DeleteRolePolicy",
                    "iam:DeleteRole",
                ],
                resources=[connector_role_arn_pattern],
            )
        )
        # PassRole for per-connector roles (requires condition)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["iam:PassRole"],
                resources=[connector_role_arn_pattern],
                conditions={
                    "StringEquals": {
                        "iam:PassedToService": "lambda.amazonaws.com",
                    },
                },
            )
        )
        # Grant Lambda create/delete for per-connector Lambdas. Functions only on the
        # ????????-ingest, ????????-poll and ????????-fn-* patterns: CDK functions such as
        # connector-sync-engine run as their own roles, and changing their code would step
        # around the boundary.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:CreateFunction",
                    "lambda:DeleteFunction",
                    "lambda:GetFunction",
                    "lambda:TagResource",
                ],
                resources=[
                    connector_function_arn_pattern,
                    connector_poll_function_arn_pattern,
                    connector_worker_function_arn_pattern,
                ],
            )
        )
        # network.private_deployment: the per-connector functions are created in the VPC
        # (``connectors_api_env`` carries where), and Lambda checks the subnets and
        # security groups with the creator's own rights.
        if private_deployment(resource_prefix=props.resource_prefix, environment=props.environment):
            self._api_lambda.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=list(RUNTIME_VPC_CREATOR_ACTIONS),
                    # EC2 Describe actions do not support resource-level scoping.
                    resources=["*"],
                )
            )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:GetLayerVersion",
                    "lambda:CreateEventSourceMapping",
                    "lambda:DeleteEventSourceMapping",
                    "lambda:GetEventSourceMapping",
                ],
                resources=[
                    f"arn:aws:lambda:*:{self.account}:layer:*",
                    f"arn:aws:lambda:*:{LambdaConstants.POWERTOOLS_LAYER_ACCOUNT}:layer:*",
                    f"arn:aws:lambda:*:{self.account}:event-source-mapping:*",
                ],
            )
        )

        # Grant permissions to version catalog resources via IAM policy
        version_table_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            ConnectorBuild.SSMPaths.version_table_arn(props.resource_prefix, props.environment),
        )

        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem"],
                resources=[version_table_arn, f"{version_table_arn}/index/*"],
            )
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[
                    f"arn:{self.partition}:s3:::{artifact_bucket_name}"
                    f"/{ArtifactsBucket.CONNECTORS_PREFIX}*"
                ],
            )
        )

        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                # UpdateFunctionCode: version upgrade/rollback.
                # Get/UpdateFunctionConfiguration: runtime push of
                # PREFIX_FILTER/DEDUP_CONFIG onto the running Worker on config PATCH.
                actions=[
                    "lambda:UpdateFunctionCode",
                    "lambda:GetFunctionConfiguration",
                    "lambda:UpdateFunctionConfiguration",
                ],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{ConnectorService.runtime_function_name_pattern(props.resource_prefix, props.environment)}",
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{ConnectorService.runtime_poll_function_name_pattern(props.resource_prefix, props.environment)}",
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{ConnectorService.runtime_worker_function_name_pattern(props.resource_prefix, props.environment)}",
                ],
            )
        )

        # S3 bucket discovery for available-buckets endpoint
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListAllMyBuckets", "s3:GetBucketLocation"],
                resources=["*"],
            )
        )
        # S3 Explorer same-account browse: list + per-object head for
        # any connected bucket in this account (cross-account browse goes through the
        # assumed MediaLakeExecutionRole instead). Read-only, no object writes.
        # Everything the API does to a connector's bucket, in ONE statement because each
        # wildcard statement carries the platform-bucket exclusion list and the role's
        # inline policies share a 10,240-character budget. The same actions and resources
        # as the separate statements they replace: browse (Explorer), read the version
        # retention (match_s3), enable EventBridge notifications, the browser-upload CORS
        # rule, and the storage-tier lifecycle rules (written only when a tenant
        # administrator opts a connector in, merged with the bucket's own rules, removed
        # by id on disable / delete). Bucket-configuration writes never reach a platform
        # bucket through this statement.
        api_read_bucket = [
            "s3:ListBucket",
            "s3:GetBucketVersioning",
            "s3:GetLifecycleConfiguration",
        ]
        api_read_object = ["s3:GetObject", "s3:GetObjectAttributes"]
        self._api_lambda.function.add_to_role_policy(
            any_connector_bucket(
                api_read_bucket
                + api_read_object
                + [
                    "s3:GetBucketNotification",
                    "s3:PutBucketNotification",
                    # Browser-upload CORS on connector buckets: the provisioner adds ONE
                    # identified rule additively when a connector opts into uploads and
                    # removes only that rule on delete (Get is required to preserve
                    # existing rules).
                    "s3:GetBucketCORS",
                    "s3:PutBucketCORS",
                    "s3:PutLifecycleConfiguration",
                ],
                sid="ConnectorBucketsOutsidePlatform",
            )
        )
        # A landing bucket is made (and unmade, when a create fails) by the provisioner,
        # under its own name pattern only: no other bucket gets these.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="LandingBucketProvisioning",
                actions=list(ConnectorService.LANDING_BUCKET_ACTIONS),
                resources=[f"arn:aws:s3:::{connector_resource_prefix}-*"],
            )
        )
        # The managed intake connector's bucket: browse and read it, and let the
        # provisioner turn on EventBridge notifications there (the deployment declares its
        # CORS and lifecycle, so those writes are not granted).
        for statement in managed_intake(
            bucket_actions=api_read_bucket
            + ["s3:GetBucketNotification", "s3:PutBucketNotification"],
            object_actions=api_read_object,
            sid="ApiManagedIntake",
        ):
            self._api_lambda.function.add_to_role_policy(statement)
        # Debug Console invocation stream: Logs Insights over the
        # per-connector Worker log groups. StartQuery is scoped to those log groups;
        # GetQueryResults does not support resource-level permissions (query-id-keyed).
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["logs:StartQuery"],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/lambda/{connector_resource_prefix}-*"
                ],
            )
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["logs:GetQueryResults"],
                resources=["*"],
            )
        )
        # Deleting a connector deletes its worker's log group: Lambda creates it on the
        # first invocation and never removes it with the function, and the connector's
        # runtime-registry row for it is dropped with the connector.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["logs:DeleteLogGroup"],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/lambda/{connector_resource_prefix}-*",
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/lambda/{connector_resource_prefix}-*:*",
                ],
            )
        )

        # STS AssumeRole for connectivity test (cross-account IAM role validation)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sts:AssumeRole"],
                resources=["*"],
                conditions={"StringLike": {"iam:ResourceTag/medialake": "connector"}},
            )
        )

        # EventBridge event publishing (Gap 1)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )

        # SQS provisioning for per-connector infrastructure (Gap 2)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "sqs:CreateQueue",
                    "sqs:DeleteQueue",
                    "sqs:GetQueueAttributes",
                    "sqs:SetQueueAttributes",
                    "sqs:TagQueue",
                    "sqs:GetQueueUrl",
                    "sqs:SendMessage",
                ],
                resources=[f"arn:aws:sqs:*:{self.account}:{connector_resource_prefix}-*"],
            )
        )

        # EventBridge rule management for per-connector infrastructure (Gap 2)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "events:PutRule",
                    "events:DeleteRule",
                    "events:PutTargets",
                    "events:RemoveTargets",
                    "events:DescribeRule",
                    "events:TagResource",
                    "events:UntagResource",
                ],
                resources=[f"arn:aws:events:*:{self.account}:rule/{connector_resource_prefix}-*"],
            )
        )

        # EventBridge Scheduler for scheduled full sync (Gap 7)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "scheduler:CreateSchedule",
                    "scheduler:DeleteSchedule",
                    "scheduler:GetSchedule",
                    "scheduler:UpdateSchedule",
                ],
                resources=[
                    f"arn:aws:scheduler:{self.region}:{self.account}:schedule/default/{connector_resource_prefix}-*"
                ],
            )
        )

        # IAM pass-role for EventBridge Scheduler targets (Gap 7)
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["iam:PassRole"],
                resources=[
                    f"arn:aws:iam::{self.account}:role/{connector_resource_prefix}-scheduler-*"
                ],
            )
        )

        # CloudWatch alarm management for health monitoring
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "cloudwatch:PutMetricAlarm",
                    "cloudwatch:DeleteAlarms",
                    "cloudwatch:DescribeAlarms",
                ],
                resources=[
                    f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:{connector_resource_prefix}-*"
                ],
            )
        )

        # CloudWatch metrics read path for connector monitoring graphs.
        # GetMetricData does not support resource-level scoping (no ARN qualifier), so it
        # must be granted account-wide. Tenant isolation is enforced in the API handler,
        # which only queries CloudWatch for queues/functions owned by the caller's connectors.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:GetMetricData"],
                resources=["*"],
            )
        )

        # Lambda event source mapping management (Gap 2). List: an upgrade finds the
        # mappings of a declared worker function by its name.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:CreateEventSourceMapping",
                    "lambda:DeleteEventSourceMapping",
                    "lambda:GetEventSourceMapping",
                    "lambda:UpdateEventSourceMapping",
                    "lambda:ListEventSourceMappings",
                ],
                resources=["*"],
            )
        )

        # Webhook mode (live TAMS sources). The API role, shared with the
        # provisioning worker that runs activation and deactivation, creates and deletes
        # each connector's webhook key secret and attaches its resource policy — and
        # never reads or writes the key: no GetSecretValue, PutSecretValue or
        # UpdateSecret (only the connector's own worker rotates it). RestoreSecret only
        # force-deletes a leftover deleted without forcing, whose name stays reserved.
        connector_key_secrets = (
            f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
            f"{props.resource_prefix}-{props.environment}/*/connector/*/webhook-key-*"
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "secretsmanager:CreateSecret",
                    "secretsmanager:DeleteSecret",
                    "secretsmanager:DescribeSecret",
                    "secretsmanager:RestoreSecret",
                    "secretsmanager:TagResource",
                    "secretsmanager:PutResourcePolicy",
                ],
                resources=[connector_key_secrets],
            )
        )
        # GetRandomPassword has no resource: the new key of a connector's webhook.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(actions=["secretsmanager:GetRandomPassword"], resources=["*"])
        )
        # Whether the hooks API is deployed (its base-URL parameter).
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter"
                    + WebhooksService.SSMPaths.base_url(props.resource_prefix, props.environment)
                ],
            )
        )
        # Two facts of the deployment the service reads from SSM, because this function's
        # environment has no room for them (backend/src/connectors/infra/deployment_facts.py):
        # the key a landing bucket is encrypted with (the core key, the uploads bucket's
        # own) and the outbound OIDC issuer address. The provisioning worker runs as this
        # same role. The issuer parameter exists only when
        # connectors.outbound_identity_federation is on; the grant is here either way, so
        # turning the feature on later changes no role.
        parameter_arn = f"arn:aws:ssm:{self.region}:{self.account}:parameter"
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ConnectorDeploymentFacts",
                actions=["ssm:GetParameter"],
                resources=[
                    parameter_arn
                    + SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment),
                    parameter_arn
                    + ConnectorService.SSMPaths.outbound_oidc_issuer(
                        props.resource_prefix, props.environment
                    ),
                ],
            )
        )
        self._outbound_identity_federation(props)

        # Asynchronous provisioning worker.
        #
        # Same code bundle and same entry root as the API Lambda, a different handler:
        # ``provisioning_worker.handler`` calls the very ``provision_connector_infrastructure``
        # the create route calls, so the two cannot drift onto different code.
        #
        # It exists because of the timeout, not the permissions. The API profile is
        # capped at 35 seconds — which is the whole reason a create can time out
        # half-provisioned with no way to learn the outcome — so this runs on the
        # 5-minute background profile.
        #
        # **It shares the API function's execution role deliberately.** The two are
        # entry points into one bundle, so the API role already carries every power
        # this needs; a separate role would imply a privilege boundary that the shared
        # code does not actually provide, and copying ~15 provisioning statements onto
        # a second role is how those two lists start to disagree.
        self._provisioning_worker = factory.worker_function(
            "ConnectorProvisioningWorker",
            function_name=ConnectorService.PROVISIONING_WORKER_FUNCTION,
            entry="backend/src/connectors/api",
            profile=LambdaProfiles.BACKGROUND,
            description="Provisions connector infrastructure off the request path",
            handler="provisioning_worker.handler",
            domain_layer=connectors_domain_layer,
            execution_role=self._api_lambda.function.role,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables=connectors_api_env,
        )
        ssm.StringParameter(
            self,
            "ProvisioningWorkerArnParam",
            parameter_name=ConnectorService.SSMPaths.provisioning_worker_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._provisioning_worker.function.function_arn,
            description="Connector asynchronous provisioning worker Lambda ARN",
        )

        # Tenant erasure worker (TenantDeletionRequested → queue → worker).
        #
        # A deleted tenant's connectors keep running until something tears them down: the
        # ingestion queue, role, worker function, mappings and rule of every connector. The
        # worker runs the very teardown ``DELETE /connectors/{id}`` runs
        # (``routes.manage_connectors.teardown_connector_runtime``), then deletes the rows,
        # and acknowledges with TenantDataErased (domain connectors).
        #
        # **It shares the API function's execution role, like the provisioning worker
        # above, for the same reason**: the teardown is that code, so the API role already
        # holds every power it needs (queues, roles, mappings, rules, schedules, alarms,
        # bucket configuration), and a second role would copy that list and let the two
        # drift. The queue's consume grant and the ack's PutEvents land on that role too.
        # (BufferedSubscription is imported at module level: a local import here would
        # make the name local to the whole method and break its earlier use.)
        self._tenant_erasure = factory.worker_function(
            "ConnectorTenantErasureWorker",
            function_name=f"{props.resource_prefix}-{props.environment}-connector-tenant-erasure",
            entry="backend/src/connectors/api",
            profile=LambdaProfiles.BACKGROUND,
            description="Tears down a deleted tenant's connectors and erases their rows",
            handler="tenant_erasure_worker.handler",
            domain_layer=connectors_domain_layer,
            execution_role=self._api_lambda.function.role,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables=connectors_api_env,
        )
        erasure_subscription = BufferedSubscription(
            self,
            "TenantErasureSubscription",
            BufferedSubscriptionProps(
                name="connectors-tenant-erasure",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                event_bus=events.EventBus.from_event_bus_name(
                    self, "TenantErasureRuleBus", props.event_bus_name
                ),
                event_pattern=events.EventPattern(
                    source=["media-lake.tenants"], detail_type=["TenantDeletionRequested"]
                ),
                function=self._tenant_erasure.function,
                observability=observability,
                max_concurrency=2,
            ),
        )
        # A long erasure continues itself on a fresh message when the invocation runs short.
        erasure_subscription.queue.grant_send_messages(self._tenant_erasure.function)
        self._tenant_erasure.function.add_environment(
            "ERASURE_QUEUE_URL", erasure_subscription.queue.queue_url
        )
        events.EventBus.from_event_bus_name(
            self, "TenantErasureAckBus", props.event_bus_name
        ).grant_put_events_to(self._tenant_erasure.function)

        # The sync-job rows of a deleted tenant's connectors are deleted by their own
        # function on its own role: the API role (shared with the erasure worker above) only
        # queues work and updates job rows. The role may query the connector index and delete
        # from the sync-job table, and nothing else.
        sync_job_eraser = factory.worker_function(
            "ConnectorSyncJobEraser",
            function_name=f"{props.resource_prefix}-{props.environment}-connector-sync-job-eraser",
            entry="backend/src/connectors/api",
            profile=LambdaProfiles.BACKGROUND,
            description=(
                "Ends one connector's running syncs and deletes its sync-job rows "
                "for the tenant erasure worker"
            ),
            handler="sync_job_eraser.handler",
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "SYNC_JOB_TABLE": self._sync_job_table.table.table_name,
                "RESOURCE_PREFIX": props.resource_prefix,
                "ENVIRONMENT": props.environment,
                "ACCOUNT_ID": self.account,
            },
        )
        sync_job_table_arn = self._sync_job_table.table.table_arn
        sync_job_eraser.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"],
                resources=[sync_job_table_arn, f"{sync_job_table_arn}/index/GSI1"],
            )
        )
        # A running sync is cancelled first: its row is marked (UpdateItem), its S3 Batch job
        # is cancelled and its per-sync intake function deleted, which gives back the
        # function's reserved concurrency. Deleting is confined to the intake name pattern;
        # the function's reservation goes with it, so no PutFunctionConcurrency is needed.
        sync_job_eraser.function.add_to_role_policy(
            # GetItem reads each job's INFO row (consistent) before it is released.
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:UpdateItem"],
                resources=[sync_job_table_arn],
            )
        )
        sync_job_eraser.function.add_to_role_policy(
            iam.PolicyStatement(actions=["lambda:DeleteFunction"], resources=intake_arns)
        )
        sync_job_eraser.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:UpdateJobStatus"],
                resources=[f"arn:aws:s3:{self.region}:{self.account}:job/*"],
            )
        )
        sync_job_eraser.function.grant_invoke(self._tenant_erasure.function)
        self._tenant_erasure.function.add_environment(
            "SYNC_JOB_ERASER_FUNCTION", sync_job_eraser.function.function_name
        )

        self._seed_managed_intake_connector(props)

        # Trigger API Gateway deployment
        self._create_api_deployment()

    def _create_connector_route_wiring(self, props, observability) -> dict[str, str]:
        """CDK side of the per-connector EventsV2 subscribers (``infra.connector_routes``).

        * **Delivery role**, assumed by EventBridge: ``sqs:SendMessage`` on the
          ``{prefix}-{env}-connector-*`` ingestion queues, the queue-stats trigger
          queue and the route DLQ, nothing else.
        * **Route DLQ** for undeliverable events (failure records, no replay target).

        Returns the provisioner's env. Empty in a Region without EventsV2, where the
        provisioner keeps creating default-bus rules.
        """
        self._connector_delivery_role: iam.Role | None = None
        if not EventsV2.supported(self.region):
            return {}
        connector_names = f"{props.resource_prefix}-{props.environment}-connector-"
        route_dlq = ManagedDeadLetterQueue(
            self,
            "ConnectorRouteDlq",
            ManagedDeadLetterQueueProps(
                name="connector-route-dlq",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="connectors",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                dlq_kind=PlatformObservability.DLQ_KIND_DELIVERY_FAILURE,
            ),
        )
        role = iam.Role(
            self,
            "ConnectorDeliveryRole",
            assumed_by=iam.ServicePrincipal(
                "events.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            ),
            description="EventsV2 subscribers -> connector ingestion and queue-stats queues",
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="SendToConnectorQueues",
                actions=["sqs:SendMessage"],
                resources=[
                    f"arn:aws:sqs:{self.region}:{self.account}:{connector_names}*",
                    self._queue_stats_queue.queue_arn,
                ],
            )
        )
        route_dlq.queue.grant_send_messages(role)
        self._connector_delivery_role = role
        return {
            "CONNECTOR_DELIVERY_ROLE_ARN": role.role_arn,
            "CONNECTOR_ROUTE_DLQ_ARN": route_dlq.queue.queue_arn,
        }

    def _grant_sync_live_view(self, props, fn) -> None:
        """The Sync History live view: read a running sync's queues, consumer, intake
        and logs, and change the shared consumer's pace. Nothing broader."""
        prefix = f"{props.resource_prefix}-{props.environment}"
        consumer = self._sync_processor.function
        log_groups = {
            "SYNC_INTAKE_LOG_GROUP": self._sync_intake_log_group.log_group_name,
            "SYNC_CONSUMER_LOG_GROUP": f"/aws/lambda/{consumer.function_name}",
            "SYNC_ENGINE_LOG_GROUP": f"/aws/lambda/{self._sync_engine.function.function_name}",
            "SYNC_COMPLETION_LOG_GROUP": (
                f"/aws/lambda/{self._sync_completion.function.function_name}"
            ),
        }
        for key, value in {
            "SYNC_WORK_QUEUE_URL": self._sync_work_queue.queue_url,
            "SYNC_WORK_DLQ_URL": self._sync_work_mq.dlq.queue_url,
            "SYNC_CONSUMER_FUNCTION": consumer.function_name,
            "SYNC_CONSUMER_MAPPING_UUID": self._sync_consumer_source.event_source_mapping_id,
            **log_groups,
        }.items():
            fn.add_environment(key, value)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sqs:GetQueueAttributes"],
                resources=[self._sync_work_queue.queue_arn, self._sync_work_mq.dlq.queue_arn],
            )
        )
        # Retry failed objects: mark their rows and queue the keys again.
        self._sync_work_queue.grant_send_messages(fn)
        fn.add_environment("SYNC_RETRY_FUNCTION_ARN", self._sync_retry.function.function_arn)
        self._sync_retry.function.grant_invoke(fn)
        # PutItem: a background retry run's RUN#retry row (conditional, one per sync),
        # and a worker sync's JOB# row (conditional on its absence). DeleteItem: a
        # worker sync report clears the failure rows of objects a retry recovered, one
        # row a call. ConditionCheckItem: a worker sync report writes a failure row in a
        # transaction that checks the job row is neither deleted nor cancelled, so no row
        # appears after a tenant erasure ends the sync. No BatchWriteItem.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:UpdateItem",
                    "dynamodb:PutItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:ConditionCheckItem",
                ],
                resources=[self._sync_job_table.table.table_arn],
            )
        )
        # Queue age and processing rate (CloudWatch metrics have no resource ARNs).
        fn.add_to_role_policy(
            iam.PolicyStatement(actions=["cloudwatch:GetMetricStatistics"], resources=["*"])
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:GetEventSourceMapping",
                    "lambda:UpdateEventSourceMapping",
                ],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:event-source-mapping:"
                    f"{self._sync_consumer_source.event_source_mapping_id}"
                ],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "lambda:GetFunctionConcurrency",
                    "lambda:PutFunctionConcurrency",
                    "lambda:DeleteFunctionConcurrency",
                    "lambda:GetFunctionConfiguration",
                    "lambda:UpdateFunctionConfiguration",
                ],
                resources=[consumer.function_arn],
            )
        )
        # The intake functions: read their reservation only.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:GetFunctionConcurrency"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:{prefix}-sync-intake-*"
                ],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["logs:FilterLogEvents"],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:{name}:*"
                    for name in log_groups.values()
                ],
            )
        )

    def _grant_connector_route_management(self, props, fn) -> None:
        """Subscriber management on ``connector-*`` names, and PassRole on the role."""
        role = self._connector_delivery_role
        if role is None:
            return
        bus_name = EventsV2.bus_name(props.resource_prefix, props.environment)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ConnectorSubscriberManagement",
                actions=[
                    "events:CreateSubscriber",
                    "events:UpdateSubscriber",
                    "events:DeleteSubscriber",
                    "events:DescribeSubscriber",
                    "events:TagResource",
                ],
                resources=[
                    EventsV2.bus_arn_pattern(
                        partition=self.partition,
                        region=self.region,
                        account=self.account,
                        bus_name=bus_name,
                    ),
                    EventsV2.subscriber_arn_pattern(
                        partition=self.partition,
                        region=self.region,
                        account=self.account,
                        name_prefix=f"{props.resource_prefix}-{props.environment}-connector-",
                    ),
                ],
            )
        )
        # ListSubscribers names no resource: a grant on the bus or on subscriber
        # ARNs is denied (probed on a test deployment), so it can only be granted on "*". It
        # reads names and ARNs only; every mutating action stays scoped above.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ConnectorSubscriberListing",
                actions=["events:ListSubscribers"],
                resources=["*"],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="PassConnectorDeliveryRole",
                actions=["iam:PassRole"],
                resources=[role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "events.amazonaws.com"}},
            )
        )

    def _seed_managed_intake_connector(self, props: ConnectorServiceStackProps) -> None:
        """Seed the connector on the platform's uploads bucket (connectors-owned).

        A custom resource fires the provisioning worker with ``seed_managed_intake``;
        the worker writes the record, its storage registration and ConnectorCreated in
        one transaction, then provisions the Worker. The bucket (DataPlaneStack, a
        dependency of this stack) is named through SSM.
        """
        from pathlib import Path

        from aws_cdk import CustomResource
        from aws_cdk import aws_lambda as lambda_

        from constructs.compute.custom_resource_provider import (
            CustomResourceProvider,
            CustomResourceProviderProps,
        )

        function_name = f"{props.resource_prefix}-{props.environment}-connector-seed-intake"
        log_group = logs.LogGroup(
            self,
            "SeedManagedConnectorLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        seed_fn = lambda_.Function(
            self,
            "SeedManagedConnectorFn",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(
                str(Path(__file__).parent.parent / "custom_resources" / "seed_managed_connector")
            ),
            timeout=Duration.minutes(1),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description="Seeds the managed intake connector through the provisioning worker",
            log_group=log_group,
            # The API role the provisioning worker shares: it may invoke the worker,
            # and a role of its own would add one to the stack's role ceiling.
            role=self._api_lambda.function.role,
        )
        # By name, not by the function's ARN token: the role is the provisioning
        # worker's own, and a policy naming that function's ARN would make the function
        # depend on its own role's policy (a cycle).
        seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{props.resource_prefix}-{props.environment}-connector-provisioning"
                ],
            )
        )
        provider = CustomResourceProvider(
            self,
            "SeedManagedConnectorProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn, removal_policy=RemovalPolicy.DESTROY
            ),
        )
        CustomResource(
            self,
            "SeedManagedConnector",
            service_token=provider.service_token,
            properties={
                "UploadsBucketName": ssm.StringParameter.value_for_string_parameter(
                    self, f"/{props.resource_prefix}/{props.environment}/uploads/bucket-name"
                ),
                "BucketRegion": self.region,
                "DefaultTenantId": "default",
                "ProvisioningWorkerArn": self._provisioning_worker.function.function_arn,
                # Bump to re-run the seed (CloudFormation re-invokes a custom resource
                # only when a property changes). 1: moved here from UploadsServiceStack.
                # 2: the re-run refreshes the managed intake connector's role, which
                # is how it gains the connector role boundary (the API may no longer
                # write a policy onto a role without it).
                "SeedRevision": "2",
            },
        )

    @property
    def provisioning_worker_function_arn(self) -> str:
        """ARN of the asynchronous provisioning worker, for callers that fire it."""
        return self._provisioning_worker.function.function_arn

    def grant_invoke_provisioning(self, grantee: iam.IGrantable) -> None:
        """Let a grantee fire connector provisioning asynchronously."""
        self._provisioning_worker.function.grant_invoke(grantee)

    def _outbound_identity_federation(self, props: ConnectorServiceStackProps) -> None:
        """Turn on AWS outbound identity federation and publish the issuer address.

        Off by default (``connectors.outbound_identity_federation``): nothing is created,
        the issuer parameter does not exist, and a connector type that needs the issuer
        shows its setup as unavailable.

        On: a custom resource turns the feature on for the account (idempotent, and a no-op
        when it is already on) and reads the issuer address, which is written to
        ``ConnectorService.SSMPaths.outbound_oidc_issuer`` for the connectors API to read
        (a parameter, not an environment variable: the API function's environment is at
        Lambda's 4 KB limit). The feature is account-wide and
        other things may rely on it, so the resource never turns it off, on delete or on
        rollback, and its role may not (``custom_resources/outbound_identity_federation``).
        The role holds exactly the two IAM actions it calls. Neither action takes a resource
        or a condition, hence ``*``.
        """
        if not props.connectors.outbound_identity_federation:
            return

        from aws_cdk import CustomResource
        from aws_cdk import aws_lambda as lambda_

        from constructs.compute.custom_resource_provider import (
            CustomResourceProvider,
            CustomResourceProviderProps,
        )

        function_name = f"{props.resource_prefix}-{props.environment}-outbound-identity"
        log_group = logs.LogGroup(
            self,
            "OutboundIdentityLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        fn = lambda_.Function(
            self,
            "OutboundIdentityFn",
            function_name=function_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(
                str(
                    Path(__file__).parent.parent
                    / "custom_resources"
                    / "outbound_identity_federation"
                )
            ),
            timeout=Duration.minutes(1),
            memory_size=LambdaConstants.Memory.API_LIGHT,
            description="Turns on AWS outbound identity federation and reads the issuer address",
            log_group=log_group,
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="OutboundIdentityFederation",
                actions=[
                    "iam:EnableOutboundWebIdentityFederation",
                    "iam:GetOutboundWebIdentityFederationInfo",
                ],
                resources=["*"],
            )
        )
        provider = CustomResourceProvider(
            self,
            "OutboundIdentityProvider",
            props=CustomResourceProviderProps(handler=fn, removal_policy=RemovalPolicy.DESTROY),
        )
        resource = CustomResource(
            self,
            "OutboundIdentity",
            service_token=provider.service_token,
            properties={
                # Bump to ask again (CloudFormation re-invokes a custom resource only when a
                # property changes).
                "Revision": "1",
            },
        )
        # Deleting this resource (stack delete, rollback) does nothing in the account: the
        # handler's Delete branch leaves the feature on.
        ssm.StringParameter(
            self,
            "OutboundOidcIssuerParam",
            parameter_name=ConnectorService.SSMPaths.outbound_oidc_issuer(
                props.resource_prefix, props.environment
            ),
            string_value=resource.get_att_string("IssuerUrl"),
            description="AWS outbound identity federation issuer address, for connector setup",
        )

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="ConnectorServiceStack",
            depends_on=[self._api_lambda],
        )

    def _resolve_connector_layers(self) -> str:
        """Resolve connector Lambda layer ARN from SSM.

        The SSM parameter is created and maintained by the ConnectorBuildStack's
        CodeBuild pipeline. On first deploy it contains a placeholder; after
        the build completes it contains the real layer ARN.

        The provisioner's _parse_lambda_layers() filters out placeholder
        values at runtime.

        Returns:
            JSON string of layer ARNs (deploy-time resolved).
        """
        import json as _json

        ssm_path = ConnectorService.SSMPaths.connector_layer_arn(
            self._props.resource_prefix, self._props.environment
        )

        layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            ssm_path,
        )

        return _json.dumps([layer_arn])

    def _create_authorizer(self) -> str:
        """Look up the shared authorizer ID from SSM.

        The authorizer is created once in ApiStack and its ID is published
        to SSM. Service stacks reference this single authorizer via L1
        CfnMethod overrides to avoid creating duplicate authorizer resources.

        Returns:
            Authorizer ID string for use with ApiLambdaProps.authorizer_id.
        """
        return ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(
                self._props.resource_prefix, self._props.environment
            ),
        )

    @property
    def connectors_table(self) -> dynamodb.ITable:
        """Returns the connectors DynamoDB table."""
        return self._tables.connectors_table

    @property
    def human_review_table(self) -> dynamodb.ITable:
        """Returns the human review DynamoDB table."""
        return self._tables.human_review_table
