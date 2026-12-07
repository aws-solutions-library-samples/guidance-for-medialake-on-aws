"""A domain's transactional event outbox: table, sweep worker, schedule and alarms.

``shared_utilities.outbox`` records a domain's events in the same DynamoDB transaction
as the change they announce; this is the infrastructure that goes with it, one per
domain, because a domain never writes another domain's table:

* the ``{prefix}-{env}-{name}`` table (PK/SK, TTL ``ttl`` as a backstop, no stream);
* a sweep worker every minute that publishes what writers recorded but did not publish;
* three alarms on the sweep's metrics (stuck rows, pending age over 15 minutes, sweep
  errors), dimension ``service=<metrics_service>``;
* ``OUTBOX_TABLE_NAME`` for the writers (:meth:`grant_writer`).

Runbook: ``openwiki/runbooks/runbook-asset-outbox.md`` (the same mechanism per domain).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as events_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns

from constructs._cdk import Construct

#: ``shared_utilities.outbox.OUTBOX_TABLE_ENV``.
OUTBOX_TABLE_ENV = "OUTBOX_TABLE_NAME"
#: ``shared_utilities.outbox.STUCK_ATTEMPTS``.
STUCK_ATTEMPTS = 10
METRIC_NAMESPACE = "MediaLake"
PENDING_AGE_ALARM_SECONDS = 15 * 60


@dataclass
class EventOutboxProps:
    #: Logical table name, e.g. ``asset-outbox`` (physical ``{prefix}-{env}-{name}``).
    name: str
    environment: str
    resource_prefix: str
    #: The domain's customer-managed key, or ``None`` for AWS-managed encryption (match
    #: the domain's own tables).
    encryption_key: kms.IKey | None
    removal_policy: RemovalPolicy
    #: The domain's LambdaFactory, layer and sweep worker entry (``.../workers/outbox_sweep``).
    factory: Any
    sweep_entry: str
    domain_layer: lambda_.ILayerVersion | None
    #: ``Metrics(service=...)`` of the sweep worker; the alarms' dimension.
    metrics_service: str
    event_bus_name: str
    alarm_topic: sns.ITopic
    sweep_environment: dict[str, str] = field(default_factory=dict)
    sweep_exclude: list[str] = field(default_factory=list)
    sweep_role: iam.IRole | None = None


class EventOutbox(Construct):
    def __init__(self, scope: Construct, construct_id: str, *, props: EventOutboxProps) -> None:
        super().__init__(scope, construct_id)
        from constructs.data.tables import DynamoDBTable, DynamoDBTableProps, EncryptionType

        self.table: dynamodb.ITable = DynamoDBTable(
            self,
            "Table",
            props=DynamoDBTableProps(
                table_name=props.name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                time_to_live_attribute="ttl",
                encryption_type=(
                    EncryptionType.CUSTOMER_MANAGED
                    if props.encryption_key is not None
                    else EncryptionType.AWS_MANAGED
                ),
                encryption_key=props.encryption_key,
                removal_policy=props.removal_policy,
            ),
        ).table

        # Named from the outbox (e.g. AssetOutboxSweepFn): the factory names the
        # function's alarms from this id, and two stacks' "SweepFn" alarms would clash.
        sweep_id = "".join(part.capitalize() for part in props.name.split("-")) + "SweepFn"
        sweep_fn = props.factory.worker_function(
            sweep_id,
            execution_role=props.sweep_role,
            entry=props.sweep_entry,
            handler="handler.handler",
            description=f"{props.name} sweep: publishes recorded events their writer did not",
            domain_layer=props.domain_layer,
            environment_variables={
                **props.sweep_environment,
                OUTBOX_TABLE_ENV: self.table.table_name,
            },
            exclude=props.sweep_exclude,
        )
        self.sweep_function = sweep_fn.function
        self.table.grant_read_write_data(sweep_fn.function)
        events.EventBus.from_event_bus_name(self, "Bus", props.event_bus_name).grant_put_events_to(
            sweep_fn.function
        )
        events.Rule(
            self,
            "SweepSchedule",
            schedule=events.Schedule.rate(Duration.minutes(1)),
            targets=[events_targets.LambdaFunction(sweep_fn.function)],
        )

        def metric(name: str, statistic: str) -> cloudwatch.Metric:
            return cloudwatch.Metric(
                namespace=METRIC_NAMESPACE,
                metric_name=name,
                dimensions_map={"service": props.metrics_service},
                period=Duration.minutes(5),
                statistic=statistic,
            )

        alarms = (
            (
                "StuckAlarm",
                "stuck",
                f"An event recorded in {props.name} has failed to publish {STUCK_ATTEMPTS} "
                "times, or its row cannot be read. Its consumers have not seen that change. "
                "See runbook-asset-outbox.",
                metric("OutboxStuck", "Maximum"),
                1,
            ),
            (
                "PendingAgeAlarm",
                "pending-age",
                f"The oldest unpublished event in {props.name} is over 15 minutes old: the "
                "bus keeps refusing it. See runbook-asset-outbox.",
                metric("OutboxOldestPendingSeconds", "Maximum"),
                PENDING_AGE_ALARM_SECONDS,
            ),
            (
                "SweepErrorsAlarm",
                "sweep-errors",
                f"The {props.name} sweep could not read part of the outbox or reach the bus. "
                "See its logs.",
                metric("OutboxSweepErrors", "Sum"),
                1,
            ),
        )
        for construct_id_, suffix, description, alarm_metric, threshold in alarms:
            alarm = cloudwatch.Alarm(
                self,
                construct_id_,
                alarm_name=f"{props.resource_prefix}-{props.environment}-{props.name}-{suffix}",
                alarm_description=description,
                metric=alarm_metric,
                threshold=threshold,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(props.alarm_topic))

    def grant_writer(self, function: lambda_.IFunction) -> None:
        """A function that records events with its writes and clears published ones."""
        self.table.grant_read_write_data(function)
