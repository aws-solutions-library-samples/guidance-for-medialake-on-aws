"""CDK stack for the Pipelines Service.

Deploys:
- Pipelines DynamoDB table (PK/SK + GSI2 for name uniqueness, DynamoDB Streams)
- Pipeline Executions DynamoDB table (PK/SK + GSI1/GSI2/GSI3, TTL, DynamoDB Streams)
- Pipeline Search Indexer Lambda (DynamoDB Streams → OpenSearch ml-pipelines)
- Execution Search Indexer Lambda (DynamoDB Streams → OpenSearch ml-pipeline-executions)
- Pipelines API Lambda with API Gateway integration
- Deploy Lambda (HEAVY profile) — single-invocation dispatcher for
  ``deploy`` / ``undeploy`` / ``test`` actions; replaces the previous
  PipelineCreator Step Functions state machine
- Stale provisioning detector Lambda (API profile, 5-minute schedule)
- Test cleanup Lambda (BACKGROUND profile, 5-minute schedule)
- IAM permissions boundary for runtime-created Lambda roles
- Provisioner IAM role for creating/deleting pipeline resources at runtime
- SSM parameters for cross-stack references

Uses per-domain Lambda layer (domain-pipelines) for shared domain/infra/stubs code
and opensearch-py dependency. Handler-only ZIPs contain api/ or workers/{name}/
code; domain/, infra/, and stubs/ are excluded and served from the layer at /opt/python/.
"""

from dataclasses import dataclass, field

from aws_cdk import Duration, Fn, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as lambda_destinations
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_ssm as ssm

from config.limits import DeploymentLimits
from config.models.merged_models import BatchGpuConfig, FacesConfig, OnnxConfig, ShotsConfig
from constants import (
    IAM,
    ColdTier,
    EnvVars,
    EventsV2,
    IdentityFeatures,
    LambdaLayers,
    NodesService,
    PipelinesService,
    PlatformBuckets,
    PlatformObservability,
    SSMPaths,
    WebSearchFeatures,
)
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.batch_gpu_node_compute import (
    BatchGpuNodeCompute,
    BatchGpuNodeComputeProps,
)
from constructs.compute.ecs_node_cluster import EcsNodeCluster, EcsNodeClusterProps
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    core_vpc_subnet_attributes,
    import_observability,
)
from constructs.core.role_import import import_same_account_role
from constructs.core.s3_grants import outside_platform_buckets
from constructs.data.app_bus import AppBusTarget, app_bus_rule, aws_service_rule
from constructs.data.cold_tier_provisioner import ColdTierProvisioner
from constructs.data.cold_tier_table import ColdTierTable, ColdTierTableProps
from constructs.data.pipeline_execution_table import (
    PipelineExecutionTableConstruct,
    PipelineExecutionTableProps,
)
from constructs.data.pipeline_table import PipelineTableConstruct, PipelineTableProps
from constructs.data.pipeline_trigger_state_table import (
    PipelineTriggerStateTableConstruct,
    PipelineTriggerStateTableProps,
)
from constructs.data.playback_journal_bucket import PlaybackJournalBucket
from constructs.data.runtime_data_bucket import RuntimeDataBucket
from constructs.domain.async_job_infra import AsyncJobInfra, AsyncJobInfraProps
from constructs.domain.name_history_relay import NameHistoryRelay, NameHistoryRelayProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class PipelinesServiceStackProps:
    """Properties for PipelinesServiceStack."""

    environment: str
    resource_prefix: str
    event_bus_name: str = ""
    log_retention: logs.RetentionDays | None = None
    deploy_api: bool = True
    #: Retention (days) for per-pipeline node/trigger Lambda log groups; 0 means
    #: never expire. Sourced from ``pipelines.step_log_retention_days`` in the
    #: config system. One value feeds both the Deploy Lambda (which applies it to
    #: each node log group it provisions) and the API Lambda (which reports it so
    #: an aged-out step reads as "logs expired" rather than as a silent step) —
    #: passing it once is what keeps those two from drifting.
    step_log_retention_days: int | None = None
    #: Whether each pipeline's state machine writes execution history to a
    #: per-pipeline vended CloudWatch log group subscribed by the step-lifecycle
    #: ingest. Sourced from ``pipelines.sfn_logging_enabled``. Kept switchable
    #: because attaching a logging configuration is the only part of
    #: provisioning that can fail ``CreateStateMachine`` — and that failure
    #: would block EVERY pipeline deploy, not just observability.
    sfn_logging_enabled: bool | None = None
    #: Identity feature flags. The deploy worker is the gate on
    #: ``review_mode`` (rejecting anything but ``required`` when unattended
    #: identities are off) and is also what injects a node Lambda's environment, so
    #: the flags the face nodes read at runtime pass through here. Optional, and the
    #: model defaults are the restrictive posture.
    faces: FacesConfig | None = None
    shots: ShotsConfig | None = None
    onnx: OnnxConfig | None = None
    #: AWS Batch GPU node tier (``aws_batch`` execution pattern). Off by default;
    #: when enabled the stack adds a GPU compute environment + job queue and wires
    #: the dispatcher and deploy worker to it. See BatchGpuConfig.
    batch_gpu: BatchGpuConfig | None = None
    #: Applied to this stack's cold-tier namespace and Iceberg table.
    #: DESTROY matches the rest of this stack's resources today.
    #: For executions that is defensible — they are operational history — but note
    #: the cold table is the ONLY copy of an expired execution once TTL has run,
    #: so a production environment must set RETAIN.
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    #: Count limits from the deployment config; see config.limits.
    limits: DeploymentLimits = field(default_factory=DeploymentLimits)
    #: Object expiration (days) of the pipeline data bucket, from
    #: ``infrastructure.s3.working_artifact_expiration_days`` (the value DataPlaneStack
    #: builds the bucket with). Passed to the API and deploy Lambdas as
    #: ``PIPELINE_DATA_EXPIRATION_DAYS`` so pipeline-state validation and the bucket
    #: lifecycle cannot disagree (pipeline). ``None`` =
    #: ``RuntimeDataBucket.EXPIRATION_DAYS``.
    working_artifact_expiration_days: int | None = None


#: S3 actions the per-pipeline role may use on any bucket (the boundary's ceiling).
PIPELINE_S3_ACTIONS = [
    "s3:GetObject",
    "s3:PutObject",
    "s3:ListBucket",
    # Managed-file pending tag (B-8): set on publish, cleared on
    # registration. Granted in the pipe-role inline policy too;
    # the boundary must permit it or the grant is capped away.
    # One wildcard for Get, Put and Delete: they are the only
    # S3 actions that end in ObjectTagging (the version-scoped
    # ones are named ...ObjectVersionTagging), and the spelled-out
    # trio left no room under the size quota.
    "s3:*ObjectTagging",
    # S3 GetPart: Source Media Info reads the first
    # part of an upload in progress. Granted in the pipe-role
    # inline policy; the boundary must permit it too.
    "s3:GetIncompleteUpload",
    # streaming-transcode lists an in-progress upload's parts.
    "s3:ListMultipartUploadParts",
]

#: Platform buckets a pipeline role may reach at all: the working bucket, the managed
#: derived media, and the intake bucket's originals (read only, by the inline policy).
PIPELINE_PLATFORM_BUCKETS = ("runtime-data", "derived", "uploads")

#: What the boundary lets those three buckets be used for: the same actions as on any
#: other bucket. The inline policy narrows them per bucket and prefix (read only on the
#: uploads originals and on the node and trigger packages).
PIPELINE_PLATFORM_S3_ACTIONS = PIPELINE_S3_ACTIONS


