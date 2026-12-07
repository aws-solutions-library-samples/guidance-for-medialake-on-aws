"""Durable handoff from an EventBridge rule to a Lambda, through a managed queue.

This is the reference implementation of the *Durable Event Handoff* design:
a classic EventBridge
rule delivers to one standard SQS queue per consumer, and the consumer's Lambda
reads it through an event-source mapping with partial-batch reporting.

Why a queue and not a direct Lambda target:

* **Both failure layers land somewhere replayable.** A direct target has two
  independent loss points — EventBridge could not invoke the function (target
  DLQ territory), and the function was invoked and then failed (Lambda async
  destination territory) — and the platform's failed-message inbox cannot
  replay the second kind at all. With a queue in between, an event EventBridge
  could not deliver to the queue goes to the queue's DLQ via the rule target's
  dead-letter config, and a record the Lambda could not process goes to the
  SAME DLQ via the queue's redrive policy. Both carry the original envelope and
  both replay to the main queue.
* **Backpressure.** The queue absorbs a burst; ``max_concurrency`` bounds how
  hard the consumer can hit DynamoDB, the directory, or the bus.
* **Partial failure.** ``ReportBatchItemFailures`` retries only the record that
  failed, so one poison event does not re-deliver its nine batch-mates.

The queue is a ``ManagedQueue``: encrypted, TLS-only, tagged for discovery, with
a depth alarm and the platform escalator attached to its DLQ. Nothing here can
be built without a dead-letter queue, which is the point.

The handler contract this construct assumes (see ``bridge_common`` in the
notifications domain): the function returns ``batchItemFailures`` for records
it could not process, raises on a failure that must retry the batch, and
refuses (does not raise on) a record that can never succeed.

**EventsV2.** Where the Region has the V2 bus and the pattern's events are
published to it (``routes_through_v2``), the queue is fed by a V2 subscriber
(``V2QueueSubscription``) instead of a classic rule, and no classic rule is
created: the V2 → classic bridge would otherwise deliver every event twice.
The SQS body is the same classic envelope either way. ``fifo=True`` makes the
queue FIFO and the subscriber ordered per event group; the handler must then
stop each group at its first failure (``shared_utilities.fifo_batch``). In a
Region without V2 a FIFO queue is fed by the classic rule with one constant
group, which is ordered but serial.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as lambda_events

from constants import PlatformObservability

from .._cdk import Construct
from ..core import ManagedQueue, ManagedQueueProps, ObservabilityWiring
from .eventsv2 import v2_bus_arn_for
from .eventsv2_subscription import V2QueueSubscription, V2QueueSubscriptionProps, routes_through_v2


@dataclass
class BufferedSubscriptionProps:
    """Properties for :class:`BufferedSubscription`.

    Attributes:
        name: Logical queue name without prefix/environment (``notification-router``).
        environment: Deployment environment.
        resource_prefix: Resource prefix from config.
        domain: Owning domain, recorded as a discovery tag on the queues.
        event_bus: The bus the rule attaches to.
        event_pattern: What the rule matches.
        function: The consumer. Its timeout drives the queue's visibility timeout.
        observability: Alarm topic + escalator ARN (``import_observability``).
        batch_size: Records per invocation. Default 10, the SQS maximum per poll.
        max_batching_window: How long to wait to fill a batch. Default 0.
        max_concurrency: Upper bound on concurrent consumer invocations, so a burst
            cannot overload a downstream dependency. ``None`` leaves it unbounded.
        retention_period: Main-queue retention. Default 4 days, well above the
            retry window, so an outage longer than the retry policy still holds
            the events for operator recovery.
        max_receive_count: Deliveries before a record is dead-lettered. Default 5.
        rule_retry_attempts: EventBridge→queue delivery retries. Default 185 (the
            classic maximum; a queue almost never refuses a send).
        rule_max_event_age: EventBridge→queue maximum event age. Default 24 h.
        fifo: FIFO queue, ordered per event group (see the module docstring).
        use_events_v2: Feed the queue from the V2 bus where it applies. Set False
            for a consumer of a bus other than the app bus.
    """

    name: str
    environment: str
    resource_prefix: str
    domain: str
    event_bus: events.IEventBus
    event_pattern: events.EventPattern
    function: lambda_.IFunction
    observability: ObservabilityWiring
    batch_size: int = 10
    max_batching_window: Duration | None = None
    max_concurrency: int | None = None
    retention_period: Duration = field(default_factory=lambda: Duration.days(4))
    max_receive_count: int = 5
    rule_retry_attempts: int = 185
    rule_max_event_age: Duration = field(default_factory=lambda: Duration.hours(24))
    fifo: bool = False
    use_events_v2: bool = True


class BufferedSubscription(Construct):
    """EventBridge rule → ``ManagedQueue`` → Lambda event-source mapping."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: BufferedSubscriptionProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        # Visibility timeout must exceed the function timeout, and Lambda's SQS
        # poller recommends at least 6x so a slow batch is never redelivered
        # while still in flight. An imported function has no timeout; 60 s is the
        # notifications default and the floor here.
        fn_timeout = getattr(props.function, "timeout", None) or Duration.seconds(60)
        window = props.max_batching_window or Duration.seconds(0)
        visibility = Duration.seconds(6 * fn_timeout.to_seconds() + window.to_seconds())

        self._mq = ManagedQueue(
            self,
            "Queue",
            ManagedQueueProps(
                name=props.name,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain=props.domain,
                alarm_topic=props.observability.alarm_topic,
                escalator_function_arn=props.observability.escalator_function_arn,
                visibility_timeout=visibility,
                retention_period=props.retention_period,
                max_receive_count=props.max_receive_count,
                fifo=props.fifo,
                high_throughput_fifo=props.fifo,
            ),
        )

        # ``report_batch_item_failures=True`` is written literally (not via
        # **kwargs) so the platform invariant that scans for it can see it.
        props.function.add_event_source(
            lambda_events.SqsEventSource(
                self._mq.queue,
                batch_size=props.batch_size,
                max_batching_window=props.max_batching_window,
                max_concurrency=props.max_concurrency,
                report_batch_item_failures=True,
            )
        )

        # Backlog alarm on the MAIN queue. The two ManagedQueue alarms both start
        # from a dead letter, and a downstream outage produces none: records are
        # retried and held, which is correct, but silent. The dev drill (runbook
        # step 6) held 20 events for over three minutes with every alarm OK. Age
        # of the oldest message is the one signal that rises through an outage
        # whether the records are visible or in flight; it is also the design's
        # named lead indicator for the 60 s delivery objective. Missing data is
        # not breaching: SQS publishes no age for an empty queue.
        self._backlog_alarm = cloudwatch.Alarm(
            self,
            "BacklogAgeAlarm",
            alarm_name=f"{props.resource_prefix}-{props.environment}-{props.name}-backlog-age",
            alarm_description=(
                f"Events have been waiting on {props.resource_prefix}-{props.environment}-"
                f"{props.name} for more than "
                f"{PlatformObservability.BACKLOG_AGE_ALARM_SECONDS}s. The consumer is "
                "stalled or a dependency is down; records are held, not lost. Check "
                "the consumer function's Errors/Throttles and its dependencies."
            ),
            metric=self._mq.queue.metric_approximate_age_of_oldest_message(
                period=Duration.minutes(1), statistic="Maximum"
            ),
            threshold=PlatformObservability.BACKLOG_AGE_ALARM_SECONDS,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=PlatformObservability.BACKLOG_AGE_EVALUATION_PERIODS,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._backlog_alarm.add_alarm_action(
            cloudwatch_actions.SnsAction(props.observability.alarm_topic)
        )

        # The rule delivers to the queue. Its dead-letter config is the SAME DLQ
        # the queue redrives into, so a transport failure (EventBridge could not
        # send) and a processing failure (Lambda could not apply) land together,
        # both as the original envelope, both replayable to the main queue. The
        # escalator tells them apart by EventBridge's RULE_ARN/ERROR_CODE message
        # attributes, which only a transport failure carries.
        self._rule: events.Rule | None = None
        self._v2: V2QueueSubscription | None = None
        bus_arn = (
            v2_bus_arn_for(
                self, resource_prefix=props.resource_prefix, environment=props.environment
            )
            if props.use_events_v2 and routes_through_v2(props.event_pattern, self)
            else None
        )
        if bus_arn is not None:
            self._v2 = V2QueueSubscription(
                self,
                "V2",
                V2QueueSubscriptionProps(
                    name=props.name,
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    domain=props.domain,
                    bus_arn=bus_arn,
                    event_pattern=props.event_pattern,
                    queue=self._mq.queue,
                    fifo=props.fifo,
                    observability=props.observability,
                ),
            )
            return

        self._rule = events.Rule(
            self,
            "Rule",
            event_bus=props.event_bus,
            event_pattern=props.event_pattern,
            targets=[
                targets.SqsQueue(
                    self._mq.queue,
                    dead_letter_queue=self._mq.dlq,
                    retry_attempts=props.rule_retry_attempts,
                    max_event_age=props.rule_max_event_age,
                    # Classic delivers to a FIFO queue with one constant group.
                    message_group_id=props.name if props.fifo else None,
                )
            ],
        )

    @property
    def queue(self):
        """The main queue the rule delivers to."""
        return self._mq.queue

    @property
    def dlq(self):
        """The shared transport + processing dead-letter queue."""
        return self._mq.dlq

    @property
    def backlog_alarm(self) -> cloudwatch.Alarm:
        """Age-of-oldest-message alarm on the main queue (a stalled consumer)."""
        return self._backlog_alarm

    @property
    def rule(self) -> events.Rule | None:
        """The classic EventBridge rule, or ``None`` when a V2 subscriber feeds the queue."""
        return self._rule

    @property
    def v2_subscription(self) -> V2QueueSubscription | None:
        """The V2 subscriber feeding the queue, or ``None`` on the classic path."""
        return self._v2

    @property
    def managed_queue(self) -> ManagedQueue:
        """The underlying managed queue (alarm, escalation, grants)."""
        return self._mq
