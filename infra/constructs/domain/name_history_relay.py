"""Name-history relay — announces an owner table's ``NAMEREV#`` / ``TOMBSTONE#`` rows.

Every owner service that keeps a display-name timeline (prompts, pipelines,
schema, …) writes its history rows in the same DynamoDB transaction as the
rename or delete (``shared_utilities.name_history``). This construct attaches one
small worker to the table's stream that turns those rows into ``ResourceRenamed``
/ ``ResourceDeleted`` EventBridge events with deterministic event ids.

Why a dedicated worker rather than a line in the service's existing stream
indexer: the indexer's failure policy is "log and move on" (a search document can
be rebuilt by a reindex), whereas a lost rename announcement is exactly what this
path exists to prevent — so this worker reports partial batch failures, retries,
and lands exhausted batches on its own DLQ.

Usage::

    NameHistoryRelay(
        self, "PromptsNameHistoryRelay",
        NameHistoryRelayProps(
            factory=self._factory, table=prompts_table, domain="prompts",
            entry="backend/src/prompts/workers/name_history_relay",
            domain_layer=..., environment=..., resource_prefix=..., event_bus_name=...,
            alarm_topic=..., escalator_function_arn=..., removal_policy=...),
    )

The table must have a stream (``NEW_AND_OLD_IMAGES`` or ``NEW_IMAGE``).
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events
from aws_cdk import aws_sns as sns

from .._cdk import Construct
from ..compute import LambdaFactory
from ..core import ManagedDeadLetterQueue, ManagedDeadLetterQueueProps


@dataclass(frozen=True)
class NameHistoryRelayProps:
    factory: LambdaFactory
    table: dynamodb.ITable
    domain: str
    entry: str
    environment: str
    resource_prefix: str
    event_bus_name: str
    alarm_topic: sns.ITopic
    escalator_function_arn: str | None = None
    domain_layer: lambda_.ILayerVersion | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class NameHistoryRelay(Construct):
    """One stream consumer per owner table that announces committed name history."""

    def __init__(self, scope: Construct, construct_id: str, props: NameHistoryRelayProps) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)

        # The physical name carries the DOMAIN: every owner table gets one relay and
        # the factory otherwise names the function after the construct id alone, so
        # two services using the same id would claim one Lambda name in one account.
        self.function = props.factory.worker_function(
            f"{construct_id}Fn",
            function_name=f"{props.domain}-name-history-relay",
            entry=props.entry,
            handler="handler.handler",
            domain_layer=props.domain_layer,
            description=(
                f"Announces {props.domain} NAMEREV#/TOMBSTONE# rows as "
                "ResourceRenamed/ResourceDeleted events"
            ),
            exclude=["**/__pycache__", "**/*.pyc", "**/tests/**", "domain/**", "infra/**"],
        )
        self.function.function.add_to_role_policy(
            iam.PolicyStatement(
                sid="AllowNameHistoryPublish",
                actions=["events:PutEvents"],
                resources=[
                    f"arn:aws:events:{stack.region}:{stack.account}:event-bus/{props.event_bus_name}"
                ],
            )
        )

        # A stream mapping with retries and no on_failure DROPS exhausted batches
        # (tests/test_stream_dlq_invariant.py). A dropped batch here is a rename
        # nobody downstream ever hears about.
        self.dlq = ManagedDeadLetterQueue(
            self,
            "Dlq",
            ManagedDeadLetterQueueProps(
                name=f"{props.domain}-name-history-relay",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain=props.domain,
                alarm_topic=props.alarm_topic,
                escalator_function_arn=props.escalator_function_arn,
                removal_policy=props.removal_policy,
            ),
        ).dlq

        self.function.function.add_event_source(
            lambda_events.DynamoEventSource(
                props.table,
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=50,
                retry_attempts=5,
                bisect_batch_on_error=True,
                report_batch_item_failures=True,
                on_failure=lambda_events.SqsDlq(self.dlq),
                # Only the history rows; the owner's other items never reach the worker.
                filters=[
                    lambda_.FilterCriteria.filter(
                        {
                            "eventName": lambda_.FilterRule.is_equal("INSERT"),
                            "dynamodb": {
                                "NewImage": {
                                    # Raw pattern: FilterRule.or_ only composes equality
                                    # rules, and a prefix OR is what we need.
                                    "SK": {"S": [{"prefix": "NAMEREV#"}, {"prefix": "TOMBSTONE#"}]}
                                }
                            },
                        }
                    )
                ],
            )
        )