class PipelinesServiceStack(Stack):
    """Stack for the Pipelines Service.

    Creates DynamoDB tables for pipelines and executions with SSM exports,
    stream processor Lambdas for OpenSearch indexing, the Pipelines API
    Lambda with API Gateway integration, the Deploy Lambda (HEAVY profile)
    that handles all deploy / undeploy / test actions through a single
    invocation, the stale-provisioning detector and test-cleanup Lambdas
    (each on a 5-minute schedule), IAM permissions boundary, and provisioner
    IAM role.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelinesServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._props = props

        # Shared by every managed queue in this stack, so the dead-letter alarms all
        # land on the one platform topic. Created once here rather than per queue
        # because each call adds its own SSM lookup, and the three queue-owning
        # methods below run in the same stack. Imported from SSM rather than passed
        # from CoreStack to avoid making CoreStack a build-time dependency of every
        # service stack.
        self._observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        # The pipeline data bucket's object expiration, for the pipeline-state
        # overflow rule (``PIPELINE_DATA_EXPIRATION_DAYS``).
        self._data_expiration_days = (
            props.working_artifact_expiration_days or RuntimeDataBucket.EXPIRATION_DAYS
        )
        # Step-log retention is resolved once here and handed to both the Deploy
        # Lambda (which applies it to every node log group it provisions) and the
        # API Lambda (which reports it). Resolving it twice would let the applied
        # retention and the reported retention drift, which turns the API's
        # "logs expired" signal into a guess.
        self._step_log_retention_days = (
            props.step_log_retention_days
            if props.step_log_retention_days is not None
            else PipelinesService.DEFAULT_STEP_LOG_RETENTION_DAYS
        )
        self._sfn_logging_enabled = (
            props.sfn_logging_enabled
            if props.sfn_logging_enabled is not None
            else PipelinesService.DEFAULT_SFN_LOGGING_ENABLED
        )

        # Create Pipelines DynamoDB table
        self._pipelines_table = PipelineTableConstruct(
            self,
            "PipelineTable",
            props=PipelineTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Create Pipeline Executions DynamoDB table
        self._executions_table = PipelineExecutionTableConstruct(
            self,
            "PipelineExecutionTable",
            props=PipelineExecutionTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Compound-trigger state: written by the per-pipeline
        # trigger Lambdas under their own role, read by the reconciler.
        self._trigger_state_table = PipelineTriggerStateTableConstruct(
            self,
            "PipelineTriggerStateTable",
            props=PipelineTriggerStateTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        # Set up shared infrastructure (VPC, SG, layers, factory)
        self._setup_shared_infrastructure()

        # Cold tier for expired executions. Created here, in the pipelines stack,
        # because the namespace and the table schema are pipelines-owned; only the
        # S3 Tables bucket underneath is shared, and it is resolved from SSM.
        # Must precede _create_search_indexers, which wires the archiver.
        self._create_execution_cold_tier()

        # Create stream processor Lambdas for OpenSearch indexing
        self._create_playback_event_queue()
        self._create_search_indexers()

        # --- Pipeline provisioning infrastructure ---
        # The Deploy Lambda replaces the old PipelineCreator SFN entirely:
        # a single HEAVY Lambda handles deploy / undeploy / test actions.
        self._create_permissions_boundary()
        self._create_provisioner_role()
        # Must precede _create_worker_lambdas: the deploy worker's environment
        # carries this function's ARN as the subscription-filter destination it
        # attaches to each pipeline's vended SFN log group.
        self._create_sfn_events_ingest()
        self._create_worker_lambdas()
        self._create_trigger_reconciler()
        self._create_execution_monitoring()
        self._create_playback_monitoring()
        self._create_trigger_monitoring()
        self._create_step_dlq_redrive_monitoring()
        self._create_produced_asset_ingest()
        self._create_batch_settlement()
        self._create_model_cost_ingest()
        self._create_step_io_ingest()
        self._create_stale_detector()
        self._create_test_cleanup()
        self._create_pipeline_state_erasure()
        self._create_draft_sweep()
        self._create_fleet_redeploy()

        # Create Pipelines API Lambda with API Gateway integration
        if props.deploy_api:
            self._create_api()
            self._create_api_deployment()

        # Export SSM parameters
        self._create_ssm_exports()

    def _setup_shared_infrastructure(self) -> None:
        """Set up shared infrastructure resources used by multiple Lambdas."""
        props = self._props

        # --- SSM lookups for shared infrastructure ---
        self._opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment)
        )
        pipelines_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix, props.environment, OsConst.CATEGORY_PIPELINES
            ),
        )
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_vpc_id(props.resource_prefix, props.environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment)
        )

        # --- Reconstruct shared resources from SSM ---
        self._pipelines_os_role = import_same_account_role(
            self, "PipelinesOsRole", pipelines_os_role_arn
        )
        # Playback workers run under their own identities. The journal bucket is
        # the authoritative event archive; granting it on the shared
        # category role handed journal read AND write to all seven Lambdas on
        # that role — the indexer, the stream dispatcher and the public API
        # Lambda included. Each grant below is unchanged in shape; it simply
        # lands on one function's role instead of the shared one.
        self._playback_os_roles = {
            name: import_same_account_role(
                self,
                construct_id,
                ssm.StringParameter.value_for_string_parameter(
                    self,
                    SSMPaths.opensearch_category_role_arn(
                        props.resource_prefix, props.environment, name
                    ),
                ),
            )
            for name, construct_id in (
                (OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER, "PlaybackWriterOsRole"),
                (OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY, "PlaybackReplayOsRole"),
                (OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD, "PlaybackRebuildOsRole"),
                (OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE, "PlaybackCoverageOsRole"),
                (OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER, "ExecutionArchiverOsRole"),
            )
        }
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)
        # Retained for the ECS node tier: the cluster construct needs the VPC
        # object, and the ecs-dispatcher passes the raw subnet-id CSV (the same
        # SSM value core_vpc_subnet_attributes consumes) to RunTask.
        self._vpc = vpc
        self._private_subnet_ids_csv = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.core_private_subnet_ids(props.resource_prefix, props.environment)
        )

        self._pipelines_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="pipelines",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        self._opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # --- LambdaFactory (shared across search indexers, API, and workers) ---
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

    def _create_execution_cold_tier(self) -> None:
        """This domain's Iceberg namespace for TTL-expired executions.

        Its own namespace, separate from any cost namespace: an execution is not
        a cost fact, and sharing one table would make the conformed cost views
        read execution rows they must then remember to filter out — a filter that,
        forgotten anywhere, counts executions as money.
        """
        props = self._props
        table_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            ColdTier.SSMPaths.table_bucket_arn(props.resource_prefix, props.environment),
        )
        provisioner_token = ColdTierProvisioner.from_ssm_lookup(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._execution_cold_tier = ColdTierTable(
            self,
            "ExecutionColdTier",
            props=ColdTierTableProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                purpose="exec",
                table_name=ColdTier.EXECUTIONS_TABLE,
                # From the domain's own cold_mappings module — the same module the
                # archiver imports, so the created table and the written columns
                # cannot drift.
                column_types=ColdTier.PIPELINE_EXECUTION_COLUMN_TYPES,
                key_columns=ColdTier.PIPELINE_EXECUTION_KEY_COLUMNS,
                table_bucket_arn=table_bucket_arn,
                provisioner_service_token=provisioner_token,
                removal_policy=props.removal_policy,
            ),
        )

    def _create_search_indexers(self) -> None:
        """Create DynamoDB Streams → OpenSearch indexer Lambdas."""
        common_env = {
            "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
            "OPENSEARCH_REGION": self.region,
        }

        # --- Pipeline Search Indexer (DynamoDB Streams → ml-pipelines) ---
        pipeline_indexer_fn = self._factory.worker_function(
            "PipelineSearchIndexerFn",
            entry="backend/src/pipelines/workers/pipelines_search_indexer",
            handler="handler.handler",
            execution_role=self._pipelines_os_role,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                "OPENSEARCH_INDEX": PipelinesService.OPENSEARCH_PIPELINES_INDEX,
                # Needed by the on-demand {"action": "reindex"} maintenance path,
                # which scans the pipelines table to rebuild the index.
                "PIPELINES_TABLE": self._pipelines_table.table.table_name,
            },
            description="Syncs pipeline DynamoDB records to OpenSearch ml-pipelines index",
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # Read access for the reindex maintenance scan (stream read comes from
        # the event source; a full-table scan needs explicit read).
        self._pipelines_table.table.grant_read_data(pipeline_indexer_fn.function)
        # A stream mapping with retries and no `on_failure` DROPS the batch once
        # they are exhausted: nothing holds it, nothing alarms, and the records age
        # out of the 24h stream unrecoverably. Enforced by
        # tests/test_stream_dlq_invariant.py.
        pipeline_indexer_dlq = ManagedDeadLetterQueue(
            self,
            "PipelineIndexer",
            ManagedDeadLetterQueueProps(
                name="pipeline-indexer",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                removal_policy=getattr(self._props, "removal_policy", RemovalPolicy.DESTROY),
            ),
        ).dlq
        pipeline_indexer_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._pipelines_table.table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(pipeline_indexer_dlq),
            )
        )

        # --- Name-history relay (pipelines table stream → ResourceRenamed/Deleted) ---
        NameHistoryRelay(
            self,
            "PipelinesNameHistoryRelay",
            NameHistoryRelayProps(
                factory=self._factory,
                table=self._pipelines_table.table,
                domain="pipelines",
                entry="backend/src/pipelines/workers/name_history_relay",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name=self._props.event_bus_name,
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                domain_layer=self._pipelines_domain_layer,
                removal_policy=getattr(self._props, "removal_policy", RemovalPolicy.DESTROY),
            ),
        )

        # --- Execution Stream Dispatcher ---
        # Replaces the legacy executions search indexer wholesale: coalesced
        # current-state projection to the Playback state write alias +
        # stream-derived canonical events onto the journal-first event queue.
        # One of exactly two stream consumers (the archiver owns REMOVE).
        dispatcher_fn = self._factory.worker_function(
            "ExecutionStreamDispatcherFn",
            function_name="pipeline-execution-stream-dispatcher",
            entry="backend/src/pipelines/workers/execution_stream_dispatcher",
            handler="handler.handler",
            execution_role=self._pipelines_os_role,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                # Coalesced recompute reads the CANONICAL row, not the stream
                # image, so the dispatcher needs direct table read access.
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                "PLAYBACK_EVENTS_QUEUE_URL": self._playback_events_queue.queue_url,
            },
            description=(
                "Playback dispatcher: executions stream → state projection + "
                "stream-derived canonical events"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # Coalesced recompute reads the canonical row, so the dispatcher needs
        # direct table read access; it also publishes onto the Playback events queue.
        self._executions_table.table.grant_read_data(dispatcher_fn.function)
        self._playback_events_queue.grant_send_messages(dispatcher_fn.function)
        # A stream mapping with retries and no `on_failure` DROPS the batch once
        # they are exhausted: nothing holds it, nothing alarms, and the records age
        # out of the 24h stream unrecoverably. Enforced by
        # tests/test_stream_dlq_invariant.py.
        #
        # The construct id and queue name still say "execution-indexer": they predate
        # main's rename of this stream consumer to the Playback dispatcher, and they
        # are deliberately NOT renamed here — the id is the CloudFormation logical id,
        # so changing it replaces a queue that may already hold undelivered records.
        execution_indexer_dlq = ManagedDeadLetterQueue(
            self,
            "ExecutionIndexer",
            ManagedDeadLetterQueueProps(
                name="execution-indexer",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                removal_policy=getattr(self._props, "removal_policy", RemovalPolicy.DESTROY),
            ),
        ).dlq
        dispatcher_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._executions_table.table,
                # TRIM_HORIZON as a deployment default — a fresh
                # environment has an empty stream; a redeployed one
                # reprocesses at most 24h idempotently (deterministic event
                # ids + create-only projection).
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(execution_indexer_dlq),
            )
        )
        self._execution_stream_dispatcher = dispatcher_fn

        # --- Execution Archiver ---
        # The other of exactly two stream consumers. The dispatcher above owns
        # INSERT/MODIFY; this one owns REMOVE, and the split is what removes the
        # archive/delete race — a single consumer owns the whole expiry sequence.
        #
        # Until now this worker existed with no infra at all, which meant TTL
        # expiry on the executions table was a plain delete: the row went, nothing
        # archived it, and the history was gone. Wiring it is what makes the cold
        # tier real rather than aspirational.
        archiver_fn = self._factory.worker_function(
            "ExecutionArchiverFn",
            function_name="pipeline-execution-archiver",
            entry="backend/src/pipelines/workers/execution_archiver",
            handler="handler.handler",
            # Its OWN identity, not the shared pipelines category role. The two
            # grants below (Iceberg writer + DynamoDB write) attach to whatever
            # role this Lambda runs as, and on the shared role they would extend
            # s3tables:PutTableData, s3tables:UpdateTableMetadataLocation and
            # glue:UpdateTable on the executions table to the indexer, the
            # stream dispatcher and the public Pipelines API Lambda. Same
            # reasoning as the Playback split above.
            execution_role=self._playback_os_roles[OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER],
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                **common_env,
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                # Catalog / namespace / table / workgroup, from the construct that
                # created them, so the archiver cannot be pointed at a name the
                # deployed Iceberg table does not have.
                **self._execution_cold_tier.writer_environment(prefix=""),
            },
            description=(
                "Archives TTL-expired executions into the pipelines Iceberg "
                "namespace, then drops the warm OpenSearch document"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**"],
        )
        # The cold-pointer write (step 3 of the sequence) puts a COLDPTR# item
        # back on the table the record just expired from, so this worker needs
        # write access — unlike the agents cost archiver, which writes no pointer.
        self._executions_table.table.grant_write_data(archiver_fn.function)
        self._execution_cold_tier.grant_writer(archiver_fn.function)
        # An on_failure destination, per tests/test_stream_dlq_invariant.py — and
        # this consumer is the sharpest case for it. `report_batch_item_failures`
        # only helps while the record is still on the stream; once the retries are
        # exhausted the batch is dropped with nothing holding it and nothing
        # alarming, and it ages out of the 24-hour window. TTL has already removed
        # the hot row, so the batch that failed to archive IS the execution's last
        # remaining copy.
        archiver_dlq = ManagedDeadLetterQueue(
            self,
            "ExecutionArchiverDlq",
            ManagedDeadLetterQueueProps(
                name="pipeline-execution-archiver",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        ).dlq
        archiver_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._executions_table.table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                # Load-bearing: an execution that fails to archive must be
                # redelivered, because TTL has already removed the hot row and the
                # cold copy is the only one that would remain.
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(archiver_dlq),
                filters=[
                    lambda_.FilterCriteria.filter(
                        {"eventName": lambda_.FilterRule.is_equal("REMOVE")}
                    ),
                ],
            )
        )
        self._execution_archiver = archiver_fn

    def _create_permissions_boundary(self) -> None:
        """Create IAM permissions boundary for runtime-created Lambda roles.

        This boundary limits what runtime-provisioned per-pipeline Lambda
        roles can do, preventing privilege escalation.
        """
        props = self._props

        # SIZE LIMIT. IAM caps a managed policy document at 6,144 characters
        # (whitespace excluded), and this boundary measured 5,980 on a dev environment
        # before the MediaConvert and completion-buffer statements were added.
        # To make room, the statements that no test looks up carry no Sid: with
        # @aws-cdk/aws-iam:minimizePolicies on (cdk.json), CDK merges Sid-less
        # statements that share a resource list, so the "*" statements collapse
        # into one. Each such statement names its former Sid in its comment.
        # Statements a test finds by Sid keep it. Before adding a statement here,
        # run infra/tests/stacks/test_pipeline_perms_boundary_size.py, which
        # renders the document at worst-case lengths and fails above the limit.
        self._permissions_boundary = iam.ManagedPolicy(
            self,
            "PipelineRuntimePermsBoundary",
            managed_policy_name=(
                f"{props.resource_prefix}-{props.environment}-pipeline-perms-boundary"
            ),
            statements=[
                # Allow basic Lambda execution (CloudWatch Logs). The vended
                # log-group family is included because the SAME per-pipeline role
                # is the state machine's execution role, and Step Functions
                # writes execution history there.
                #
                # The boundary sits close to IAM's 6,144-character managed-policy
                # quota (a deploy failed with ServiceLimitExceeded at about 6,450
                # once the pipeline-state statements were added), so it lists no
                # resource a broader one already matches: an IAM resource "*"
                # matches ":" and "/", so ".../pipe/*" already covers the
                # ".../pipe/*:*" log-stream form the inline grant spells out.
                iam.PolicyStatement(
                    sid="AllowBasicLambdaExecution",
                    actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                    resources=[
                        f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/lambda/{props.resource_prefix}-{props.environment}-pipe-*",
                        f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/vendedlogs/states/{props.resource_prefix}-{props.environment}-pipe/*",
                    ],
                ),
                # Step Functions execution logging. SFN delivers history to
                # CloudWatch through the Logs *delivery* API on behalf of the
                # state machine's role. Every action here is documented by AWS as
                # NOT supporting resource-level permissions, so "*" is required —
                # a resource-scoped version is rejected and logging silently
                # never starts. Isolated in its own statement so the "*" cannot
                # drift onto the scopable log-group writes above. The boundary is
                # a ceiling, so it must permit what provisioner.py grants inline
                # (sid StateMachineLogDelivery) or that grant is capped away.
                iam.PolicyStatement(
                    sid="AllowStateMachineLogDelivery",
                    actions=[
                        "logs:CreateLogDelivery",
                        "logs:GetLogDelivery",
                        "logs:UpdateLogDelivery",
                        "logs:DeleteLogDelivery",
                        "logs:ListLogDeliveries",
                        "logs:PutResourcePolicy",
                        "logs:DescribeResourcePolicies",
                        "logs:DescribeLogGroups",
                    ],
                    resources=["*"],
                ),
                # X-Ray tracing (formerly Sid AllowXRayTracing) shares the "*"
                # statement with KMS and the task-token callbacks below.
                # Node execution metrics. On Lambda the middleware emits EMF to
                # stdout and the platform extracts the metrics, needing no IAM
                # at all. Container-tier nodes have no such platform hook —
                # awslogs stores EMF as a plain log line — so they publish the
                # same two metrics through the CloudWatch API instead, and the
                # SAME per-pipeline role is the ECS task role. Without this
                # ceiling the inline grant is capped away and ecs_fargate nodes
                # vanish from MediaLake/Nodes (verified live).
                #
                # PutMetricData takes no resource ARN, so the namespace
                # condition is the only available scope — it confines the grant
                # to the platform's own namespace and keeps a compromised node
                # from poisoning unrelated dashboards or alarms.
                iam.PolicyStatement(
                    sid="AllowNodeMetrics",
                    actions=["cloudwatch:PutMetricData"],
                    resources=["*"],
                    conditions={
                        "StringEquals": {
                            "cloudwatch:namespace": PipelinesService.NODE_METRICS_NAMESPACE
                        }
                    },
                ),
                # Allow EventBridge event publishing (formerly Sid AllowEventBridgePublish).
                iam.PolicyStatement(
                    actions=["events:PutEvents"],
                    resources=[
                        f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                    ],
                ),
                # Allow SQS operations for pipeline queues (formerly Sid AllowSQSOperations).
                iam.PolicyStatement(
                    actions=[
                        "sqs:SendMessage",
                        "sqs:ReceiveMessage",
                        "sqs:DeleteMessage",
                        "sqs:GetQueueAttributes",
                        # invoke-pipeline addresses the CHILD pipeline's trigger queue by
                        # name. Reading a queue's URL is strictly weaker than the
                        # SendMessage already allowed on the same resources, and without it
                        # SQS masks the denial as NonExistentQueue — which reads as "the
                        # child is not deployed" and is impossible to diagnose.
                        "sqs:GetQueueUrl",
                        # The ordered trigger gate's hold (live-source): the trigger role sets a held FIFO record's visibility.
                        # Granted inline only on `…-pipe-*.fifo`; the boundary must
                        # permit it or that grant is capped away.
                        "sqs:ChangeMessageVisibility",
                    ],
                    resources=[
                        f"arn:aws:sqs:{self.region}:{self.account}:{props.resource_prefix}-{props.environment}-pipe-*"
                    ],
                ),
                # Allow DynamoDB access to pipeline tables
                iam.PolicyStatement(
                    sid="AllowDynamoDBAccess",
                    actions=[
                        "dynamodb:GetItem",
                        "dynamodb:PutItem",
                        "dynamodb:UpdateItem",
                        "dynamodb:Query",
                    ],
                    resources=[
                        # Each table and its indexes in one pattern ("{table}*" matches
                        # "{table}/index/..."), for the size quota. No other table's name
                        # starts with one of these; the inline grants name exact ARNs.
                        f"{self._pipelines_table.table.table_arn}*",
                        f"{self._executions_table.table.table_arn}*",
                        # Compound-trigger state — written by the
                        # per-pipeline trigger role, which carries this boundary.
                        f"{self._trigger_state_table.table.table_arn}*",
                        # Pending-jobs table (async-wait task-token records). Name is
                        # deterministic; constructed to avoid a construct ordering dep
                        # on AsyncJobInfra (created later in this stack).
                        f"arn:aws:dynamodb:{self.region}:{self.account}:table/{props.resource_prefix}-{props.environment}-pending-jobs*",
                    ],
                ),
                # Pipeline state (spec pipeline-state-live-entities): the
                # pipeline role's own state shards and trigger partition, and its
                # overflow prefix. The inline statements narrow these to one
                # pipeline's partition values and prefix; the boundary must permit
                # every action they use (DeleteItem, DeleteObject) or it silently
                # caps them away. No Scan, here or inline. Only the actions the
                # statements above do not already allow are listed (GetItem,
                # PutItem, UpdateItem and Query on the table come from
                # AllowDynamoDBAccess; GetObject and PutObject from
                # AllowS3ReadWrite), to keep the boundary under the size quota.
                #
                # The table delete and the S3 deletes share one statement, also for
                # the size quota. That grants nothing extra: an action only matches
                # a resource of its own service, so DeleteItem never matches an S3
                # ARN and DeleteObject never matches the table.
                #
                # The async-wait node deletes the completion record it reads from
                # the completion buffer; provisioner.py grants s3:DeleteObject inline
                # on completion-buffer/<tenant>/*, and without this ceiling the
                # delete is capped away (the wait node then logs an AccessDenied
                # warning). Only these prefixes: the "completion-buffer/" literal
                # must equal COMPLETION_BUFFER_PREFIX in
                # backend/src/pipelines/infra/provisioner.py, and "pipeline-state/"
                # is the overflow prefix (formerly Sid AllowPipelineStateOverflow).
                iam.PolicyStatement(
                    sid="AllowPipelineState",
                    actions=["dynamodb:DeleteItem", "s3:DeleteObject"],
                    resources=[
                        self._trigger_state_table.table.table_arn,
                        *(
                            PlatformBuckets.object_pattern(
                                "runtime-data",
                                f"{prefix}*",
                                props.resource_prefix,
                                props.environment,
                                self.account,
                            )
                            for prefix in ("pipeline-state/", "completion-buffer/")
                        ),
                    ],
                ),
                # Allow S3 read for node artifacts + write for trigger payloads / node outputs.
                # ListBucket is required by container proxy/metadata nodes that probe
                # for the ingested source object (a GetObject on a missing key returns
                # 403 not 404 without it); the boundary must permit it or the role's
                # inline grant is capped away. Formerly Sid AllowS3ReadWrite.
                # Customer and connector buckets, whose names are unknown at deploy time:
                # every bucket except the platform's own (the two patterns cover them all).
                outside_platform_buckets(
                    PIPELINE_S3_ACTIONS,
                    resource_prefix=props.resource_prefix,
                    environment=props.environment,
                    account_id=self.account,
                    compact=True,
                ),
                # The platform buckets a pipeline role may ever use, by name. The inline
                # policy (provisioner._build_s3_data_statements) narrows each to the
                # tenant's prefixes; the delete of pipeline-state/ and completion-buffer/
                # objects is AllowPipelineState above. Nothing else of the platform is
                # here, so a role cannot reach agents, webhooks, reports or code.
                iam.PolicyStatement(
                    actions=PIPELINE_PLATFORM_S3_ACTIONS,
                    resources=[
                        PlatformBuckets.bucket_pattern(
                            name,
                            props.resource_prefix,
                            props.environment,
                            self.account,
                        )
                        for name in PIPELINE_PLATFORM_BUCKETS
                    ],
                ),
                # Allow passing the MediaConvert execution role — the
                # mediaconvert-submit node's CreateJob sets Role=<that role>, which
                # requires iam:PassRole (also granted in the pipe-role inline policy;
                # the boundary must permit it too). Scoped to the mediaconvert service.
                iam.PolicyStatement(
                    sid="AllowPassMediaConvertRole",
                    actions=["iam:PassRole"],
                    # The exact role, not a name pattern: its CloudFormation-generated
                    # name is truncated, so no stable prefix survives.
                    resources=[
                        ssm.StringParameter.value_for_string_parameter(
                            self,
                            SSMPaths.mediaconvert_execution_role_arn(
                                props.resource_prefix, props.environment
                            ),
                        )
                    ],
                    conditions={
                        "StringEquals": {"iam:PassedToService": "mediaconvert.amazonaws.com"}
                    },
                ),
                # Allow the mediaconvert-submit node to create + poll transcode jobs.
                # CreateJob fires the proxy transcode; the boundary must permit it in
                # addition to the pipe-role inline policy. Formerly Sid
                # AllowMediaConvertJobs. These stay on "*": the service
                # authorization reference lists no required resource for them, and
                # CreateJob can tag a job before the job ARN exists.
                iam.PolicyStatement(
                    actions=[
                        "mediaconvert:CreateJob",
                        "mediaconvert:ListJobs",
                        "mediaconvert:TagResource",
                        "mediaconvert:UntagResource",
                        "mediaconvert:ListTagsForResource",
                        "mediaconvert:DescribeEndpoints",
                        "mediaconvert:ListQueues",
                    ],
                    resources=["*"],
                ),
                # Job reads and cancels take a job ARN and GetQueue a queue ARN, so
                # they are scoped to this account's jobs and queues (formerly part of
                # AllowMediaConvertJobs). One statement for the size quota: GetJob and
                # CancelJob only ever match a job ARN and GetQueue a queue ARN, so
                # pairing them with both resources grants nothing extra.
                iam.PolicyStatement(
                    actions=[
                        "mediaconvert:GetJob",
                        "mediaconvert:CancelJob",
                        "mediaconvert:GetQueue",
                    ],
                    resources=[
                        f"arn:aws:mediaconvert:{self.region}:{self.account}:jobs/*",
                        f"arn:aws:mediaconvert:{self.region}:{self.account}:queues/*",
                    ],
                ),
                # smart-crop-analyze reads the Elemental Inference feed that its
                # SMART_CROP MediaConvert job creates. The provisioner grants these two
                # reads inline on ``feed/*``; the boundary must permit them too, or the
                # grant is capped away (AccessDenied "no permissions boundary allows").
                # Formerly Sid AllowElementalInferenceFeedRead (size quota).
                iam.PolicyStatement(
                    actions=["elemental-inference:GetFeed", "elemental-inference:GetMetadata"],
                    resources=[f"arn:aws:elemental-inference:{self.region}:{self.account}:feed/*"],
                ),
                # Allow the trigger to start, and the state machine to manage,
                # per-pipeline executions. SCOPED to the per-pipeline naming: every
                # action here takes a state-machine or execution ARN, so the pattern
                # is real least privilege.
                iam.PolicyStatement(
                    sid="AllowStateMachineExecution",
                    actions=[
                        "states:StartExecution",
                        "states:StartSyncExecution",
                        "states:StopExecution",
                        "states:ListExecutions",
                        "states:DescribeExecution",
                        "states:DescribeStateMachine",
                        # `pipeline-usage-tracking` reads its OWN execution history to
                        # price the run per state. The boundary is a CEILING, so it must
                        # permit what `provisioner.py` grants inline (Sid `SFNAccess`) or
                        # the inline grant is capped away — silently, and the node would
                        # report `history_unreadable` with an AccessDenied nobody
                        # configured.
                        "states:GetExecutionHistory",
                    ],
                    resources=[
                        f"arn:aws:states:{self.region}:{self.account}:stateMachine:{props.resource_prefix}-{props.environment}-pipeline-*",
                        f"arn:aws:states:{self.region}:{self.account}:execution:{props.resource_prefix}-{props.environment}-pipeline-*:*",
                    ],
                ),
                # The task-token actions (formerly Sid AllowTaskTokenCallbacks) live in
                # the "*" statement with KMS below, NOT in the scoped statement above:
                # they do not support resource-level permissions — the caller presents
                # an opaque token, not an ARN, so naming ARNs matches nothing and grants
                # nothing. Folded into the scoped statement they were silently inert.
                # See the longer note in `review_service_stack.py`.
                # Allow the state machine to invoke the per-pipeline node Lambdas.
                #
                # `pipeline-usage-tracking` resolves each invoked function's memory and
                # ARCHITECTURE, which is what decides the price. Read-only, and scoped to
                # the same pipe-* namespace the role may already invoke, so it adds no
                # reach — it only lets the role describe what it can already run.
                # Mirrors `provisioner.py`'s `ReadNodeLambdaConfig`; the boundary is the
                # ceiling and must permit it or that grant is capped away. One statement
                # for both, since they share the resource, to keep the boundary under the
                # managed-policy size quota.
                iam.PolicyStatement(
                    sid="AllowInvokeNodeLambdas",
                    actions=["lambda:InvokeFunction", "lambda:GetFunctionConfiguration"],
                    resources=[
                        f"arn:aws:lambda:{self.region}:{self.account}:function:{props.resource_prefix}-{props.environment}-pipe-*"
                    ],
                ),
                # Allow the state machine to invoke the SHARED ecs-dispatcher
                # for ecs_fargate nodes. A separate statement because the
                # dispatcher is deliberately named OUTSIDE the pipe-* runtime
                # namespace above (it is CDK-owned, not provisioned per
                # pipeline), so the glob does not reach it.
                #
                # This boundary entry is load-bearing and its absence is not
                # obvious: the per-pipeline role's inline policy already grants
                # this (provisioner.create_iam_role, sid InvokeEcsDispatcher),
                # but the boundary is a CEILING over that grant — so without
                # this the grant is silently capped away and every ecs_fargate
                # step fails with "not authorized to perform:
                # lambda:InvokeFunction ... because no permissions boundary
                # allows" it. Reproduced live on the first end-to-end run.
                iam.PolicyStatement(
                    sid="AllowInvokeEcsDispatcher",
                    actions=["lambda:InvokeFunction"],
                    resources=[
                        f"arn:aws:lambda:{self.region}:{self.account}:function:{props.resource_prefix}-{props.environment}-pipeline-ecs-dispatcher",
                        f"arn:aws:lambda:{self.region}:{self.account}:function:{props.resource_prefix}-{props.environment}-pipeline-ecs-dispatcher:*",
                    ],
                ),
                # Actions granted on "*" with no condition, in one statement so the
                # boundary stays under the managed-policy size quota (the person-faces
                # ...-ft-* transient collections pushed it over the margin). Merging
                # statements that share Resource "*" and carry no condition changes no
                # permission.
                # - KMS for encrypted buckets (source media, pipeline data); formerly
                #   Sid AllowKMSForPipelineData.
                # - X-Ray tracing; formerly Sid AllowXRayTracing.
                # - Step Functions task-token callbacks (see the note above); formerly
                #   Sid AllowTaskTokenCallbacks.
                iam.PolicyStatement(
                    actions=[
                        "kms:Decrypt",
                        "kms:GenerateDataKey",
                        "kms:DescribeKey",
                        "xray:PutTraceSegments",
                        "xray:PutTelemetryRecords",
                        "states:SendTaskSuccess",
                        "states:SendTaskFailure",
                        "states:SendTaskHeartbeat",
                    ],
                    resources=["*"],
                ),
                # Allow nodes to call the MediaLake service APIs (SigV4-signed).
                # Formerly Sid AllowInvokeServiceApis.
                iam.PolicyStatement(
                    actions=["execute-api:Invoke"],
                    resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*"],
                ),
                # Allow agent-task (agentcore) nodes to invoke the AgentCore
                # workflow runtime data-plane. The pipe-role inline policy also
                # grants this (provisioner.py "InvokeAgentCoreRuntime"); the
                # boundary must permit it too or the grant is capped away.
                # InvokeAgentRuntime authorizes on the runtime ARN AND its
                # qualifier/endpoint sub-resource (runtime/{id}/*); "runtime/*" matches
                # both, because an IAM resource "*" also matches "/" (the inline grant
                # lists both forms; the boundary keeps one for the size quota).
                iam.PolicyStatement(
                    actions=["bedrock-agentcore:InvokeAgentRuntime"],
                    resources=[
                        f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:runtime/*",
                    ],
                ),
                # Allow the external-sfn-step node to assume the
                # admin-created invocation role before StartExecution on a
                # customer-owned state machine. The pipe-role inline policy also
                # grants this (provisioner.py "AssumeExternalSfnInvoker"); the
                # boundary is the ceiling and must permit the same ARN or the
                # inline grant is capped away. Formerly Sid
                # AllowAssumeExternalSfnInvokerRoles (infra/constants/_services/
                # integration.py still refers to it by that name).
                iam.PolicyStatement(
                    actions=["sts:AssumeRole"],
                    resources=[
                        f"arn:aws:iam::{self.account}:role/"
                        f"{props.resource_prefix}-{props.environment}-ext-sfn-invoker*"
                    ],
                ),
                # Rekognition ceiling for the face nodes.
                # The boundary is a CEILING, so it must permit what
                # provisioner.py grants inline or the grant is capped away — and
                # it must permit no MORE, because the boundary is also what stops
                # a compromised provisioner from widening a pipeline role. The
                # action lists are imported from the shared layer rather than
                # restated so the two files cannot drift.
                #
                # Stateless detection: no collection resource exists for these
                # APIs, so "*" is the only expressible scope.
                iam.PolicyStatement(
                    sid="AllowRekognitionDetection",
                    actions=list(IdentityFeatures.REKOGNITION_DETECTION_ACTIONS),
                    resources=["*"],
                ),
                # Transient per-execution collections — the ONLY place a pipeline
                # role may write face vectors. IndexFaces appears here and
                # NOWHERE against a tenant collection.
                iam.PolicyStatement(
                    sid="AllowRekognitionTransientCollections",
                    actions=list(IdentityFeatures.REKOGNITION_TRANSIENT_COLLECTION_ACTIONS),
                    resources=[
                        f"arn:aws:rekognition:{self.region}:{self.account}:collection/"
                        f"{props.resource_prefix}-{props.environment}-transient-*",
                        # Entities-owned transient collections (person-faces). A
                        # boundary is shared by every tenant, so it cannot be narrower;
                        # the per-pipeline inline statement names the role's own
                        # tenant hash (provisioner._build_scoped_transient_statements).
                        f"arn:aws:rekognition:{self.region}:{self.account}:collection/"
                        f"{props.resource_prefix}-{props.environment}-ft-*",
                    ],
                ),
                # No statement for TENANT collections (`…-t-*`) — deliberately
                # A read grant used to live here for
                # `face-suggest`'s SearchFacesByImage, with a promise that a per-call
                # session policy would narrow it to the caller's tenant; that
                # narrowing was never built, so the grant reached every tenant's
                # collection. `face-suggest` 1.1.0 asks the Entity Service instead
                # (POST /entities/identify), which searches under its own role keyed
                # on the caller's tenant. The boundary is a CEILING, so its absence
                # here is what makes the rule real: a future inline policy asking for
                # `…-t-*` is capped away rather than trusted.
                #
                # AgentCore Web Search ceiling for classify-entities-web. The
                # boundary is a CEILING, so it must permit exactly what
                # provisioner.py grants inline ("AgentCoreWebSearch"): one action
                # on the AWS-managed tool ARN, no wildcard. Built from
                # WebSearchFeatures, the CDK copy of
                # shared_utilities.web_search_features; a parity test holds the
                # two copies equal. Formerly Sid AllowAgentCoreWebSearch (size quota).
                iam.PolicyStatement(
                    actions=list(WebSearchFeatures.WEB_SEARCH_ACTIONS),
                    resources=[WebSearchFeatures.tool_arn(self.region)],
                ),
                # Integration secrets (node-credentials). The per-node grant lives in
                # the role's inline `PipelineIntegrationSecrets` policy, written by the
                # deploy step with each node's exact secret ARNs. This is its ceiling,
                # and it is independent of that policy being right:
                #   * only the Integration Service's secret path for this deployment;
                #   * only when the call comes from a Lambda function's code
                #     (`lambda:SourceFunctionArn` present) — not Step Functions, not an
                #     ECS task, not a session lifted from the role;
                #   * only a secret whose `tenant_id` tag equals the role's
                #     `IntegrationTenantId` tag, so even a wrong inline grant cannot
                #     read another tenant's key.
                iam.PolicyStatement(
                    sid="AllowBoundIntegrationSecretRead",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[
                        f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:"
                        f"{props.resource_prefix}-{props.environment}/*/integration/*"
                    ],
                    conditions={
                        "Null": {"lambda:SourceFunctionArn": "false"},
                        "StringEquals": {
                            "secretsmanager:ResourceTag/tenant_id": (
                                "${aws:PrincipalTag/IntegrationTenantId}"
                            )
                        },
                    },
                ),
            ],
        )

    def _create_provisioner_role(self) -> None:
        """Create IAM role for the provisioner to create/delete pipeline resources.

        This role is assumed by the deploy and cleanup worker Lambdas to
        create and delete per-pipeline AWS resources at runtime.
        """
        props = self._props
        resource_prefix = f"{props.resource_prefix}-{props.environment}-pipe"

        from constants import Lambda as LambdaConst
        from constants import NodesService as NodesConst
        from constants import ResourceNames

        nodes_table_name = ResourceNames.table_name(
            NodesConst.NODES_TABLE, props.environment, props.resource_prefix
        )

        self._provisioner_role = iam.Role(
            self,
            "PipelineProvisionerRole",
            role_name=f"{props.resource_prefix}-{props.environment}-pipeline-provisioner",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
                iam.ManagedPolicy.from_aws_managed_policy_name("AWSXRayDaemonWriteAccess"),
            ],
        )

        # Lambda management for per-pipeline functions
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaManagement",
                actions=[
                    "lambda:CreateFunction",
                    "lambda:DeleteFunction",
                    "lambda:GetFunction",
                    "lambda:UpdateFunctionCode",
                    "lambda:UpdateFunctionConfiguration",
                    # The provisioner publishes an immutable Lambda version on
                    # every node create/update (mirrors the SFN version/alias
                    # discipline) so a run's as-ran node code is reproducible.
                    # Without this, create/update_code reconciles fail
                    # AccessDenied at the publish step and the deploy rolls back.
                    "lambda:PublishVersion",
                    # After publishing, the provisioner prunes old published
                    # versions beyond a recent safety window:
                    # it lists versions, then deletes stale ones (delete is
                    # covered by lambda:DeleteFunction above). Without list
                    # access the prune fails AccessDenied on every deploy and
                    # old versions accumulate against the code-storage quota.
                    "lambda:ListVersionsByFunction",
                    "lambda:TagResource",
                    "lambda:GetLayerVersion",
                    "lambda:CreateEventSourceMapping",
                    "lambda:DeleteEventSourceMapping",
                    "lambda:GetEventSourceMapping",
                    # An ESM created before partial-batch reporting existed has
                    # FunctionResponseTypes=[], which makes the trigger's
                    # batchItemFailures silently ignored and a genuinely failed
                    # record deleted. The provisioner repairs that in place via
                    # _align_batch_item_failure_reporting, so it needs Update as
                    # well as Create — without it every deploy logs AccessDenied
                    # and the ESM stays mis-aligned forever.
                    "lambda:UpdateEventSourceMapping",
                    # The trigger Lambda re-queues held and throttled starts to its
                    # own queue (Lambda -> SQS -> same Lambda), so the provisioner
                    # sets its recursion config to Allow; without it Lambda's
                    # recursive-loop detection drops every chain at the 17th hop
                    # (_allow_trigger_recursive_loop).
                    "lambda:PutFunctionRecursionConfig",
                ],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:{resource_prefix}-*",
                    f"arn:aws:lambda:{self.region}:{self.account}:layer:*",
                    f"arn:aws:lambda:{self.region}:{self.account}:event-source-mapping:*",
                    # AWS-managed Powertools layer lives in a different account, so
                    # GetLayerVersion on it needs an explicit cross-account resource.
                    f"arn:aws:lambda:{self.region}:{LambdaConst.POWERTOOLS_LAYER_ACCOUNT}:layer:AWSLambdaPowertoolsPython*",
                ],
            )
        )

        # lambda:ListEventSourceMappings does not support resource-level
        # scoping and must be granted on "*". Without it the provisioner's
        # idempotent pre-check (list existing mappings before create) fails
        # AccessDenied, so re-provisioning a pipeline conflicts on the
        # already-existing SQS->trigger mapping.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="LambdaListEventSourceMappings",
                actions=["lambda:ListEventSourceMappings"],
                resources=["*"],
            )
        )

        # Step Functions management for per-pipeline state machines
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="StepFunctionsManagement",
                actions=[
                    "states:CreateStateMachine",
                    "states:DeleteStateMachine",
                    "states:DescribeStateMachine",
                    "states:UpdateStateMachine",
                    "states:TagResource",
                    "states:ListTagsForResource",
                    # Versioning + aliasing: the provisioner
                    # publishes an immutable version and repoints an environment
                    # alias on every deploy so a run's as-ran definition is
                    # reproducible for Visual Replay / Re-run.
                    "states:PublishStateMachineVersion",
                    "states:ListStateMachineVersions",
                    "states:DeleteStateMachineVersion",
                    "states:CreateStateMachineAlias",
                    "states:UpdateStateMachineAlias",
                    "states:DescribeStateMachineAlias",
                    "states:ListStateMachineAliases",
                    "states:DeleteStateMachineAlias",
                ],
                resources=[
                    f"arn:aws:states:{self.region}:{self.account}:stateMachine:{props.resource_prefix}-{props.environment}-pipeline-*",
                    # Version/alias ARNs append ``:<version>`` / ``:<alias>`` to
                    # the state-machine ARN — cover them explicitly.
                    f"arn:aws:states:{self.region}:{self.account}:stateMachine:{props.resource_prefix}-{props.environment}-pipeline-*:*",
                ],
            )
        )

        # IAM role management for per-pipeline execution roles (the node role and
        # the per-tenant trigger role, both {stem}-pipe-role-*). Creating a role, or
        # adding permissions to one, requires the pipeline boundary: for
        # PutRolePolicy/AttachRolePolicy IAM checks the boundary the role already
        # carries, so a role without it cannot be widened. AttachRolePolicy is
        # limited to the one managed policy the provisioner attaches. No
        # iam:DeleteRolePermissionsBoundary.
        pipeline_role_arn_pattern = f"arn:aws:iam::{self.account}:role/{resource_prefix}-role-*"
        pipeline_boundary_condition = {
            "StringEquals": {
                "iam:PermissionsBoundary": self._permissions_boundary.managed_policy_arn
            }
        }
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMRoleManagement",
                actions=[
                    "iam:CreateRole",
                    "iam:PutRolePermissionsBoundary",
                    "iam:PutRolePolicy",
                ],
                resources=[pipeline_role_arn_pattern],
                conditions=pipeline_boundary_condition,
            )
        )
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMAttachBasicExecution",
                actions=["iam:AttachRolePolicy"],
                resources=[pipeline_role_arn_pattern],
                conditions={
                    **pipeline_boundary_condition,
                    "ArnEquals": {"iam:PolicyARN": IAM.LAMBDA_BASIC_EXECUTION_POLICY_ARN},
                },
            )
        )
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMRoleReadAndRemove",
                actions=[
                    "iam:GetRole",
                    "iam:DeleteRole",
                    "iam:DeleteRolePolicy",
                    "iam:ListRolePolicies",
                    "iam:DetachRolePolicy",
                    "iam:TagRole",
                    # Removing the `ResourceType=live-source-pipeline-role` tag from a
                    # pipeline role whose pipeline no longer holds a live-source node,
                    # so it stops acting as `live-source-node`.
                    "iam:UntagRole",
                    # Reading a role's tags before converging the signed-identity
                    # binding tags, so concurrent deploys sharing the tenant trigger
                    # role do not all rewrite it (IAM ConcurrentModification).
                    "iam:ListRoleTags",
                    # Refreshing an EXISTING pipeline role's trust policy.
                    # CreateRole applies the trust document only at creation, so
                    # without this an already-deployed pipeline can never gain a
                    # new trusted principal — which is what blocked ecs-tasks
                    # from assuming the role and made RunTask fail with "ECS was
                    # unable to assume the role".
                    "iam:UpdateAssumeRolePolicy",
                ],
                resources=[pipeline_role_arn_pattern],
            )
        )

        # PassRole for per-pipeline roles (Lambda and SFN services)
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="PassRole",
                actions=["iam:PassRole"],
                resources=[f"arn:aws:iam::{self.account}:role/{resource_prefix}-role-*"],
                conditions={
                    "StringEquals": {
                        "iam:PassedToService": ["lambda.amazonaws.com", "states.amazonaws.com"],
                    },
                },
            )
        )

        # Pipeline state lifecycle (spec pipeline-state-live-entities): the
        # deploy worker runs as this role and deletes a deleted pipeline's state
        # partitions and overflow prefix, and sweeps an old epoch's namespace and the
        # step rows of removed node instances. Query + BatchWriteItem (deletes) only:
        # it never reads or writes a document's value.
        #
        # A customer-managed policy, not the role's inline policy: IAM caps a role's
        # inline policies at 10,240 characters in total, and with these statements
        # inline the provisioner's policy reached that cap (UPDATE_FAILED
        # ServiceLimitExceeded on deploy). Same statements, same role.
        state_bucket = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment)
        )
        iam.ManagedPolicy(
            self,
            "PipelineProvisionerStateLifecyclePolicy",
            description="Pipeline provisioner: delete a pipeline's state rows and overflow",
            roles=[self._provisioner_role],
            statements=[
                iam.PolicyStatement(
                    sid="PipelineStateSweep",
                    actions=["dynamodb:Query", "dynamodb:BatchWriteItem"],
                    resources=[self._trigger_state_table.table.table_arn],
                ),
                iam.PolicyStatement(
                    sid="PipelineStateOverflowSweep",
                    actions=["s3:DeleteObject"],
                    resources=[f"arn:aws:s3:::{state_bucket}/pipeline-state/*"],
                ),
                iam.PolicyStatement(
                    sid="PipelineStateOverflowList",
                    actions=["s3:ListBucket"],
                    resources=[f"arn:aws:s3:::{state_bucket}"],
                    conditions={"StringLike": {"s3:prefix": ["pipeline-state/*"]}},
                ),
            ],
        )
        # ECS task-definition management for ecs_fargate nodes.
        #
        # Register genuinely cannot be resource-scoped: the family/revision does
        # not exist at authorization time. TagResource CAN be, and is — the
        # provisioner only ever tags inline via RegisterTaskDefinition's `tags`
        # parameter, so the resource authorized is the task definition being
        # created, which always matches the runtime family glob. Leaving it on
        # "*" would additionally allow tagging unrelated ECS resources.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="EcsTaskDefinitionRegister",
                actions=["ecs:RegisterTaskDefinition"],
                resources=["*"],
            )
        )
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="EcsTaskDefinitionTag",
                actions=["ecs:TagResource"],
                resources=[
                    f"arn:aws:ecs:{self.region}:{self.account}:task-definition/{resource_prefix}-*:*"
                ],
            )
        )
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="EcsTaskDefinitionLifecycle",
                actions=["ecs:DeregisterTaskDefinition"],
                # ecs:DeregisterTaskDefinition has NO resource-level permissions:
                # the Service Authorization Reference lists no resource type for
                # it, and ECS authorizes the call against "*". An ARN-scoped grant
                # therefore matched nothing — every deregister failed AccessDenied
                # ("not authorized to perform: ecs:DeregisterTaskDefinition on
                # resource: *"), so a node leaving the Fargate tier or removed from
                # a pipeline left its revision ACTIVE. The blast radius stays bounded
                # in code: the provisioner deregisters only task-definition ARNs it
                # recorded in a pipeline's own resource manifest.
                resources=["*"],
            )
        )
        # Separate statement on "*" for the same reason as the sweeper's:
        # ecs:DescribeTaskDefinition does not support resource-level
        # permissions, so an ARN-scoped grant would deny every call.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="EcsTaskDefinitionDescribe",
                actions=["ecs:DescribeTaskDefinition"],
                resources=["*"],
            )
        )
        # AWS Batch job-definition management for aws_batch nodes (GPU tier) —
        # the exact analogue of the ECS statements above. Register cannot be
        # resource-scoped (the name:revision does not exist yet); Deregister and
        # TagResource are scoped to the runtime naming glob; Describe does not
        # support resource-level permissions. Granted even when the tier is not
        # enabled: the statements are inert without a queue, and keeping them
        # unconditional means enabling the tier later is a config change, not a
        # role change that has to land first.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="BatchJobDefinitionRegister",
                actions=["batch:RegisterJobDefinition", "batch:DescribeJobDefinitions"],
                resources=["*"],
            )
        )
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="BatchJobDefinitionLifecycle",
                actions=["batch:DeregisterJobDefinition", "batch:TagResource"],
                resources=[
                    f"arn:aws:batch:{self.region}:{self.account}:job-definition/{resource_prefix}-*"
                ],
            )
        )
        # The registered task definitions carry the CDK-owned node task +
        # execution roles (fixed names — see EcsNodeCluster).
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="PassNodeTaskRoles",
                actions=["iam:PassRole"],
                resources=[
                    # The cluster-wide EXECUTION role (ECS agent identity)...
                    f"arn:aws:iam::{self.account}:role/{props.resource_prefix}-{props.environment}-pipeline-node-exec",
                    # ...and the per-pipeline role the container runs AS. The
                    # existing PassRole statement above already covers
                    # pipe-role-* for lambda + states; ECS needs its own
                    # PassedToService, hence this second grant.
                    f"arn:aws:iam::{self.account}:role/{resource_prefix}-role-*",
                ],
                conditions={
                    "StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
                },
            )
        )
        # Batch job definitions carry the same two roles; Batch validates the
        # pass against its own service principal as well as ECS's.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="PassNodeJobRolesToBatch",
                actions=["iam:PassRole"],
                resources=[
                    f"arn:aws:iam::{self.account}:role/{props.resource_prefix}-{props.environment}-pipeline-node-exec",
                    f"arn:aws:iam::{self.account}:role/{resource_prefix}-role-*",
                ],
                conditions={"StringEquals": {"iam:PassedToService": "batch.amazonaws.com"}},
            )
        )

        # SQS management for per-pipeline queues and DLQs
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="SQSManagement",
                actions=[
                    "sqs:CreateQueue",
                    "sqs:DeleteQueue",
                    "sqs:GetQueueAttributes",
                    "sqs:SetQueueAttributes",
                    "sqs:GetQueueUrl",
                    "sqs:TagQueue",
                ],
                resources=[f"arn:aws:sqs:{self.region}:{self.account}:{resource_prefix}-*"],
            )
        )

        # EventBridge rule management for per-pipeline triggers
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgeManagement",
                actions=[
                    "events:PutRule",
                    "events:DeleteRule",
                    "events:PutTargets",
                    "events:RemoveTargets",
                    "events:ListTargetsByRule",
                    "events:DescribeRule",
                    "events:EnableRule",
                    "events:DisableRule",
                    "events:TagResource",
                ],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:rule/{props.event_bus_name}/{props.resource_prefix}-{props.environment}-pipe-*",
                    f"arn:aws:events:{self.region}:{self.account}:rule/{props.resource_prefix}-{props.environment}-pipe-*",
                ],
            )
        )

        # EventBridge PutEvents for publishing deployment events
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="EventBridgePublish",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )

        # S3 read for node Lambda packages (pre-flight validation)
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="S3ArtifactRead",
                # Node and trigger packages are built into these two prefixes of the
                # runtime-data bucket (PipelineNodeBuild, buildspec-pipeline-trigger),
                # and CreateFunction/UpdateFunctionCode read them with this role. No
                # other bucket holds a package. "s3:HeadObject" is not an IAM action
                # (GetObject authorizes it), so it is not listed.
                actions=["s3:GetObject"],
                resources=[
                    PlatformBuckets.object_pattern(
                        "runtime-data",
                        f"{prefix}*",
                        props.resource_prefix,
                        props.environment,
                        self.account,
                    )
                    for prefix in ("pipeline-nodes/", "pipeline-trigger/")
                ],
            )
        )

        # KMS decrypt for reading node artifacts from KMS-encrypted S3 buckets
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="KMSDecryptArtifacts",
                actions=["kms:Decrypt", "kms:GenerateDataKey"],
                resources=[f"arn:aws:kms:{self.region}:{self.account}:key/*"],
            )
        )

        # DynamoDB access for updating pipeline deployment status
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="DynamoDBAccess",
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                    "dynamodb:BatchGetItem",
                ],
                resources=[
                    self._pipelines_table.table.table_arn,
                    f"{self._pipelines_table.table.table_arn}/index/*",
                    self._executions_table.table.table_arn,
                    f"{self._executions_table.table.table_arn}/index/*",
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{nodes_table_name}",
                ],
            )
        )

        # EventBridge Scheduler management for per-pipeline schedule triggers
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="SchedulerManagement",
                actions=[
                    "scheduler:CreateSchedule",
                    "scheduler:DeleteSchedule",
                    "scheduler:GetSchedule",
                    "scheduler:UpdateSchedule",
                ],
                resources=[
                    f"arn:aws:scheduler:{self.region}:{self.account}:schedule/default/{props.resource_prefix}-*"
                ],
            )
        )

        # Log-group retention on provisioned node/trigger Lambdas. Lambda
        # auto-creates its log group with no retention policy (never expire), so
        # the Deploy Lambda creates the group up front and sets the configured
        # retention on it. Without this the retention the step-logs API reports
        # would describe a policy nothing had applied. Because the group is
        # created here rather than by Lambda, nothing else owns it: undeploy
        # deletes it alongside the function, so DeleteLogGroup is granted on the
        # same family. Both ARN forms are granted because CloudWatch Logs matches
        # group-level actions against the group ARN with and without the
        # trailing ``:*``.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="NodeLogRetention",
                actions=[
                    "logs:CreateLogGroup",
                    "logs:DeleteLogGroup",
                    "logs:PutRetentionPolicy",
                    "logs:DescribeLogGroups",
                ],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/lambda/{props.resource_prefix}-{props.environment}-pipe-*",
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/lambda/{props.resource_prefix}-{props.environment}-pipe-*:*",
                ],
            )
        )

        # Per-pipeline vended SFN log group lifecycle. The Deploy Lambda creates
        # the group (Step Functions validates the destination during
        # CreateStateMachine, so it must exist first), sets retention on it,
        # attaches the step-lifecycle subscription filter, and deletes the whole
        # group on undeploy. Scoped to the vended family this stack owns, so the
        # provisioner cannot touch any other service's log groups. Kept separate
        # from NodeLogRetention because the resource families and the reason for
        # the grant are different.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="SfnVendedLogGroupManagement",
                actions=[
                    "logs:CreateLogGroup",
                    "logs:DeleteLogGroup",
                    "logs:PutRetentionPolicy",
                    "logs:DescribeLogGroups",
                    "logs:PutSubscriptionFilter",
                    "logs:DeleteSubscriptionFilter",
                    "logs:DescribeSubscriptionFilters",
                ],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/vendedlogs/states/{props.resource_prefix}-{props.environment}-pipe/*",
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/vendedlogs/states/{props.resource_prefix}-{props.environment}-pipe/*:*",
                ],
            )
        )

        # IAM list actions required by the Deploy Lambda to diff and rebuild
        # per-pipeline execution-role policies during incremental redeploys.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="IAMListPolicies",
                actions=[
                    "iam:ListAttachedRolePolicies",
                    "iam:ListRolePolicies",
                ],
                resources=[f"arn:aws:iam::{self.account}:role/{props.resource_prefix}-*"],
            )
        )

        # SSM read for resolving node artifact S3 keys at deploy time.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="SSMParameterRead",
                actions=[
                    "ssm:GetParameter",
                    "ssm:GetParameters",
                    "ssm:GetParametersByPath",
                ],
                resources=[
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter/{props.resource_prefix}/{props.environment}/pipeline-nodes/*",
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter/{props.resource_prefix}/{props.environment}/pipeline-trigger/*",
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter/{props.resource_prefix}/{props.environment}/mediaconvert/*",
                    # Node-attachable LAYER ARNs. The deploy
                    # worker's `_resolve_node_layer_arns` reads
                    # `/{prefix}/{env}/layers/{name}/python{ver}/{arch}/arn` for every layer
                    # a node manifest declares. Without this the read fails AccessDenied,
                    # which that resolver deliberately treats as "unresolved" — so the
                    # pipeline is refused with "the layer is either not built yet,
                    # misspelled in the manifest, or its SSM ARN parameter is missing", none
                    # of which is what happened. Found on a live deployment: `extract-frames`
                    # declares `ffmpeg-python`, the layer was built and published, and
                    # `shot-detection-pipeline` still could not deploy.
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter/{props.resource_prefix}/{props.environment}/layers/*",
                    # The step-DLQ redrive Lambda ARN, published below. The deploy
                    # worker reads it to wire each pipeline's step-failure DLQ to that
                    # Lambda; without the read, every DLQ was created with no consumer
                    # (test deployment: 29 step DLQs, 0 event-source mappings).
                    f"arn:aws:ssm:{self.region}:{self.account}:parameter/{props.resource_prefix}/{props.environment}/pipelines/step-dlq-redrive-arn",
                ],
            )
        )

        # Catalog-driven deploy: the deploy worker calls the Nodes
        # API (design/deploy-time catalog resolution) and the Integration
        # Service credential-resolve route (integration_reference → secretArn) via
        # IAM SigV4 against the shared API Gateway.
        #
        # Routes are listed action-by-action rather than as ``POST/integrations/*``:
        # that wildcard would also admit ``POST /integrations`` (create an arbitrary
        # credential binding) and ``POST /integrations/{id}/rotate``, neither of which
        # a deploy has any business calling. ``POST/integrations/*/resolve`` and
        # ``.../sfn-targets/ensure`` are the only two it needs. The authorizer's
        # capability check (integrations.credentials:resolve /
        # integrations.sfntargets:ensure) is the second gate, not the only one.
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="InvokeCatalogAndIntegrationApis",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/nodes",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/nodes/*",
                    f"arn:aws:execute-api:{self.region}:{self.account}"
                    ":*/*/POST/integrations/*/resolve",
                    f"arn:aws:execute-api:{self.region}:{self.account}"
                    ":*/*/POST/integrations/sfn-targets/ensure",
                    # Governed-namespace advice at deploy:
                    # the same point read the assets write path resolves policy from.
                    f"arn:aws:execute-api:{self.region}:{self.account}"
                    ":*/*/GET/schemas/blocks/by-namespace/*/config",
                ],
            )
        )

    def _create_worker_lambdas(self) -> None:
        """Create the single Deploy Lambda (HEAVY profile).

        The Deploy Lambda dispatches on an ``action`` field (``deploy``,
        ``undeploy``, ``test``) and performs the full provisioning /
        teardown / test-run workflow in one invocation. It replaces the
        old PipelineCreator SFN orchestrator and the separate cleanup
        worker. Undeploy functionality is now merged into the Deploy
        Lambda's ``undeploy`` action.
        """
        props = self._props

        # Resolve the pipeline data bucket name from SSM (DataPlaneStack).
        runtime_data_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment),
        )

        # Resolve the shared content bucket (hosts node manifests + artifacts).
        content_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.infrastructure_bucket_name(props.resource_prefix, props.environment),
        )

        # Resolve the Nodes DynamoDB table name via the project's
        # deterministic naming convention (same pattern used by other
        # cross-domain consumers — see ConfigServiceStack, UsersServiceStack,
        # and the comments in app.py). This avoids a cross-domain stack
        # dependency and a deploy-time SSM lookup for a value whose name
        # is already known from config.
        from constants import NodesService as NodesConst
        from constants import ResourceNames

        nodes_table_name = ResourceNames.table_name(
            NodesConst.NODES_TABLE, props.environment, props.resource_prefix
        )

        # Resolve the node middleware layer ARNs from SSM (LayersStack).
        # These are consumed by the Deploy Lambda at runtime when it
        # provisions per-pipeline node Lambdas.
        self._node_middleware_python_layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            PipelinesService.SSMPaths.node_middleware_python_layer_arn(
                props.resource_prefix, props.environment
            ),
        )
        self._node_middleware_js_layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            PipelinesService.SSMPaths.node_middleware_js_layer_arn(
                props.resource_prefix, props.environment
            ),
        )

        # Resolve the shared-utils layer ARN from SSM (LayersStack).
        # Consumed by the Deploy Lambda at runtime when provisioning
        # per-pipeline trigger Lambdas that need shared_utilities.
        self._shared_utils_layer_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            LambdaLayers.SSMPaths.layer_arn(
                props.resource_prefix, "shared-utilities", "3.13", "arm64", props.environment
            ),
        )

        # AWS-managed Lambda Powertools (Python) layer — a static, AWS-published
        # ARN (no SSM, no build). The Deploy Lambda attaches it to every Python
        # node Lambda + the trigger Lambda so Powertools is available without
        # bundling it into any node artifact or custom layer.
        from constants import Lambda as LambdaConst  # noqa: PLC0415

        powertools_layer_arn = LambdaConst.powertools_layer_arn(self.region, "arm64")

        # Resolve MediaConvert infrastructure from SSM (DataPlaneStack).
        # These are consumed by the Deploy Lambda at runtime when it
        # provisions per-pipeline node Lambdas that use MediaConvert
        # (e.g., mediaconvert-submit, mediaconvert-proxy-finalize).
        mediaconvert_endpoint_url = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.mediaconvert_endpoint_url(props.resource_prefix, props.environment),
        )
        mediaconvert_execution_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.mediaconvert_execution_role_arn(props.resource_prefix, props.environment),
        )
        mediaconvert_queue_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.mediaconvert_queue_arn(props.resource_prefix, props.environment),
        )
        # Managed derived-media bucket (DataPlaneStack). The Deploy Lambda passes
        # it into each pipeline's trigger Lambda env; it flows down the SFN context
        # so the MediaConvert proxy finalize copies the proxy here (origin=managed).
        derived_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.derived_bucket_name(props.resource_prefix, props.environment),
        )

        # Resolve the shared REST API endpoint from SSM — used as ASSET_SERVICE_URL
        # so that node Lambdas provisioned at runtime can call the Asset Service.
        # Mirrors the pattern in connector_service_stack.py (line ~269).
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )
        # The SSM endpoint is the full invoke URL incl. the ``/v1`` stage, but the
        # node middleware clients (AssetAccessor / ModelsClient) append ``/v1/...``
        # themselves — so they need the host-only root or they call ``/v1/v1/...``
        # (unmatched route -> 403 before the authorizer even runs). Strip the
        # ``/v1`` stage so node calls resolve to a single ``/v1``.
        api_gateway_root = Fn.select(0, Fn.split("/v1", api_gateway_endpoint))

        # Identity feature flags — `withheld()`, not `FacesConfig()`.
        # The feature is opt-out in base-config, so the model default is permissive; a
        # missed wiring must still withhold unattended naming rather than grant it. See
        # `FacesConfig.withheld` for why the two are separate definitions.
        faces = props.faces or FacesConfig.withheld()
        shots = props.shots or ShotsConfig()
        onnx = props.onnx or OnnxConfig()
        identity_feature_env = {
            IdentityFeatures.ENV_FACES_ENABLED: IdentityFeatures.env_value(faces.enabled),
            IdentityFeatures.ENV_FACES_SUGGESTION_ENABLED: IdentityFeatures.env_value(
                faces.suggestion_enabled
            ),
            IdentityFeatures.ENV_FACES_AUTO_ACCEPT_MATCHES: IdentityFeatures.env_value(
                faces.auto_accept_matches
            ),
            IdentityFeatures.ENV_FACES_ENROLLMENT_ENABLED: IdentityFeatures.env_value(
                faces.enrollment_enabled
            ),
            IdentityFeatures.ENV_FACES_UNATTENDED_IDENTITIES: IdentityFeatures.env_value(
                faces.unattended_identities
            ),
            IdentityFeatures.ENV_FACES_CELEBRITY_NAMING_ENABLED: IdentityFeatures.env_value(
                faces.celebrity_naming_enabled
            ),
            IdentityFeatures.ENV_SHOTS_ENABLED: IdentityFeatures.env_value(shots.enabled),
            IdentityFeatures.ENV_ONNX_ENABLED: IdentityFeatures.env_value(onnx.enabled),
        }

        # --- ECS Fargate node tier (cluster + roles + dispatcher) ----------
        # Static half of the ecs_fargate execution pattern. The deploy worker
        # registers per-(pipeline, node) task definitions against this cluster,
        # and each ecs_fargate SFN state invokes the dispatcher below with
        # .waitForTaskToken.
        self._ecs_node_cluster = EcsNodeCluster(
            self,
            "EcsNodeCluster",
            props=EcsNodeClusterProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                vpc=self._vpc,
                log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
                removal_policy=getattr(props, "removal_policy", RemovalPolicy.DESTROY),
            ),
        )

        # --- AWS Batch GPU node tier (optional) -----------------------------
        # Static half of the aws_batch execution pattern: a GPU compute
        # environment that scales from zero plus a job queue. Shares the ECS
        # tier's security group, execution role and log group (Batch on EC2 IS
        # ECS underneath). The deploy worker registers per-(pipeline, node) job
        # definitions; the SAME dispatcher below submits to the queue when a
        # node's compiled context says compute=aws_batch.
        batch_gpu = props.batch_gpu or BatchGpuConfig()
        self._batch_gpu_compute: BatchGpuNodeCompute | None = None
        if batch_gpu.enabled:
            self._batch_gpu_compute = BatchGpuNodeCompute(
                self,
                "BatchGpuNodeCompute",
                props=BatchGpuNodeComputeProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    vpc=self._vpc,
                    security_group=self._ecs_node_cluster.security_group,
                    instance_types=list(batch_gpu.instance_types),
                    max_vcpus=batch_gpu.max_vcpus,
                    spot=batch_gpu.spot,
                    root_volume_gib=batch_gpu.root_volume_gib,
                ),
            )
        batch_job_queue_arn = (
            self._batch_gpu_compute.job_queue.job_queue_arn if self._batch_gpu_compute else ""
        )

        self._ecs_dispatcher = self._factory.worker_function(
            "EcsNodeDispatcher",
            function_name="pipeline-ecs-dispatcher",
            entry="backend/src/pipelines/workers/ecs_dispatcher",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description=(
                "ECS/Batch node dispatcher - starts the Fargate task (or submits "
                "the Batch GPU job) for a container-tier pipeline node and "
                "returns; the container redeems the state's task token"
            ),
            environment_variables={
                # Empty when the GPU tier is not enabled; an aws_batch dispatch
                # then fails as a contract error naming the missing wiring.
                "BATCH_JOB_QUEUE_ARN": batch_job_queue_arn,
                "ECS_CLUSTER_ARN": self._ecs_node_cluster.cluster.cluster_arn,
                "ECS_SUBNET_IDS": self._private_subnet_ids_csv,
                "ECS_SECURITY_GROUP_ID": (self._ecs_node_cluster.security_group.security_group_id),
                "ECS_CONTAINER_NAME": "node",
                "RESOURCE_PREFIX": props.resource_prefix,
                "ENVIRONMENT": props.environment,
                EnvVars.RUNTIME_DATA_BUCKET: runtime_data_bucket_name,
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        dispatcher_role = self._ecs_dispatcher.function.role
        assert dispatcher_role is not None  # noqa: S101 — factory always attaches one
        dispatcher_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="RunNodeTasks",
                actions=["ecs:RunTask"],
                # Task definitions are runtime-registered with families
                # {prefix}-{env}-pipe-{pipeline8}-{alias}; any revision.
                resources=[
                    f"arn:aws:ecs:{self.region}:{self.account}:task-definition/"
                    f"{props.resource_prefix}-{props.environment}-pipe-*:*"
                ],
                conditions={
                    "ArnEquals": {"ecs:cluster": self._ecs_node_cluster.cluster.cluster_arn}
                },
            )
        )
        dispatcher_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ListNodeTasks",
                # The double-dispatch guard lists live tasks by startedBy marker.
                actions=["ecs:ListTasks"],
                resources=["*"],
                conditions={
                    "ArnEquals": {"ecs:cluster": self._ecs_node_cluster.cluster.cluster_arn}
                },
            )
        )
        dispatcher_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="PassNodeTaskRoles",
                actions=["iam:PassRole"],
                resources=[
                    self._ecs_node_cluster.execution_role.role_arn,
                    # The container's own identity is the PER-PIPELINE role
                    # (the derived bucket's tenant-isolation policy denies a
                    # shared one), so RunTask passes that too.
                    f"arn:aws:iam::{self.account}:role/{props.resource_prefix}-{props.environment}-pipe-role-*",
                ],
                conditions={"StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"}},
            )
        )
        if self._batch_gpu_compute is not None:
            dispatcher_role.add_to_principal_policy(
                iam.PolicyStatement(
                    sid="SubmitNodeBatchJobs",
                    actions=["batch:SubmitJob", "batch:TagResource"],
                    # SubmitJob authorizes against BOTH the queue and the job
                    # definition; definitions are runtime-registered under the
                    # same {prefix}-{env}-pipe-* naming as task families.
                    resources=[
                        self._batch_gpu_compute.job_queue.job_queue_arn,
                        self._batch_gpu_compute.job_definition_arn_glob,
                    ],
                )
            )
            dispatcher_role.add_to_principal_policy(
                iam.PolicyStatement(
                    sid="ListNodeBatchJobs",
                    # The double-dispatch guard lists jobs by name; ListJobs has
                    # no resource-level permissions.
                    actions=["batch:ListJobs"],
                    resources=["*"],
                )
            )
        dispatcher_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="WriteDispatchContext",
                actions=["s3:PutObject"],
                resources=[
                    f"arn:aws:s3:::{runtime_data_bucket_name}/executions/*",
                    f"arn:aws:s3:::{runtime_data_bucket_name}/test/*",
                ],
            )
        )
        # The runtime-data bucket is KMS-encrypted, so PutObject also needs
        # GenerateDataKey — without it the dispatcher fails with AccessDenied on
        # kms:GenerateDataKey and never starts the task (reproduced live on the
        # first end-to-end run; s3:PutObject alone is not sufficient on an
        # encrypted bucket). Scoped via kms:ViaService to S3, matching the
        # pattern the other cross-stack bucket consumers in this stack use.
        dispatcher_role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="KMSForDispatchContext",
                actions=["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"],
                resources=[f"arn:aws:kms:{self.region}:{self.account}:key/*"],
                conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
            )
        )

        # --- Pipeline trigger routes (EventsV2 subscribers / Scheduler) ---
        # P1-P4.
        trigger_route_env = self._create_trigger_route_wiring(props)

        worker_env = {
            **trigger_route_env,
            # The fan-out cap the deploy worker forwards into every trigger worker it
            # provisions.
            **props.limits.pipelines_deploy_env(),
            EnvVars.PIPELINES_TABLE: self._pipelines_table.table.table_name,
            EnvVars.EXECUTIONS_TABLE: self._executions_table.table.table_name,
            # Threaded into every trigger Lambda's env by the deploy worker and
            # compiled into every state node's context ;
            # the deploy worker also sweeps and erases state rows in it .
            "TRIGGER_STATE_TABLE": self._trigger_state_table.table.table_name,
            # Pipeline-state validation's overflow rule.
            "PIPELINE_DATA_EXPIRATION_DAYS": str(self._data_expiration_days),
            EnvVars.NODES_TABLE: nodes_table_name,
            "NODES_TABLE_NAME": nodes_table_name,
            EnvVars.CONTENT_BUCKET: content_bucket_name,
            "ACCOUNT_ID": self.account,
            EnvVars.PERMISSIONS_BOUNDARY_ARN: self._permissions_boundary.managed_policy_arn,
            "RESOURCE_PREFIX": props.resource_prefix,
            "ENVIRONMENT": props.environment,
            # EVENT_BUS_NAME is auto-injected by LambdaFactory.
            EnvVars.RUNTIME_DATA_BUCKET: runtime_data_bucket_name,
            EnvVars.NODE_MIDDLEWARE_PYTHON_LAYER_ARN: self._node_middleware_python_layer_arn,
            EnvVars.NODE_MIDDLEWARE_JS_LAYER_ARN: self._node_middleware_js_layer_arn,
            EnvVars.SHARED_UTILS_LAYER_ARN: self._shared_utils_layer_arn,
            EnvVars.POWERTOOLS_LAYER_ARN: powertools_layer_arn,
            # The ONE canonical base URL for internal calls: the full invoke URL
            # including the ``/v1`` stage. Callers append a bare resource path via
            # shared_utilities.service_urls / the node middleware's service_urls
            # (``service_url(ServicePaths.ASSETS)`` -> ``.../v1/assets``).
            EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
            # --- Legacy per-service URL vars: NODE-LAMBDA COMPATIBILITY ONLY ---
            # Published node versions under extensions/**/<version>/ are immutable
            # artifacts pinned to these names, and they disagree about what they
            # append: the middleware clients append ``/v1/...`` (so they need the
            # host-only root), while the catalog/integration clients append a bare
            # ``/nodes``|``/integrations`` (so they need the ``/v1`` form). Both
            # forms are derived from the same endpoint — nothing new is resolved.
            # New node versions must use the middleware's service_urls helper;
            # retire these once no supported node version reads them.
            EnvVars.ASSET_SERVICE_URL_LEGACY: api_gateway_root,
            EnvVars.MODELS_SERVICE_URL_LEGACY: api_gateway_root,
            EnvVars.INDEXES_SERVICE_URL_LEGACY: api_gateway_root,
            EnvVars.NODES_SERVICE_URL_LEGACY: api_gateway_endpoint,
            EnvVars.INTEGRATIONS_SERVICE_URL_LEGACY: api_gateway_endpoint,
            # MediaConvert infrastructure (injected into pipeline node Lambdas at runtime)
            EnvVars.MEDIACONVERT_ENDPOINT_URL: mediaconvert_endpoint_url,
            EnvVars.MEDIACONVERT_EXECUTION_ROLE_ARN: mediaconvert_execution_role_arn,
            EnvVars.MEDIACONVERT_QUEUE_ARN: mediaconvert_queue_arn,
            "DERIVED_BUCKET": derived_bucket_name,
            # The per-pipeline role generator names runtime-data, derived and uploads
            # from this and excludes every platform bucket from its general S3 grant
            # (provisioner._build_s3_data_statements). Without it no role is created.
            "PLATFORM_BUCKET_ARN_TEMPLATE": PlatformBuckets.arn_template(
                props.resource_prefix, props.environment, self.account
            ),
            # Pending-jobs table — passed down to async-wait node Lambdas so they
            # register their task-token record in the right table (the AsyncJobInfra
            # table below; name is deterministic so no construct ordering dep).
            "PENDING_JOBS_TABLE": f"{props.resource_prefix}-{props.environment}-pending-jobs",
            "ACCOUNT_PREFIX": self.account[:6],
            # The provisioner applies this retention to each node/trigger Lambda
            # log group it creates. Without it those groups inherit Lambda's
            # implicit "never expire", so the retention the API reports would be
            # a claim about a policy nothing had actually set.
            "STEP_LOG_RETENTION_DAYS": str(self._step_log_retention_days),
            # Step Functions execution logging. Attaching a loggingConfiguration
            # is the only part of provisioning that can fail CreateStateMachine
            # itself, so it stays switchable from deployment config — flipping
            # this to false restores the pre-logging deploy path with no code
            # change. Off means per-step lifecycle arrives only via
            # execution_event_processor (on execution-status change).
            "SFN_LOGGING_ENABLED": "true" if self._sfn_logging_enabled else "false",
            # Subscription destination for each pipeline's vended log group.
            "SFN_EVENTS_INGEST_FN_ARN": self._sfn_events_ingest.function.function_arn,
            # --- ECS Fargate node tier ---
            # The deploy worker compiles every ecs_fargate node's SFN state
            # against the dispatcher and bakes roles/log group into the task
            # definitions it registers.
            "ECS_DISPATCHER_FN_ARN": self._ecs_dispatcher.function.function_arn,
            "NODE_TASK_EXECUTION_ROLE_ARN": self._ecs_node_cluster.execution_role.role_arn,
            "ECS_NODE_LOG_GROUP": self._ecs_node_cluster.log_group.log_group_name,
            # --- AWS Batch GPU node tier --- (empty = not enabled; the
            # provisioner refuses aws_batch nodes with a clear error).
            "BATCH_JOB_QUEUE_ARN": batch_job_queue_arn,
            # Identity feature flags. The deploy worker needs
            # `unattended_identities` because it is the gate on `review_mode`: with
            # unattended naming off, a pipeline declaring anything other than
            # `required` is rejected at DEPLOY rather than at execution, so a
            # review-gated deployment cannot end up running a pipeline that names
            # people without a human. The rest ride along because the deploy worker
            # is what injects a node Lambda's environment, and the face nodes read
            # them at runtime.
            **identity_feature_env,
        }

        # Deploy Lambda — HEAVY profile (4096 MB, 15 min). Handles
        # deploy / undeploy / test actions in a single invocation.
        self._deploy_worker = self._factory.worker_function(
            "DeployPipelineWorker",
            function_name="pipeline-deploy-worker",
            entry="backend/src/pipelines/workers/deploy_pipeline",
            handler="handler.handler",
            profile=LambdaProfiles.HEAVY,
            execution_role=self._provisioner_role,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Pipeline Deploy Lambda — single-invocation dispatcher for "
                "deploy / undeploy / test actions"
            ),
            environment_variables=worker_env,
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )

        # Fleet re-validation worker: ops-invoked Lambda
        # that re-validates every stored pipeline definition against the live
        # Nodes catalog (PIPE_014 + handle-level checks). Fail-closed when the
        # catalog is unreachable. Shares the provisioner role for table read +
        # execute-api access to the Nodes API.
        self._fleet_revalidation_worker = self._factory.worker_function(
            "FleetRevalidationWorker",
            function_name="pipeline-fleet-revalidation",
            entry="backend/src/pipelines/workers/fleet_revalidation",
            handler="handler.handler",
            execution_role=self._provisioner_role,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Pipeline fleet re-validation — verifies stored pipeline "
                "definitions against the Nodes catalog"
            ),
            environment_variables=worker_env,
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._pipelines_table.table.grant_read_data(self._fleet_revalidation_worker.function)

        # --- Automatic node patch adoption (R14) ---
        # The nodes catalog publishes NodeCreated/NodeUpdated on the central bus. A
        # patch of a pinned node is adopted into every deployed pipeline that allows
        # it and redeployed through the same lock + Deploy Lambda the redeploy route
        # uses; minors/majors only surface as an available update. SQS in between
        # bounds fan-out (one node patch may touch every pipeline in the fleet) and
        # retries a pipeline that was mid-deploy (batch item failure).
        adoption_mq = ManagedQueue(
            self,
            "NodePatchAdoption",
            ManagedQueueProps(
                name="pipe-node-patch-adoption",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),
                retention_period=Duration.days(4),
            ),
        )
        self._adopt_node_patch_worker = self._factory.worker_function(
            "AdoptNodePatchWorker",
            function_name="pipeline-adopt-node-patch",
            entry="backend/src/pipelines/workers/adopt_node_patch",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._provisioner_role,
            domain_layer=self._pipelines_domain_layer,
            description=(
                "Adopts node patch releases into deployed pipelines and redeploys them "
                "(extension-versioning-release-contract, R14)"
            ),
            environment_variables={
                **worker_env,
                "DEPLOY_PIPELINE_FN_ARN": self._deploy_worker.function.function_arn,
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._pipelines_table.table.grant_read_write_data(self._adopt_node_patch_worker.function)
        # Invoke permission by name pattern, not by grant: the worker shares the
        # provisioner role with the Deploy Lambda, so a grant that referenced the
        # Deploy Lambda's ARN would make the role's policy depend on the function
        # that depends on the role (CloudFormation cycle).
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{props.resource_prefix}-{props.environment}-pipeline-deploy*"
                ],
            )
        )
        self._adopt_node_patch_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                adoption_mq.queue,
                batch_size=1,  # one node release per invocation; fan-out is inside
                max_concurrency=2,  # bound the redeploy storm a popular node's patch can start
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "NodePatchAdoptionRule",
            rule_name=f"{props.resource_prefix}-{props.environment}-pipe-node-patch-adoption",
            event_bus=events.EventBus.from_event_bus_name(
                self, "NodePatchAdoptionBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=[NodesService.EVENT_SOURCE],
                detail_type=["NodeCreated", "NodeUpdated"],
            ),
            description="R14: node catalog releases → automatic patch adoption queue",
        ).add_target(AppBusTarget.queue(adoption_mq.queue))

        # Async-job platform infra: the pending-jobs table, EventBridge completion
        # rules (MediaConvert/Transcribe/Rekognition/Bedrock + custom nodes), the
        # SQS completion queue, the completion router, and the stale sweeper. This
        # is what resumes a paused execution (.waitForTaskToken) when a MediaConvert
        # job completes — required for the auto-proxy pipeline (submit → wait →
        # finalize). Previously orphaned; wired here.
        self._async_job_infra = AsyncJobInfra(
            self,
            "AsyncJobInfra",
            props=AsyncJobInfraProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                runtime_data_bucket_arn=f"arn:aws:s3:::{runtime_data_bucket_name}",
                runtime_data_bucket_name=runtime_data_bucket_name,
                factory=self._factory,
                removal_policy=getattr(props, "removal_policy", RemovalPolicy.DESTROY),
            ),
        )

    def _create_playback_event_queue(self) -> None:
        """Create the canonical-event queue for the Playback journal pipeline.

        The ONLY direct canonical-event producers
        (``sfn_events_ingest``, ``execution_event_processor``) and the stream
        dispatcher enqueue canonical events here; the Event Journal Writer is
        the sole consumer (journal-first — S3 batch + manifest committed
        BEFORE any OpenSearch projection).

        SQS **Standard** with duplicate-tolerant idempotency: event IDs are
        deterministic (``domain/playback_events.compute_event_id``) and the
        projection is create-only, so at-least-once delivery converges. FIFO
        is adopted only if an ordering guarantee beyond the sources'
        per-execution ordering is ever proven necessary.

        Per-pipeline runtime roles get NO permissions on this queue —
        runtime-originated facts arrive stream-derived via the dispatcher.
        """
        props = self._props
        playback_mq = ManagedQueue(
            self,
            "PlaybackEvents",
            ManagedQueueProps(
                name=PipelinesService.PLAYBACK_EVENTS_QUEUE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),  # 5.5 min > Lambda timeout
                # Longer than the worker queues: the journal writer is the
                # only path to the authoritative archive, so an extended
                # consumer outage must not expire undelivered facts.
                retention_period=Duration.days(14),
            ),
        )
        self._playback_events_queue = playback_mq.queue

        # --- Event Journal Writer + Projection Writer (sole queue consumer) ---
        # Journal-first: commits immutable S3 batches + manifests to
        # the dedicated journal bucket BEFORE the create-only OpenSearch
        # projection; both stages run serially in one worker so journal-first
        # is a code-order guarantee.
        journal_bucket = PlaybackJournalBucket.from_ssm_lookup(
            self,
            "PlaybackJournalBucketRef",
            props.environment,
            props.resource_prefix,
        )
        writer_fn = self._factory.worker_function(
            "PlaybackEventWriterFn",
            function_name="pipeline-playback-event-writer",
            entry="backend/src/pipelines/workers/playback_event_writer",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._playback_os_roles[OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER],
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                "PLAYBACK_JOURNAL_BUCKET": journal_bucket.bucket_name,
                # The create-only event projection writes through
                # opensearch_client.get_client(), which requires both vars.
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
            },
            description=(
                "Playback journal-first writer: canonical-event queue → "
                "immutable S3 journal batches + manifests → create-only "
                "event-stream projection"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        journal_bucket.grant_write(writer_fn.function)
        # The journal bucket is SSE-KMS encrypted with the platform master
        # key; the imported IBucket carries no key reference, so grant_write
        # alone would fail every put with a KMS AccessDenied. Same
        # via-service-scoped pattern the other cross-stack bucket consumers
        # in this stack use.
        writer_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="KMSForPlaybackJournal",
                actions=["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"],
                resources=[f"arn:aws:kms:{self.region}:{self.account}:key/*"],
                conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
            )
        )
        writer_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self._playback_events_queue,
                batch_size=10,
                # Bounded: every step of every execution writes a playback event, so a
                # bulk ingest drove this to 171 concurrent executions on its own.
                max_concurrency=50,
                report_batch_item_failures=False,
            )
        )
        self._playback_event_writer = writer_fn

        # --- Journal replay tool ---
        # Manually invoked (no event source): the event-rebuild half of the
        # recovery contract. Replays journal batches into an event index via
        # the SAME create-only projection the live writer uses, deduplicating
        # by distinct event ID. Exists in every environment so the
        # journal-to-event replay drill is an invocation, not a deployment.
        replay_fn = self._factory.worker_function(
            "PlaybackJournalReplayFn",
            function_name="pipeline-playback-journal-replay",
            entry="backend/src/pipelines/workers/playback_journal_replay",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._playback_os_roles[OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY],
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                "PLAYBACK_JOURNAL_BUCKET": journal_bucket.bucket_name,
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
            },
            description=(
                "Playback event-rebuild tool: replays S3 journal "
                "batches into an event index (create-only, distinct-event-id "
                "dedup) — manual invoke only"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        journal_bucket.grant_read(replay_fn.function)
        replay_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="KMSForPlaybackJournalRead",
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[f"arn:aws:kms:{self.region}:{self.account}:key/*"],
                conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
            )
        )

        # --- State rebuild tool ---
        # Manually invoked, phase-driven (project | status | cutover): scans
        # the canonical EXEC rows, projects through the CURRENT contract into
        # the next concrete state index, and atomically swaps the alias pair.
        # What the mandatory alias pair exists for; provisioned everywhere so
        # the alias-cutover drill is an invocation, not a deployment.
        state_rebuild_fn = self._factory.worker_function(
            "PlaybackStateRebuildFn",
            function_name="pipeline-playback-state-rebuild",
            entry="backend/src/pipelines/workers/playback_state_rebuild",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._playback_os_roles[OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD],
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
            },
            description=(
                "Playback state-rebuild tool: scan canonical EXEC rows "
                "→ project into the next concrete state index → atomic alias "
                "cutover — manual invoke only"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_data(state_rebuild_fn.function)

        # --- Coverage reconciler (fast + repair paths) ---
        coverage_mq = ManagedQueue(
            self,
            "PlaybackCoverage",
            ManagedQueueProps(
                name="pipe-playback-coverage",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),
                retention_period=Duration.days(4),
            ),
        )
        reconciler_fn = self._factory.worker_function(
            "PlaybackCoverageReconcilerFn",
            function_name="pipeline-playback-coverage",
            entry="backend/src/pipelines/workers/playback_coverage_reconciler",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._playback_os_roles[OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE],
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
            },
            description=(
                "Playback coverage reconciler: verifies canonical-event "
                "completeness per execution and patches the state document's "
                "playback object (fast path on terminal events + scheduled "
                "repair sweep)"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_data(reconciler_fn.function)
        reconciler_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                coverage_mq.queue,
                batch_size=10,
                report_batch_item_failures=False,
            )
        )
        # Fast path: terminal domain events (published by the lifecycle
        # processor onto the central bus) route straight to verification.
        central_bus_ref = events.EventBus.from_event_bus_name(
            self, "PlaybackCoverageBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "PlaybackCoverageFastPathRule",
            rule_name=(f"{props.resource_prefix}-{props.environment}-pipe-playback-coverage"),
            event_bus=central_bus_ref,
            event_pattern=events.EventPattern(
                source=[PipelinesService.EVENT_SOURCE],
                detail_type=["ExecutionCompleted", "ExecutionFailed"],
            ),
            description=("Playback fast path: terminal executions → coverage verification queue"),
        ).add_target(AppBusTarget.queue(coverage_mq.queue))
        # Repair path: scheduled sweep over the operations surface for
        # terminal executions whose coverage is absent, partial, or stale.
        events.Rule(
            self,
            "PlaybackCoverageSweepSchedule",
            rule_name=(f"{props.resource_prefix}-{props.environment}-pipe-playback-sweep"),
            schedule=events.Schedule.rate(Duration.minutes(10)),
            description="Playback repair path: scheduled coverage sweep",
        ).add_target(events_targets.LambdaFunction(reconciler_fn.function))

    def _create_trigger_reconciler(self) -> None:
        """Compound-trigger repair path (story A1-6).

        A scheduled sweep over the trigger-state table that re-drives rows whose
        start was lost (eligible but never leased, or a lease that expired) and
        backfills a single missing condition from the assets service when the
        constituent event was never delivered. Re-drives go through each
        pipeline's own trigger queue so the trigger worker stays the single start
        path; the reconciler never calls StartExecution itself.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )
        reconciler_fn = self._factory.worker_function(
            "TriggerReconcilerFn",
            function_name="pipeline-trigger-reconciler",
            entry="backend/src/pipelines/workers/trigger_reconciler",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            environment_variables={
                "TRIGGER_STATE_TABLE": self._trigger_state_table.table.table_name,
                "PIPELINES_TABLE": self._pipelines_table.table.table_name,
                # The one shared API endpoint (the /v1 form); the worker appends bare
                # resource paths via shared_utilities.service_urls.
                EnvVars.PLATFORM_API_BASE_URL: api_gateway_endpoint,
            },
            description=(
                "Compound-trigger reconciler: re-drives stuck asset-conditions "
                "starts and backfills a single lost condition from the assets service"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # The OPEN index query and the row re-read / backfill put the repository
        # makes. No Scan: the table also holds pipeline state rows, which the
        # reconciler has no business reading (pipeline).
        trigger_state_arn = self._trigger_state_table.table.table_arn
        reconciler_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="QueryOpenTriggerRows",
                actions=["dynamodb:Query"],
                resources=[
                    f"{trigger_state_arn}/index/{PipelinesService.TRIGGER_STATE_OPEN_INDEX}"
                ],
            )
        )
        reconciler_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="RepairTriggerRows",
                actions=["dynamodb:GetItem", "dynamodb:PutItem"],
                resources=[trigger_state_arn],
            )
        )
        # The pipeline row lookup is one GetItem by key. Not grant_read_data, which
        # carries Scan and would put a Scan back on this role.
        reconciler_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadPipelineRows",
                actions=["dynamodb:GetItem"],
                resources=[self._pipelines_table.table.table_arn],
            )
        )
        reconciler_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="RedriveViaTriggerQueues",
                actions=["sqs:SendMessage", "sqs:GetQueueUrl"],
                resources=[self.format_arn(service="sqs", resource=f"{prefix}-pipe-*")],
            )
        )
        reconciler_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadAssetStateForBackfill",
                actions=["execute-api:Invoke"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/assets/*"],
            )
        )
        events.Rule(
            self,
            "TriggerReconcilerSchedule",
            rule_name=f"{prefix}-pipe-trigger-reconcile",
            schedule=events.Schedule.rate(Duration.minutes(15)),
            description="Compound-trigger repair sweep (asset-conditions-trigger)",
        ).add_target(events_targets.LambdaFunction(reconciler_fn.function))
        self._trigger_reconciler = reconciler_fn

    def _create_execution_monitoring(self) -> None:
        """Create execution monitoring infrastructure.

        Sets up:
        - SQS queue (with DLQ) for buffering Step Functions status change events
        - EventBridge rule on the central bus filtering `source: ["aws.states"]`
          with `detail-type: ["Step Functions Execution Status Change"]`
        - Execution event processor Lambda consuming from the SQS queue
        - IAM permissions for EventBridge → SQS delivery
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        # --- Main SQS queue for execution events, plus its alarmed DLQ ---
        exec_events_mq = ManagedQueue(
            self,
            "ExecEvents",
            ManagedQueueProps(
                name="pipe-exec-events",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),  # 5.5 min > Lambda timeout
                retention_period=Duration.days(4),
            ),
        )
        self._exec_events_queue = exec_events_mq.queue

        # --- EventBridge rule: SFN status change → SQS ---
        # Look up the central event bus by name
        central_bus = events.EventBus.from_event_bus_name(
            self, "CentralEventBus", props.event_bus_name
        )

        exec_events_rule = app_bus_rule(
            self,
            "SfnStatusChangeRule",
            rule_name=f"{prefix}-pipe-sfn-status-change",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["aws.states"],
                detail_type=["Step Functions Execution Status Change"],
            ),
            description="Routes forwarded (cross-region satellite) Step Functions execution status changes to the execution event processor queue",
        )

        exec_events_rule.add_target(AppBusTarget.queue(self._exec_events_queue))

        # --- EventBridge rule: SFN status change on the DEFAULT bus → SQS ---
        # AWS Step Functions emits "Step Functions Execution Status Change"
        # events natively onto the account's *default* event bus, never a custom
        # bus. The central-bus rule above only catches events explicitly
        # forwarded there (e.g. by the satellite provisioner in a secondary
        # region). For same-region primary executions we must subscribe on the
        # default bus, otherwise the executions table is never populated.
        # Default bus, or the EventsV2 bus's aws.states event source (aws_service_rule).
        default_bus_rule = aws_service_rule(
            self,
            "SfnStatusChangeRuleDefaultBus",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            rule_name=f"{prefix}-pipe-sfn-status-change-default",
            event_pattern=events.EventPattern(
                source=["aws.states"],
                detail_type=["Step Functions Execution Status Change"],
            ),
            description="Routes native (same-region) Step Functions execution status changes to the execution event processor queue",
        )

        default_bus_rule.add_target(AppBusTarget.queue(self._exec_events_queue))

        # --- Execution event processor Lambda (BACKGROUND profile) ---
        self._exec_event_processor = self._factory.worker_function(
            "ExecEventProcessorWorker",
            function_name="pipeline-exec-event-processor",
            entry="backend/src/pipelines/workers/execution_event_processor",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description="Processes Step Functions execution status change events and writes execution records",
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                "PIPELINES_TABLE": self._pipelines_table.table.table_name,
                # Direct canonical-event production: the
                # execution.* lifecycle family goes onto the journal queue.
                "PLAYBACK_EVENTS_QUEUE_URL": self._playback_events_queue.queue_url,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )

        # Grant read/write access to both DynamoDB tables
        self._pipelines_table.table.grant_read_write_data(self._exec_event_processor.function)
        self._executions_table.table.grant_read_write_data(self._exec_event_processor.function)
        self._playback_events_queue.grant_send_messages(self._exec_event_processor.function)
        # Per-pipeline step-failure DLQs are provisioned at deploy under
        # {prefix}-{env}-pipe-*-step-dlq; the processor resolves the URL from the
        # pipeline manifest and sends to it, so grant SendMessage on that name
        # pattern (the queues do not exist at stack-synth time).
        self._exec_event_processor.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["sqs:SendMessage", "sqs:GetQueueUrl"],
                resources=[
                    self.format_arn(
                        service="sqs",
                        resource=(
                            f"{self._props.resource_prefix}-{self._props.environment}"
                            f"-pipe-*-step-dlq"
                        ),
                    )
                ],
            )
        )

        # Grant events:PutEvents for publishing domain events
        self._exec_event_processor.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[central_bus.event_bus_arn],
            )
        )

        # Grant states:GetExecutionHistory so the processor can populate the
        # per-step timeline from authoritative SFN history at terminal time
        # Pipeline state machines are named per-pipeline, so
        # scope to the account's execution ARNs rather than a single SM.
        self._exec_event_processor.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["states:GetExecutionHistory"],
                resources=[f"arn:aws:states:{self.region}:{self.account}:execution:*:*"],
            )
        )

        # Wire SQS → Lambda event source mapping
        self._exec_event_processor.function.add_event_source(
            lambda_events.SqsEventSource(
                self._exec_events_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

        # --- Step-failure DLQ redrive worker -------------
        # SHARED Lambda; the per-pipeline step-DLQs are wired to it by the deploy
        # worker's provisioner via a per-pipeline event-source mapping (the
        # queues are runtime-created, so there is no static ESM here). It reads
        # the disposition off each message and either native-RedriveExecutions
        # the throttled/transient failures or marks the rest for human review.
        self._step_dlq_redrive = self._factory.worker_function(
            "StepDlqRedriveWorker",
            function_name="pipeline-step-dlq-redrive",
            entry="backend/src/pipelines/workers/step_dlq_redrive",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description="Consumes per-pipeline step-failure DLQs: auto-redrives capacity-class failures, routes the rest to human review",
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        # Read/write step rows (the dead_letter marker) + native redrive + drain
        # any per-pipeline step-DLQ. The queues do not exist at synth time, so the
        # SQS grant is a name-pattern ARN.
        self._executions_table.table.grant_read_write_data(self._step_dlq_redrive.function)
        # Execution ARNs are per-run, so the grant is a name pattern: pipeline state
        # machines are always named ``{prefix}-{env}-pipeline-...`` (provisioner and
        # satellite provisioner) and test-run ones ``{prefix}-{env}-sfn-...``. Any
        # region, because satellite pipelines run outside the home region.
        # DescribeExecution supplies the execution's own redriveCount (the
        # auto-redrive cap) and its latest stopDate (the backoff clock).
        self._step_dlq_redrive.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["states:RedriveExecution", "states:DescribeExecution"],
                resources=[
                    f"arn:aws:states:*:{self.account}:execution:{prefix}-pipeline-*:*",
                    f"arn:aws:states:*:{self.account}:execution:{prefix}-sfn-*:*",
                ],
            )
        )
        self._step_dlq_redrive.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                ],
                resources=[
                    self.format_arn(
                        service="sqs",
                        resource=(
                            f"{self._props.resource_prefix}-{self._props.environment}"
                            f"-pipe-*-step-dlq"
                        ),
                    )
                ],
            )
        )
        # Publish the redrive Lambda ARN so the deploy worker's provisioner can
        # create a per-pipeline ESM (step-DLQ → this Lambda) at deploy.
        ssm.StringParameter(
            self,
            "StepDlqRedriveArnParam",
            parameter_name=(
                f"/{self._props.resource_prefix}/{self._props.environment}"
                f"/pipelines/step-dlq-redrive-arn"
            ),
            string_value=self._step_dlq_redrive.function.function_arn,
        )
        # No resource-based permission for the step-DLQs: an SQS event source
        # mapping is polled by the Lambda service under the function's execution
        # role (the sqs:ReceiveMessage/DeleteMessage/GetQueueAttributes grant
        # above), and SQS never invokes the function. A former
        # `add_permission(principal=sqs.amazonaws.com)` here had no SourceArn, so it
        # let any SQS queue in any account invoke this Lambda while serving no
        # purpose.

        # --- Tolerated step failures → their step rows -----------------------
        # A step whose failure the pipeline tolerates (on_failure: continue, or a
        # failure route) publishes StepFailureHandled from the state machine. Its
        # row is already FAILED; this worker stamps failure_handled on it so the
        # run view can say the run went on. SQS in between because the event can
        # beat the history ingest to the row: the worker returns that message as a
        # batch item failure and it is redelivered.
        failure_handled_mq = ManagedQueue(
            self,
            "StepFailureHandled",
            ManagedQueueProps(
                name="pipe-step-failure-handled",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),  # > the BACKGROUND Lambda timeout
                retention_period=Duration.days(4),
            ),
        )
        self._step_failure_handled = self._factory.worker_function(
            "StepFailureHandledWorker",
            # Same permission class as the other execution-event ingesters: a non-VPC
            # background worker reading its queue and writing step rows, nothing privileged.
            execution_role=self._factory.role_class("execution-ingest"),
            function_name="pipeline-step-failure-handled",
            entry="backend/src/pipelines/workers/step_failure_handled",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description="Records tolerated step failures (StepFailureHandled) on their step rows",
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_write_data(self._step_failure_handled.function)
        self._step_failure_handled.function.add_event_source(
            lambda_events.SqsEventSource(
                failure_handled_mq.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        app_bus_rule(
            self,
            "StepFailureHandledRule",
            rule_name=f"{prefix}-pipe-step-failure-handled",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=["StepFailureHandled"],
            ),
            description="Tolerated step failures → the step-failure-handled worker queue",
        ).add_target(AppBusTarget.queue(failure_handled_mq.queue))

        # --- Execution → realtime envelope publisher (WST-1) ---
        # Consumes the domain's execution lifecycle + NodeRun events and
        # republishes them as RealtimePublishRequested envelopes (one per
        # channel, lens-shaped) via shared_utilities.publish_realtime. The shared
        # websocket-transport fan-out delivers them to subscribed WS connections.
        # This replaces the bespoke execution_realtime_handler that used to live
        # in the notifications package.
        self._exec_realtime_publisher = self._factory.worker_function(
            "ExecRealtimePublisherWorker",
            function_name="pipeline-exec-realtime-publisher",
            entry="backend/src/pipelines/workers/execution_realtime_publisher",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description="Republishes pipeline execution events as realtime WebSocket envelopes",
            exclude=[
                "**/__pycache__",
                "**/*.pyc",
                "**/tests/**",
                "infra/**",
                "**/.venv/**",
                ".venv/**",
            ],
        )
        # Publish RealtimePublishRequested envelopes to the central bus.
        self._exec_realtime_publisher.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[central_bus.event_bus_arn],
            )
        )
        # Consume execution lifecycle + NodeRun events from the central bus.
        exec_realtime_rule = app_bus_rule(
            self,
            "ExecRealtimePublisherRule",
            rule_name=f"{prefix}-pipe-exec-realtime",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                detail_type=[
                    "ExecutionStarted",
                    "ExecutionCompleted",
                    "ExecutionFailed",
                    "NodeRunStarted",
                    "NodeRunSucceeded",
                    "NodeRunFailed",
                    "NodeRunCompleted",
                ],
            ),
            description="Routes pipeline execution events to the realtime envelope publisher",
        )
        exec_realtime_rule.add_target(AppBusTarget.function(self._exec_realtime_publisher.function))

    def _create_playback_monitoring(self) -> None:
        """Playback path alarms.

        The queue-age/DLQ alarms ride :class:`ManagedQueue` and the
        per-function error/throttle alarms ride the Lambda constructs, so
        what this method adds is the playback-SPECIFIC signals:

        * **Dispatcher iterator age** — the executions stream is the source
          of every state projection and stream-derived event; a lagging
          iterator is invisible in error counts but is exactly "state
          searchability lag".
        * **Approximate-timestamp fallback** — stream-approximate time
          on a NEW execution is a DEFECT (every writer stamps precise
          moments day one), so a single occurrence alarms.
        * **Degraded root resolution** — the run-contract routes: ``degraded`` is
          legal in data but each occurrence is an operational alarm.
        * **Strict-envelope rejections** — an unparseable canonical event
          means a producer broke the ordering contract; the fact is preserved
          on the DLQ but somebody must be told.
        * **Sustained incomplete coverage** — the complete/partial
          distribution; one incomplete verification is the reconciler doing
          its job, three consecutive periods of them is a recording gap.

        The custom metrics are Powertools EMF (namespace ``MediaLake``,
        dimension ``service`` = the worker's POWERTOOLS_SERVICE_NAME).
        """
        alarm_topic = self._observability.alarm_topic
        prefix = f"{self._props.resource_prefix}-{self._props.environment}"

        def _emf_alarm(
            construct_id: str,
            *,
            metric_name: str,
            service: str,
            description: str,
            evaluation_periods: int = 1,
        ) -> None:
            alarm = cloudwatch.Alarm(
                self,
                construct_id,
                alarm_name=f"{prefix}-{construct_id}",
                metric=cloudwatch.Metric(
                    namespace="MediaLake",
                    metric_name=metric_name,
                    dimensions_map={"service": service},
                    statistic="Sum",
                    period=Duration.minutes(5),
                ),
                threshold=0,
                comparison_operator=(cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD),
                evaluation_periods=evaluation_periods,
                # Emitters only publish on occurrence — silence is health.
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=description,
            )
            if alarm_topic is not None:
                alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

        _emf_alarm(
            "playback-approx-timestamp",
            metric_name="PlaybackApproxTimestampFallback",
            service="pipeline-execution-stream-dispatcher",
            description=(
                "Playback: a stream-derived event on a NEW execution fell "
                "back to the DynamoDB-stream approximate timestamp. Every "
                "writer stamps precise provenance moments day one, so this is "
                "a defect in a producer, not an operating mode."
            ),
        )
        _emf_alarm(
            "playback-root-degraded",
            metric_name="PlaybackRootResolutionDegraded",
            service="pipeline-execution-stream-dispatcher",
            description=(
                "Playback: root resolution degraded (missing parent, "
                "cycle, or depth breach). The projection stays honest — "
                "root_execution_id = self — but the lineage break needs a "
                "human."
            ),
        )
        _emf_alarm(
            "playback-event-unparseable",
            metric_name="PlaybackEventUnparseable",
            service="pipeline-playback-event-writer",
            description=(
                "Playback a canonical event failed the strict envelope "
                "contract. The record is preserved on the queue DLQ; a "
                "producer is emitting out-of-contract events."
            ),
        )
        _emf_alarm(
            "playback-coverage-incomplete",
            metric_name="PlaybackCoverageIncomplete",
            service="pipeline-playback-coverage",
            description=(
                "Playback coverage verification found incomplete "
                "recording for 3 consecutive periods — a sustained recording "
                "gap, not the reconciler's normal catch-up."
            ),
            evaluation_periods=3,
        )

        # Latency objective: recorded event visible in history p95 ≤ 3 s
        # from the source fact. The writer emits one raw observation per
        # projected event; CloudWatch computes the p95 the objective is
        # stated in. Three consecutive breaching periods = sustained miss,
        # not one slow batch.
        latency_alarm = cloudwatch.Alarm(
            self,
            "playback-event-visible-lag",
            alarm_name=f"{prefix}-playback-event-visible-lag",
            metric=cloudwatch.Metric(
                namespace="MediaLake",
                metric_name="PlaybackEventVisibleLagMs",
                dimensions_map={"service": "pipeline-playback-event-writer"},
                statistic="p95",
                period=Duration.minutes(5),
            ),
            threshold=3_000,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=3,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                "Playback p95 source-fact → visible-in-history latency "
                "exceeded the 3-second objective for 15 minutes."
            ),
        )
        if alarm_topic is not None:
            latency_alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

        # Dispatcher iterator age: the stream consumer falling behind delays
        # every state projection ("state searchability lag") without
        # a single error anywhere.
        iterator_alarm = cloudwatch.Alarm(
            self,
            "playback-dispatcher-iterator-age",
            alarm_name=f"{prefix}-playback-dispatcher-iterator-age",
            metric=self._execution_stream_dispatcher.function.metric(
                "IteratorAge",
                statistic="Maximum",
                period=Duration.minutes(5),
            ),
            threshold=60_000,  # 1 minute of lag, in ms
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=3,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                "Playback the execution-stream dispatcher is reading "
                "the DynamoDB stream more than a minute behind for 15 "
                "minutes — state projections and stream-derived events are "
                "lagging the source facts."
            ),
        )
        if alarm_topic is not None:
            iterator_alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

    def _create_trigger_monitoring(self) -> None:
        """Alarm on an ordered trigger record the trigger acked without a run.

        With an EventsV2 FIFO subscriber for a pipeline's ordered types, a copy of one
        of those events on the trigger's standard queue is acked and counted
        ``TriggerOrderedRecordIgnored``. That is harmless when the subscriber also
        delivered it, and a lost event when it reached only the classic bus (a
        publisher not yet refreshed, or a V2 put that fell back to classic). The
        metric is the only signal, so each occurrence alarms; the trigger's WARNING
        log names the deduplication_id, group and connector to republish.

        The trigger Lambdas are provisioned at runtime per pipeline and publish with
        no dimensions to ``{prefix}-{env}/Pipelines``, so one alarm covers them all.
        """
        prefix = f"{self._props.resource_prefix}-{self._props.environment}"
        alarm = cloudwatch.Alarm(
            self,
            "TriggerOrderedRecordIgnoredAlarm",
            alarm_name=f"{prefix}-{PipelinesService.TRIGGER_ORDERED_RECORD_IGNORED_ALARM}",
            metric=cloudwatch.Metric(
                namespace=f"{prefix}/{PipelinesService.TRIGGER_METRICS_NAMESPACE_SUFFIX}",
                metric_name=PipelinesService.TRIGGER_ORDERED_RECORD_IGNORED_METRIC,
                statistic="Sum",
                period=Duration.minutes(5),
            ),
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=1,
            # Emitted only on occurrence — silence is health.
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                "An ordered trigger record (TAMS store event) reached a pipeline "
                "trigger's standard queue while its ordered route is an EventsV2 FIFO "
                "subscriber, and was acked without a run. If it was published to the "
                "classic bus only, it is lost: find 'acked without a run' in the "
                "pipe-*-trigger logs and republish by its deduplication_id."
            ),
        )
        alarm_topic = self._observability.alarm_topic
        if alarm_topic is not None:
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

        single_flight_alarm = cloudwatch.Alarm(
            self,
            "TriggerSingleFlightExpiredAlarm",
            alarm_name=f"{prefix}-{PipelinesService.TRIGGER_SINGLE_FLIGHT_EXPIRED_ALARM}",
            metric=cloudwatch.Metric(
                namespace=f"{prefix}/{PipelinesService.TRIGGER_METRICS_NAMESPACE_SUFFIX}",
                metric_name=PipelinesService.TRIGGER_SINGLE_FLIGHT_EXPIRED_METRIC,
                statistic="Sum",
                period=Duration.minutes(15),
            ),
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=1,
            # Emitted only on occurrence — silence is health.
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                "A single-flight pipeline start waited behind its state group's running "
                "execution past the hold budget (run timeout + 5 minutes) and was rejected "
                "(TriggerRejected single_flight_expired). Find 'Giving up a single-flight "
                "start' in the pipe-*-trigger logs for the pipeline and group; a pipeline "
                "relying on a last event needs its scheduled backstop to cover it."
            ),
        )
        if alarm_topic is not None:
            single_flight_alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

        # The live-hour finalize backstop (pipeline). Published by the
        # nodes as EMF in the node namespace with Deployment = {prefix}-{env}; summed over
        # one hour, the sweep's period. LiveHourFinalizeForceClosed is also published per
        # reason; the alarm watches the deployment total.
        for metric_name, alarm_suffix, description in PipelinesService.LIVE_HOUR_FINALIZE_ALARMS:
            live_hour_alarm = cloudwatch.Alarm(
                self,
                f"{metric_name}Alarm",
                alarm_name=f"{prefix}-{alarm_suffix}",
                metric=cloudwatch.Metric(
                    namespace=PipelinesService.NODE_METRICS_NAMESPACE,
                    metric_name=metric_name,
                    dimensions_map={PipelinesService.LIVE_HOUR_METRICS_DIMENSION: prefix},
                    statistic="Sum",
                    period=Duration.hours(1),
                ),
                threshold=0,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluation_periods=1,
                # Emitted only on occurrence (or 0 by the sweep) — silence is health.
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=description,
            )
            if alarm_topic is not None:
                live_hour_alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

    def _create_step_dlq_redrive_monitoring(self) -> None:
        """Alarms on step-DLQ auto-redrive volume and SFN history read volume.

        An unbounded redrive loop on one execution (2,447 redrives, each
        followed by a full ``GetExecutionHistory`` re-read) was visible only in
        CloudTrail. The redrive cap and the incremental history read now bound
        it; these alarms report it if a regression lets it happen again.

        * **Redrive volume, all pipelines** — ``StepDlqAutoRedriven`` Sum.
        * **Redrive volume, worst single pipeline** — pipelines are created at
          runtime, so there is one Metrics Insights alarm over
          ``StepDlqAutoRedrivenByPipeline`` grouped by ``pipeline_id`` and
          ordered to its top series, instead of one alarm per pipeline.
        * **History pages read** — ``SfnHistoryPages`` Sum from the execution
          event processor. The account publishes no ``States`` usage metric,
          so this is the GetExecutionHistory call rate.
        """
        alarm_topic = self._observability.alarm_topic
        prefix = f"{self._props.resource_prefix}-{self._props.environment}"
        redrive_service = "pipeline-step-dlq-redrive"

        alarms: list[cloudwatch.Alarm] = [
            cloudwatch.Alarm(
                self,
                "step-dlq-auto-redrive-volume",
                alarm_name=f"{prefix}-step-dlq-auto-redrive-volume",
                metric=cloudwatch.Metric(
                    namespace="MediaLake",
                    metric_name="StepDlqAutoRedriven",
                    dimensions_map={"service": redrive_service},
                    statistic="Sum",
                    period=Duration.minutes(5),
                ),
                threshold=PipelinesService.STEP_DLQ_AUTO_REDRIVE_ALARM_THRESHOLD,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=(
                    "Step-DLQ auto-redrives across all pipelines exceeded "
                    f"{PipelinesService.STEP_DLQ_AUTO_REDRIVE_ALARM_THRESHOLD} in 5 "
                    "minutes. Each execution is capped at a few redrives, so this "
                    "means many executions are failing with throttled/transient "
                    "errors, or the cap has regressed."
                ),
            ),
            cloudwatch.Alarm(
                self,
                "step-dlq-pipeline-redrive-volume",
                alarm_name=f"{prefix}-step-dlq-pipeline-redrive-volume",
                metric=cloudwatch.MathExpression(
                    expression=(
                        "SELECT SUM(StepDlqAutoRedrivenByPipeline) "
                        'FROM SCHEMA("MediaLake", pipeline_id, service) '
                        f"WHERE service = '{redrive_service}' "
                        "GROUP BY pipeline_id ORDER BY SUM() DESC LIMIT 1"
                    ),
                    using_metrics={},
                    label="Auto-redrives, busiest pipeline",
                    period=Duration.minutes(5),
                ),
                threshold=PipelinesService.STEP_DLQ_PIPELINE_REDRIVE_ALARM_THRESHOLD,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=(
                    "One pipeline was auto-redriven more than "
                    f"{PipelinesService.STEP_DLQ_PIPELINE_REDRIVE_ALARM_THRESHOLD} "
                    "times in 5 minutes. Find it with the "
                    "StepDlqAutoRedrivenByPipeline metric (dimension pipeline_id) "
                    "and check its failing step."
                ),
            ),
            cloudwatch.Alarm(
                self,
                "sfn-history-pages",
                alarm_name=f"{prefix}-sfn-history-pages",
                metric=cloudwatch.Metric(
                    namespace="MediaLake",
                    metric_name="SfnHistoryPages",
                    dimensions_map={"service": "pipeline-exec-event-processor"},
                    statistic="Sum",
                    period=Duration.minutes(5),
                ),
                threshold=PipelinesService.SFN_HISTORY_PAGES_ALARM_THRESHOLD,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=(
                    "The execution event processor read more than "
                    f"{PipelinesService.SFN_HISTORY_PAGES_ALARM_THRESHOLD} "
                    "GetExecutionHistory pages in 5 minutes. A read normally costs "
                    "one page; look for an execution being redriven or failing "
                    "in a loop."
                ),
            ),
        ]
        if alarm_topic is not None:
            for alarm in alarms:
                alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))

    def _create_produced_asset_ingest(self) -> None:
        """Produced-asset ingest: attribute produced outputs
        to their execution's ``produced_assets``.

        Central-bus EventBridge rule on Assets ``RepresentationRegistered`` +
        ``AssetCreated`` (net-new assets) → SQS → Lambda set-union writer. Without
        this, an execution's produced assets are never populated.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        produced_mq = ManagedQueue(
            self,
            "ProducedAsset",
            ManagedQueueProps(
                name="pipe-produced-asset",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),
                retention_period=Duration.days(4),
            ),
        )
        produced_queue = produced_mq.queue

        central_bus = events.EventBus.from_event_bus_name(
            self, "ProducedAssetCentralBus", props.event_bus_name
        )
        produced_rule = app_bus_rule(
            self,
            "ProducedAssetRule",
            rule_name=f"{prefix}-pipe-produced-asset",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.assets"],
                # RepresentationSuperseded: run-produced new VERSIONS
                # of existing reps are produced artifacts too ("run -> Proxy v4").
                detail_type=[
                    "RepresentationRegistered",
                    # A no-op re-registration (same id, same bytes). Not an
                    # appearance — triggers ignore it — but the run did register
                    # it, so attribution keeps listening.
                    "RepresentationReaffirmed",
                    "AssetCreated",
                    "RepresentationSuperseded",
                ],
            ),
            description="Routes produced-asset events (representations, new versions, net-new assets) to the produced-asset ingest queue",
        )
        produced_rule.add_target(AppBusTarget.queue(produced_queue))

        produced_worker = self._factory.worker_function(
            "ProducedAssetIngestWorker",
            execution_role=self._factory.role_class("execution-ingest"),
            function_name="pipeline-produced-asset-ingest",
            entry="backend/src/pipelines/workers/produced_asset_ingest",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description="Attributes produced representations + net-new assets to their execution (produced_assets set-union)",
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_write_data(produced_worker.function)
        produced_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                produced_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

    def _create_batch_settlement(self) -> None:
        """Batch settlement (``domain.batch_settlement``): the last run of a bin
        action finishes, once.

        Fast path: the pipelines domain's own terminal events (``ExecutionCompleted``
        / ``ExecutionFailed``) on the central bus → SQS → a consumer that records each
        run-group member's outcome (first writer wins) and, when every member has
        one, claims settlement once and publishes ``BatchSettled`` — the event a
        ``batch-settled-trigger`` pipeline starts from (one zip of everything a bin
        action produced, say).

        The consumer waits the produced-asset grace in-process (once per batch, a
        few seconds) before it reads what the runs made, so the queue's visibility
        follows the usual rule — longer than the function timeout — rather than the
        grace.

        Repair path: a scheduled invocation of the same function sweeps the
        single-partition open-batch index for groups whose every member is terminal
        without a terminal event ever arriving (every start failed) or whose deferral
        outlived the queue's retries.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        settlement_mq = ManagedQueue(
            self,
            "BatchSettlement",
            ManagedQueueProps(
                name="pipe-batch-settlement",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),  # 5.5 min > Lambda timeout
                retention_period=Duration.days(4),
            ),
        )
        settlement_queue = settlement_mq.queue

        central_bus = events.EventBus.from_event_bus_name(
            self, "BatchSettlementCentralBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "BatchSettlementRule",
            rule_name=f"{prefix}-pipe-batch-settlement",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=[PipelinesService.EVENT_SOURCE],
                detail_type=["ExecutionCompleted", "ExecutionFailed"],
                # Only runs that belong to a run group; every other run is noise here.
                detail={"run_group_id": [{"exists": True}]},
            ),
            description="Routes terminal run-group executions to the batch settlement queue",
        ).add_target(AppBusTarget.queue(settlement_queue))

        settlement_worker = self._factory.worker_function(
            "BatchSettlementWorker",
            execution_role=self._factory.role_class("execution-ingest"),
            function_name="pipeline-batch-settlement",
            entry="backend/src/pipelines/workers/batch_settlement",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description=(
                "Records each run-group member's outcome and publishes BatchSettled once "
                "every member has finished"
            ),
            environment_variables={
                "PIPELINES_TABLE_NAME": self._pipelines_table.table.table_name,
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                "BATCH_SETTLEMENT_GRACE_SECONDS": str(
                    PipelinesService.BATCH_SETTLEMENT_GRACE_SECONDS
                ),
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._pipelines_table.table.grant_read_write_data(settlement_worker.function)
        self._executions_table.table.grant_read_data(settlement_worker.function)
        settlement_worker.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[central_bus.event_bus_arn],
            )
        )
        settlement_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                settlement_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        events.Rule(
            self,
            "BatchSettlementSweepSchedule",
            rule_name=f"{prefix}-pipe-batch-settlement-sweep",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            description="Batch settlement repair path: closes groups whose every start failed",
        ).add_target(events_targets.LambdaFunction(settlement_worker.function))

    def _create_model_cost_ingest(self) -> None:
        """Model-cost ingest (news-persona decomposition, E-3): project the Models
        Service's ``ModelInvoked`` events into one ledger row per invocation on
        the execution it was made for.

        Central-bus rule on ``media-lake.models`` / ``ModelInvoked`` → SQS → Lambda
        with a conditional put keyed on the invocation id. The Models Service's own
        invocation record expires after 7 days; this projection is what lets an
        execution's model spend be read for the whole hot window, and a
        correlation's spend be summed without reaching into another domain's table.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        model_cost_mq = ManagedQueue(
            self,
            "ModelCost",
            ManagedQueueProps(
                name="pipe-model-cost",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),
                retention_period=Duration.days(4),
            ),
        )
        model_cost_queue = model_cost_mq.queue

        central_bus = events.EventBus.from_event_bus_name(
            self, "ModelCostCentralBus", props.event_bus_name
        )
        model_cost_rule = app_bus_rule(
            self,
            "ModelCostRule",
            rule_name=f"{prefix}-pipe-model-cost",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["ModelInvoked"],
            ),
            description="Routes ModelInvoked events to the pipelines model-cost ledger queue",
        )
        model_cost_rule.add_target(AppBusTarget.queue(model_cost_queue))

        model_cost_worker = self._factory.worker_function(
            "ModelCostIngestWorker",
            execution_role=self._factory.role_class("execution-ingest"),
            function_name="pipeline-model-cost-ingest",
            entry="backend/src/pipelines/workers/model_cost_ingest",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description="Projects ModelInvoked events into per-execution model-cost ledger rows (idempotent on invocation id)",
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_write_data(model_cost_worker.function)
        model_cost_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                model_cost_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

    def _create_step_io_ingest(self) -> None:
        """NodeRun* → step I/O + NodeRun-pointer ingest.

        Central-bus EventBridge rule on the node middleware's lineage events
        (``NodeRunStarted`` / ``NodeRunSucceeded`` / ``NodeRunFailed``) → SQS →
        Lambda. Writes the step rows' I/O attributes AND the
        ``NODERUN#{node_run_id}`` → execution pointer row the scope owners'
        metadata-write verification resolves (created_by_run_id ==
        node_run_id). Without this consumer, every workflow metadata write is
        forced ``candidate`` (unverifiable provenance).
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        step_io_mq = ManagedQueue(
            self,
            "StepIoIngest",
            ManagedQueueProps(
                name="pipe-step-io",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PipelinesService.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.seconds(330),
                retention_period=Duration.days(4),
            ),
        )
        step_io_queue = step_io_mq.queue

        central_bus = events.EventBus.from_event_bus_name(
            self, "StepIoIngestCentralBus", props.event_bus_name
        )
        step_io_rule = app_bus_rule(
            self,
            "StepIoIngestRule",
            rule_name=f"{prefix}-pipe-step-io",
            event_bus=central_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.pipelines"],
                # "NodeRunCompleted" is the detail-type the node middleware
                # ACTUALLY publishes on completion (NodeRunCompleted.detail_type
                # in medialake_node_core/events.py). It was missing here, so every
                # completion event was dropped by the rule: step rows got the
                # coordinates carried on NodeRunStarted (log group/stream, node run
                # id) but never the completion payload — no documents, no
                # artifacts, no metered units — which made the step-evidence and
                # cost surfaces look empty for runs that had in fact produced
                # everything and written it to S3.
                # The Succeeded/Failed names are retained for any emitter still
                # using the older split vocabulary; an extra detail-type costs
                # nothing, a missing one costs the whole payload.
                detail_type=[
                    "NodeRunStarted",
                    "NodeRunCompleted",
                    "NodeRunSucceeded",
                    "NodeRunFailed",
                ],
            ),
            description=(
                "Routes node-middleware NodeRun lineage events to the step I/O "
                "ingest queue (step rows + NodeRun→execution pointer)"
            ),
        )
        step_io_rule.add_target(AppBusTarget.queue(step_io_queue))

        step_io_worker = self._factory.worker_function(
            "StepIoIngestWorker",
            execution_role=self._factory.role_class("execution-ingest"),
            function_name="pipeline-step-io-ingest",
            entry="backend/src/pipelines/workers/step_io_ingest",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Ingests NodeRun lineage events: step I/O attributes + the "
                "NodeRun→execution pointer the metadata trust boundary reads"
            ),
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_write_data(step_io_worker.function)
        step_io_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                step_io_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )

    def _create_sfn_events_ingest(self) -> None:
        """SFN execution history → per-step lifecycle ingest.

        Each pipeline's state machine writes its history (level ``ALL``, without
        execution data) to its OWN vended CloudWatch log group, named so it
        carries the owning tenant and pipeline. The pipeline provisioner attaches
        a subscription filter on that group at deploy time, pointing here.

        Why a CloudWatch Logs subscription and not an EventBridge rule: SFN's
        EventBridge integration emits EXECUTION-level status changes only. There
        is no per-step event source. The execution history log stream is the only
        place ``TaskStateEntered`` / ``TaskFailed`` / ``ParallelStateExited`` and
        friends are observable as they happen.

        This is a LATENCY improvement, not new data: ``execution_event_processor``
        already reconstructs the step timeline from ``GetExecutionHistory`` when
        the execution reaches a terminal status, and ``execution_reconciler``
        repairs gaps. Both write through the same epoch-guarded
        ``advance_step_lifecycle`` upsert, so the three writers converge rather
        than clobber, and losing this one degrades freshness only.

        The invoke grant is declared here, statically, for the whole vended
        log-group family — the alternative is the deploy worker calling
        ``lambda:AddPermission`` per pipeline, which would need a far broader
        grant and would grow the function's resource policy without bound.
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        self._sfn_events_ingest = self._factory.worker_function(
            "SfnEventsIngestWorker",
            execution_role=self._factory.role_class("execution-ingest"),
            function_name="pipeline-sfn-events-ingest",
            entry="backend/src/pipelines/workers/sfn_events_ingest",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Ingests Step Functions execution history from per-pipeline "
                "vended log groups into step-execution lifecycle attributes"
            ),
            environment_variables={
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                # Direct canonical-event production: step.* +
                # execution.redrive_started go onto the journal-first queue.
                "PLAYBACK_EVENTS_QUEUE_URL": self._playback_events_queue.queue_url,
            },
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self._executions_table.table.grant_read_write_data(self._sfn_events_ingest.function)
        self._playback_events_queue.grant_send_messages(self._sfn_events_ingest.function)

        # CloudWatch Logs invokes this function on behalf of the subscription
        # filters the provisioner creates. Scoped to the vended log-group family
        # this platform owns AND to this account, so another account's log group
        # cannot be pointed at it.
        self._sfn_events_ingest.function.add_permission(
            "AllowVendedSfnLogSubscription",
            principal=iam.ServicePrincipal("logs.amazonaws.com"),
            action="lambda:InvokeFunction",
            source_account=self.account,
            source_arn=(
                f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                f"/aws/vendedlogs/states/{prefix}-pipe/*:*"
            ),
        )

    def _create_stale_detector(self) -> None:
        """Create the stale-provisioning detector Lambda on a 5-minute schedule.

        Scans the pipelines table for records stuck in ``PROVISIONING`` (or
        one of its sub-stages) for longer than ``STALE_THRESHOLD_MINUTES``
        and marks them ``FAILED`` with ``deployment_error.code=PIPE_TIMEOUT``.
        Guards against Deploy Lambda crashes or hangs.

        """
        props = self._props

        self._stale_detector = self._factory.worker_function(
            "PipelineStaleDetector",
            execution_role=self._factory.role_class("maintenance-sweeps"),
            function_name="pipeline-stale-detector",
            entry="backend/src/pipelines/workers/stale_detector",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Stale provisioning detector — marks pipelines stuck in "
                "PROVISIONING beyond the stale threshold as FAILED"
            ),
            environment_variables={
                "PIPELINES_TABLE": self._pipelines_table.table.table_name,
                "STALE_THRESHOLD_MINUTES": "20",
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )

        # The detector needs read/write on the pipelines table so it can
        # scan for stale records and conditional-update them to FAILED.
        self._pipelines_table.table.grant_read_write_data(self._stale_detector.function)

        events.Rule(
            self,
            "PipelineStaleDetectorSchedule",
            rule_name=f"{props.resource_prefix}-{props.environment}-pipe-stale-detector",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            description="Runs the stale provisioning detector every 5 minutes",
            targets=[events_targets.LambdaFunction(self._stale_detector.function)],
        )

    def _create_pipeline_state_erasure(self) -> None:
        """Erase a deleted tenant's pipeline state (pipeline).

        Subscribes to ``media-lake.tenants`` / ``TenantDeletionRequested``: reads the
        tenant's pipeline ids (deleted ones from their tombstones) from the pipelines
        table, deletes their trigger partitions, every state shard and overflow
        prefix, runs the tenant-filtered leftover scan, and acks ``TenantDataErased``
        with domain ``pipeline-state``. A direct EventBridge target with retries and
        a dead-letter queue, the shape of the other domains' erasure subscribers.
        Its own role: read-only on the pipelines table, delete-only on the state
        table (``Scan`` for the leftover pass, which the spec accepts because erasure
        is rare and the table is TTL-bounded), and the ``pipeline-state/`` prefix.
        """
        props = self._props
        state_bucket = ssm.StringParameter.value_for_string_parameter(
            self, SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment)
        )
        fn = self._factory.worker_function(
            "PipelineStateErasure",
            function_name="pipeline-state-erasure",
            entry="backend/src/pipelines/workers/pipeline_state_erasure",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Erases a deleted tenant's pipeline state rows and overflow objects on "
                "TenantDeletionRequested"
            ),
            environment_variables={
                "PIPELINES_TABLE_NAME": self._pipelines_table.table.table_name,
                "TRIGGER_STATE_TABLE": self._trigger_state_table.table.table_name,
                "RUNTIME_DATA_BUCKET": state_bucket,
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadTenantPipelineIds",
                actions=["dynamodb:Query"],
                resources=[self._pipelines_table.table.table_arn],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EraseTenantPipelineState",
                actions=["dynamodb:Query", "dynamodb:Scan", "dynamodb:BatchWriteItem"],
                resources=[self._trigger_state_table.table.table_arn],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="EraseTenantPipelineStateOverflow",
                actions=["s3:DeleteObject"],
                resources=[f"arn:aws:s3:::{state_bucket}/pipeline-state/*"],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ListTenantPipelineStateOverflow",
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{state_bucket}"],
                conditions={"StringLike": {"s3:prefix": ["pipeline-state/*"]}},
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineStateErasureAck",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )

        dlq = ManagedDeadLetterQueue(
            self,
            "PipelineStateErasure",
            ManagedDeadLetterQueueProps(
                name="pipeline-state-erasure",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                retention_period=Duration.days(14),
                removal_policy=props.removal_policy,
            ),
        ).queue
        # The target's DLQ above catches only a failure to DELIVER the event. Once Lambda has
        # accepted it, a function error is retried twice by Lambda's async queue and then
        # dropped, which left a deleted tenant half-erased with no trace and no alarm. The
        # on-failure destination sends the exhausted event to the same alarmed queue.
        fn.function.configure_async_invoke(
            on_failure=lambda_destinations.SqsDestination(dlq),
            retry_attempts=2,
        )
        bus = events.EventBus.from_event_bus_name(
            self, "PipelineStateErasureBus", props.event_bus_name
        )
        app_bus_rule(
            self,
            "TenantDeletionRequestedPipelineStateRule",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"],
                detail_type=["TenantDeletionRequested"],
            ),
            targets=[AppBusTarget.function(fn.function, retry_attempts=2, dead_letter_queue=dlq)],
            description="Tenant cascade delete: erase the tenant's pipeline state",
        )
        self._pipeline_state_erasure = fn

    def _create_test_cleanup(self) -> None:
        """Create the test-resource cleanup Lambda on a 5-minute schedule.

        Uses the Resource Groups Tagging API to find Lambda, SFN, and
        EventBridge rules tagged ``mlake:test=true`` whose ``mlake:ttl``
        has elapsed, and deletes them. Runs under the provisioner role
        so it can delete the same resources the Deploy Lambda created.

        """
        props = self._props

        self._test_cleanup = self._factory.worker_function(
            "PipelineTestCleanup",
            function_name="pipeline-test-cleanup",
            entry="backend/src/pipelines/workers/test_cleanup",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            execution_role=self._provisioner_role,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Deletes ephemeral test resources (Lambda / SFN / EventBridge rules) "
                "tagged mlake:test=true whose mlake:ttl has elapsed"
            ),
            environment_variables={
                "RESOURCE_PREFIX": props.resource_prefix,
                "ENVIRONMENT": props.environment,
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )

        # Resource Groups Tagging API read access so the Lambda can find
        # the tagged ephemeral resources.
        self._test_cleanup.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TaggingApiRead",
                actions=[
                    "tag:GetResources",
                    "tag:GetTagKeys",
                    "tag:GetTagValues",
                ],
                resources=["*"],
            )
        )

        events.Rule(
            self,
            "PipelineTestCleanupSchedule",
            rule_name=f"{props.resource_prefix}-{props.environment}-pipe-test-cleanup",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            description="Runs the pipeline test-resource cleanup every 5 minutes",
            targets=[events_targets.LambdaFunction(self._test_cleanup.function)],
        )

    def _create_draft_sweep(self) -> None:
        """Create the draft retention sweep Lambda on an hourly schedule.

        Sweeps expired ``DRAFT#`` snapshot rows (config-driven retention via
        ``DRAFT_RETENTION_SECONDS``, counted from the last test run) while
        never deleting a draft referenced by a hot-window execution — that
        would orphan the manifest the run's as-ran view depends on.

        """
        props = self._props

        self._draft_sweep = self._factory.worker_function(
            "PipelineDraftSweep",
            execution_role=self._factory.role_class("maintenance-sweeps"),
            function_name="pipeline-draft-sweep",
            entry="backend/src/pipelines/workers/draft_sweep",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            description=(
                "Draft retention sweep — deletes expired DRAFT# snapshots while "
                "protecting manifests referenced by hot-window executions"
            ),
            environment_variables={
                "PIPELINES_TABLE": self._pipelines_table.table.table_name,
                "EXECUTIONS_TABLE": self._executions_table.table.table_name,
                # Config-driven retention — 7 days by default.
                "DRAFT_RETENTION_SECONDS": str(7 * 24 * 3600),
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**"],
        )

        # Scan + delete drafts on the pipelines table; read the executions
        # table for the hot-window draft-reference set.
        self._pipelines_table.table.grant_read_write_data(self._draft_sweep.function)
        self._executions_table.table.grant_read_data(self._draft_sweep.function)

        events.Rule(
            self,
            "PipelineDraftSweepSchedule",
            rule_name=f"{props.resource_prefix}-{props.environment}-pipe-draft-sweep",
            schedule=events.Schedule.rate(Duration.hours(1)),
            description="Runs the pipeline draft retention sweep hourly",
            targets=[events_targets.LambdaFunction(self._draft_sweep.function)],
        )

    def _create_fleet_redeploy(self) -> None:
        """The worker that redeploys every deployed pipeline (service identity migration).

        A pipeline's node and trigger Lambdas keep the layer versions and trigger
        artifact they were deployed with, so a change in those reaches running
        pipelines only by a redeploy. The service-identity migration invokes this
        once, at the end of the deploy that introduces the signed identity proof.
        Exactly what ``POST /pipelines/{id}/deploy`` does, per pipeline. Runs on the
        provisioner role, like the node-patch adoption worker that also redeploys: a
        shared permission class may not hold ``lambda:InvokeFunction``.
        """
        props = self._props
        self._fleet_redeploy = self._factory.worker_function(
            "PipelineFleetRedeploy",
            execution_role=self._provisioner_role,
            function_name="pipeline-fleet-redeploy",
            entry="backend/src/pipelines/workers/fleet_redeploy",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=self._pipelines_domain_layer,
            description="Redeploys every deployed pipeline (platform migrations)",
            environment_variables={
                "PIPELINES_TABLE": self._pipelines_table.table.table_name,
                "DEPLOY_PIPELINE_FN_ARN": self._deploy_worker.function.function_arn,
            },
            log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**"],
        )
        self._pipelines_table.table.grant_read_write_data(self._fleet_redeploy.function)
        # By name pattern, not grant_invoke: the role is the Deploy Lambda's own, so a
        # grant naming its ARN would be a CloudFormation cycle (see the adoption worker).
        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:aws:lambda:{self.region}:{self.account}:function:"
                    f"{props.resource_prefix}-{props.environment}-pipeline-deploy*"
                ],
            )
        )
        ssm.StringParameter(
            self,
            "FleetRedeployArnParam",
            parameter_name=PipelinesService.SSMPaths.fleet_redeploy_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._fleet_redeploy.function.function_arn,
        )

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

    def _create_api(self) -> None:
        """Create the Pipelines API Lambda with API Gateway integration."""
        props = self._props

        # Import shared REST API from SSM (deploy-time resolution)
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        # Shared authorizer ID from SSM
        authorizer_id = self._create_authorizer()

        # Resolve the pipeline data bucket name from SSM. The API Lambda
        # needs this so the test-pipeline route can hand the value back to
        # the Deploy Lambda on synchronous invocation.
        runtime_data_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.runtime_data_bucket_name(props.resource_prefix, props.environment),
        )

        # Shared REST API endpoint (incl. /v1 stage) — base URL for the
        # design-time Nodes catalog client.
        pipelines_api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )

        # Permissions table: the API Lambda's
        # authorize(action, pipeline) decision point reads the caller's
        # permission-set assignments + pipeline grants live on every decision
        # (no stale materialization).
        from constants import ResourceNames

        permissions_table_name = ResourceNames.table_name(
            "permissions", props.environment, props.resource_prefix
        )

        # Create Pipelines API Lambda (API profile: 256 MB, 35s)
        self._api_lambda = self._factory.api_function(
            "PipelinesApi",
            entry="backend/src/pipelines/api",
            handler="handler.handler",
            resource_path="pipelines",
            rest_api=rest_api,
            authorizer_id=authorizer_id,
            description="Pipelines Service API",
            domain_layer=self._pipelines_domain_layer,
            layers_extra=[self._opensearch_layer],
            execution_role=self._pipelines_os_role,
            vpc=True,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
            environment_variables={
                "PIPELINES_TABLE_NAME": self._pipelines_table.table.table_name,
                "EXECUTIONS_TABLE_NAME": self._executions_table.table.table_name,
                # Run-group subject cap.
                **props.limits.pipelines_api_env(),
                # Design-time catalog resolution: pipeline
                # save/validate and the canvas resolve node truth from the live
                # Nodes API via the SigV4 catalog client (fail closed).
                EnvVars.PLATFORM_API_BASE_URL: pipelines_api_gateway_endpoint,
                # Live grant reads for authorize().
                "PERMISSIONS_TABLE_NAME": permissions_table_name,
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self.region,
                # Deploy Lambda wiring — the API layer async-invokes this
                # function for deploy / redeploy / delete and
                # synchronously-invokes it for test actions.
                "DEPLOY_PIPELINE_FN_ARN": self._deploy_worker.function.function_arn,
                "RUNTIME_DATA_BUCKET": runtime_data_bucket_name,
                # Pipeline-state validation's overflow rule: the same value
                # the bucket's lifecycle expiration is built from.
                "PIPELINE_DATA_EXPIRATION_DAYS": str(self._data_expiration_days),
                # Read-only state inspection routes .
                "TRIGGER_STATE_TABLE": self._trigger_state_table.table.table_name,
                # Node preview delivery TTL and
                # inline-size caps live in infra/constants (single source).
                "PREVIEW_URL_TTL_SECONDS": str(PipelinesService.PREVIEW_URL_TTL_SECONDS),
                "PREVIEW_INLINE_MAX_BYTES": str(PipelinesService.PREVIEW_INLINE_MAX_BYTES),
                # Same value the Deploy Lambda applies to node log groups, so the
                # step-logs API reports the retention that is actually in force
                # and can tell "logs aged out" apart from "step was silent".
                "STEP_LOG_RETENTION_DAYS": str(self._step_log_retention_days),
                # ESM toggle wiring — the API layer reads these to reconstruct
                # the trigger queue/function name for disable/enable endpoints.
                "RESOURCE_PREFIX": props.resource_prefix,
                "ENVIRONMENT": props.environment,
                "ACCOUNT_ID": self.account,
                # Abort cascade: the abort route queries pending
                # sub-pipeline jobs to StopExecution on spawned children.
                "PENDING_JOBS_TABLE": f"{props.resource_prefix}-{props.environment}-pending-jobs",
                # Cold read for GET /pipelines/executions/{id} after TTL expiry:
                # the same table the archiver writes.
                **self._execution_cold_tier.writer_environment(prefix=""),
            },
        )

        # Read-only cold tier access (no MERGE/UpdateTable).
        self._execution_cold_tier.grant_reader(self._api_lambda.function)

        # Grant DynamoDB read/write to both tables
        self._pipelines_table.table.grant_read_write_data(self._api_lambda.function)
        self._executions_table.table.grant_read_write_data(self._api_lambda.function)

        # Abort cascade: read pending sub-pipeline jobs. Table
        # name is deterministic (no construct-ordering dep on AsyncJobInfra).
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PendingJobsCascadeReads",
                actions=["dynamodb:Query", "dynamodb:GetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/"
                    f"{props.resource_prefix}-{props.environment}-pending-jobs",
                ],
            )
        )

        # Read-only access to the permissions table for the
        # authorize() decision point (GetItem for PS metadata, Query for
        # PS_ASSIGNMENT rows). Least privilege — never write.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineGrantReads",
                actions=["dynamodb:GetItem", "dynamodb:Query", "dynamodb:BatchGetItem"],
                resources=[
                    f"arn:aws:dynamodb:{self.region}:{self.account}:table/{permissions_table_name}",
                ],
            )
        )

        # Allow the API Lambda to enqueue starts onto the per-pipeline trigger
        # SQS queues (start-path convergence: manual
        # triggers, run-group starts, retries, and re-runs all SendMessage to
        # ``{prefix}-{env}-pipe-*-trigger``). The api_lambda runs under the
        # imported OpenSearch category role (for FGAC search), so this grant
        # must be attached to THAT role here — the AllowSQSOperations statement
        # elsewhere lands on a different (unused-by-this-Lambda) role. Without
        # it every start 500s with AccessDenied on sqs:SendMessage.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerEnqueue",
                actions=["sqs:SendMessage", "sqs:GetQueueUrl", "sqs:GetQueueAttributes"],
                resources=[
                    f"arn:aws:sqs:{self.region}:{self.account}:"
                    f"{props.resource_prefix}-{props.environment}-pipe-*"
                ],
            )
        )

        # Allow the API Lambda to publish domain events to the central bus.
        # The agent-launch route (POST /pipelines/{id}/agent-run) publishes
        # ``AgentTriggerRequested`` via shared_utilities.publish_event, which
        # swallows PutEvents errors — without this grant the launch returns 202
        # but the event never reaches the bus (silent no-op). The api_lambda
        # runs under the imported OpenSearch role, so the grant must attach here
        # (the workers' PutEvents grants land on different roles).
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineApiPublishEvents",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{self.region}:{self.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )

        # Allow the API Lambda to invoke the Deploy Lambda (both Event
        # and RequestResponse invocation types).
        self._deploy_worker.function.grant_invoke(self._api_lambda.function)

        # Allow the API Lambda to drive executions for Re-run / Resume:
        # StartExecution (Re-run at the as-ran version), RedriveExecution (Resume
        # a failed run in place), StopExecution (abort), and Describe/history for
        # status. Scoped to this env's pipeline state machines + their executions.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ExecutionControl",
                actions=[
                    "states:StartExecution",
                    "states:RedriveExecution",
                    "states:StopExecution",
                    "states:DescribeExecution",
                    "states:GetExecutionHistory",
                ],
                resources=[
                    f"arn:aws:states:{self.region}:{self.account}:stateMachine:{props.resource_prefix}-{props.environment}-pipeline-*",
                    f"arn:aws:states:{self.region}:{self.account}:stateMachine:{props.resource_prefix}-{props.environment}-pipeline-*:*",
                    f"arn:aws:states:{self.region}:{self.account}:execution:{props.resource_prefix}-{props.environment}-pipeline-*:*",
                ],
            )
        )

        # Allow the API Lambda to pause/resume pipeline trigger ESMs
        # (workflow disable/enable buffering) and read trigger-queue depth
        # for the buffered-event count surfaced in the GET/list APIs.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerEsmToggle",
                actions=[
                    "lambda:ListEventSourceMappings",
                    "lambda:GetEventSourceMapping",
                    "lambda:UpdateEventSourceMapping",
                ],
                # ESM actions are not name-scopable (List takes no resource;
                # Update targets the ESM UUID, unknown at synth). Scope is "*".
                resources=["*"],
            )
        )
        # Node preview delivery: read-only access to the
        # execution-scoped prefix of the pipeline data bucket so the API can
        # HEAD/GET node output documents and presign in-scope artifacts.
        # Least privilege — scoped to executions/* only, never write.
        #
        # SECOND CONSUMER: the Re-run routes read
        # ``executions/{tenant}/{pipeline}/{execution}/trigger/payload.json`` to
        # replay a run's original triggering event. Do not narrow this prefix
        # below ``executions/*`` without re-checking Re-run — losing that read
        # silently degrades every Re-run to an unfaithful replay.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="NodePreviewArtifactRead",
                actions=["s3:GetObject", "s3:HeadObject"],
                resources=[f"arn:aws:s3:::{runtime_data_bucket_name}/executions/*"],
            )
        )

        # Read-only pipeline state inspection (pipeline): Query and
        # GetItem on the state table, and the overflow bodies under pipeline-state/.
        # No write, no Scan: the routes address one pipeline's partitions, built from
        # the caller's tenant, and never list the table.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineStateInspect",
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[self._trigger_state_table.table.table_arn],
            )
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineStateOverflowRead",
                actions=["s3:GetObject"],
                resources=[f"arn:aws:s3:::{runtime_data_bucket_name}/pipeline-state/*"],
            )
        )

        # The runtime-data bucket is SSE-KMS encrypted with the platform master
        # key, so s3:GetObject alone is NOT sufficient — without kms:Decrypt every
        # read of a step document fails AccessDenied and the route returns 500.
        # The S3 grant above and this one only work as a pair.
        # Decrypt only: the API never writes to this bucket, so it needs no
        # GenerateDataKey.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="StepDocumentDecrypt",
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[f"arn:aws:kms:{self.region}:{self.account}:key/*"],
                conditions={
                    # Confine the grant to keys used via S3 in this region, so it
                    # cannot decrypt unrelated ciphertext elsewhere in the account.
                    "StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}
                },
            )
        )

        # Per-step log reads. Step rows are self-describing: each one records
        # the log group / stream of the runtime that ran it, and the API tails
        # exactly that location. There are exactly two families a step row can
        # point at, and the grant covers both and nothing else in the account:
        #
        #   1. Lambda-tier nodes. Runtime-provisioned node and trigger functions
        #      are named "{prefix}-{env}-pipe-*" (provisioner._pipeline_lambda_name),
        #      so "/aws/lambda/{prefix}-{env}-pipe-*" is the whole family. The
        #      same "pipe-*" glob is already the convention for pipeline resource
        #      scoping elsewhere in this stack.
        #   2. ecs_fargate-tier nodes. Container stdout goes to the ONE shared
        #      group owned by EcsNodeCluster, which the provisioner bakes into
        #      each task definition as AWS_LAMBDA_LOG_GROUP_NAME so the
        #      middleware reports it on the step row. Omitting it is not a
        #      degradation but a hard failure: _query_logs maps the resulting
        #      AccessDeniedException to ForbiddenError, so the route answers
        #      "Not permitted to read logs for this pipeline" for every
        #      container step. Verified live before this grant existed.
        #
        # Tenant isolation on the shared group is enforced by the caller-side
        # checks and the node_run_id filter pattern the route already applies,
        # not by this ARN — the group is deliberately one group for all tenants.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="StepLogsRead",
                actions=[
                    "logs:FilterLogEvents",
                    "logs:GetLogEvents",
                    "logs:DescribeLogStreams",
                    "logs:StartQuery",
                ],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:"
                    f"/aws/lambda/{props.resource_prefix}-{props.environment}"
                    f"-pipe-*:*",
                    self._ecs_node_cluster.log_group.log_group_arn,
                ],
            )
        )

        # Logs Insights result retrieval is keyed on a query id, not a log
        # group, so IAM offers no resource-level control for these actions.
        # Reach is still bounded: a query id only exists because StartQuery
        # above succeeded against an in-scope log group.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="StepLogsQueryResults",
                actions=["logs:GetQueryResults", "logs:StopQuery"],
                resources=["*"],
            )
        )

        # Opt-in document discovery (?discover=true on the step artifacts
        # route) lists a node's own output prefix for objects the step row
        # never reported. Bucket-level action, so the prefix restriction has
        # to ride a condition — without it, ListBucket would expose every key
        # in the bucket. Discovery already degrades to the manifest-only list
        # when the grant is absent, so this only widens the debugging view.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="StepDocumentsList",
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{runtime_data_bucket_name}"],
                conditions={"StringLike": {"s3:prefix": ["executions/*"]}},
            )
        )

        # Design-time catalog resolution: allow the API Lambda to
        # call the Nodes API through the shared gateway with IAM SigV4. The same
        # save also checks every node's prompt binding through the Prompt
        # Service's public POST /prompts/{ref}/bindings/validate (prompts:read on
        # the pipelines-api registry row); the grant is scoped to that one path.
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="InvokeNodesCatalogApi",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/nodes",
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/GET/nodes/*",
                    f"arn:aws:execute-api:{self.region}:{self.account}"
                    ":*/*/POST/prompts/*/bindings/validate",
                    # POST /pipelines/validate surfaces the governed-namespace
                    # warning from the same read the deploy makes.
                    f"arn:aws:execute-api:{self.region}:{self.account}"
                    ":*/*/GET/schemas/blocks/by-namespace/*/config",
                    # POST /pipelines/run-groups confirms every asset-bearing subject
                    # exists in the tenant (and learns its real type) through the
                    # Assets service's batch reference resolver (assets:read on the
                    # pipelines-api registry row; ``infra.assets_gateway``).
                    f"arn:aws:execute-api:{self.region}:{self.account}:*/*/POST/assets/resolve",
                ],
            )
        )
        self._api_lambda.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerQueueDepth",
                actions=["sqs:GetQueueUrl", "sqs:GetQueueAttributes"],
                resources=[
                    f"arn:aws:sqs:{self.region}:{self.account}:"
                    f"{props.resource_prefix}-{props.environment}-pipe-*"
                ],
            )
        )

    def _create_api_deployment(self) -> None:
        """Trigger an API Gateway deployment with retry + jitter."""
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            stack_label="PipelinesServiceStack",
            depends_on=[self._api_lambda] if self._api_lambda else [],
        )

    # TODO: Observability CDK infrastructure
    # - Create CDK-deployed CloudWatch dashboard with key pipeline metrics
    #   (deployment count, deployment duration, deployment failures,
    #    execution success rate, DLQ depth, avg latency)
    # - Configure log group retention (30 days default) for all pipeline Lambdas
    # - Publish domain events to central EventBridge bus with source
    #   `media-lake.pipelines` for all pipeline events
    # - Add CloudWatch alarms for critical thresholds:
    #   * DLQ depth > 100
    #   * Deployment failure rate > 10%
    #   * Execution failure rate > 20%

    def _create_ssm_exports(self) -> None:
        """Export resource ARNs to SSM for cross-stack references."""
        props = self._props

        # Export API Lambda ARN (only if API was deployed)
        if props.deploy_api and hasattr(self, "_api_lambda"):
            ssm.StringParameter(
                self,
                "ApiLambdaArnParam",
                parameter_name=PipelinesService.SSMPaths.api_lambda_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._api_lambda.function.function_arn,
            )

        # --- Pipeline provisioning SSM exports ---
        if hasattr(self, "_permissions_boundary"):
            ssm.StringParameter(
                self,
                "PermsBoundaryArnParam",
                parameter_name=PipelinesService.SSMPaths.permissions_boundary_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._permissions_boundary.managed_policy_arn,
            )

        if hasattr(self, "_deploy_worker"):
            ssm.StringParameter(
                self,
                "DeployWorkerArnParam",
                parameter_name=PipelinesService.SSMPaths.deploy_worker_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._deploy_worker.function.function_arn,
            )

        if hasattr(self, "_stale_detector"):
            ssm.StringParameter(
                self,
                "StaleDetectorArnParam",
                parameter_name=PipelinesService.SSMPaths.stale_detector_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._stale_detector.function.function_arn,
            )

        if hasattr(self, "_test_cleanup"):
            ssm.StringParameter(
                self,
                "TestCleanupArnParam",
                parameter_name=PipelinesService.SSMPaths.test_cleanup_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._test_cleanup.function.function_arn,
            )

        # Export execution event processor ARN (only if monitoring was created)
        if hasattr(self, "_exec_event_processor"):
            ssm.StringParameter(
                self,
                "ExecProcessorArnParam",
                parameter_name=PipelinesService.SSMPaths.execution_processor_arn(
                    props.resource_prefix, props.environment
                ),
                string_value=self._exec_event_processor.function.function_arn,
            )

    def _create_trigger_route_wiring(self, props: "PipelinesServiceStackProps") -> dict[str, str]:
        """CDK side of the runtime trigger routes the deploy worker creates.

        * **Delivery role** — assumed by EventBridge (EventsV2 subscribers) and by
          EventBridge Scheduler to send to a pipeline's STANDARD trigger queue. A V2
          subscriber authenticates with a role, not a queue policy. Scoped to the
          pipeline trigger queues by name and to the route DLQ.
        * **Route DLQ** — undeliverable subscriber/schedule events. It holds failure
          RECORDS (event ids, error code), not trigger messages, so it has no replay
          target: the inbox offers inspect/discard, and redrive is a point-in-time
          subscriber over the bus's retention.
        * **Schedule group** — every pipeline schedule lives here, so ``cdk destroy``
          and the sweeper find them (they used to be meant for ``default``).
        * **Deploy-worker grants** — subscriber and schedule management, scoped to
          the ``{prefix}-{env}-pipe-`` names, and PassRole on the delivery role only.

        Returns the deploy worker env entries. In a Region without EventsV2 the
        subscriber parts are skipped; Scheduler is wired everywhere (it is what
        fixes schedule triggers, defect P-1).
        """
        prefix = f"{props.resource_prefix}-{props.environment}"
        pipe_names = f"{prefix}-pipe-"

        route_dlq = ManagedDeadLetterQueue(
            self,
            "PipelineTriggerRouteDlq",
            ManagedDeadLetterQueueProps(
                name="pipe-trigger-route-dlq",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="pipelines",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                # Subscriber failures are records; a Scheduler failure is the
                # target input, but it has no partner queue either.
                dlq_kind=PlatformObservability.DLQ_KIND_DELIVERY_FAILURE,
            ),
        )

        delivery_role = iam.Role(
            self,
            "PipelineTriggerDeliveryRole",
            assumed_by=iam.CompositePrincipal(
                iam.ServicePrincipal(
                    "events.amazonaws.com",
                    conditions={"StringEquals": {"aws:SourceAccount": self.account}},
                ),
                iam.ServicePrincipal(
                    "scheduler.amazonaws.com",
                    conditions={"StringEquals": {"aws:SourceAccount": self.account}},
                ),
            ),
            description="EventsV2 subscribers and Scheduler schedules -> pipeline trigger queues",
        )
        delivery_role.add_to_policy(
            iam.PolicyStatement(
                sid="SendToPipelineTriggerQueues",
                actions=["sqs:SendMessage"],
                resources=[f"arn:aws:sqs:{self.region}:{self.account}:{pipe_names}*"],
            )
        )
        route_dlq.queue.grant_send_messages(delivery_role)

        schedule_group = scheduler.CfnScheduleGroup(
            self, "PipelineScheduleGroup", name=f"{prefix}-pipelines"
        )

        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="PipelineScheduleManagement",
                actions=[
                    "scheduler:CreateSchedule",
                    "scheduler:UpdateSchedule",
                    "scheduler:DeleteSchedule",
                    "scheduler:GetSchedule",
                    "scheduler:TagResource",
                ],
                resources=[
                    f"arn:aws:scheduler:{self.region}:{self.account}:schedule/"
                    f"{schedule_group.name}/{pipe_names}*"
                ],
            )
        )
        passed_to = ["scheduler.amazonaws.com"]
        env = {
            "PIPELINE_TRIGGER_DELIVERY_ROLE_ARN": delivery_role.role_arn,
            "PIPELINE_TRIGGER_ROUTE_DLQ_ARN": route_dlq.queue.queue_arn,
            "PIPELINE_SCHEDULE_GROUP": schedule_group.name,
        }

        if EventsV2.supported(self.region):
            bus_pattern = EventsV2.bus_arn_pattern(
                partition=self.partition,
                region=self.region,
                account=self.account,
                bus_name=EventsV2.bus_name(props.resource_prefix, props.environment),
            )
            subscriber_pattern = EventsV2.subscriber_arn_pattern(
                partition=self.partition,
                region=self.region,
                account=self.account,
                name_prefix=pipe_names,
            )
            # Which resource each subscriber action authorises against is not
            # spelled out per action, so both the bus and the pipe-* subscribers are
            # named; nothing broader.
            self._provisioner_role.add_to_policy(
                iam.PolicyStatement(
                    sid="PipelineSubscriberManagement",
                    actions=[
                        "events:CreateSubscriber",
                        "events:UpdateSubscriber",
                        "events:DeleteSubscriber",
                        "events:DescribeSubscriber",
                        "events:TagResource",
                    ],
                    resources=[bus_pattern, subscriber_pattern],
                )
            )
            # ListSubscribers names no resource: a grant on the bus or on subscriber
            # ARNs is denied (probed on a test deployment), so it can only be granted on "*". It
            # reads names and ARNs only; every mutating action stays scoped above.
            self._provisioner_role.add_to_policy(
                iam.PolicyStatement(
                    sid="PipelineSubscriberListing",
                    actions=["events:ListSubscribers"],
                    resources=["*"],
                )
            )
            passed_to.append("events.amazonaws.com")

        self._provisioner_role.add_to_policy(
            iam.PolicyStatement(
                sid="PassTriggerDeliveryRole",
                actions=["iam:PassRole"],
                resources=[delivery_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": passed_to}},
            )
        )
        return env

    @property
    def pipelines_table(self) -> dynamodb.ITable:
        """Returns the pipelines DynamoDB table."""
        return self._pipelines_table.table

    @property
    def executions_table(self) -> dynamodb.ITable:
        """Returns the pipeline executions DynamoDB table."""
        return self._executions_table.table

    # ------------------------------------------------------------------
    # V1.1 TODO: AVP Infrastructure (ABAC via AVP)
    # ------------------------------------------------------------------
    # TODO: Create AVP policy store construct with Cedar schema for Pipeline entity type
    # TODO: Grant API Lambda `verifiedpermissions:IsAuthorized` permission
    # TODO: Set `ENABLE_AVP_AUTHORIZATION=true` on existing custom authorizer for pipeline routes
    # TODO: Create Cedar schema defining Pipeline entity with owner_id, project_id, team_id attributes
    # TODO: Upload Cedar policies from backend/src/pipelines/domain/cedar_policies/
