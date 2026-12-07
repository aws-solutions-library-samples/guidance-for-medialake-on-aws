"""The DLQ escalator Lambda and its permissions.

One function consumes every dead-letter queue in the platform. Before this, all 27
had zero consumers, and the reason was structural rather than negligent: a
per-domain escalator is 22 Lambdas, 22 sets of IAM, and 22 opportunities to skip
the work — which is why 20 domains skipped it. Making it one function means the
next queue is watched by default.

**Why this lives in DataPlaneStack.** The escalator reads the failed-message store,
which DataPlaneStack owns, and DataPlaneStack also owns the Neptune queues, whose
dead-letter queues need to attach to the escalator. Putting the function anywhere
downstream of DataPlaneStack would make those two facts a dependency cycle. It is
not a stateful resource, so it is a slight stretch of the data tier's remit, and
the alternative is a stack that cannot deploy.

**Why the IAM is wildcarded.** The event source mappings are created in ~20
different service stacks, alongside the queues they read. CDK's usual
``grantConsumeMessages`` cannot help across a stack boundary — the escalator is an
imported ARN there, with no role to attach a policy to — so the permission has to be
granted here, once, against ``{prefix}-{env}-*``. That is a genuine widening
compared with per-queue grants, and it is the price of one consumer instead of
twenty-two. The queue names are prefix-scoped, so the blast radius is this
deployment's own queues.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import PlatformObservability

from .._cdk import Construct
from ..compute import LambdaFactory, LambdaFactoryProps
from ..compute.lambda_profiles import LambdaProfiles
from ..compute.python_lambda import PythonLambdaConstruct

__all__ = ["DlqEscalator", "DlqEscalatorProps"]

#: Cap on how many escalator containers can run at once.
#:
#: A dead-letter storm is exactly when this matters: 27 queues can fill
#: simultaneously during a downstream outage, and an unbounded escalator would scale
#: out to consume the account's concurrency, starving the very services that are
#: already struggling. Escalation is not latency-sensitive — nothing is waiting on a
#: record of work that has already failed — so bounding it is free, and 10 is enough
#: to drain thousands of messages a minute.
_RESERVED_CONCURRENCY = 10


@dataclass
class DlqEscalatorProps:
    """Properties for :class:`DlqEscalator`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Resource prefix from config.
        dlq_events_table: The failed-message store to write to.
        event_bus: Bus for ``DlqEventEscalated``.
        log_retention: Log retention override.
    """

    environment: str
    resource_prefix: str
    dlq_events_table: dynamodb.ITable
    event_bus: events.IEventBus
    log_retention: logs.RetentionDays | None = None


class DlqEscalator(Construct):
    """The single consumer for every dead-letter queue in the platform."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: DlqEscalatorProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus.event_bus_name,
            ),
        )

        domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            # Underscore: the layer name must match the directory under
            # ``backend/src``, because the build derives one from the other.
            domain_name="platform_ops",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        self._function = factory.worker_function(
            "DlqEscalatorFn",
            function_name="dlq-escalator",
            entry="backend/src/platform_ops/workers/dlq_escalator",
            handler="handler.handler",
            profile=LambdaProfiles.BACKGROUND,
            domain_layer=domain_layer,
            description=(
                "DLQ escalator — records every dead-lettered message in the "
                "failed-message store before it can expire"
            ),
            environment_variables={
                "DLQ_EVENTS_TABLE": props.dlq_events_table.table_name,
            },
            reserved_concurrent_executions=_RESERVED_CONCURRENCY,
            log_retention=props.log_retention,
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )

        self._grant_permissions()
        self._publish_ssm_parameters()

    def _grant_permissions(self) -> None:
        props = self._props
        function = self._function.function
        stack = Stack.of(self)
        queue_wildcard = (
            f"arn:aws:sqs:{stack.region}:{stack.account}:"
            f"{props.resource_prefix}-{props.environment}-*"
        )

        props.dlq_events_table.grant_write_data(function)
        props.event_bus.grant_put_events_to(function)

        # Consume from every managed dead-letter queue in this deployment. Wildcarded
        # because the event source mappings are declared in ~20 other stacks where
        # this function is only an ARN — see the module docstring.
        function.add_to_role_policy(
            iam.PolicyStatement(
                sid="ConsumeManagedDeadLetterQueues",
                actions=[
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                    # Reading the queue's discovery tags is how the escalator knows
                    # which domain and replay target a record belongs to. Notably
                    # absent: sqs:GetQueueUrl. Queue URLs are derived from the ARN,
                    # so there is no lookup to permit.
                    "sqs:ListQueueTags",
                ],
                resources=[queue_wildcard],
            )
        )

    def _publish_ssm_parameters(self) -> None:
        props = self._props
        ssm.StringParameter(
            self,
            "DlqEscalatorArnParam",
            parameter_name=PlatformObservability.SSMPaths.escalator_function_arn(
                props.resource_prefix, props.environment
            ),
            string_value=self._function.function.function_arn,
            description="DLQ escalator Lambda ARN — the event source target for every managed DLQ",
        )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def function(self) -> lambda_.IFunction:
        """The escalator function."""
        return self._function.function

    @property
    def function_arn(self) -> str:
        """The ARN service stacks target from their event source mappings.

        DataPlaneStack's own queues use this directly; every other stack reads the
        same value from SSM via ``constructs.core.import_escalator_arn``.
        """
        return self._function.function.function_arn
