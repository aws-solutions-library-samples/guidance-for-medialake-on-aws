"""Models Service domain construct.

Creates the Models Service Lambdas (3 Node.js + 1 Python), SQS queue with DLQ,
EventBridge scheduled rule, DynamoDB Streams event source mapping, and all IAM
permissions.

Lambdas:
- Models API Lambda (Node.js 24, 1024 MB, 35s, ARM64, REST API Gateway trigger)
- Catalog Updater Lambda (Node.js 24, 1024 MB, 15 min, ARM64, EventBridge cron)
- Async Job Worker Lambda (Node.js 24, 1024 MB, 5 min, ARM64, SQS trigger)
- Models Search Indexer Lambda (Python 3.13, 1024 MB, 5 min, ARM64, DynamoDB Streams)

"""

import json
from dataclasses import dataclass
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

from constants import (
    ArtifactsBucket,
    CloudWatch,
    EnvVars,
    Lambda,
    ModelRuntime,
    ModelsServiceConstants,
    NodeLambdaBuild,
    PlatformBuckets,
    PromptsService,
    ResourceNames,
    SSMPaths,
)
from constants import OpenSearch as OsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.compute.lambda_profiles import LambdaProfiles
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    core_vpc_subnet_attributes,
    import_observability,
)
from constructs.core.role_import import import_same_account_role
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps
from constructs.data.cold_tier_table import ColdTierTable
from constructs.data.tables import DynamoDBTable


