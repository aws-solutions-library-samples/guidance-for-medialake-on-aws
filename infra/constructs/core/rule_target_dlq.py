"""Dead-letter queues for EventBridge rule targets.

An EventBridge target that fails after its retries is dropped without a trace
unless the target names a dead-letter queue. This factory gives every rule
target in a stack one KMS-encrypted queue, the retry policy the platform uses,
and the age and escalation alarms that :class:`ManagedDeadLetterQueue` already
carries.

EventBridge cannot deliver to a queue encrypted with the AWS-managed
``alias/aws/sqs`` key (its key policy cannot be edited), so the queues use a
customer-managed key whose policy admits the EventBridge service principal and,
for the DLQ escalator and operators redriving messages, same-account callers
that reach the key through SQS.
"""

from __future__ import annotations

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_sns as sns

from .._cdk import Construct
from .managed_queue import ManagedDeadLetterQueue, ManagedDeadLetterQueueProps

__all__ = ["RULE_TARGET_MAX_EVENT_AGE", "RULE_TARGET_RETRY_ATTEMPTS", "RuleTargetDlqs"]

#: Delivery attempts after the first before EventBridge dead-letters the event.
RULE_TARGET_RETRY_ATTEMPTS = 4
#: How long EventBridge keeps retrying one event.
RULE_TARGET_MAX_EVENT_AGE = Duration.hours(2)


class RuleTargetDlqs(Construct):
    """One customer-managed key plus a factory for per-target dead-letter queues."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        environment: str,
        resource_prefix: str,
        domain: str,
        alarm_topic: sns.ITopic | None,
        escalator_function_arn: str | None,
        removal_policy: RemovalPolicy = RemovalPolicy.DESTROY,
    ) -> None:
        super().__init__(scope, construct_id)
        self._environment = environment
        self._resource_prefix = resource_prefix
        self._domain = domain
        self._alarm_topic = alarm_topic
        self._escalator_function_arn = escalator_function_arn
        self._removal_policy = removal_policy
        stack = Stack.of(self)

        self._key = kms.Key(
            self,
            "Key",
            enable_key_rotation=True,
            removal_policy=removal_policy,
            description=f"{resource_prefix}-{environment} {domain} EventBridge target DLQs",
        )
        self._key.add_to_resource_policy(
            iam.PolicyStatement(
                sid="EventBridgeDeadLetterDelivery",
                principals=[iam.ServicePrincipal("events.amazonaws.com")],
                actions=["kms:GenerateDataKey*", "kms:Decrypt"],
                resources=["*"],
                conditions={"StringEquals": {"aws:SourceAccount": stack.account}},
            )
        )
        self._key.add_to_resource_policy(
            iam.PolicyStatement(
                sid="SameAccountThroughSqs",
                principals=[iam.AnyPrincipal()],
                actions=["kms:Decrypt", "kms:GenerateDataKey*"],
                resources=["*"],
                conditions={
                    "StringEquals": {
                        "kms:CallerAccount": stack.account,
                        "kms:ViaService": f"sqs.{stack.region}.amazonaws.com",
                    }
                },
            )
        )

    @property
    def key(self) -> kms.IKey:
        """The key the queues are encrypted with."""
        return self._key

    def create(self, construct_id: str, name: str) -> ManagedDeadLetterQueue:
        """Create a KMS-encrypted DLQ named ``name`` (``-dlq`` is appended)."""
        return ManagedDeadLetterQueue(
            self,
            construct_id,
            ManagedDeadLetterQueueProps(
                name=name,
                environment=self._environment,
                resource_prefix=self._resource_prefix,
                domain=self._domain,
                alarm_topic=self._alarm_topic,
                escalator_function_arn=self._escalator_function_arn,
                encryption_key=self._key,
                removal_policy=self._removal_policy,
            ),
        )
