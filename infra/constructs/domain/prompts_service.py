"""Prompts Service domain construct.

Creates the Prompts API Lambda, the two usage workers (SQS-triggered ingest and
DynamoDB-Streams-triggered aggregate), the usage SQS queue + DLQ, the inbound
EventBridge rules (``PromptExecuted`` / ``ModelInvoked``), and all IAM grants.

All infrastructure-as-code for the Prompts domain lives here, per the per-domain
service-construct convention (see ``TeamsService``).

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_sqs as sqs

from constants import EnvVars
from constants import PromptsService as PromptsConst
from constructs.data.app_bus import AppBusTarget, app_bus_rule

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

        self._api_fn = self._create_api_lambda(factory)
        self._ingest_worker = self._create_ingest_worker(factory)
        self._aggregate_worker = self._create_aggregate_worker(factory)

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

    # ------------------------------------------------------------- Lambdas
    def _create_api_lambda(self, factory: LambdaFactory) -> ApiLambdaConstruct:
        return factory.api_function(
            "PromptsApiFn",
            entry="backend/src/prompts/api",
            handler="handler.handler",
            resource_path="prompts",
            rest_api=self._props.rest_api,
            authorizer_id=self._props.authorizer_id,
            description="Prompts Service API — CRUD, draft, versions, aliases, compile, usage",
            domain_layer=self._props.prompts_domain_layer,
            exclude=_EXCLUDE,
            environment_variables={
                EnvVars.PROMPTS_TABLE_NAME: self._props.prompts_table_name,
                EnvVars.PROMPT_EXECUTIONS_TABLE_NAME: self._props.executions_table_name,
                # Schema and Pipelines are both reached over the ONE shared API
                # Gateway; callers pick the destination with ServicePaths.
                EnvVars.PLATFORM_API_BASE_URL: self._props.api_endpoint,
                # Cost-gate threshold. Passed explicitly rather than left to the
                # domain default so the deployed limit is visible on the function
                # and tunable without a code change.
                EnvVars.MAX_PROMPT_PASS_COUNT: str(PromptsConst.MAX_PASS_COUNT),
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
        # Pipeline-path usage.
        app_bus_rule(
            self,
            "PromptExecutedRule",
            event_bus=bus,
            event_pattern=events.EventPattern(
                source=[PromptsConst.ConsumedEvents.PIPELINES_SOURCE],
                detail_type=[PromptsConst.ConsumedEvents.PROMPT_EXECUTED],
            ),
            targets=[AppBusTarget.queue(self._usage_queue)],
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
        # API → Schema Service (/v1/schemas) + Pipelines Service via SigV4.
        # Both are PUBLIC, capability-gated routes; there is no internal API
        # surface. This execute-api grant is the network gate, scoped to exactly
        # the two paths this function calls. Authorization is the universal
        # authorizer's IAM strategy: it resolves ``X-Source-Service: prompts-api``
        # to the seeded ceiling (``schemas:read``, ``pipelines:read`` — see
        # ``api_stack._seed_service_registry``) and gates each route on it.
        self._api_fn.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["execute-api:Invoke"],
                resources=[
                    f"arn:aws:execute-api:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:*/*/GET/schemas/*",
                    f"arn:aws:execute-api:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}"
                    f":*/*/GET/pipelines/prompt-references/*",
                ],
            )
        )

        # Ingest worker: consume queue + write executions.
        self._usage_queue.grant_consume_messages(self._ingest_worker.function)
        exec_table.grant_read_write_data(self._ingest_worker.function)

        # Aggregate worker: read stream + write rollups (stream read granted by event source).
        exec_table.grant_read_write_data(self._aggregate_worker.function)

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
