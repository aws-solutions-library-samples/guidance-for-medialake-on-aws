"""Agent Fabric workers: the stream dispatcher, its queues and their consumers.

Covers the stream readers, consumer queues, outbox relay, cost-fact archiver,
run archiver, run-archive purge, tenant-deprovision subscriber, delegation worker
and resume worker, and the IAM grants for each.

The agents table stream has exactly two readers: ``index_agents`` (owned by
:class:`AgentsService`) and the dispatcher built here. The dispatcher reads no
table and transforms nothing: it forwards outbox INSERTs to the relay queue and
TTL REMOVEs to the cost-fact, run-archiver and deprovision final-pass queues.
Each consumer filters its queue again and checks once more in code.

The archivers hold only the merge writer grant on their tables; only the purge
and the deprovision subscriber delete.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration, NestedStack, RemovalPolicy, Stack
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events

from constants import EnvVars

from .._cdk import Construct
from ..compute import LambdaFactory
from ..compute.lambda_profiles import LambdaProfiles
from ..compute.python_lambda import PythonLambdaConstruct
from ..core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
    import_observability,
)
from ..data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps
from ..data.cold_tier_table import ColdTierTable

#: A REMOVE with this principal is a TTL expiry, not a user delete.
_TTL_PRINCIPAL = "dynamodb.amazonaws.com"
#: SQS retention for the consumer queues.
_QUEUE_RETENTION = Duration.days(14)
#: Visibility timeout = 6 × the consumer's timeout (AWS guidance for Lambda).
_VISIBILITY_FACTOR = 6
#: The pricing worker re-prices unpriced facts hourly.
_PRICING_SCHEDULE = events.Schedule.rate(Duration.hours(1))
#: The expiry job sweeps due pointers every minute (runtime-start and
#: approval timeouts are measured in minutes).
_EXPIRY_SCHEDULE = events.Schedule.rate(Duration.minutes(1))
#: The deployment health worker checks every deployment every 5 minutes.
_HEALTH_SCHEDULE = events.Schedule.rate(Duration.minutes(5))


class AgentsEventSubscriptionsStack(NestedStack):
    """The agents event consumers' buffered subscriptions.

    Nested to keep the agents stack under CloudFormation's 500-resource limit;
    ``PlatformObservability.STACK_DOMAINS`` names it agents."""


@dataclass
class AgentsFabricWorkersProps:
    environment: str
    resource_prefix: str
    event_bus_name: str
    agents_table: dynamodb.ITable
    agents_table_name: str
    agents_domain_layer: lambda_.ILayerVersion
    exclude: list[str]
    alarm_topic: object
    escalator_function_arn: str | None
    #: The existing cost-fact archiver, moved from the stream to its queue.
    cost_archiver: PythonLambdaConstruct
    #: The IAM-inbound runtime the resume worker invokes on ``live``.
    workflow_runtime: agentcore.Runtime
    memory: agentcore.Memory
    api_function: lambda_.IFunction
    #: Main's invocation cold export, where every run lands,
    #: A); the deprovision subscriber erases a tenant's rows there.
    invocations_cold_tier: ColdTierTable | None = None
    cost_cold_tier: ColdTierTable | None = None
    run_store_bucket_arn: str = ""
    #: Other IAM-inbound runtimes a child or resumed run may be pinned to.
    extra_task_runtimes: list = field(default_factory=list)
    #: The shared API's stage URL and id, for the pricing worker's read.
    api_endpoint: str = ""
    rest_api_id: str = ""
    record_run_content: bool = True
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    extra_env: dict[str, str] = field(default_factory=dict)


class AgentsFabricWorkers(Construct):
    """The dispatcher, the five queues and the Agent Fabric workers."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        factory: LambdaFactory,
        props: AgentsFabricWorkersProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._factory = factory
        self._props = props
        self._stack = Stack.of(self)
        self._bus = events.EventBus.from_event_bus_name(self, "Bus", props.event_bus_name)

        background = LambdaProfiles.BACKGROUND.timeout
        heavy = LambdaProfiles.HEAVY.timeout
        self.outbox_queue = self._queue("OutboxRelay", "agents-outbox-relay", background)
        self.cost_in_queue = self._queue("CostFactIn", "agents-cost-fact-archiver-in", background)
        self.run_archiver_queue = self._queue("RunArchiver", "agents-run-archiver", background)
        self.final_pass_queue = self._queue(
            "DeprovisionFinalPass", "agents-deprovision-final-pass", heavy
        )
        # Main's invocation tiers, fed by Fabric runs through the dispatcher
        #: the stream keeps two readers per shard.
        self.invocations_projector_queue = self._queue(
            "InvocationsProjector", "agents-invocations-projector-in", background
        )
        self.invocations_indexer_queue = self._queue(
            "InvocationsIndexer", "agents-invocations-indexer-in", background
        )
        self.resume_queue = self._queue("Resume", "agents-resume", background)
        self.delegation_queue = self._queue("Delegation", "agents-delegation", heavy)

        self.dispatcher = self._create_dispatcher()
        self.outbox_relay = self._create_outbox_relay()
        self._wire_cost_archiver()
        self.run_archiver = self._create_run_archiver()
        self.deprovision = self._create_deprovision_subscriber()
        self.expiry_job = self._scheduled(
            "ExpiryJob",
            "expiry_job",
            "agents-expiry-job",
            _EXPIRY_SCHEDULE,
            "Ends runs, actions and interrupts whose deadline passed",
        )
        self.pricing_worker = self._scheduled(
            "PricingWorker",
            "pricing_worker",
            "agents-pricing-worker",
            _PRICING_SCHEDULE,
            "Re-prices unpriced cost facts hourly; marks them unavailable after 7 days",
            env={"MEDIALAKE_API_ENDPOINT": props.api_endpoint, "SERVICE_ID": "agents-api"},
        )
        if props.rest_api_id:
            self.pricing_worker.function.add_to_role_policy(
                iam.PolicyStatement(
                    sid="ReadModelRates",
                    actions=["execute-api:Invoke"],
                    resources=[
                        f"arn:aws:execute-api:{self._stack.region}:{self._stack.account}:"
                        f"{props.rest_api_id}/v1/GET/models/pricing/rates"
                    ],
                )
            )
        self.resume_worker = self._create_resume_worker()
        self.deployment_health = self._create_deployment_health()
        self.prompt_projection = self._create_prompt_projection()
        self.delegation_worker = self._create_delegation_worker()

        # The API queues a granted delegation's child start.
        self.delegation_queue.grant_send(props.api_function)
        if isinstance(props.api_function, lambda_.Function):
            props.api_function.add_environment(
                "AGENTS_DELEGATION_QUEUE_URL", self.delegation_queue.queue_url
            )

        # The API dispatches non-chat resumes to the resume queue.
        self.resume_queue.grant_send(props.api_function)
        if isinstance(props.api_function, lambda_.Function):
            props.api_function.add_environment(
                "AGENTS_RESUME_QUEUE_URL", self.resume_queue.queue_url
            )

    # ------------------------------------------------------------------
    # Building blocks
    # ------------------------------------------------------------------

    def _queue(self, construct_id: str, name: str, consumer_timeout: Duration) -> ManagedQueue:
        return ManagedQueue(
            self,
            construct_id,
            ManagedQueueProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="agents",
                alarm_topic=self._props.alarm_topic,
                escalator_function_arn=self._props.escalator_function_arn,
                max_receive_count=4,
                visibility_timeout=Duration.seconds(
                    consumer_timeout.to_seconds() * _VISIBILITY_FACTOR
                ),
                retention_period=_QUEUE_RETENTION,
                removal_policy=self._props.removal_policy,
            ),
        )

    def _buffered(
        self,
        construct_id: str,
        *,
        name: str,
        function: lambda_.IFunction,
        event_pattern: events.EventPattern,
    ) -> BufferedSubscription:
        """Rule -> ManagedQueue -> Lambda with partial-batch reporting (main's standard).

        The queues, alarms and rules live in a nested stack: the agents stack sits
        near CloudFormation's 500-resource limit (as with AgentsInvocationTiersStack).
        Only the event-source mapping and the consume grant stay with the function.
        """
        nested = self._subscriptions_stack()
        return BufferedSubscription(
            nested,
            f"{construct_id}Subscription",
            BufferedSubscriptionProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="agents",
                event_bus=events.EventBus.from_event_bus_name(
                    nested, f"{construct_id}Bus", self._props.event_bus_name
                ),
                event_pattern=event_pattern,
                function=function,
                observability=self._subscription_observability,
            ),
        )

    def _subscriptions_stack(self) -> Stack:
        if getattr(self, "_nested_subscriptions", None) is None:
            self._nested_subscriptions = AgentsEventSubscriptionsStack(self, "EventSubscriptions")
            self._subscription_observability = import_observability(
                self._nested_subscriptions,
                "SubscriptionsObservabilityWiring",
                resource_prefix=self._props.resource_prefix,
                environment=self._props.environment,
            )
        return self._nested_subscriptions

    def _dlq(self, construct_id: str, name: str):
        return ManagedDeadLetterQueue(
            self,
            construct_id,
            ManagedDeadLetterQueueProps(
                name=name,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="agents",
                alarm_topic=self._props.alarm_topic,
                escalator_function_arn=self._props.escalator_function_arn,
                removal_policy=self._props.removal_policy,
            ),
        ).dlq

    def _worker(
        self,
        construct_id: str,
        worker: str,
        function_name: str,
        description: str,
        *,
        env: dict[str, str] | None = None,
        profile=LambdaProfiles.BACKGROUND,
    ) -> PythonLambdaConstruct:
        return self._factory.worker_function(
            construct_id,
            entry=f"backend/src/agents/workers/{worker}",
            handler="handler.handler",
            function_name=function_name,
            description=description,
            domain_layer=self._props.agents_domain_layer,
            exclude=self._props.exclude,
            profile=profile,
            environment_variables={
                EnvVars.AGENTS_TABLE_NAME: self._props.agents_table_name,
                **self._props.extra_env,
                **(env or {}),
            },
        )

    def _table_arns(self) -> list[str]:
        return [self._props.agents_table.table_arn]

    def _runs_prefix_statements(self, fn: lambda_.IFunction, *, sid: str) -> None:
        """List and delete under the run store's ``agent-runs/*`` only."""
        if not self._props.run_store_bucket_arn:
            return
        bucket = self._props.run_store_bucket_arn
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid=f"{sid}List",
                actions=["s3:ListBucket"],
                resources=[bucket],
                conditions={"StringLike": {"s3:prefix": ["agent-runs/*"]}},
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                sid=f"{sid}Delete",
                actions=["s3:DeleteObject"],
                resources=[f"{bucket}/agent-runs/*"],
            )
        )

    # ------------------------------------------------------------------
    # Stream dispatcher (the second stream reader)
    # ------------------------------------------------------------------

    def _create_dispatcher(self) -> PythonLambdaConstruct:
        fn = self._worker(
            "StreamDispatcherFn",
            "stream_dispatcher",
            "agents-stream-dispatcher",
            "Forwards outbox INSERTs, agent run writes and TTL REMOVEs off the agents stream to their queues (Q4 A)",
            env={
                "OUTBOX_RELAY_QUEUE_URL": self.outbox_queue.queue_url,
                "COST_FACT_ARCHIVER_QUEUE_URL": self.cost_in_queue.queue_url,
                "RUN_ARCHIVER_QUEUE_URL": self.run_archiver_queue.queue_url,
                "DEPROVISION_FINAL_PASS_QUEUE_URL": self.final_pass_queue.queue_url,
                "INVOCATIONS_PROJECTOR_QUEUE_URL": self.invocations_projector_queue.queue_url,
                "INVOCATIONS_INDEXER_QUEUE_URL": self.invocations_indexer_queue.queue_url,
            },
        )
        for queue in (
            self.outbox_queue,
            self.cost_in_queue,
            self.run_archiver_queue,
            self.final_pass_queue,
            self.invocations_projector_queue,
            self.invocations_indexer_queue,
        ):
            queue.grant_send(fn.function)
        fn.function.add_event_source(
            lambda_events.DynamoEventSource(
                self._props.agents_table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=100,
                retry_attempts=3,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                parallelization_factor=1,
                on_failure=lambda_events.SqsDlq(
                    self._dlq("StreamDispatcherDlq", "agents-stream-dispatcher")
                ),
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "eventName": lambda_.FilterRule.is_equal("INSERT"),
                            "dynamodb": {
                                "NewImage": {
                                    "record_type": {
                                        "S": lambda_.FilterRule.is_equal("fabric_outbox")
                                    }
                                }
                            },
                        }
                    ),
                    # An agent's run row written: one run is one invocation (A).
                    lambda_.FilterCriteria.filter(
                        {
                            "eventName": lambda_.FilterRule.or_("INSERT", "MODIFY"),
                            "dynamodb": {
                                "NewImage": {
                                    "record_type": {"S": lambda_.FilterRule.is_equal("fabric_run")},
                                    "agent_id": {"S": lambda_.FilterRule.exists()},
                                }
                            },
                        }
                    ),
                    lambda_.FilterCriteria.filter(
                        {
                            "eventName": lambda_.FilterRule.is_equal("REMOVE"),
                            "userIdentity": {
                                "principalId": lambda_.FilterRule.is_equal(_TTL_PRINCIPAL)
                            },
                        }
                    ),
                ],
            )
        )
        return fn

    # ------------------------------------------------------------------
    # Consumers
    # ------------------------------------------------------------------

    def _create_outbox_relay(self) -> PythonLambdaConstruct:
        fn = self._worker(
            "OutboxRelayFn",
            "outbox_relay",
            "agents-outbox-relay",
            "Publishes Agent Fabric outbox rows to EventBridge and marks them published",
        )
        fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self.outbox_queue.queue, batch_size=10, report_batch_item_failures=True
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="MarkOutboxPublished",
                actions=["dynamodb:UpdateItem"],
                resources=self._table_arns(),
            )
        )
        # Gap 2: the relay projects each server's activity from the
        # audit records it publishes, into that partition only.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ProjectServerActivity",
                actions=["dynamodb:PutItem"],
                resources=self._table_arns(),
                conditions={
                    "ForAllValues:StringLike": {
                        "dynamodb:LeadingKeys": ["TENANT#*#SERVERACTIVITY#*"]
                    }
                },
            )
        )
        self._bus.grant_put_events_to(fn.function)
        return fn

    def _wire_cost_archiver(self) -> None:
        """The cost-fact archiver reads ``-in`` now, not the stream."""
        self._props.cost_archiver.function.add_event_source(
            lambda_events.SqsEventSource(
                self.cost_in_queue.queue,
                batch_size=25,
                # SQS batches over 10 need a batching window.
                max_batching_window=Duration.seconds(5),
                report_batch_item_failures=True,
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "body": {
                                "eventName": lambda_.FilterRule.is_equal("REMOVE"),
                                "dynamodb": {
                                    "OldImage": {
                                        "entityType": {"S": lambda_.FilterRule.is_equal("CostFact")}
                                    }
                                },
                            }
                        }
                    )
                ],
            )
        )

    def _create_run_archiver(self) -> PythonLambdaConstruct:
        # No cold write: the run reached main's invocation
        # export while it ran. This only tombstones and deletes run content.
        fn = self._worker(
            "RunArchiverFn",
            "run_archiver",
            "agents-run-archiver",
            "Tombstones a TTL-expired run and deletes its run store prefix",
        )
        fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self.run_archiver_queue.queue,
                batch_size=25,
                max_batching_window=Duration.seconds(5),
                max_concurrency=2,
                report_batch_item_failures=True,
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "body": {
                                "dynamodb": {
                                    "Keys": {"SK": {"S": lambda_.FilterRule.is_equal("META")}},
                                    "OldImage": {
                                        "record_type": {
                                            "S": lambda_.FilterRule.is_equal("fabric_run")
                                        },
                                        "tombstone": lambda_.FilterRule.not_exists(),
                                    },
                                }
                            }
                        }
                    )
                ],
            )
        )
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="RunArchiverTable",
                # GetItem for the ERASED# marker (consistent read); conditional
                # PutItem and UpdateItem for the tombstone and archivedAt.
                actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"],
                resources=self._table_arns(),
            )
        )
        self._runs_prefix_statements(fn.function, sid="RunArchiverRunStore")
        return fn

    def _create_deprovision_subscriber(self) -> PythonLambdaConstruct:
        invocations_tier = self._props.invocations_cold_tier
        cost_tier = self._props.cost_cold_tier
        fn = self._worker(
            "TenantDeprovisionFn",
            "tenant_deprovision",
            "agents-tenant-deprovision",
            "Erases a tenant's agents data and acknowledges TenantDataErased",
            profile=LambdaProfiles.HEAVY,
            # EVENT_BUS_NAME is injected by LambdaFactory.
            env={
                **(
                    invocations_tier.writer_environment(prefix="INVOCATIONS_")
                    if invocations_tier is not None
                    else {}
                ),
                **(cost_tier.writer_environment(prefix="COST_") if cost_tier is not None else {}),
            },
        )
        # Tenant erasure must not be lost: buffered (Durable Event Handoff, decided
        # 2026-11-10), so a failed erasure is retried and then waits in a
        # replayable DLQ. The handler answers a partial batch response.
        self._buffered(
            "TenantDeletionRequestedAgents",
            name="agents-tenant-deletion-events",
            function=fn.function,
            event_pattern=events.EventPattern(
                source=["media-lake.tenants"], detail_type=["TenantDeletionRequested"]
            ),
        )
        fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self.final_pass_queue.queue,
                batch_size=1,
                report_batch_item_failures=True,
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "body": {
                                "dynamodb": {
                                    "Keys": {"SK": {"S": lambda_.FilterRule.begins_with("ERASED#")}}
                                }
                            }
                        }
                    )
                ],
            )
        )
        self._props.agents_table.grant_read_write_data(fn.function)
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DeprovisionTableIndexes",
                actions=["dynamodb:Query"],
                resources=[f"{self._props.agents_table.table_arn}/index/*"],
            )
        )
        self._runs_prefix_statements(fn.function, sid="DeprovisionRunStore")
        # Two writer grants on one role, so the Sids carry the namespace.
        for tier in (invocations_tier, cost_tier):
            if tier is not None:
                tier.grant_writer(fn.function)
        self._props.memory.grant_delete(fn.function)
        self._props.memory.grant_read(fn.function)
        self._bus.grant_put_events_to(fn.function)
        return fn

    def _scheduled(
        self,
        construct_id: str,
        worker: str,
        function_name: str,
        schedule,
        description: str,
        *,
        env: dict[str, str] | None = None,
    ) -> PythonLambdaConstruct:
        fn = self._worker(f"{construct_id}Fn", worker, function_name, description, env=env)
        dlq = self._dlq(f"{construct_id}Dlq", function_name)
        events.Rule(
            self,
            f"{construct_id}Schedule",
            schedule=schedule,
            description=description,
            targets=[targets.LambdaFunction(fn.function, retry_attempts=2, dead_letter_queue=dlq)],
        )
        self._props.agents_table.grant_read_write_data(fn.function)
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid=f"{construct_id}Indexes",
                actions=["dynamodb:Query"],
                resources=[f"{self._props.agents_table.table_arn}/index/*"],
            )
        )
        return fn

    def _create_deployment_health(self) -> PythonLambdaConstruct:
        """Readiness, recent run starts and health per deployment.

        Reads only this deployment's AgentCore runtimes, whose names start with
        ``{prefix}_{env}_``; it never invokes them.
        """
        fn = self._scheduled(
            "DeploymentHealth",
            "deployment_health",
            "agents-deployment-health",
            _HEALTH_SCHEDULE,
            "Checks runtime readiness and recent run starts; writes deployment health",
        )
        prefix = self._props.resource_prefix.replace("-", "_")
        env = self._props.environment.replace("-", "_")
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadRuntimeStatus",
                actions=["bedrock-agentcore:GetAgentRuntime"],
                resources=[
                    f"arn:{self._stack.partition}:bedrock-agentcore:{self._stack.region}:"
                    f"{self._stack.account}:runtime/{prefix}_{env}_*"
                ],
            )
        )
        return fn

    def _create_prompt_projection(self) -> PythonLambdaConstruct:
        """The four prompts events feed the PromptTemplateRef projection."""
        fn = self._worker(
            "PromptProjectionFn",
            "prompt_projection",
            "agents-prompt-projection",
            "Folds the prompts events into the agents prompt projection",
        )
        # A missed PromptArchived would leave agents on an archived prompt: buffered
        # ; the handler answers a partial batch response.
        self._buffered(
            "PromptEvents",
            name="agents-prompt-events",
            function=fn.function,
            event_pattern=events.EventPattern(
                source=["media-lake.prompts"],
                detail_type=[
                    "PromptVersionPublished",
                    "PromptVersionDeprecated",
                    "PromptArchived",
                    "PromptRestored",
                ],
            ),
        )
        self._props.agents_table.grant_read_write_data(fn.function)
        return fn

    def _create_delegation_worker(self) -> PythonLambdaConstruct:
        """Invokes a delegated child's IAM-inbound runtime on ``live``.

        HEAVY, because the invoke returns when the child ends, which its 840 s
        deadline bounds. One message per invocation.
        """
        fn = self._worker(
            "DelegationWorkerFn",
            "delegation_worker",
            "agents-delegation-worker",
            "Starts a delegated child run on the IAM-inbound runtime",
            env={"WORKFLOW_RUNTIME_ARN": self._props.workflow_runtime.agent_runtime_arn},
            profile=LambdaProfiles.HEAVY,
        )
        fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self.delegation_queue.queue, batch_size=1, report_batch_item_failures=True
            )
        )
        self._props.workflow_runtime.grant_invoke(fn.function)
        for runtime in self._props.extra_task_runtimes:
            runtime.grant_invoke(fn.function)
        self._props.agents_table.grant_read_write_data(fn.function)
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="DelegationWorkerIndexes",
                actions=["dynamodb:Query"],
                resources=[f"{self._props.agents_table.table_arn}/index/*"],
            )
        )
        return fn

    def _create_resume_worker(self) -> PythonLambdaConstruct:
        fn = self._worker(
            "ResumeWorkerFn",
            "resume_worker",
            "agents-resume-worker",
            "Re-invokes a paused non-chat run on the IAM-inbound runtime's live endpoint",
            env={"WORKFLOW_RUNTIME_ARN": self._props.workflow_runtime.agent_runtime_arn},
        )
        fn.function.add_event_source(
            lambda_events.SqsEventSource(
                self.resume_queue.queue, batch_size=10, report_batch_item_failures=True
            )
        )
        self._props.workflow_runtime.grant_invoke(fn.function)
        for runtime in self._props.extra_task_runtimes:
            runtime.grant_invoke(fn.function)
        # The run's pinned runtime is on its row (``stream.runtimeArn``): find the
        # run through the run index, then read it. Reads only.
        fn.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ReadPinnedRun",
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[
                    self._props.agents_table.table_arn,
                    f"{self._props.agents_table.table_arn}/index/*",
                ],
            )
        )
        return fn


__all__ = ["AgentsFabricWorkers", "AgentsFabricWorkersProps"]
