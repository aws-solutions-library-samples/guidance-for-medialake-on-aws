"""Prompts Service domain construct (prompts v3).

Creates the Prompts API Lambda, the usage workers (SQS-triggered ingest and
DynamoDB-Streams-triggered aggregate), the bindings-projection worker (SQS fed by
``PipelinePromptBindingsChanged``), the daily purge worker, the
transactional outbox for prompt events with its sweep worker, the queues
and DLQs, the inbound EventBridge rules and all IAM grants.

All infrastructure-as-code for the Prompts domain lives here, per the per-domain
service-construct convention (see ``TeamsService``).

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_sqs as sqs

from constants import EnvVars
from constants import PromptsService as PromptsConst
from constructs.data.app_bus import AppBusTarget, app_bus_rule
from constructs.data.event_outbox import OUTBOX_TABLE_ENV, EventOutbox, EventOutboxProps

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.api_lambda import ApiLambdaConstruct
from ..compute.python_lambda import PythonLambdaConstruct
from ..core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    import_observability,
)
from .name_history_relay import NameHistoryRelay, NameHistoryRelayProps

_EXCLUDE = ["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"]


@dataclass
class PromptsServiceProps:
    """Properties for the PromptsService construct."""

    environment: str
    resource_prefix: str
    event_bus_name: str
    rest_api: object
    authorizer_id: str
    api_endpoint: str
    prompts_table: dynamodb.ITable
    prompts_table_name: str
    executions_table: dynamodb.ITable
    executions_table_name: str
    prompts_domain_layer: lambda_.ILayerVersion
    #: The runtime-data bucket (DataPlaneStack), by name: execution payloads over the
    #: item budget go under ``prompts/`` there. Both values come from SSM at deploy time.
    runtime_data_bucket_name: str
    #: The core CMK the bucket is encrypted with; S3 asks KMS for a data key as the caller.
    core_kms_key_arn: str
    #: ``cost_retention.invocations_warm_total_days`` / ``prompt_usage_rollup_days``.
    execution_retention_days: int = 90
    usage_rollup_days: int = 400
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PromptsService(Construct):
    """Prompts Service — API Lambda + usage workers, queues, rules, and IAM."""

    def __init__(self, scope: Construct, construct_id: str, props: PromptsServiceProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
            ),
        )
        self._factory = factory

        self._usage_mq = self._create_usage_queue()
        self._usage_queue = self._usage_mq.queue
        self._usage_dlq = self._usage_mq.dlq
        self._bindings_queue = self._create_bindings_queue().queue

        self._outbox = EventOutbox(
            self,
            "Outbox",
            props=EventOutboxProps(
                name=PromptsConst.OUTBOX_TABLE,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                encryption_key=None,
                removal_policy=props.removal_policy,
                factory=factory,
                sweep_entry="backend/src/prompts/workers/outbox_sweep",
                domain_layer=props.prompts_domain_layer,
                metrics_service=PromptsConst.OUTBOX_SWEEP_SERVICE,
                event_bus_name=props.event_bus_name,
                alarm_topic=self._observability.alarm_topic,
                sweep_exclude=_EXCLUDE,
            ),
        )

        self._api_fn = self._create_api_lambda(factory)
        self._ingest_worker = self._create_ingest_worker(factory)
        self._aggregate_worker = self._create_aggregate_worker(factory)
        self._bindings_worker = self._create_bindings_worker(factory)
        self._purge_worker = self._create_purge_worker(factory)

        self._wire_event_sources()
        self._wire_eventbridge_rules()
        self._grant_permissions()

    # ---------------------------------------------------------------- SQS
    def _create_usage_queue(self) -> ManagedQueue:
        # ``USAGE_DLQ`` is still the DLQ's name — ManagedQueue derives it by
        # appending ``-dlq`` to ``USAGE_QUEUE``, which is exactly what the constant
        # already spelled out.
        observability = import_observability(
            self,
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
        )
        # Kept on the instance: the usage-aggregate stream DLQ is built in
        # `_wire_event_sources`, and calling import_observability twice in one scope
        # collides on construct ids.
        self._observability = observability
        return ManagedQueue(
            self,
            "Usage",
            ManagedQueueProps(
                name=PromptsConst.USAGE_QUEUE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="prompts",
                alarm_topic=observability.alarm_topic,
                escalator_function_arn=observability.escalator_function_arn,
                max_receive_count=PromptsConst.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.minutes(6),  # 6x worker timeout (BACKGROUND = 5 min)
                retention_period=Duration.days(4),
            ),
        )

    def _create_bindings_queue(self) -> ManagedQueue:
        return ManagedQueue(
            self,
            "Bindings",
            ManagedQueueProps(
                name=PromptsConst.BINDINGS_QUEUE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="prompts",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                max_receive_count=PromptsConst.MAX_RECEIVE_COUNT,
                visibility_timeout=Duration.minutes(6),
                retention_period=Duration.days(4),
            ),
        )

    # ------------------------------------------------------------- Lambdas
    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        return factory.api_function(
            "PromptsApiFn",
            entry="backend/src/prompts/api",
            handler="handler.handler",
            resource_path="prompts",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Prompts Service API — CRUD, draft, versions, labels, compile, usage",
            domain_layer=self._props.prompts_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.PROMPTS_TABLE_NAME: self._props.prompts_table_name,
                EnvVars.PROMPT_EXECUTIONS_TABLE_NAME: self._props.executions_table_name,
                # Schema and Config are both reached over the ONE shared API
                # Gateway; callers pick the destination with ServicePaths.
                EnvVars.PLATFORM_API_BASE_URL: self._props.api_endpoint,
                # Pass ceiling. Passed explicitly rather than left to the
                # domain default so the deployed limit is visible on the function
                # and tunable without a code change.
                EnvVars.MAX_PROMPT_PASS_COUNT: str(PromptsConst.MAX_PASS_COUNT),
                # Retention from the deploy configuration.
                EnvVars.PROMPT_EXECUTION_RETENTION_DAYS: str(self._props.execution_retention_days),
                EnvVars.PROMPT_USAGE_ROLLUP_DAYS: str(self._props.usage_rollup_days),
                EnvVars.RUNTIME_DATA_BUCKET: self._props.runtime_data_bucket_name,
                EnvVars.TEMPLATES_SERVICE_PRINCIPAL: PromptsConst.TEMPLATES_SERVICE_PRINCIPAL,
                OUTBOX_TABLE_ENV: self._outbox.table.table_name,
            },
        )

    def _create_ingest_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        return factory.worker_function(
            "PromptsUsageIngestFn",
            execution_role=factory.role_class("prompt-usage"),
            entry="backend/src/prompts/workers/usage_ingest",
            handler="handler.handler",
            # Short name only — BaseLambda prepends {prefix}-{environment};
            # a pre-formatted name here double-prefixed the deployed function.
            function_name="prompts-usage-ingest",
            description="Prompts usage ingest — SQS → executions table (idempotent)",
            domain_layer=self._props.prompts_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.PROMPT_EXECUTIONS_TABLE_NAME: self._props.executions_table_name,
                EnvVars.PROMPT_EXECUTION_RETENTION_DAYS: str(self._props.execution_retention_days),
                EnvVars.PROMPT_USAGE_ROLLUP_DAYS: str(self._props.usage_rollup_days),
                EnvVars.RUNTIME_DATA_BUCKET: self._props.runtime_data_bucket_name,
            },
        )

    def _create_aggregate_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        return factory.worker_function(
            "PromptsUsageAggregateFn",
            execution_role=factory.role_class("prompt-usage"),
            entry="backend/src/prompts/workers/usage_aggregate",
            handler="handler.handler",
            # Short name only — BaseLambda prepends {prefix}-{environment}.
            function_name="prompts-usage-aggregate",
            description="Prompts usage aggregate — executions stream → daily rollups",
            domain_layer=self._props.prompts_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.PROMPT_EXECUTIONS_TABLE_NAME: self._props.executions_table_name,
                EnvVars.PROMPT_EXECUTION_RETENTION_DAYS: str(self._props.execution_retention_days),
                EnvVars.PROMPT_USAGE_ROLLUP_DAYS: str(self._props.usage_rollup_days),
            },
        )

    def _create_bindings_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        return factory.worker_function(
            "PromptsBindingsProjectionFn",
            # One role for the two prompts-table maintenance workers (bindings
            # projection and purge): both read and write the catalog, neither
            # touches the executions table.
            execution_role=factory.role_class("prompt-maintenance"),
            entry="backend/src/prompts/workers/bindings_projection",
            handler="handler.handler",
            function_name="prompts-bindings-projection",
            description="Prompts bindings projection — PipelinePromptBindingsChanged → BINDING# rows",
            domain_layer=self._props.prompts_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.PROMPTS_TABLE_NAME: self._props.prompts_table_name,
            },
        )

    def _create_purge_worker(self, factory: LambdaFactory) -> PythonLambdaConstruct:
        return factory.worker_function(
            "PromptsPurgeFn",
            execution_role=factory.role_class("prompt-maintenance"),
            entry="backend/src/prompts/workers/purge",
            handler="handler.handler",
            function_name="prompts-purge",
            description="Prompts purge — removes archived prompts past their restore window",
            domain_layer=self._props.prompts_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.PROMPTS_TABLE_NAME: self._props.prompts_table_name,
            },
        )

    # -------------------------------------------------------- event wiring
    def _wire_event_sources(self) -> None:
        # SQS → usage-ingest (partial-batch failures reported by the handler)
        self._ingest_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                self._usage_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        # SQS → bindings projection
        self._bindings_worker.function.add_event_source(
            lambda_events.SqsEventSource(
                self._bindings_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        # Daily purge of archived prompts past their restore window.
        events.Rule(
            self,
            "PurgeSchedule",
            schedule=events.Schedule.rate(Duration.days(1)),
            targets=[events_targets.LambdaFunction(self._purge_worker.function)],
        )
        # executions DynamoDB stream → usage-aggregate
        # A stream mapping with retries and no `on_failure` DROPS the batch once they
        # are exhausted, so aggregated usage silently under-counts with nothing to
        # replay. Enforced by tests/test_stream_dlq_invariant.py.
        aggregate_dlq = ManagedDeadLetterQueue(
            self,
            "UsageAggregate",
            ManagedDeadLetterQueueProps(
                name="prompts-usage-aggregate",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="prompts",
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
            ),
        ).dlq
        self._aggregate_worker.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._props.executions_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=100,
                retry_attempts=3,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(aggregate_dlq),
            )
        )
        # prompts DynamoDB stream → name-history relay (ResourceRenamed / ResourceDeleted)
        NameHistoryRelay(
            self,
            "NameHistoryRelay",
            NameHistoryRelayProps(
                factory=self._factory,
                table=self._props.prompts_table,
                domain="prompts",
                entry="backend/src/prompts/workers/name_history_relay",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                event_bus_name=self._props.event_bus_name,
                alarm_topic=self._observability.alarm_topic,
                escalator_function_arn=self._observability.escalator_function_arn,
                domain_layer=self._props.prompts_domain_layer,
            ),
        )

    def _wire_eventbridge_rules(self) -> None:
        bus = events.EventBus.from_event_bus_name(self, "EventBus", self._props.event_bus_name)
        # Pipeline save and delete announce the pipeline's prompt bindings.
        app_bus_rule(
            self,
            "PipelinePromptBindingsChangedRule",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=[PromptsConst.ConsumedEvents.PIPELINES_SOURCE],
                detail_type=[PromptsConst.ConsumedEvents.PIPELINE_PROMPT_BINDINGS_CHANGED],
            ),
            targets=[AppBusTarget.queue(self._bindings_queue)],
        )
        # Direct Models Service invocations — only those carrying a prompt id.
        # The Models Service (TypeScript) publishes camelCase ``promptId``;
        # ``$or`` also admits snake_case so a publisher-side change can never
        # silently zero out usage again (the ingest worker reads both cases).
        app_bus_rule(
            self,
            "ModelInvokedRule",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=[PromptsConst.ConsumedEvents.MODELS_SOURCE],
                detail_type=[PromptsConst.ConsumedEvents.MODEL_INVOKED],
                detail={
                    "$or": [
                        {"promptId": [{"exists": True}]},
                        {"prompt_id": [{"exists": True}]},
                    ]
                },
            ),
            targets=[AppBusTarget.queue(self._usage_queue)],
        )

    # ----------------------------------------------------------------- IAM
    def _grant_payload_prefix(self, fn: lambda_.IFunction, *, read: bool) -> None:
        """Object access on ``prompts/*`` of the runtime-data bucket, and nothing else.

        Written explicitly, not with ``Bucket.grant_read_write``, because that adds
        bucket-level ``List*`` on the whole bucket and so would let this role list model
        and step output keys. Nothing deletes a payload: the prefix's lifecycle rule does.
        The CMK grant is limited to S3 in this region.
        """
        bucket = f"arn:aws:s3:::{self._props.runtime_data_bucket_name}"
        actions = ["s3:PutObject"] + (["s3:GetObject"] if read else [])
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="PromptPayloadObjects",
                actions=actions,
                resources=[f"{bucket}/{PromptsConst.PAYLOAD_PREFIX}*"],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="PromptPayloadEncrypt",
                actions=["kms:GenerateDataKey", "kms:Encrypt", "kms:Decrypt"]
                if read
                else ["kms:GenerateDataKey", "kms:Encrypt"],
                resources=[self._props.core_kms_key_arn],
                conditions={
                    "StringEquals": {"kms:ViaService": f"s3.{cdk.Aws.REGION}.amazonaws.com"}
                },
            )
        )

    def _grant_permissions(self) -> None:
        prompts_table = self._props.prompts_table
        exec_table = self._props.executions_table

        # API: prompts table R/W + GSI query; executions read; publish events.
        prompts_table.grant_read_write_data(self._api_fn.function)
        exec_table.grant_read_data(self._api_fn.function)
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"],
                resources=[
                    f"{prompts_table.table_arn}/index/*",
                    f"{exec_table.table_arn}/index/*",
                ],
            )
        )
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:"
                    f"event-bus/{self._props.event_bus_name}"
                ],
            )
        )
        # API → Schema Service (/v1/schemas) + Config Service (/v1/config/system) via
        # SigV4. Both are PUBLIC, capability-gated routes; there is no internal API
        # surface. This execute-api grant is the network gate, scoped to exactly
        # the two paths this function calls. Authorization is the universal
        # authorizer's IAM strategy: it resolves ``X-Source-Service: prompts-api``
        # to the seeded ceiling (``schemas:read``, ``config:read`` — see
        # ``api_stack._seed_service_registry``) and gates each route on it.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:*/*/GET/schemas/*",
                    f"arn:aws:execute-api:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}"
                    f":*/*/GET/config/system",
                ],
            )
        )
        # API records applied executions (POST /prompts/{ref}/executions) and resolves
        # offloaded payloads; the executions prefix is the only one it touches.
        exec_table.grant_write_data(self._api_fn.function)
        self._grant_payload_prefix(self._api_fn.function, read=True)
        self._outbox.grant_writer(self._api_fn.function)

        # Ingest worker: consume queue + write executions (+ payload offload).
        self._usage_queue.grant_consume_messages(self._ingest_worker.function)
        exec_table.grant_read_write_data(self._ingest_worker.function)
        self._grant_payload_prefix(self._ingest_worker.function, read=False)

        # Aggregate worker: read stream + write rollups (stream read granted by event source).
        exec_table.grant_read_write_data(self._aggregate_worker.function)

        # Bindings projection: consume queue + write BINDING# rows (needs the GSI for slug lookups).
        self._bindings_queue.grant_consume_messages(self._bindings_worker.function)
        prompts_table.grant_read_write_data(self._bindings_worker.function)
        # Purge: every row of a due prompt, in every tenant partition.
        prompts_table.grant_read_write_data(self._purge_worker.function)
        for fn in (self._bindings_worker.function, self._purge_worker.function):
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["dynamodb:Query", "dynamodb:Scan"],
                    resources=[f"{prompts_table.table_arn}/index/*"],
                )
            )

    # ---------------------------------------------------------- properties
    @property
    def api(self) -> ApiLambdaConstruct:
        return self._api_fn

    @property
    def ingest_worker(self) -> PythonLambdaConstruct:
        return self._ingest_worker

    @property
    def aggregate_worker(self) -> PythonLambdaConstruct:
        return self._aggregate_worker

    @property
    def usage_queue(self) -> sqs.Queue:
        return self._usage_queue

    @property
    def bindings_queue(self) -> sqs.Queue:
        return self._bindings_queue

    @property
    def bindings_worker(self) -> PythonLambdaConstruct:
        return self._bindings_worker

    @property
    def purge_worker(self) -> PythonLambdaConstruct:
        return self._purge_worker

    @property
    def outbox(self) -> EventOutbox:
        return self._outbox