@dataclass
class ModelsServiceProps:
    """Properties for ModelsService construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix for naming (e.g., "mlake")
        event_bus_name: EventBridge bus name for event publishing
        catalog_table: DynamoDB ModelCatalog table construct (Streams enabled)
        invocations_table: DynamoDB ModelInvocations table construct
        rest_api: Imported API Gateway REST API
        authorizer_id: API Gateway authorizer ID
        log_retention: CloudWatch log retention for Lambda functions
        integrations_cmk_arn: Optional KMS key encrypting Integration Service
            credential secrets. This service resolves provider credentials by
            reading those secrets directly, so when the operator supplies a key it
            must be able to USE it — otherwise every provider credential lookup
            fails with an opaque KMS AccessDenied.
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    catalog_table: DynamoDBTable
    invocations_table: DynamoDBTable
    rest_api: object
    authorizer_id: str
    log_retention: logs.RetentionDays | None = None
    #: Media bucket the inline media-embedding path may READ frames from and WRITE
    #: spilled embedding manifests to. One bucket for both
    #: because it is the pipeline bucket: the frames were written there by an earlier
    #: node in the same run and the manifest is read by a later one.
    pipeline_bucket: object | None = None
    #: The derived bucket (filmstrip frames). /decide validates image references against it.
    derived_bucket: object | None = None
    #: ARN of the core CMK the ``models-runtime`` table is encrypted with. Every table
    #: reader needs ``kms:Decrypt`` on it through DynamoDB, or ``GetItem``/``Query`` are
    #: refused by KMS. Empty only for a caller that wires no key; then no grant is made.
    core_kms_key_arn: str = ""
    #: Optional customer-managed KMS key guarding Integration Service credential
    #: secrets. Models reads those secrets directly to resolve provider credentials,
    #: so it needs use of the same key.
    integrations_cmk_arn: str = ""
    #: Cold export for invocation history. When absent the archival path is not
    #: created at all, so an environment can run without a cold tier rather than
    #: half-wiring one.
    invocations_cold_tier: ColdTierTable | None = None
    #: Days of cold invocation history to keep; ``0`` disables expiry.
    cold_retention_days: int = 0
    #: Partition granularity, which is also the unit retention deletes in.
    cold_partition_granularity: str = "day"
    #: Intake bucket a save copies generated media into. Empty disables the save
    #: route, which then answers 503 rather than copying into the working bucket and
    #: producing an asset that expires.
    uploads_bucket_name: str = ""
    #: CMK encrypting the intake bucket. Needed to WRITE there at all — SSE-KMS
    #: requires a data key, not just s3:PutObject.
    uploads_bucket_kms_key_arn: str = ""
    #: Days a generated artifact survives before its lifecycle removes it.
    #: Sourced from ``infrastructure.s3.working_artifact_expiration_days`` so this
    #: matches pipeline data — the same kind of working output, and they had
    #: drifted (90 vs 7), which let a generated clip expire while that week's
    #: pipeline data was still present. ``None`` keeps the built-in default.
    working_artifact_expiration_days: int | None = None
    #: ARN of the core CMK the pipeline bucket is encrypted with. Required by every
    #: role that reads or writes that bucket: with a customer-managed key, S3 mints the
    #: data key on the CALLER's behalf, so ``s3:PutObject`` without
    #: ``kms:GenerateDataKey`` is refused by KMS rather than by S3. Passed as an ARN
    #: string (not an ``IKey``) to match ``integrations_cmk_arn`` and to keep the
    #: import by SSM name inside this construct.
    pipeline_cmk_arn: str = ""
    #: Name of the runtime-data bucket, supplied independently of ``pipeline_bucket``.
    #: The AudioShake provider stages its inputs and streams its outputs under
    #: ``audio-models/audioshake/`` on this bucket. An operator onboards it
    #: at runtime, so nothing at synth says whether it will be used, and every deployment
    #: needs the name. ``pipeline_bucket`` is different: its presence turns on the ONNX
    #: ``PIPELINE_BUCKET`` env var, so it stays gated. Falls back to
    #: ``pipeline_bucket.bucket_name``. When both are empty, AudioShake is not wired.
    pipeline_bucket_name: str = ""


class ModelsService(Construct):
    """Models Service — API Lambda, workers, SQS, EventBridge schedule, search indexer.

    Creates:
    - 3 Node.js Lambdas (API, catalog updater, async job worker)
    - 1 Python Lambda (search indexer with DynamoDB Streams trigger)
    - SQS queue with DLQ for async jobs
    - EventBridge scheduled rule for nightly catalog sync (03:00 UTC)
    - IAM grants for DynamoDB, Bedrock, EventBridge, SQS, OpenSearch

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ModelsServiceProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._stack = cdk.Stack.of(self)

        # The CMK guarding the pipeline bucket. Imported by ARN so that every path that
        # reads or writes that bucket can be granted use of it: runtime-model I/O, the
        # ONNX embeddings spill, and AudioShake I/O. ModelsServiceStack always supplies
        # it, because the AudioShake path exists in every deployment. None only when a
        # caller wires no key, in which case no CMK grant is made.
        self._pipeline_cmk: kms.IKey | None = None
        if props.pipeline_cmk_arn:
            self._pipeline_cmk = kms.Key.from_key_arn(
                self, "PipelineDataKey", props.pipeline_cmk_arn
            )
        # Construct paths of the functions that already hold the pipeline-CMK grant.
        # Several paths grant it to the same function; see _grant_pipeline_cmk.
        self._pipeline_cmk_granted: set[str] = set()
        # The runtime-data bucket NAME. The AudioShake I/O path needs it in every
        # deployment (see ModelsServiceProps.pipeline_bucket_name).
        self._pipeline_bucket_name: str = props.pipeline_bucket_name or (
            props.pipeline_bucket.bucket_name if props.pipeline_bucket is not None else ""
        )

        # Resolve shared infrastructure from SSM
        self._resolve_shared_resources()

        # Create LambdaFactory for all Lambda creation
        self._create_lambda_factory()

        # Create SQS queue with DLQ for async jobs
        self._create_sqs_queue()

        # Create Node.js Lambdas (API, catalog updater, async job worker)
        self._create_node_lambdas()

        # Create Python search indexer Lambda with DynamoDB Streams trigger
        self._create_search_indexer()
        # After the indexer: both use _observability, and the archival path also
        # needs the factory the indexer set up.
        self._create_invocations_archival()

        # Create EventBridge scheduled rule for nightly catalog sync
        self._create_eventbridge_schedule()

        # Grant IAM permissions
        self._grant_iam_permissions()

        # The manifest-write the inline media-embedding path needs.
        # Its invoke grant is the runtime one below: embedding models are runtime
        # models.
        self._grant_media_embedding_spill()

        # Runtime models: the descriptor table
        # read and the namespace-scoped invoke/I/O grants. Unconditional, because runtime
        # models are installed through the API after deploy, so nothing at synth says
        # which will exist.
        self._grant_runtime_model_access()
        # The transfer broker: job inputs into a location's I/O bucket.
        self._create_transfer_broker()

        # AudioShake I/O prefix. Unconditional, because the provider is
        # onboarded at runtime.
        self._grant_audioshake_io()

        # Seed default Bedrock provider and trigger initial catalog sync
        self._create_seed_custom_resource()

    # ------------------------------------------------------------------
    # Shared resource resolution
    # ------------------------------------------------------------------

    def _resolve_shared_resources(self) -> None:
        """Resolve shared resources from SSM for cross-stack references."""
        props = self._props

        # OpenSearch endpoint
        self._opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment),
        )

        # OpenSearch FGAC role for models category
        models_os_role_arn = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix, props.environment, OsConst.CATEGORY_MODELS
            ),
        )
        self._models_os_role = import_same_account_role(
            self._stack, "ModelsOsRole", models_os_role_arn
        )

        # VPC + security group for private Lambda (search indexer)
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self._stack, SSMPaths.core_vpc_id(props.resource_prefix, props.environment)
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self._stack, SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment)
        )

        from aws_cdk import aws_ec2 as ec2

        # One shared helper pairs each private subnet with the AZ it is actually
        # in, and uses all of them -- see constructs/core/vpc_import.py. This
        # construct previously carried its own copy of the two-AZ reconstruction;
        # because it lived here rather than in a stack, and spelled the region
        # `self._stack.region`, it was missed when the twelve stacks were
        # migrated, and its Lambdas were still on two subnets after deploy.
        _core_subnets = core_vpc_subnet_attributes(
            self._stack,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        self._vpc = ec2.Vpc.from_vpc_attributes(
            self._stack,
            "ModelsVpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        self._lambda_sg = ec2.SecurityGroup.from_security_group_id(
            self._stack, "ModelsLambdaSg", lambda_sg_id
        )

        # OpenSearch client layer for Python search indexer
        self._opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self._stack,
            "ModelsOsClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        # Node.js artifact bucket — the shared artifacts bucket (CoreStack); NodeBuildStack
        # writes the bundles under node-lambdas/
        node_artifact_bucket_name = ArtifactsBucket.bucket_name_for(
            props.environment,
            props.resource_prefix,
            account_id=cdk.Stack.of(self._stack).account,
            region=cdk.Stack.of(self._stack).region,
        )
        self._artifact_bucket = s3.Bucket.from_bucket_name(
            self._stack, "ModelsArtifactBucket", node_artifact_bucket_name
        )

        self._require_current_node_artifact(props)

        # Node.js artifact S3 keys for each function
        self._api_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "models-api"
            ),
        )

        # API Gateway endpoint for Integration Service calls
        self._api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )
        self._catalog_sync_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "catalog-sync"
            ),
        )
        self._async_worker_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "async-job-worker"
            ),
        )
        self._cost_aggregator_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "cost-aggregator"
            ),
        )
        self._async_job_dlq_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "async-job-dlq"
            ),
        )
        self._async_job_sweeper_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "async-job-sweeper"
            ),
        )
        self._transfer_broker_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "transfer-broker"
            ),
        )
        self._async_job_wake_artifact_key = ssm.StringParameter.value_for_string_parameter(
            self._stack,
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                props.resource_prefix, props.environment, "models", "async-job-wake"
            ),
        )

    def _require_current_node_artifact(self, props) -> None:
        """Make CloudFormation refuse this stack when the built artifact is stale.

        Every models function is built from ``backend/src/models`` in one
        NodeBuildStack build, so one Rule on ``models-api`` covers them all: it
        compares the source digest that build wrote to SSM with this synth's digest.
        Deploying this stack alone after a models change then fails at changeset
        validation, before any resource changes, instead of running the previous
        build (test deployment: a pre-caller-proof models-api refused by the authorizer). Skipped
        with ``-c allowStaleNodeArtifacts=true``.
        """
        from aws_cdk import CfnParameter, CfnRule, CfnRuleAssertion, Fn  # noqa: PLC0415

        from constructs.compute.node_artifact_digest import (  # noqa: PLC0415
            ALLOW_STALE_NODE_CONTEXT_KEY,
            node_service_source_digest,
        )

        stack = cdk.Stack.of(self._stack)
        if str(stack.node.try_get_context(ALLOW_STALE_NODE_CONTEXT_KEY)).lower() == "true":
            return
        built_from = CfnParameter(
            stack,
            "ModelsArtifactSourceDigest",
            type="AWS::SSM::Parameter::Value<String>",
            default=NodeLambdaBuild.SSMPaths.source_digest(
                props.resource_prefix, props.environment, "models", "models-api"
            ),
            description="Source digest the deployed models artifacts were built from (SSM).",
        )
        CfnRule(
            stack,
            "ModelsArtifactIsCurrent",
            assertions=[
                CfnRuleAssertion(
                    assert_=Fn.condition_equals(
                        built_from.value_as_string,
                        node_service_source_digest("backend/src/models"),
                    ),
                    assert_description=(
                        "The models Lambda artifacts were built from different source than "
                        f"this deploy. Deploy {props.resource_prefix}-{props.environment}-"
                        "NodeBuildStack first, or in the same cdk deploy."
                    ),
                )
            ],
        )

    # ------------------------------------------------------------------
    # LambdaFactory
    # ------------------------------------------------------------------

    def _create_lambda_factory(self) -> None:
        """Create LambdaFactory with VPC config for private functions."""
        props = self._props
        self._factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=self._vpc,
                lambda_sg=self._lambda_sg,
                log_retention=props.log_retention or logs.RetentionDays.TWO_WEEKS,
            ),
        )

    # ------------------------------------------------------------------
    # SQS queue with DLQ
    # ------------------------------------------------------------------

    def _create_sqs_queue(self) -> None:
        """Create SQS queue with DLQ for async job processing.

        - Visibility timeout: 6 minutes (> Lambda 5 min timeout)
        - DLQ maxReceiveCount: 3
        """
        props = self._props

        observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )
        # Kept on the instance: the search-indexer stream DLQ is built in a later
        # method, and calling import_observability twice in one scope collides on
        # construct ids.
        self._observability = observability
        self._async_jobs_mq = ManagedQueue(
            self,
            "AsyncJobs",
            ManagedQueueProps(
                name="models-async-jobs",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                alarm_topic=observability.alarm_topic,
                # No escalator on this DLQ. The domain consumer
                # (`AsyncJobDlqConsumer`, below) is its one semantic consumer: it
                # writes the job's terminal failure and publishes the terminal
                # events. Two event source mappings on one queue split its messages
                # between them, so with the escalator also attached, roughly half
                # the dead-lettered jobs were taken by the generic escalator, never
                # closed, and left their waiting pipeline to time out. The depth
                # alarm stays; `test_models_service_stack` pins one mapping.
                escalator_function_arn=None,
                # MUST exceed the worker's own timeout, which is now 15 minutes:
                # the worker holds one slow synchronous provider call open for the
                # whole invocation. A visibility timeout shorter than the function
                # timeout makes SQS hand the message to a SECOND worker while the
                # first is still running it, so the provider is invoked twice and
                # billed twice for one job.
                visibility_timeout=Duration.minutes(16),
                retention_period=Duration.days(14),
            ),
        )
        self._async_jobs_queue = self._async_jobs_mq.queue
        self._async_jobs_dlq = self._async_jobs_mq.dlq

    def _create_invocations_archival(self) -> None:
        """Wire the durability path: Streams → projector → SQS → archiver → Iceberg.

        Skipped entirely when no cold tier is configured, so an environment runs
        without one rather than half-wired.

        WHY THE QUEUE SITS IN THE MIDDLE
        --------------------------------
        DynamoDB Streams retain 24 hours; SQS retains 14 days. The queue turns "the
        lake writer was broken over a long weekend" from data loss into a backlog,
        and lets the stream's continuous small batches feed the lake's preference for
        few, large commits.
        """
        props = self._props
        cold_tier = props.invocations_cold_tier
        if cold_tier is None:
            return

        buffer = ManagedQueue(
            self,
            "InvocationsArchival",
            ManagedQueueProps(
                name="models-invocations-archival",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                # Must exceed the archiver's timeout, or SQS hands the batch to a
                # second archiver while the first is still committing it. Two
                # concurrent MERGEs of the same rows is exactly the commit conflict
                # the batching exists to avoid.
                visibility_timeout=Duration.minutes(6),
                # The durability bound. The stream's own 24h is tighter today, but
                # this is what makes a multi-day writer outage recoverable.
                retention_period=Duration.days(14),
            ),
        )
        self._invocations_archival_queue = buffer.queue

        cold_env = cold_tier.writer_environment(prefix="")

        # --- projector: Streams → conformed fact → queue -------------------
        self._invocations_projector_fn = self._factory.worker_function(
            "InvocationsProjector",
            entry="backend/src/models/workers",
            handler="invocations_projector.handler.handler",
            environment_variables={
                "INVOCATIONS_QUEUE_URL": buffer.queue.queue_url,
            },
            description="Projects model invocation rows onto the conformed contract",
            profile=LambdaProfiles.BACKGROUND,
        )
        buffer.queue.grant_send_messages(self._invocations_projector_fn.function)

        # A stream mapping with retries and no `on_failure` DROPS the batch once
        # they are exhausted: nothing holds it, nothing alarms, and the records age
        # out of the 24h stream unrecoverably. Enforced by
        # tests/test_stream_dlq_invariant.py.
        projector_dlq = ManagedDeadLetterQueue(
            self,
            "InvocationsProjector",
            ManagedDeadLetterQueueProps(
                name="models-invocations-projector",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        ).dlq
        self._invocations_projector_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                props.invocations_table.table,
                # LATEST: the export starts when the mapping is created; the hot
                # table remains the read path for its own window.
                starting_position=lambda_.StartingPosition.LATEST,
                batch_size=100,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(projector_dlq),
            )
        )

        # --- archiver: queue → one batched MERGE per batch -----------------
        self._invocations_archiver_fn = self._factory.worker_function(
            "InvocationsArchiver",
            entry="backend/src/models/workers",
            # SINGLE-FLIGHT, deliberately. Iceberg commits are optimistically
            # concurrent: two writers committing to one table at the same moment conflict
            # and one loses with ICEBERG_COMMIT_ERROR. SQS will happily run several
            # archiver invocations in parallel, and that is exactly what happened on the
            # first real batch in a dev account - one shape committed, the sibling failed.
            #
            # Reserved concurrency of 1 serialises the writer, which is the correct shape
            # for an Iceberg table: it accepts one commit at a time. Throughput is not the
            # constraint here - the batching window already coalesces a minute of
            # invocations into one commit, and the owner's constraint is explicitly that
            # volume is low.
            reserved_concurrent_executions=1,
            handler="invocations_archiver.handler.handler",
            environment_variables={
                **cold_env,
                "COLD_PARTITION_GRANULARITY": props.cold_partition_granularity,
            },
            description="Archives model invocations to the Iceberg cold export",
            profile=LambdaProfiles.BACKGROUND,
        )
        # grant_writer carries the s3tables:namespace condition and the Athena and
        # Glue grants this write needs; reproducing them by hand per domain is how
        # they drift.
        cold_tier.grant_writer(self._invocations_archiver_fn.function)
        self._invocations_archiver_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                buffer.queue,
                # One commit per batch is the whole point, so the batch is large and
                # the window generous. Partial batch responses are what keep a bad
                # message from blocking the rest.
                batch_size=1000,
                max_batching_window=Duration.seconds(60),
                report_batch_item_failures=True,
            )
        )

        # --- indexer: Streams → the OpenSearch fast tier -------------------
        # Reads the SAME stream as the projector rather than chaining off the
        # archiver: two consumers of one ordered source cannot disagree about what
        # happened, whereas chaining would make the fast tier's freshness depend on
        # the lake's batch cadence.
        self._invocations_indexer_fn = self._factory.worker_function(
            "InvocationsIndexer",
            entry="backend/src/models/workers",
            handler="invocations_indexer.handler.handler",
            execution_role=self._models_os_role,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self._stack.region,
                "INVOCATIONS_INDEX": OsConst.MODEL_INVOCATIONS_WRITE_ALIAS,
            },
            description="Indexes model invocations into the OpenSearch fast tier",
            profile=LambdaProfiles.BACKGROUND,
        )
        indexer_dlq = ManagedDeadLetterQueue(
            self,
            "InvocationsIndexer",
            ManagedDeadLetterQueueProps(
                name="models-invocations-indexer",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        ).dlq
        self._invocations_indexer_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                props.invocations_table.table,
                starting_position=lambda_.StartingPosition.LATEST,
                batch_size=100,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(indexer_dlq),
            )
        )

        # --- archive reader: serves tier=archive from the export ------------
        # A Lambda the API invokes rather than Athena code in the API, because the
        # validated path from a value to cold-tier SQL is Python: cold_store owns the
        # identifier rule, the type allowlist and sql_string_literal's measured proof
        # that an Athena `?` is not a bound value. A TypeScript copy of that
        # reasoning is the copy that gets it wrong.
        self._invocations_archive_reader_fn = self._factory.worker_function(
            "InvocationsArchiveReader",
            entry="backend/src/models/workers",
            handler="invocations_archiver.archive_reader.handler",
            environment_variables={
                **cold_env,
                "COLD_PARTITION_GRANULARITY": props.cold_partition_granularity,
            },
            description="Reads model invocation history from the Iceberg cold export",
            profile=LambdaProfiles.BACKGROUND,
        )
        # Read-only against the cold tier would be the narrower grant, but
        # grant_writer is what carries the s3tables namespace condition plus the
        # Athena workgroup and Glue database grants an Iceberg SELECT needs — and an
        # Athena query writes its own result set regardless of what it reads.
        cold_tier.grant_writer(self._invocations_archive_reader_fn.function)
        # The API invokes it for tier=archive. One narrow grant on one ARN rather than
        # an endpoint reachable by anything holding a URL, and the function name is
        # passed as an env var so the API can never be asked to invoke an
        # attacker-chosen ARN.
        self._invocations_archive_reader_fn.function.grant_invoke(
            self._api_fn.lambda_construct.function
        )
        self._api_fn.lambda_construct.function.add_environment(
            "INVOCATIONS_ARCHIVE_READER_FUNCTION",
            self._invocations_archive_reader_fn.function.function_name,
        )

        # --- retention: scheduled partition expiry -------------------------
        # Created even when disabled (0 days), so enabling retention is a config
        # change rather than a new resource — and so the schedule's absence can
        # never be mistaken for "retention ran and found nothing".
        self._invocations_retention_fn = self._factory.worker_function(
            "InvocationsRetention",
            entry="backend/src/models/workers",
            handler="invocations_archiver.retention.handler",
            environment_variables={
                **cold_env,
                "COLD_PARTITION_GRANULARITY": props.cold_partition_granularity,
                "COLD_RETENTION_DAYS": str(props.cold_retention_days),
            },
            description="Expires cold model invocations older than the retention window",
            profile=LambdaProfiles.BACKGROUND,
        )
        cold_tier.grant_writer(self._invocations_retention_fn.function)
        events.Rule(
            self,
            "InvocationsRetentionSchedule",
            schedule=events.Schedule.cron(minute="30", hour="4"),
            description="Daily cold invocation retention sweep",
            targets=[events_targets.LambdaFunction(self._invocations_retention_fn.function)],
        )

    # ------------------------------------------------------------------
    # Async invocation output (runtime-data bucket, ``models/`` prefix)
    # ------------------------------------------------------------------

    def _async_output_env(self) -> dict[str, str]:
        """Where Bedrock writes asynchronous invocation output, and where job payloads go.

        This is part of the **invocation protocol**, not a storage choice. TwelveLabs
        Marengo Embed (the only multimodal embedding models on Bedrock) expose no
        synchronous entry point: ``StartAsyncInvoke`` requires an
        ``outputDataConfig.s3OutputDataConfig.s3Uri`` and the embedding is delivered
        there. Without a bucket the whole media-embedding path fails inside Bedrock.

        The bucket is the shared runtime-data bucket, under ``models/{tenantId}/``
        (``outputPrefixFor`` in ``infra/bedrock-async-invoke.ts``; job payloads and
        generated media sit beside it). Objects expire with the bucket's working-artifact
        rule. The prefix is deliberately not under ``tenants/``: per-pipeline roles hold
        a grant on ``tenants/{tenant}/*`` in this bucket and must not reach model output.

        The bucket default is the platform CMK, and Bedrock writes the output with the
        caller's credentials, so the key is also named in ``s3OutputDataConfig.kmsKeyId``
        (``MODELS_ASYNC_OUTPUT_KMS_KEY_ARN``) rather than left to the bucket default.
        """
        env = {"MODELS_ASYNC_OUTPUT_BUCKET": self._pipeline_bucket_name}
        if self._props.pipeline_cmk_arn:
            env["MODELS_ASYNC_OUTPUT_KMS_KEY_ARN"] = self._props.pipeline_cmk_arn
        return env

    def _grant_async_output(self, fn: lambda_.IFunction, *, write: bool) -> None:
        """Object access on ``models/*`` of the runtime-data bucket, and nothing else.

        ``write`` is for the async worker (Bedrock writes as the caller's identity, so
        read-only produces an AccessDenied raised inside Bedrock, attributed to the
        invocation rather than to this role) and for the API's payload offload. ListBucket
        is limited to the same prefix: it is what makes a missing key a 404 rather than a 403.
        """
        bucket = f"arn:aws:s3:::{self._pipeline_bucket_name}"
        root = ModelsServiceConstants.ASYNC_OUTPUT_ROOT
        actions = ["s3:GetObject"]
        if write:
            actions += ["s3:PutObject", "s3:AbortMultipartUpload"]
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ModelsAsyncOutputObjects",
                actions=actions,
                resources=[f"{bucket}/{root}/*"],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ModelsAsyncOutputList",
                actions=["s3:ListBucket"],
                resources=[bucket],
                conditions={"StringLike": {"s3:prefix": [f"{root}/*"]}},
            )
        )
        self._grant_pipeline_cmk(fn)

    # ------------------------------------------------------------------
    # Node.js Lambdas
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Media-embedding and decision wiring
    # ------------------------------------------------------------------

    def _media_env(self) -> dict[str, str]:
        """The buckets the inline media-embedding and decision paths check references against.

        Omitted when a bucket is not wired, rather than set to an empty string. The route
        distinguishes "unset" from "set but empty" and reports the former as a wiring
        fault. The function a model runs in comes from the runtime table, so
        nothing here grows per model.
        """
        env: dict[str, str] = {}
        if self._props.pipeline_bucket is not None:
            env["PIPELINE_BUCKET"] = self._props.pipeline_bucket.bucket_name
        if self._props.derived_bucket is not None:
            # /decide validates frame references against `s3://{derived}/tenant/{id}/`.
            env["DERIVED_BUCKET"] = self._props.derived_bucket.bucket_name
        return env

    # ------------------------------------------------------------------
    # Runtime models
    # ------------------------------------------------------------------

    @property
    def models_runtime_table_name(self) -> str:
        """``{prefix}-{env}-models-runtime``, computed rather than read from SSM.

        ``ModelRuntimeStack`` owns the table and already depends on this stack (it reads
        the ``/models`` resource id this stack publishes). Reading the table name from
        the SSM parameter that stack writes would need the opposite edge and make a
        cycle, so the name is derived the same way the owner derives it.
        """
        return ResourceNames.table_name(
            ModelRuntime.TABLE_NAME, self._props.environment, self._props.resource_prefix
        )

    def _runtime_table_env(self) -> dict[str, str]:
        """``MODELS_RUNTIME_TABLE_NAME`` for every function that reads runtime descriptors.

        It replaces ``SAGEMAKER_ENDPOINT_MAP``, which grew ~130 bytes per SageMaker model on
        a 4 KB environment cap and hit that cap twice. The table name is constant-size, so
        installing a model no longer changes any Lambda's environment.
        """
        return {EnvVars.MODELS_RUNTIME_TABLE_NAME: self.models_runtime_table_name}

    def _grant_runtime_table_read(self, fn: lambda_.IFunction) -> None:
        """``dynamodb:GetItem`` and ``Query`` on ``models-runtime`` and its indexes.

        Exactly what ``runtime-descriptors.ts`` issues: ``GetItem`` on the
        ``SOURCE#`` uniqueness item and on ``LOCATION#`` items (routing, task 8.5), and
        ``Query`` on a ``MODEL#`` partition, the ``LOCATIONS`` listing or ``location-index``. Never ``Scan`` and never a write — the table is written only
        by the Python runtime.

        The table is encrypted with the core CMK, so a reader also needs ``kms:Decrypt``
        through DynamoDB; without it the first read is refused by KMS with a message that
        names a key, not the table.
        """
        stack = self._stack
        table_arn = (
            f"arn:aws:dynamodb:{stack.region}:{stack.account}:table/"
            f"{self.models_runtime_table_name}"
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadModelsRuntimeTable",
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[table_arn, f"{table_arn}/index/*"],
            )
        )
        if self._props.core_kms_key_arn:
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    sid="DecryptModelsRuntimeTable",
                    actions=["kms:Decrypt"],
                    resources=[self._props.core_kms_key_arn],
                    conditions={
                        "StringEquals": {"kms:ViaService": f"dynamodb.{stack.region}.amazonaws.com"}
                    },
                )
            )

    def _grant_runtime_model_access(self) -> None:
        """The Models Service IAM on the functions that reach runtime models.

        * Table read (and ``MODELS_RUNTIME_TABLE_NAME``) on the API, the async-job worker
          and catalog sync — the three entry points whose bundles reach
          ``runtime-descriptors.ts`` or serve a runtime model. Catalog sync (which also
          runs compute pricing) only reads descriptors and gets nothing else.
        * Invoke and I/O on the API and the worker only, scoped to the runtime worker's
          ``{prefix}-{env}-model-*`` namespace rather than to listed resources: endpoints
          and functions are created after deploy, so no list exists at synth. That
          namespace is reserved for runtime-created resources (``ModelRuntime``), so the
          pattern reaches nothing CloudFormation owns.

          - ``sagemaker:InvokeEndpointAsync`` and ``InvokeEndpoint`` on
            ``endpoint/{prefix}-{env}-model-*``;
          - ``lambda:InvokeFunction`` on ``function:{prefix}-{env}-model-*:live`` — the
            ``live`` alias only, never ``$LATEST`` or a bare version;
          - ``s3:PutObject`` on each I/O root's ``*/async-input/*``, ``s3:GetObject`` on
            ``*/async-output/*`` and ``*/async-failure/*``, and ``s3:ListBucket`` on the
            bucket with an ``s3:prefix`` condition limited to those prefixes. ListBucket
            is what lets the poll read a missing key as 404 ("not finished") rather than
            403: without it, S3 will not confirm a key's absence and the first poll of a
            healthy in-flight job failed with AccessDenied;
          - the pipeline CMK through S3 (``kms:ViaService``), because S3 mints and opens
            data keys on the caller's behalf.

        Non-home Deployments get no grant here (a gateway invoke is added later).
        """
        consumers = (
            self._api_fn.function,
            self._async_worker_fn.function,
            self._catalog_sync_fn.function,
        )
        for fn in consumers:
            self._grant_runtime_table_read(fn)

        stack = self._stack
        runtime_prefix = ModelRuntime.runtime_name_prefix(
            self._props.environment, self._props.resource_prefix
        )
        invoke_endpoint = iam.PolicyStatement(
            sid="InvokeRuntimeModelEndpoints",
            actions=["sagemaker:InvokeEndpoint", "sagemaker:InvokeEndpointAsync"],
            resources=[
                f"arn:aws:sagemaker:{stack.region}:{stack.account}:endpoint/{runtime_prefix}*"
            ],
        )
        invoke_function = iam.PolicyStatement(
            sid="InvokeRuntimeModelFunctions",
            actions=["lambda:InvokeFunction"],
            resources=[
                f"arn:aws:lambda:{stack.region}:{stack.account}:function:"
                f"{runtime_prefix}*:{ModelRuntime.LIVE_ALIAS}"
            ],
        )
        io_statements: list[iam.PolicyStatement] = []
        if self._pipeline_bucket_name:
            bucket = self._pipeline_bucket_name
            roots = ModelsServiceConstants.RUNTIME_IO_ROOTS
            input_suffix = ModelsServiceConstants.RUNTIME_IO_INPUT_SUFFIX
            result_suffixes = ModelsServiceConstants.RUNTIME_IO_RESULT_SUFFIXES
            input_keys = [f"{root}/*/{input_suffix}/*" for root in roots]
            result_keys = [f"{root}/*/{suffix}/*" for root in roots for suffix in result_suffixes]
            io_statements = [
                iam.PolicyStatement(
                    sid="StageRuntimeModelRequests",
                    actions=["s3:PutObject"],
                    resources=[f"arn:aws:s3:::{bucket}/{key}" for key in input_keys],
                ),
                iam.PolicyStatement(
                    sid="ReadRuntimeModelResults",
                    actions=["s3:GetObject"],
                    resources=[f"arn:aws:s3:::{bucket}/{key}" for key in result_keys],
                ),
                iam.PolicyStatement(
                    sid="ProbeRuntimeModelResults",
                    actions=["s3:ListBucket"],
                    resources=[f"arn:aws:s3:::{bucket}"],
                    conditions={"StringLike": {"s3:prefix": [*input_keys, *result_keys]}},
                ),
            ]
        # A Deployment installed on a list of instance types is served by whichever
        # pool SageMaker found capacity in; the worker asks which, so the job result
        # and its cost name the hardware that ran. Describe only, on the same
        # endpoint namespace, for the worker alone. The Price List read prices that
        # type (the API supports only "*"; catalog sync holds the same grant).
        self._async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeRuntimeModelEndpoints",
                actions=["sagemaker:DescribeEndpoint"],
                resources=[
                    f"arn:aws:sagemaker:{stack.region}:{stack.account}:endpoint/{runtime_prefix}*"
                ],
            )
        )
        self._async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadSageMakerHostingPrices",
                actions=["pricing:GetProducts"],
                resources=["*"],
            )
        )
        for fn in (self._api_fn.function, self._async_worker_fn.function):
            fn.add_to_role_policy(invoke_endpoint)
            fn.add_to_role_policy(invoke_function)
            for statement in io_statements:
                fn.add_to_role_policy(statement)
            if io_statements:
                self._grant_pipeline_cmk(fn)

    def _create_transfer_broker(self) -> None:
        """``models-transfer-broker`` and its exact-name role.

        Its role name is the one every location's foundation (1.5.0) admits on its
        ``modelctl-io`` bucket and key: ``models-io/*/input/*`` writes carrying the 7-day TTL
        tag, and ``models-io/*/output/*`` reads. In home it reads only the
        ``modelctl-transfer/`` staging prefix of the pipeline bucket, the job items and the
        runtime descriptors. Only the async job worker invokes it.
        """
        props = self._props
        if not self._pipeline_bucket_name:
            return
        stack = self._stack
        prefix, env = props.resource_prefix, props.environment
        role = iam.Role(
            stack,
            "TransferBrokerRole",
            role_name=f"{prefix}-{env}-models-transfer-broker",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Runtime-model transfer broker: job inputs into a location",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )
        staging = f"arn:aws:s3:::{self._pipeline_bucket_name}/{ModelsServiceConstants.TRANSFER_STAGING_ROOT}/*"
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadTransferStaging", actions=["s3:GetObject"], resources=[staging]
            )
        )
        io_buckets = f"arn:aws:s3:::{prefix}-{env}-modelctl-io-*"
        role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteLocationInputs",
                actions=["s3:PutObject", "s3:PutObjectTagging"],
                resources=[f"{io_buckets}/models-io/*/input/*"],
                conditions={"StringEquals": {"s3:RequestObjectTag/medialake:ttl": "7d"}},
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadLocationOutputs",
                actions=["s3:GetObject"],
                resources=[f"{io_buckets}/models-io/*/async-output/results/*"],
            )
        )
        # Outputs over the gateway's fetch are copied into home's transfer prefix.
        home_outputs = (
            f"arn:aws:s3:::{self._pipeline_bucket_name}/"
            f"{ModelsServiceConstants.TRANSFER_STAGING_ROOT}/*/*/output/*"
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteHomeOutputs",
                actions=["s3:PutObject", "s3:PutObjectTagging", "s3:GetObject"],
                resources=[home_outputs],
            )
        )
        # The location's IoKey: its key policy names this role; the IAM side is limited to
        # S3 and to the I/O buckets' models-io/ objects by encryption context.
        role.add_to_policy(
            iam.PolicyStatement(
                sid="LocationIoKeys",
                actions=["kms:GenerateDataKey", "kms:Encrypt", "kms:Decrypt"],
                resources=["*"],
                conditions={
                    "StringLike": {
                        "kms:ViaService": "s3.*.amazonaws.com",
                        "kms:EncryptionContext:aws:s3:arn": f"{io_buckets}/models-io/*",
                    }
                },
            )
        )
        self._transfer_broker_fn = self._factory.node_worker_function(
            "TransferBroker",
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._transfer_broker_artifact_key,
            function_name="models-transfer-broker",
            execution_role=role,
            profile=LambdaProfiles.BACKGROUND,
            description="Runtime-model transfer broker: copies one job input into a location",
            environment_variables={
                "PIPELINE_BUCKET": self._pipeline_bucket_name,
                "HOME_ACCOUNT_ID": Stack.of(self).account,
                EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
                **self._runtime_table_env(),
            },
            service_name="models-transfer-broker",
        )
        fn = self._transfer_broker_fn.function
        props.invocations_table.table.grant_read_data(fn)
        self._grant_runtime_table_read(fn)
        self._grant_pipeline_cmk(fn)
        # The worker stages under the transfer prefix (tagged, checksummed) and invokes it.
        worker = self._async_worker_fn.function
        worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="StageTransferInputs",
                actions=["s3:PutObject", "s3:PutObjectTagging"],
                resources=[staging],
            )
        )
        worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadTransferredOutputs", actions=["s3:GetObject"], resources=[home_outputs]
            )
        )
        fn.grant_invoke(worker)
        worker.add_environment("MODELS_TRANSFER_BROKER_FUNCTION", fn.function_name)

    def _grant_pipeline_cmk(self, fn: lambda_.IFunction) -> None:
        """Grant the CMK actions that reading and writing the pipeline bucket require.

        An ``s3:PutObject`` grant is not sufficient on its own for a bucket encrypted
        with a customer-managed key: S3 asks KMS to mint a data key on the CALLER's
        behalf, so a role without ``kms:GenerateDataKey`` is refused by KMS, not by S3.
        The error names ``kms:GenerateDataKey`` on a key id and does not mention the
        bucket or the object, which is a long way from "the transport cannot stage its
        request".

        This was a real failure, not a precaution: the first end-to-end audio invocation
        reached the async worker, resolved the alias, and then failed staging with
        exactly that denial.

        The key is imported by SSM name rather than taken from
        ``pipeline_bucket.encryption_key`` because the bucket itself is imported with
        ``from_bucket_name`` (to avoid a CloudFormation export/import edge that breaks
        ``--exclusively`` deploys), and an imported-by-name bucket carries no key
        reference. ``kms:ViaService`` narrows the grant so it cannot be used to decrypt
        anything except through S3 in this region.

        Idempotent per function. Three paths need this key: runtime-model I/O (API and
        worker, always), the ONNX spill (API), and AudioShake I/O (worker, always). So the
        worker reaches this twice in every deployment. Each
        path grants what it needs instead of relying on another path, and this guard
        stops that from writing the same statement into one role's policy twice.
        """
        if self._pipeline_cmk is None:
            return
        if fn.node.path in self._pipeline_cmk_granted:
            return
        self._pipeline_cmk_granted.add(fn.node.path)
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "kms:Decrypt",
                    "kms:GenerateDataKey",
                    "kms:DescribeKey",
                ],
                resources=[self._pipeline_cmk.key_arn],
                conditions={
                    "StringEquals": {"kms:ViaService": f"s3.{self._stack.region}.amazonaws.com"}
                },
            )
        )

    def _media_read_resources(self) -> list[str]:
        """Where media a model reads can live in this deployment, by bucket and prefix.

        Bedrock (Marengo, Pegasus) and Transcribe read ``s3Location`` media with the
        caller's credentials, and the API presigns managed representations with its own.
        Those inputs are managed derived media (``tenant/``), originals uploaded through
        the managed intake bucket (``shared/``, ``user/``), and pipeline working copies
        and artifacts in the runtime-data bucket (``executions/``, ``tenants/``; the
        prefixes /decide and /vision accept). Every other platform bucket (agents,
        webhooks, reports, code, logs) is out of reach. A ``{prefix}-{env}-*`` wildcard
        used to cover all fourteen.
        """
        props = self._props
        account = self._stack.account
        roots = {
            "derived": ("tenant/",),
            "uploads": ("shared/", "user/"),
            "runtime-data": ("executions/", "tenants/"),
        }
        return [
            PlatformBuckets.object_pattern(
                name, f"{prefix}*", props.resource_prefix, props.environment, account
            )
            for name, prefixes in roots.items()
            for prefix in prefixes
        ]

    def _grant_media_embedding_spill(self) -> None:
        """``s3:PutObject`` on the tenant embeddings prefix only, for the API Lambda.

        The inline media-embedding route WRITES spilled manifests there and never reads
        them back, and it must not be able to write anywhere else in the pipeline bucket.
        It gets NO ``s3:GetObject``: the frames are read by the model function's own role,
        under its own grant, which is what makes the reference check in
        ``media-embedding.ts`` the actual boundary rather than a formality.
        """
        if self._props.pipeline_bucket is None:
            return
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject"],
                resources=[self._props.pipeline_bucket.arn_for_objects("tenants/*/embeddings/*")],
            )
        )
        # The bucket is encrypted with a customer-managed key, so s3:PutObject alone is
        # refused by KMS.
        self._grant_pipeline_cmk(self._api_fn.function)

    # ------------------------------------------------------------------
    # AudioShake I/O wiring (audioshake-inference-provider)
    # ------------------------------------------------------------------

    def _audioshake_env(self) -> dict[str, str]:
        """``AUDIOSHAKE_IO_PREFIX`` for the async worker.

        The value is ``s3://{bucket}/audio-models/audioshake/``, with a trailing slash.
        That is the shape of a SageMaker entry's ``inputPrefix`` and ``outputPrefix``.
        Callers append ``async-input/...`` or
        ``async-output/results/{tenantId}/{jobId}/...``.

        Only the worker gets it. Every AudioShake capability is async-only and refused
        inline, so the API Lambda never reads it, and Lambda's 4 KB
        environment cap (see ``_runtime_table_env``) is a reason not to send it there.
        """
        if not self._pipeline_bucket_name:
            return {}
        return {
            EnvVars.AUDIOSHAKE_IO_PREFIX: (
                f"s3://{self._pipeline_bucket_name}/{ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX}/"
            ),
        }

    def _grant_audioshake_io(self) -> None:
        """Grant the async worker the AudioShake I/O prefix on the pipeline bucket.

        Unlike the ONNX grant, this one is unconditional. AudioShake is a SaaS provider
        that an operator onboards at runtime with a credential, and nothing in the
        deployment config says whether it will be used. It is separate from the
        runtime-model I/O grant because its prefix and actions differ (it presigns
        reads and aborts multipart uploads), and the API Lambda gets none of it.

        The grant is for the worker only, because the API Lambda never calls AudioShake
        (see ``_audioshake_env``). It covers object actions on one prefix.

        ``s3:ListBucket`` is left out on purpose. In the design the worker writes
        keys it chose and records copied outputs on the job handle, so it does not need
        to check whether a key exists. Without ListBucket, S3 answers a GET for a
        missing key under this prefix with 403, not 404, so code here must not rely on
        ``NoSuchKey``.

        The analysis master that the worker presigns is in the DERIVED bucket, and that
        needs no new grant. ``ReadMediaForAsyncEmbedding`` already gives this role
        ``s3:GetObject`` there. The bucket is SSE-S3 (see
        ``constructs/data/derived_bucket.py``), so the role does not need to decrypt
        anything.
        """
        if not self._pipeline_bucket_name:
            return
        worker = self._async_worker_fn.function
        worker.add_to_role_policy(
            iam.PolicyStatement(
                sid="AudioShakeIoObjects",
                actions=[
                    # Writes the cropped region WAVs under async-input/, and streams
                    # each stem and the result manifest under async-output/results/.
                    # Also allows CreateMultipartUpload, UploadPart and
                    # CompleteMultipartUpload (every multipart step except abort),
                    # which is how a multi-GB stem is written.
                    "s3:PutObject",
                    # AudioShake fetches a region WAV through a URL that THIS role
                    # presigns, and a presigned URL works only if the signer has
                    # s3:GetObject. Also allows HEAD and ranged reads of objects the
                    # worker wrote. ReadMediaForAsyncEmbedding does not cover this
                    # prefix, so this grant is the only read here.
                    "s3:GetObject",
                    # When a stem copy fails or runs out of the pickup's time budget,
                    # the worker aborts the upload. Otherwise the uploaded parts stay
                    # billed until the bucket's one-day abort rule removes them.
                    "s3:AbortMultipartUpload",
                ],
                resources=[
                    f"arn:aws:s3:::{self._pipeline_bucket_name}/"
                    f"{ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX}/*"
                ],
            )
        )
        # The pipeline bucket is SSE-KMS with the core CMK. Every write needs
        # kms:GenerateDataKey. A multipart upload needs kms:Decrypt too, because S3
        # reads the encrypted parts to complete it. So does every read, including
        # AudioShake's fetch through a presigned URL, which S3 decrypts with the
        # signer's permissions.
        self._grant_pipeline_cmk(worker)

    def _create_node_lambdas(self) -> None:
        """Create 3 Node.js Lambda functions.

        - Models API Lambda: REST API handler (1024 MB, 35s, resource path 'models')
        - Catalog Updater Lambda: Nightly sync worker (1024 MB, 15 min)
        - Async Job Worker Lambda: SQS consumer (1024 MB, 5 min)
        """
        props = self._props
        # The end-user id salt (backend/src/models/domain/end-user.ts). Generated once
        # per deployment and never rotated: rotating it changes every user's id, which
        # splits each person's abuse history at the provider. Retained on stack
        # deletion for the same reason. Lambdas get the ARN only and read the value at
        # runtime (test_no_secrets_in_lambda_env).
        self._end_user_salt = secretsmanager.Secret(
            self,
            "EndUserIdSalt",
            description=(
                "Salt for the pseudonymous end-user ids sent to model providers (do not rotate)"
            ),
            generate_secret_string=secretsmanager.SecretStringGenerator(
                secret_string_template="{}",
                generate_string_key="salt",
                exclude_punctuation=True,
                password_length=64,
            ),
            removal_policy=RemovalPolicy.RETAIN,
        )
        common_env = {
            "END_USER_ID_SALT_ARN": self._end_user_salt.secret_arn,
            # Where a save copies generated media. Empty disables the save route,
            # which then answers 503 rather than copying into the working bucket and
            # producing an asset that expires.
            "UPLOADS_BUCKET": props.uploads_bucket_name,
            # Oversized execution payloads go under ``prompts/`` here. Empty keeps the
            # snapshot inline and logs when it would not fit.
            EnvVars.RUNTIME_DATA_BUCKET: self._pipeline_bucket_name,
            EnvVars.MODELS_CATALOG_TABLE_NAME: props.catalog_table.table_name,
            EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
            "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
            "OPENSEARCH_REGION": self._stack.region,
            "OPENSEARCH_INDEX": OsConst.INDEX_MODELS,
            "OPENSEARCH_ROLE_ARN": self._models_os_role.role_arn,
            "ASYNC_JOB_QUEUE_URL": self._async_jobs_queue.queue_url,
            # Where an oversized job payload goes instead of into the DynamoDB item.
            # The API needs this because it is `createJob` that stores the REQUEST,
            # and a long-context transcript exceeds the 400 KB item limit on its own
            # (measured: a 508 KB request from the news-persona partition step).
            # Without it `storePayload` falls back to inline — deliberately loud —
            # and the write then fails with "Item size has exceeded the maximum
            # allowed size", retried identically three times because the failure is
            # deterministic in the input. The async worker already had this; only the
            # result path was ever exercised.
            **self._async_output_env(),
            # Bedrock requires `s3Location.bucketOwner` on every media reference, and
            # the API runs SYNCHRONOUS Bedrock Pegasus calls (general analysis of a
            # short clip, the model test) as well as the worker's queued ones. All
            # analysable media lives in this deployment's own buckets.
            "MEDIA_BUCKET_OWNER_ACCOUNT_ID": self._stack.account,
            **self._media_env(),
            # Runtime model descriptors: replaces SAGEMAKER_ENDPOINT_MAP.
            **self._runtime_table_env(),
            # Integrations AND Prompts are both reached over the ONE shared API
            # Gateway; callers pick the destination with ServicePaths. The
            # models-api resolves a prompt_service-referenced ``{promptId}`` via
            # POST /prompts/{promptId}/compile over this same base.
            EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
        }

        # ── Models API Lambda (Node.js 24, 1024 MB, 35s, VPC for OpenSearch) ──
        self._api_fn = self._factory.node_api_function(
            "ModelsApi",
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._api_artifact_key,
            resource_path="models",
            rest_api=props.rest_api,
            authorizer_id=props.authorizer_id,
            description="Models Service API — unified AI model invocation and catalog CRUD",
            environment_variables=common_env,
            service_name="models-api",
            vpc=True,
        )

        # ── Catalog Updater Lambda (Node.js 24, 1024 MB, 15 min) ──────
        self._catalog_sync_fn = self._factory.node_worker_function(
            "CatalogSync",
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._catalog_sync_artifact_key,
            function_name="models-catalog-sync",
            profile=LambdaProfiles.HEAVY,
            description="Models catalog updater — nightly provider model sync",
            # One sync at a time. Every invocation reads the stored catalog, then
            # re-puts, prices and removes against that snapshot, so two overlapping
            # runs (nightly + manual, or two manual clicks) interleave writes and
            # append duplicate price history. Every caller invokes asynchronously
            # (EventBridge targets, the seed custom resource, `POST
            # /providers/{id}/sync` with InvocationType=Event), so a throttled
            # invocation is retried by Lambda's async queue rather than dropped.
            reserved_concurrent_executions=1,
            environment_variables={
                EnvVars.MODELS_CATALOG_TABLE_NAME: props.catalog_table.table_name,
                "SYSTEM_TENANT_ID": "default",
                # The built-in aliases seeded after a tenant's first Bedrock sync.
                "BUILT_IN_ALIASES_JSON": json.dumps(
                    ModelsServiceConstants.BUILT_IN_ALIASES, separators=(",", ":")
                ),
                # Every internal model it seeds comes from the models-runtime table
                # (sync-internal-audio.ts, sync-internal-onnx.ts, compute pricing).
                **self._runtime_table_env(),
                EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
            },
            service_name="models-catalog-sync",
        )

        # ── Async Job Worker Lambda (Node.js 24, 1024 MB, 15 min) ─────
        self._async_worker_fn = self._factory.node_worker_function(
            "AsyncJobWorker",
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._async_worker_artifact_key,
            function_name="models-async-job-worker",
            # LONG_IO, not BACKGROUND: the worker now also runs queued /invoke
            # jobs, which exist precisely because the model is synchronous but
            # slower than API Gateway's 29-second ceiling. Those calls have to be
            # held open, so the 5-minute BACKGROUND budget would kill them.
            # LONG_IO keeps BACKGROUND's 1024 MB because the time is spent idle on
            # one HTTPS request, not computing.
            profile=LambdaProfiles.LONG_IO,
            description=(
                "Models async job worker — queued invocations, image generation, "
                "batch inference, and asynchronous embedding (Bedrock "
                "StartAsyncInvoke poll loop)"
            ),
            environment_variables={
                EnvVars.MODELS_CATALOG_TABLE_NAME: props.catalog_table.table_name,
                EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
                # A queued /invoke job resolves a prompt_service reference and
                # reaches the Models Service over the shared gateway exactly as
                # models-api does — so it needs the same base URL. Without it the
                # worker fails every queued chat job with "PLATFORM_API_BASE_URL
                # environment variable is not set", which surfaces to a
                # wait-for-async-job node as ExternalJobFailed. models-api and
                # catalog-sync already carry it; the async worker was the one
                # queued-invocation consumer missing it.
                EnvVars.PLATFORM_API_BASE_URL: self._api_gateway_endpoint,
                # Where Bedrock writes async invocation output, and where the
                # worker reads embeddings back from. Part of the invocation
                # protocol for Marengo, which has no synchronous entry point.
                **self._async_output_env(),
                # Oversized prompt payloads go under ``prompts/`` of this bucket; the worker
                # records executions too, and without it would keep only the hash.
                EnvVars.RUNTIME_DATA_BUCKET: self._pipeline_bucket_name,
                # Queued provider requests carry the same pseudonymous end-user id.
                "END_USER_ID_SALT_ARN": self._end_user_salt.secret_arn,
                # Marengo 3.0 REQUIRES s3Location.bucketOwner (confused-deputy
                # guard) on every media reference. All embeddable media lives in
                # this deployment's own buckets, so the stack account is the owner.
                "MEDIA_BUCKET_OWNER_ACCOUNT_ID": self._stack.account,
                # The worker re-enqueues its own message with a delay when a
                # provider invocation outlives one Lambda, so it needs the queue
                # URL as well as the event-source mapping.
                "ASYNC_JOB_QUEUE_URL": self._async_jobs_queue.queue_url,
                # The audio processors resolve a runtime model's Deployment and target
                # from the models-runtime table, then invoke it and poll its async
                # output (replaces SAGEMAKER_ENDPOINT_MAP).
                **self._runtime_table_env(),
                # PIPELINE_BUCKET and DERIVED_BUCKET: a Lambda runtime model is reached
                # through the internal-lambda transport on the ASYNC path too, and Whisper
                # (RTF ~0.25 on arm64) can only be served there, not under API Gateway's
                # 29 s ceiling. Its function comes from the runtime table.
                **self._media_env(),
                # AUDIOSHAKE_IO_PREFIX: where the AudioShake processors stage region
                # inputs and stream stems and manifests. It is set in every deployment,
                # not only where an internal audio model is (see _grant_audioshake_io).
                **self._audioshake_env(),
            },
            service_name="models-async-job-worker",
        )

        # Wire SQS event source to async job worker
        self._async_worker_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self._async_jobs_queue,
                batch_size=1,
                report_batch_item_failures=True,
                # Bounded so a burst cannot take the whole account pool, but high
                # enough that a diarization fan-out (dozens of assets x many
                # transcribe windows) does not queue a window past its poll budget
                # and fail it. At 20 the queue drained ~20 model jobs at a time
                # and every window behind them timed out at 840s; the model
                # Lambdas themselves never throttled. 500 leaves the account's
                # unreserved pool with headroom (SQS ESM max is 1000).
                max_concurrency=500,
            )
        )
        # The worker polls a long provider job by sending ITSELF a delayed message on its
        # own queue (`requeueJob`: Lambda -> SQS -> same Lambda), one hop a minute for an
        # audio job. Lambda's recursive-loop detection treats that chain as runaway and,
        # after ~16 hops, stops invoking: the message is received, never delivered, and
        # dead-lettered (`RecursiveInvocationsDropped`). Measured on a test deployment: five
        # MOSS jobs queued behind one GPU; the four still waiting at hop 16 stopped polling
        # at 19:17:46 although SageMaker wrote every result by 19:28, and the sweeper then
        # closed them JOB_TIMEOUT. Any audio, Transcribe or embedding job whose wait
        # exceeds ~16 polls was exposed. Each chain is bounded by its own
        # `*_MAX_POLL_ATTEMPTS` and the job deadline, so allowing it is safe. Same fix and
        # reason as the search KB provisioner.
        self._async_worker_fn.function.node.default_child.add_property_override(
            "RecursiveLoop", "Allow"
        )

        # ── Cost Aggregator Lambda (Node.js 24, 1024 MB, 5 min) ───────
        # Consumes ModelInvoked events and rolls them into durable monthly/daily
        # cost aggregates (one item per period/model, incremented in place).
        self._cost_aggregator_fn = self._factory.node_worker_function(
            "CostAggregator",
            execution_role=self._factory.role_class("async-job-maintenance"),
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._cost_aggregator_artifact_key,
            function_name="models-cost-aggregator",
            profile=LambdaProfiles.BACKGROUND,
            description="Models cost aggregator — rolls ModelInvoked events into durable monthly/daily cost aggregates",
            environment_variables={
                EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
            },
            service_name="models-cost-aggregator",
        )

        # ── Async Job DLQ Consumer (Node.js 24, 1024 MB, 5 min) ───────
        #
        # A job only becomes terminal because the worker made it so. When the
        # worker cannot — out of memory, killed at its 15-minute timeout, an
        # unhandled fault — nothing is written, the message is redelivered until
        # maxReceiveCount is exhausted, and it lands on the DLQ. Without a consumer
        # that was the end of it: the job stayed `processing` for its 90-day TTL and
        # any pipeline waiting on it waited out its own task timeout to learn
        # nothing. This writes the failure down and publishes the terminal events so
        # a paused execution is resumed with a real reason.
        self._async_job_dlq_fn = self._factory.node_worker_function(
            "AsyncJobDlqConsumer",
            execution_role=self._factory.role_class("async-job-maintenance"),
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._async_job_dlq_artifact_key,
            function_name="models-async-job-dlq",
            # BACKGROUND, not LONG_IO: this runs after something already went
            # wrong and only touches DynamoDB and the event bus. It must not be
            # able to fail the same way the worker just did.
            profile=LambdaProfiles.BACKGROUND,
            description=(
                "Models async job DLQ consumer — records a terminal failure for jobs "
                "whose worker never completed them"
            ),
            environment_variables={
                EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
            },
            service_name="models-async-job-dlq",
        )

        self._async_job_dlq_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self._async_jobs_dlq,
                batch_size=10,
                # The handler returns `batchItemFailures`; without this flag Lambda
                # ignores them and a single failed record retries the whole batch.
                report_batch_item_failures=True,
            )
        )

        # ── Async Job Sweeper (Node.js 24, 1024 MB, 5 min) ────────────
        #
        # The backstop that makes "every job closes" true. Three things can write a
        # terminal state and none covers every case: the worker (not when it is
        # killed), the DLQ consumer (the embedding re-drive sends a FRESH message each
        # pickup, so its receive count never accumulates and it never reaches the DLQ
        # by that route), and the read routes (which only INFER failure from the
        # deadline — telling whoever asks and nobody else, so a paused execution is
        # never resumed). This finds non-terminal jobs past their deadline, writes the
        # terminal state, and publishes the terminal events.
        self._async_job_sweeper_fn = self._factory.node_worker_function(
            "AsyncJobSweeper",
            execution_role=self._factory.role_class("async-job-maintenance"),
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._async_job_sweeper_artifact_key,
            function_name="models-async-job-sweeper",
            profile=LambdaProfiles.BACKGROUND,
            description=(
                "Models async job sweeper — closes jobs whose worker went quiet and "
                "publishes their terminal events"
            ),
            environment_variables={
                EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
            },
            service_name="models-async-job-sweeper",
        )

        # Every 5 minutes. Frequent enough that a lost job is closed well inside a
        # pipeline's task timeout (which is what the events exist to pre-empt), and
        # cheap because the scan is over an index containing only job rows and the
        # normal result is an empty list.
        sweeper_rule = events.Rule(
            self,
            "AsyncJobSweeperSchedule",
            rule_name=f"{props.resource_prefix}-{props.environment}-models-async-job-sweeper",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            description="Closes models async jobs that exceeded their deadline",
        )
        sweeper_rule.add_target(events_targets.LambdaFunction(self._async_job_sweeper_fn.function))

        # ── Async Job Wake (Node.js 24, BACKGROUND) ──────────────────────
        #
        # A fal media job runs on fal's queue with a single-use, fal-signed callback
        # URL from the webhooks service. When fal calls back, the webhooks ingress
        # verifies it and publishes WebhookReceived (kind=callback,
        # event_source=media-lake.models); this re-queues the job at once instead of
        # at its next backstop poll. It never reads the callback body: the worker
        # re-polls fal with the tenant's key, so a stray event costs one early poll.
        self._async_job_wake_mq = ManagedQueue(
            self,
            "AsyncJobWake",
            ManagedQueueProps(
                name="models-async-job-wake",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                visibility_timeout=Duration.minutes(6),
                retention_period=Duration.days(1),
            ),
        )
        self._async_job_wake_fn = self._factory.node_worker_function(
            "AsyncJobWake",
            artifact_bucket=self._artifact_bucket,
            artifact_key=self._async_job_wake_artifact_key,
            function_name="models-async-job-wake",
            profile=LambdaProfiles.BACKGROUND,
            description=(
                "Models async job wake — re-queues a provider job as soon as its "
                "verified provider callback arrives"
            ),
            environment_variables={
                EnvVars.MODELS_INVOCATIONS_TABLE_NAME: props.invocations_table.table_name,
                "ASYNC_JOB_QUEUE_URL": self._async_jobs_queue.queue_url,
            },
            service_name="models-async-job-wake",
        )
        self._async_job_wake_fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self._async_job_wake_mq.queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        wake_rule = app_bus_rule(
            self,
            "AsyncJobWakeRule",
            rule_name=f"{props.resource_prefix}-{props.environment}-models-async-job-wake",
            event_bus=events.EventBus.from_event_bus_name(
                self, "ModelsWakeEventBus", props.event_bus_name
            ),
            event_pattern=events.EventPattern(
                source=["media-lake.webhooks"],
                detail_type=["WebhookReceived"],
                detail={"kind": ["callback"], "event_source": ["media-lake.models"]},
            ),
            description="Wakes a Models async job when its verified provider callback arrives",
        )
        wake_rule.add_target(AppBusTarget.queue(self._async_job_wake_mq.queue))
        # Read the job record, re-send its stored message, and raise the job's poll
        # generation so the superseded delayed backstop is dropped at pickup. Only
        # UpdateItem is added: the bump is a single conditional SET on the job row.
        props.invocations_table.table.grant_read_data(self._async_job_wake_fn.function)
        props.invocations_table.table.grant(self._async_job_wake_fn.function, "dynamodb:UpdateItem")
        self._async_jobs_queue.grant_send_messages(self._async_job_wake_fn.function)

        # The API's manual-sync route (`POST /providers/{id}/sync`) dispatches an
        # async invocation of the catalog-sync worker. The worker is created
        # AFTER the API function, so the wiring is late-bound here rather than
        # in common_env. (Invoke permission is granted in _grant_iam_permissions.)
        self._api_fn.lambda_construct.function.add_environment(
            "CATALOG_SYNC_FUNCTION_NAME", self._catalog_sync_fn.function.function_name
        )

    # ------------------------------------------------------------------
    # Python search indexer Lambda
    # ------------------------------------------------------------------

    def _create_search_indexer(self) -> None:
        """Create Python search indexer Lambda with DynamoDB Streams trigger.

        - Python 3.13, 1024 MB, 5 min timeout, ARM64
        - DynamoDB Streams trigger: batch size 25, bisect on error, partial batch response
        - Uses OpenSearch client layer + shared-utilities layer
        - Runs with FGAC role for models category
        """
        props = self._props

        self._search_indexer_fn = self._factory.worker_function(
            "ModelsSearchIndexer",
            entry="backend/src/models/workers/models_search_indexer",
            execution_role=self._models_os_role,
            layers_extra=[self._opensearch_layer],
            vpc=True,
            environment_variables={
                "OPENSEARCH_ENDPOINT": self._opensearch_endpoint,
                "OPENSEARCH_REGION": self._stack.region,
                "OPENSEARCH_INDEX": OsConst.INDEX_MODELS,
            },
            description="Models search indexer — DynamoDB Streams to OpenSearch models-0001",
            profile=LambdaProfiles.BACKGROUND,
        )

        # Wire DynamoDB Streams event source
        # A stream mapping with retries and no `on_failure` DROPS the batch once they
        # are exhausted: nothing holds it, nothing alarms, and the records age out of
        # the 24h stream unrecoverably. Enforced by tests/test_stream_dlq_invariant.py.
        indexer_dlq = ManagedDeadLetterQueue(
            self,
            "SearchIndexer",
            ManagedDeadLetterQueueProps(
                name="models-search-indexer",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="models",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        ).dlq
        self._search_indexer_fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                props.catalog_table.table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=25,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(indexer_dlq),
            )
        )

    # ------------------------------------------------------------------
    # EventBridge scheduled rule
    # ------------------------------------------------------------------

    def _create_eventbridge_schedule(self) -> None:
        """Create EventBridge rules for catalog sync.

        1. Nightly scheduled rule at 03:00 UTC for full catalog sync
        2. ProviderCreated event rule for immediate model discovery on provider onboarding
        """
        props = self._props
        prefix = f"{props.resource_prefix}-{props.environment}"

        # Nightly scheduled sync
        self._catalog_sync_rule = events.Rule(
            self,
            "CatalogSyncSchedule",
            rule_name=f"{prefix}-models-catalog-sync",
            schedule=events.Schedule.cron(hour="3", minute="0"),
            description="Triggers nightly model catalog sync at 03:00 UTC",
        )
        self._catalog_sync_rule.add_target(
            events_targets.LambdaFunction(self._catalog_sync_fn.function, retry_attempts=2)
        )

        # ProviderCreated event rule — triggers immediate model discovery
        event_bus = events.EventBus.from_event_bus_name(
            self, "ModelsEventBus", props.event_bus_name
        )
        self._provider_created_rule = app_bus_rule(
            self,
            "ProviderCreatedSyncRule",
            rule_name=f"{prefix}-models-provider-created-sync",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["ProviderCreated"],
            ),
            description="Triggers immediate catalog sync when a new provider is onboarded",
        )
        self._provider_created_rule.add_target(
            AppBusTarget.function(self._catalog_sync_fn.function, retry_attempts=2)
        )

        # Runtime model status changes: every internal model is a runtime model
        # installed after deploy, so its catalog rows follow its Deployment going ready,
        # failed or removed instead of waiting for the nightly sync.
        self._runtime_model_sync_rule = app_bus_rule(
            self,
            "RuntimeModelStatusSyncRule",
            rule_name=f"{prefix}-models-runtime-status-sync",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["ModelDeploymentStatusChanged"],
                detail={"to_status": ["ready", "failed", "removed", "draining"]},
            ),
            description="Syncs the internal provider when a runtime model Deployment changes",
        )
        self._runtime_model_sync_rule.add_target(
            AppBusTarget.function(self._catalog_sync_fn.function, retry_attempts=2)
        )

        # Reference libraries. A Prepare is accepted by the API
        # and run here, where every provider's credentials path already exists; the
        # Collections events keep the prepared resources honest: an item change marks
        # them stale, a PURGE deletes them. BUFFERED, not bare targets: a lost prepare
        # leaves a row `preparing` forever, and a lost purge orphans a billed provider
        # resource until teardown. The catalog-sync handler unwraps SQS batches.
        BufferedSubscription(
            self,
            "LibraryPrepareSubscription",
            BufferedSubscriptionProps(
                name="models-library-prepare",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                event_bus=event_bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.models"],
                    detail_type=["LibraryPrepareRequested"],
                ),
                function=self._catalog_sync_fn.function,
                observability=self._observability,
                batch_size=1,
                # No event-source MaximumConcurrency: its floor is 2, and the function's
                # reserved concurrency of 1 is the bound. A throttled poll returns the
                # message to the queue and it is retried after the visibility timeout.
            ),
        )
        BufferedSubscription(
            self,
            "LibraryCollectionsSubscription",
            BufferedSubscriptionProps(
                name="models-library-collections",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain="models",
                event_bus=event_bus,
                event_pattern=events.EventPattern(
                    source=["media-lake.collections"],
                    detail_type=[
                        "CollectionItemAdded",
                        "CollectionItemRemoved",
                        "CollectionPurged",
                    ],
                ),
                function=self._catalog_sync_fn.function,
                observability=self._observability,
                # Same bound as above: the function's reserved concurrency of 1.
            ),
        )

        # ModelInvoked event rule — feeds the durable cost aggregator
        self._model_invoked_rule = app_bus_rule(
            self,
            "ModelInvokedCostRule",
            rule_name=f"{prefix}-models-invoked-cost",
            event_bus=event_bus,
            event_pattern=events.EventPattern(
                source=["media-lake.models"],
                detail_type=["ModelInvoked"],
            ),
            description="Routes ModelInvoked events to the durable cost aggregator",
        )
        self._model_invoked_rule.add_target(
            AppBusTarget.function(self._cost_aggregator_fn.function, retry_attempts=2)
        )

    # ------------------------------------------------------------------
    # IAM permissions
    # ------------------------------------------------------------------

    def _grant_iam_permissions(self) -> None:
        """Grant IAM permissions following least-privilege principle.

        Grants:
        - DynamoDB: read/write to catalog and invocations tables
        - Bedrock: InvokeModel, ListFoundationModels
        - EventBridge: PutEvents
        - SQS: send/receive for async jobs queue
        - OpenSearch: via FGAC role (search indexer)
        - execute-api:Invoke for Prompt Service and Integration Service
        """
        props = self._props
        stack = self._stack

        # ── DynamoDB grants ────────────────────────────────────────────
        # API Lambda: read/write both tables
        props.catalog_table.table.grant_read_write_data(self._api_fn.lambda_construct.function)
        props.invocations_table.table.grant_read_write_data(self._api_fn.lambda_construct.function)
        # Saving a generated artifact is a server-side copy: read the working
        # object, write it into intake with provenance tags. Offloading an oversized job
        # payload is a WRITE under the same prefix (`models/{tenantId}/jobs/{jobId}/...`
        # as `storePayload` lays it out), which is also the prefix the runtime-data bucket
        # policy deliberately leaves out of its tenant-tag carve-outs.
        self._grant_async_output(self._api_fn.lambda_construct.function, write=True)
        if self._pipeline_bucket_name:
            # Execution payload offload: write-only, under ``prompts/`` of the runtime-data
            # bucket (its lifecycle rule on that prefix expires them with the execution
            # records). The bucket is encrypted with the pipeline CMK, so the write also
            # needs a data key through S3.
            for fn in (self._api_fn.lambda_construct.function, self._async_worker_fn.function):
                fn.add_to_role_policy(
                    iam.PolicyStatement(
                        sid="ModelsPromptPayloadOffload",
                        actions=["s3:PutObject"],
                        resources=[
                            f"arn:aws:s3:::{self._pipeline_bucket_name}/"
                            f"{PromptsService.PAYLOAD_PREFIX}*"
                        ],
                    )
                )
                self._grant_pipeline_cmk(fn)
        if props.uploads_bucket_name:
            self._api_fn.lambda_construct.function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["s3:PutObject", "s3:PutObjectTagging"],
                    resources=[f"arn:aws:s3:::{props.uploads_bucket_name}/*"],
                )
            )
            # The intake bucket is SSE-KMS, so writing an object needs
            # a data key as well as PutObject. Without this the copy fails with
            # kms:GenerateDataKey denied, which reads as an S3 permissions problem
            # and is not one.
            if props.uploads_bucket_kms_key_arn:
                self._api_fn.lambda_construct.function.add_to_role_policy(
                    iam.PolicyStatement(
                        # Sid so this grant is distinguishable from the pipeline-bucket
                        # one below. Both mint data keys and, in the shipped
                        # configuration, both name the SAME core CMK — so without a
                        # discriminator a policy assertion about one silently also
                        # covers the other, which is exactly how
                        # `test_no_cmk_grant_without_a_consumer` came to assert a
                        # property of a grant it was not written about.
                        sid="ModelsIntakeObjectEncrypt",
                        actions=["kms:GenerateDataKey", "kms:Encrypt", "kms:DescribeKey"],
                        resources=[props.uploads_bucket_kms_key_arn],
                        # Scoped exactly as `_grant_pipeline_cmk` scopes its own grant,
                        # and for a stronger reason. This key ARN DEFAULTS to the core
                        # CMK resolved from SSM (see ModelsServiceStack), which protects
                        # far more than the intake bucket, and both this and the bucket
                        # name default to deploy-time SSM references — so the grant is
                        # unconditional in every deployment rather than contingent on
                        # anything. Unscoped, it let this role mint data keys and
                        # describe the core key through ANY service. ViaService confines
                        # it to the S3 write it exists for.
                        conditions={
                            "StringEquals": {"kms:ViaService": f"s3.{stack.region}.amazonaws.com"}
                        },
                    )
                )

        # Catalog sync: read/write catalog table only
        props.catalog_table.table.grant_read_write_data(self._catalog_sync_fn.function)

        # Async job worker: read catalog, read/write invocations
        props.catalog_table.table.grant_read_data(self._async_worker_fn.function)
        props.invocations_table.table.grant_read_write_data(self._async_worker_fn.function)

        # Cost aggregator: read/write invocations (cost aggregates + dedup markers)
        props.invocations_table.table.grant_read_write_data(self._cost_aggregator_fn.function)
        # Reads the job to check it did not finish, then writes the terminal failure.
        props.invocations_table.table.grant_read_write_data(self._async_job_dlq_fn.function)
        # Queries the sparse SweepIndex for due jobs, then writes their terminal state.
        props.invocations_table.table.grant_read_write_data(self._async_job_sweeper_fn.function)

        # Search indexer: DynamoDB Streams access is granted by the event source mapping

        # ── Bedrock grants ─────────────────────────────────────────────
        bedrock_policy = iam.PolicyStatement(
            actions=[
                "bedrock:InvokeModel",
                "bedrock:InvokeModelWithResponseStream",
                "bedrock:ListFoundationModels",
                "bedrock:GetFoundationModel",
            ],
            resources=["*"],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(bedrock_policy)
        self._catalog_sync_fn.function.add_to_role_policy(bedrock_policy)
        self._async_worker_fn.function.add_to_role_policy(bedrock_policy)

        # ── Inference-profile discovery (catalog sync only) ───────────
        # The sync records which system-defined cross-Region profiles each model
        # offers in this Region, because the prefix is not derivable from the
        # Region (TwelveLabs Pegasus 1.5 has `us.` from the US Regions and only
        # `global.` from eu-west-1). Read-only listing; the invoking roles do not
        # need it — they invoke the profile id the sync recorded.
        self._catalog_sync_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="BedrockInferenceProfileDiscovery",
                actions=[
                    "bedrock:ListInferenceProfiles",
                    "bedrock:GetInferenceProfile",
                ],
                resources=["*"],
            )
        )

        # ── AWS Marketplace grants (Bedrock 3P model auto-subscription) ──
        # First invocation of a Bedrock serverless model with an AWS Marketplace
        # product ID auto-subscribes the ACCOUNT — but only when the invoking
        # role can subscribe and view subscriptions (per the Bedrock "model
        # access" docs). Unsubscribe is not granted: nothing here cancels a
        # subscription. Without them the model-test endpoint's first call to an
        # un-enabled 3P model fails AccessDeniedException forever. The
        # marketplace subscription actions only support resource "*"; they can
        # optionally be narrowed per model with the aws-marketplace:ProductId
        # condition key, but product ids are not known at synth time.
        #
        # Accepted finding, kept on purpose (Prowler
        # iam_inline_policy_no_wildcard_marketplace_subscribe, AWS-010; owner decision
        # 2026-11-22): Bedrock's first use of a third-party model needs these two actions on
        # the invoking role. They take no resource ARN, and the aws-marketplace:ProductId
        # values a condition would need are not known at synth time, so the grant stays on
        # "*" and only on the two functions that invoke models (models API and async job
        # worker). The ceiling test
        # test_marketplace_subscribe_is_held_only_by_the_model_invokers fails if another
        # role gains it.
        marketplace_policy = iam.PolicyStatement(
            actions=[
                "aws-marketplace:Subscribe",
                "aws-marketplace:ViewSubscriptions",
            ],
            resources=["*"],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(marketplace_policy)
        self._async_worker_fn.function.add_to_role_policy(marketplace_policy)

        # ── Manual catalog sync (API → worker) ────────────────────────
        # The API dispatches `POST /providers/{id}/sync` as an async invocation
        # of the catalog-sync worker (the sync outlives the API's 35s budget).
        self._catalog_sync_fn.function.grant_invoke(self._api_fn.lambda_construct.function)

        # ── Bedrock asynchronous invocation (async embedding) ──────────
        # Separate statement because these are the only actions the async worker
        # needs beyond the shared set, and because they are the load-bearing
        # permissions for media embedding: TwelveLabs Marengo has no synchronous
        # entry point, so without StartAsyncInvoke no video, audio or image can be
        # embedded at all. GetAsyncInvoke is how completion is discovered —
        # Bedrock emits no EventBridge event for these invocations, so the worker
        # polls. ListAsyncInvokes supports operational inspection.
        self._async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="BedrockAsyncInvoke",
                actions=[
                    "bedrock:StartAsyncInvoke",
                    "bedrock:GetAsyncInvoke",
                    "bedrock:ListAsyncInvokes",
                ],
                resources=["*"],
            )
        )

        # ── Async invocation output (runtime-data bucket, models/) ──────
        # Bedrock writes as the *caller's* identity, so the worker's role needs
        # write access even though it only reads the result back. Granting read
        # alone produces an AccessDenied raised inside Bedrock, attributed to the
        # invocation rather than to this role.
        self._grant_async_output(self._async_worker_fn.function, write=True)

        # ── Media read for asynchronous embedding inputs ───────────────
        # Marengo receives media by `mediaSource.s3Location` and Bedrock performs
        # that read with the INVOKING role's credentials — the async worker's.
        # Without this, StartAsyncInvoke is accepted and the invocation then fails
        # inside Bedrock with an S3 AccessDenied attributed to the job, not to the
        # missing grant. Scoped to this deployment's own buckets (assets, derived,
        # media output), which is where every resolvable representation lives.
        # Pegasus on Amazon Bedrock reads its video the same way (s3Location with
        # the invoking role's credentials) — only the TwelveLabs SaaS path takes a
        # presigned HTTPS URL instead.
        # The API function needs the same media read for SYNC invocations: an
        # asset-referenced media part resolves to a managed representation whose
        # CloudFront delivery is cookie-gated, so infra/asset-resolver.ts presigns
        # the underlying object with this role's own credentials — a presigned URL
        # is only as good as the signer's s3:GetObject.
        self._api_fn.lambda_construct.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadMediaForAssetRefResolution",
                actions=["s3:GetObject"],
                resources=self._media_read_resources(),
                conditions={
                    "StringEquals": {"aws:ResourceAccount": self._stack.account},
                },
            )
        )

        self._async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadMediaForAsyncEmbedding",
                actions=["s3:GetObject"],
                resources=self._media_read_resources(),
                # S3 bucket ARNs carry NO account id, so the wildcard above would
                # otherwise match a same-named bucket in any account — and bucket
                # names are globally unique with a predictable prefix here. The
                # condition pins the grant to this deployment's own account, which
                # is the only place a resolvable representation can live.
                conditions={
                    "StringEquals": {"aws:ResourceAccount": self._stack.account},
                },
            )
        )

        # ── Amazon Transcribe grants (batch speech-to-text) ────────────
        # The ASYNC WORKER needs these, not the API function.
        #
        # Batch transcription used to be submitted and read by the API function,
        # over `POST /transcribe` and `GET /transcribe/{jobId}`. Those routes were
        # retired: all transcription now enters through `POST /invoke`, and for
        # `aws-transcribe` — which is submit-then-poll and cannot answer inside API
        # Gateway's 29-second ceiling — `?async=true` hands it to the batch
        # processor in the async worker
        # (backend/src/models/workers/async-job-worker/processors/transcribe.ts).
        # The worker submits the job, persists the job name as a provider handle,
        # and re-drives its own message until Transcribe finishes.
        #
        # Granting the API function instead is not merely untidy, it does not work:
        # the submit runs in the worker's execution role, so the job was rejected
        # with `not authorized to perform: transcribe:StartTranscriptionJob`. Unit
        # tests cannot catch that — they mock the Transcribe client — so it appears
        # only on a real deploy.
        #
        # No `OutputBucketName` is set on the job, so Transcribe writes to a
        # service-managed bucket and hands back a presigned `TranscriptFileUri`
        # the Lambda fetches over HTTPS. That is why there is no S3 *write* grant
        # here, and no output bucket to own or expire.
        self._async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="TranscribeBatchJobs",
                actions=[
                    "transcribe:StartTranscriptionJob",
                    "transcribe:GetTranscriptionJob",
                ],
                # Transcribe job ARNs are minted at submit time from a name this
                # service generates, so there is no pre-existing resource to scope
                # to. Tenant isolation is enforced in the job NAME instead — it
                # encodes the tenant and reads verify it (see
                # backend/src/models/infra/transcribe-jobs.ts).
                resources=["*"],
            )
        )

        # Transcribe reads the media with the CALLER's credentials too (no
        # DataAccessRoleArn is passed), so without a read grant the job is accepted and
        # then fails inside the service. ReadMediaForAsyncEmbedding above is that grant:
        # the same action on the same buckets and prefixes, so it is not repeated here.

        # ── AWS Price List grants (catalog sync fetches every AWS rate) ──
        # Covers BOTH the Bedrock model rates (service codes AmazonBedrock and
        # AmazonBedrockFoundationModels) and the AgentCore infrastructure rates
        # (AmazonBedrockAgentCore) that used to ship as a seed file, and the compute rates
        # the in-account models and Amazon Transcribe are priced at (AmazonSageMaker,
        # AWSLambda, transcribe — `infra/compute-pricing.ts`). All run in this
        # same function and use this same action, so nothing new is needed here — noted
        # because a reader checking whether the AgentCore fetch is permitted should not
        # have to infer it from a comment that names only Bedrock.
        # The Price List API only supports resource "*".
        pricing_policy = iam.PolicyStatement(
            actions=["pricing:GetProducts", "pricing:DescribeServices"],
            resources=["*"],
        )
        self._catalog_sync_fn.function.add_to_role_policy(pricing_policy)

        # ── Secrets Manager grants (for resolving integration credentials) ──
        # Scoped to the INTEGRATION credential path only —
        # ``{prefix}-{env}/{tenantId}/integration/{integrationId}``. The previous
        # ``{prefix}-{env}/*`` grant covered every secret in the deployment
        # (signing keys, the API-key HMAC secret, anything a future stack adds),
        # which is far more than resolving a provider credential requires.
        secrets_policy = iam.PolicyStatement(
            actions=["secretsmanager:GetSecretValue"],
            resources=[
                f"arn:aws:secretsmanager:{stack.region}:{stack.account}:secret:"
                f"{props.resource_prefix}-{props.environment}/*/integration/*",
            ],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(secrets_policy)
        self._catalog_sync_fn.function.add_to_role_policy(secrets_policy)

        # Secrets Manager decrypts with the integrations CMK on the caller's behalf,
        # so reading a credential needs kms:Decrypt on that key as well as
        # GetSecretValue. Narrowed with kms:ViaService so the grant cannot be used to
        # decrypt anything outside Secrets Manager. Skipped when no key is configured
        # (the AWS-managed key needs no explicit grant).
        if props.integrations_cmk_arn:
            integrations_cmk_policy = iam.PolicyStatement(
                sid="UseIntegrationsCmkViaSecretsManager",
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[props.integrations_cmk_arn],
                conditions={
                    "StringEquals": {
                        "kms:ViaService": f"secretsmanager.{stack.region}.amazonaws.com"
                    }
                },
            )
            self._api_fn.lambda_construct.function.add_to_role_policy(integrations_cmk_policy)
            self._catalog_sync_fn.function.add_to_role_policy(integrations_cmk_policy)
            # The async worker executes invocations, which resolve provider
            # credentials, and it already holds secrets_policy below — without the key
            # grant a CMK-configured deployment would fail every async invocation
            # with an opaque KMS AccessDenied.
            self._async_worker_fn.function.add_to_role_policy(integrations_cmk_policy)
        self._async_worker_fn.function.add_to_role_policy(secrets_policy)
        # The end-user salt: read by the two functions that build provider requests,
        # and nothing else.
        self._end_user_salt.grant_read(self._api_fn.lambda_construct.function)
        self._end_user_salt.grant_read(self._async_worker_fn.function)

        # ── EventBridge grants ─────────────────────────────────────────
        event_bus_arn = (
            f"arn:aws:events:{stack.region}:{stack.account}:event-bus/{props.event_bus_name}"
        )
        eventbridge_policy = iam.PolicyStatement(
            actions=["events:PutEvents"],
            resources=[event_bus_arn],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(eventbridge_policy)
        self._catalog_sync_fn.function.add_to_role_policy(eventbridge_policy)
        self._async_worker_fn.function.add_to_role_policy(eventbridge_policy)
        # The DLQ consumer publishes the terminal events for a job whose worker
        # never got to. Without them a paused pipeline execution has nothing to
        # resume on.
        self._async_job_dlq_fn.function.add_to_role_policy(eventbridge_policy)
        # Publishes the terminal events for a job nothing else will close.
        self._async_job_sweeper_fn.function.add_to_role_policy(eventbridge_policy)

        # ── SQS grants ────────────────────────────────────────────────
        # API Lambda sends messages to the async jobs queue
        self._async_jobs_queue.grant_send_messages(self._api_fn.lambda_construct.function)
        # Async job worker receives messages (also granted by event source mapping)
        # and SENDS them: an embedding job whose provider invocation outlives one
        # Lambda re-enqueues itself with a delay rather than throwing, because a
        # throw counts against maxReceiveCount and would DLQ a healthy long job on
        # its third poll.
        self._async_jobs_queue.grant_send_messages(self._async_worker_fn.function)

        # ── OpenSearch grants ──────────────────────────────────────────
        # API Lambda needs read access to OpenSearch for search/list endpoints
        opensearch_domain_arn = ssm.StringParameter.value_for_string_parameter(
            stack,
            SSMPaths.opensearch_domain_arn(props.resource_prefix, props.environment),
        )
        opensearch_policy = iam.PolicyStatement(
            actions=[
                "es:ESHttpGet",
                "es:ESHttpPost",
                "es:ESHttpHead",
            ],
            resources=[
                f"{opensearch_domain_arn}/*",
            ],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(opensearch_policy)

        # API Lambda assumes the FGAC role for OpenSearch queries
        self._models_os_role.grant_assume_role(
            self._api_fn.lambda_construct.function.grant_principal
        )

        # ── execute-api:Invoke for Prompt Service and Integration Service ──
        rest_api_id = ssm.StringParameter.value_for_string_parameter(
            stack,
            SSMPaths.api_gateway_rest_api_id(props.resource_prefix, props.environment),
        )
        execute_api_policy = iam.PolicyStatement(
            actions=["execute-api:Invoke"],
            resources=[
                f"arn:aws:execute-api:{stack.region}:{stack.account}:{rest_api_id}/v1/*",
            ],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(execute_api_policy)
        self._catalog_sync_fn.function.add_to_role_policy(execute_api_policy)
        # The async worker mints a single-use provider callback URL per queued fal job
        # (POST /webhooks/callbacks as models-api). Scoped to that one route.
        self._async_worker_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ModelsMintProviderCallback",
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{stack.region}:{stack.account}:{rest_api_id}"
                    "/v1/POST/webhooks/callbacks",
                ],
            )
        )

        # ── Step Functions callback for satellite pipeline async proxy (Req 19.5) ──
        # SendTaskSuccess/SendTaskFailure do not support resource-level
        # scoping (per the AWS service authorization reference they declare
        # no resource types — the task token itself encodes the target), so
        # a stateMachine-ARN resource would never match and the callback
        # would be denied. "*" is the required resource for these actions;
        # access is still bounded by possession of a valid task token.
        sfn_callback_policy = iam.PolicyStatement(
            actions=["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources=["*"],
        )
        self._api_fn.lambda_construct.function.add_to_role_policy(sfn_callback_policy)
        self._async_worker_fn.function.add_to_role_policy(sfn_callback_policy)

    # ------------------------------------------------------------------
    # Seed default Bedrock provider
    # ------------------------------------------------------------------

    def _create_seed_custom_resource(self) -> None:
        """Seed the IAM-authenticated providers into the catalog on deployment.

        Creates a custom resource that:
        1. Writes the Bedrock provider record to DynamoDB (idempotent via
           conditional PutItem).
        2. Writes the Amazon Transcribe provider and its single `batch`
           provider-model row. Transcribe has no catalog to sync — it is one
           batch API — so the row is authored rather than discovered, and without
           it `POST /transcribe` 404s at model resolution.
        3. Invokes the catalog sync Lambda asynchronously to discover and
           populate all Bedrock foundation models.

        This solves the chicken-and-egg problem: the catalog sync worker
        only processes providers that already exist, but nothing else
        creates the initial provider record.
        """
        props = self._props
        resource_prefix = props.resource_prefix
        log_retention = CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS)

        handler_path = (
            Path(__file__).parent.parent.parent / "custom_resources" / "seed_bedrock_provider"
        )

        seed_log_group = logs.LogGroup(
            self,
            "SeedBedrockProviderLogGroup",
            log_group_name=(
                f"/aws/lambda/{resource_prefix}-{props.environment}-models-seed-provider"
            ),
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        seed_fn = lambda_.Function(
            self,
            "SeedBedrockProviderFn",
            function_name=f"{resource_prefix}-{props.environment}-models-seed-provider",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            timeout=Duration.minutes(2),
            memory_size=Lambda.Memory.API_LIGHT,
            description="Seeds default Bedrock provider and triggers catalog sync",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "models-seed-provider",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        # Grant DynamoDB write to seed the provider record
        props.catalog_table.table.grant_read_write_data(seed_fn)

        # Grant Lambda invoke to trigger the catalog sync
        self._catalog_sync_fn.function.grant_invoke(seed_fn)

        provider = CustomResourceProvider(
            self,
            "SeedBedrockProviderCRProvider",
            props=CustomResourceProviderProps(
                handler=seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        CustomResource(
            self,
            "SeedBedrockProviderCR",
            service_token=provider.service_token,
            properties={
                "TableName": props.catalog_table.table.table_name,
                "DefaultTenantId": "default",
                "Region": self._stack.region,
                "CatalogSyncFunctionName": self._catalog_sync_fn.function.function_name,
                # The `internal` provider row that makes
                # `catalog-sync`'s `case 'internal'` reachable at all. Always seeded:
                # every internal model is a runtime model installed after deploy, so
                # nothing at synth says whether one will exist.
                "SeedInternalProvider": "true",
                # Bump to re-run the seeder. CloudFormation only invokes a custom
                # resource on Update when one of its PROPERTIES changes — a new
                # handler deployment alone leaves the resource untouched, so
                # without this a fix to a seeded row silently never applies.
                # 2: adds the aws-transcribe provider and its batch model.
                "SeedRevision": "2",
            },
        )

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def api_fn(self):
        """The Models API Lambda construct (ApiLambdaConstruct)."""
        return self._api_fn

    @property
    def catalog_sync_fn(self):
        """The Catalog Updater Lambda construct (NodeLambdaConstruct)."""
        return self._catalog_sync_fn

    @property
    def async_worker_fn(self):
        """The Async Job Worker Lambda construct (NodeLambdaConstruct)."""
        return self._async_worker_fn

    @property
    def cost_aggregator_fn(self):
        """The Cost Aggregator Lambda construct (NodeLambdaConstruct)."""
        return self._cost_aggregator_fn

    @property
    def search_indexer_fn(self):
        """The Models Search Indexer Lambda construct (PythonLambdaConstruct)."""
        return self._search_indexer_fn

    @property
    def async_jobs_queue(self) -> sqs.Queue:
        """The SQS queue for async job processing."""
        return self._async_jobs_queue

    @property
    def async_jobs_dlq(self) -> sqs.Queue:
        """The SQS dead-letter queue for failed async jobs."""
        return self._async_jobs_dlq
