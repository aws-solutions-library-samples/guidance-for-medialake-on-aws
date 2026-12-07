"""Managed SQS queues — discoverable, alarmed, and impossible to leave unwatched.

Before this construct, every queue in the platform was hand-rolled: 27 dead-letter
queues declared inline across 15 files, **none** with a consumer and 22 with no
alarm. A message that exhausted its retries sat in a DLQ for 14 days and then
expired, with no record that it had ever existed and no way to recover it. Nothing
was wrong with any individual declaration; the problem was that watching a DLQ was
an optional extra step, and an optional step gets skipped 22 times out of 27.

So this construct inverts the default. Creating a queue through it necessarily
produces:

* **a depth alarm** on the dead-letter queue, wired to the platform alarm topic —
  because the alarm is created by the same call that creates the queue, it cannot
  be forgotten;
* **discovery tags**, so the observability read path finds the queue with one
  ``resourcegroupstaggingapi`` call and newly deployed queues appear with no code
  change anywhere;
* **a replay-target tag** on the DLQ, which is what lets a failed message be
  replayed with no per-domain code: the escalator copies the tag onto the stored
  item, so the item knows its own way home.

A CI lint blocks ``sqs.DeadLetterQueue`` outside this module, which is what keeps
the invariant true rather than merely true today.

Two shapes, because the platform has two kinds of dead-letter queue and they need
different replay handling:

:class:`ManagedQueue`
    A main queue with an SQS redrive policy to its own DLQ. Replaying means
    sending the message back to the main queue.

:class:`ManagedDeadLetterQueue`
    A standalone DLQ used as a **Lambda async failure destination** — there is no
    partner queue, so there is nothing to send a message "back" to. Replaying
    means re-invoking the function. Six of these exist (deprovision, permissions
    provisioning, teams, audit deprovision, review indexer), and they were the
    least-watched queues in the platform precisely because they do not look like
    queues.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration, RemovalPolicy, Tags
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

from constants import PlatformObservability

from .._cdk import Construct

__all__ = [
    "ManagedDeadLetterQueue",
    "ManagedDeadLetterQueueProps",
    "ManagedQueue",
    "ManagedQueueProps",
    "ObservabilityWiring",
    "import_alarm_topic",
    "import_escalator_arn",
    "import_observability",
]


def import_alarm_topic(
    scope: Construct,
    construct_id: str,
    *,
    resource_prefix: str,
    environment: str,
) -> sns.ITopic:
    """Import the platform alarm topic CoreStack publishes.

    Every stack that owns a managed queue needs this topic, and importing it from
    SSM rather than passing the construct across stacks avoids making CoreStack a
    build-time dependency of all ~20 service stacks — which would serialise
    deployment and couple unrelated tiers.

    Call once per stack and share the result across that stack's queues; each call
    creates its own SSM lookup and imported-topic construct.
    """
    topic_arn = ssm.StringParameter.value_for_string_parameter(
        scope,
        PlatformObservability.SSMPaths.alarm_topic_arn(resource_prefix, environment),
    )
    return sns.Topic.from_topic_arn(scope, construct_id, topic_arn)


def import_escalator_arn(
    scope: Construct,
    *,
    resource_prefix: str,
    environment: str,
) -> str:
    """Read the DLQ escalator's ARN from SSM.

    Returned as a plain string rather than an ``IFunction`` deliberately. The only
    use is naming an event source mapping's target, and an imported function would
    invite ``grant``-style calls that silently do nothing on an imported role — see
    :func:`_add_escalation`.
    """
    return ssm.StringParameter.value_for_string_parameter(
        scope,
        PlatformObservability.SSMPaths.escalator_function_arn(resource_prefix, environment),
    )


@dataclass(frozen=True)
class ObservabilityWiring:
    """The two platform dependencies every managed queue needs.

    Attributes:
        alarm_topic: Where the dead-letter depth alarm publishes.
        escalator_function_arn: The consumer for the dead-letter queue.
    """

    alarm_topic: sns.ITopic
    escalator_function_arn: str


def import_observability(
    scope: Construct,
    construct_id: str = "PlatformObservabilityWiring",
    *,
    resource_prefix: str,
    environment: str,
) -> ObservabilityWiring:
    """Resolve the alarm topic and the escalator ARN together, once per stack.

    They travel as a pair because a managed queue is only fully watched when it has
    both: the alarm says something is stuck, the escalator preserves what. Resolving
    them in one call rather than two also means one SSM lookup pair per stack instead
    of one per queue — and the earlier per-queue pattern was already creating a
    separate imported-topic construct for every queue that used it.

    Both come from SSM rather than cross-stack construct references so that neither
    CoreStack nor DataPlaneStack becomes a build-time dependency of all ~20 service
    stacks, which would serialise deployment across unrelated tiers.
    """
    return ObservabilityWiring(
        alarm_topic=import_alarm_topic(
            scope,
            construct_id,
            resource_prefix=resource_prefix,
            environment=environment,
        ),
        escalator_function_arn=import_escalator_arn(
            scope,
            resource_prefix=resource_prefix,
            environment=environment,
        ),
    )


def _fifo_suffix(name: str, fifo: bool) -> str:
    """Append ``.fifo`` when required. SQS rejects a FIFO queue without it."""
    if not fifo:
        return name
    return name if name.endswith(".fifo") else f"{name}.fifo"


def _alarm_name(queue_name: str) -> str:
    """Alarm names mirror the queue name so an alarm is traceable to its queue."""
    return f"{queue_name.removesuffix('.fifo')}-depth"


def _apply_common_tags(
    scope: Construct,
    *,
    role: str,
    domain: str,
) -> None:
    """Tag a queue for discovery. See :class:`PlatformObservability` for the scheme."""
    tags = Tags.of(scope)
    tags.add(PlatformObservability.TAG_MANAGED, "true")
    tags.add(PlatformObservability.TAG_ROLE, role)
    tags.add(PlatformObservability.TAG_DOMAIN, domain)


def _add_escalation(
    scope: Construct,
    construct_id: str,
    *,
    dlq: sqs.IQueue,
    escalator_function_arn: str | None,
    fifo: bool = False,
) -> lambda_.CfnEventSourceMapping | None:
    """Point the DLQ escalator at this dead-letter queue.

    This is the line that turns 27 unwatched queues into 27 watched ones. Without a
    consumer, a dead-lettered message sits for 14 days and then expires with no
    record; with one, it is copied to the failed-message store on arrival.

    Deliberately the **L1** ``CfnEventSourceMapping`` rather than
    ``function.add_event_source(SqsEventSource(...))``. The escalator lives in
    DataPlaneStack and this queue usually does not, so the L2 path would need an
    imported ``IFunction`` — and an imported function has no role, so the
    ``grantConsumeMessages`` that ``SqsEventSource`` performs would silently do
    nothing. That is the worst kind of failure here: a mapping that synthesizes
    cleanly, deploys, and never receives a message because the consumer cannot read
    the queue. Naming the ARN directly makes it obvious that the permission is
    granted centrally on the escalator instead.

    ``ReportBatchItemFailures`` matters as much as the mapping itself: without it one
    unwritable record forces redelivery of its whole batch indefinitely and the queue
    stops draining behind it.
    """
    if not escalator_function_arn:
        return None

    kwargs: dict = {
        "function_name": escalator_function_arn,
        "event_source_arn": dlq.queue_arn,
        "batch_size": PlatformObservability.ESCALATOR_BATCH_SIZE,
        "function_response_types": ["ReportBatchItemFailures"],
    }
    # A batching window is not permitted on a FIFO event source — Lambda rejects the
    # mapping outright with "Batching window is not supported for FIFO queues". FIFO
    # delivery is already serialised per message group, so the window would buy
    # nothing anyway; the batch size alone does the amortising.
    if not fifo:
        kwargs["maximum_batching_window_in_seconds"] = (
            PlatformObservability.ESCALATOR_BATCHING_WINDOW_SECONDS
        )

    return lambda_.CfnEventSourceMapping(scope, construct_id, **kwargs)


def _add_depth_alarm(
    scope: Construct,
    construct_id: str,
    *,
    dlq: sqs.IQueue,
    queue_name: str,
    alarm_topic: sns.ITopic | None,
) -> cloudwatch.Alarm:
    """Alarm when a message has been sitting in a dead-letter queue.

    This is the BACKSTOP for the escalator itself being down, so it must fire on
    a message the escalator is failing to drain. It watches
    ``ApproximateAgeOfOldestMessage``, not ``ApproximateNumberOfMessagesVisible``:
    the dev drill (runbook step 7) stopped the escalator and dead-lettered a
    record, and the visible count stayed 0 for ten minutes while the record sat
    there — Lambda's poller keeps RECEIVING the message even when every invoke is
    throttled, so it is in flight (``NotVisible``) until the visibility timeout,
    then received again. Age of the oldest message climbs regardless of which of
    the two states the message is in, which is what "stuck" means.

    The threshold is the escalator DLQ visibility timeout plus a short grace: a
    message older than that has survived at least one full receive cycle without
    being deleted, i.e. the escalator took it and did not store it. The
    escalator stores a record in seconds when healthy, so a healthy queue never
    gets near the threshold. ``TREAT_MISSING_DATA.NOT_BREACHING`` is correct —
    SQS publishes no age datapoint for an empty queue, and empty is fine.
    """
    age_threshold_seconds = (
        PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
        + PlatformObservability.DLQ_STUCK_GRACE_SECONDS
    )
    alarm = cloudwatch.Alarm(
        scope,
        construct_id,
        alarm_name=_alarm_name(queue_name),
        alarm_description=(
            f"A message has been stuck in {queue_name} for more than "
            f"{age_threshold_seconds}s: the escalator is not draining it. Check the "
            "dlq-escalator function (throttles, errors, concurrency), then inspect "
            "the queue from Platform > Observability."
        ),
        metric=dlq.metric_approximate_age_of_oldest_message(
            period=Duration.seconds(PlatformObservability.DLQ_ALARM_PERIOD_SECONDS),
            statistic="Maximum",
        ),
        threshold=age_threshold_seconds,
        comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluation_periods=PlatformObservability.DLQ_ALARM_EVALUATION_PERIODS,
        treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
    )
    if alarm_topic is not None:
        alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))
    return alarm


def _add_escalation_alarm(
    scope: Construct,
    construct_id: str,
    *,
    domain: str,
    dlq_name: str,
    alarm_topic: sns.ITopic | None,
) -> cloudwatch.Alarm | None:
    """Alarm when the escalator records a failure from THIS queue.

    The depth alarm above samples ``ApproximateNumberOfMessagesVisible`` every
    five minutes, but the escalator drains a dead-lettered message into the
    failed-message store within seconds of arrival — so a failure can come and go
    between two samples and the depth alarm never fires (durable-event review
    DEH-009). The escalator's own ``DlqEventEscalatedByQueue`` metric is written
    on every escalation and dimensioned by queue, so it cannot be missed. Depth
    stays as the backstop for the escalator itself being down.

    No alarm is created without a topic to deliver to; an alarm nobody hears is
    the failure mode this construct exists to remove.
    """
    if alarm_topic is None:
        return None
    alarm = cloudwatch.Alarm(
        scope,
        construct_id,
        alarm_name=f"{dlq_name}-escalated",
        alarm_description=(
            f"A message from {dlq_name} was recorded in the failed-message store. "
            "Inspect it under Platform > Observability; replay or discard it."
        ),
        metric=cloudwatch.Metric(
            namespace=PlatformObservability.ESCALATOR_METRICS_NAMESPACE,
            metric_name=PlatformObservability.METRIC_DLQ_ESCALATED_BY_QUEUE,
            dimensions_map={"Domain": domain, "Queue": dlq_name},
            statistic="Sum",
            period=Duration.minutes(1),
        ),
        threshold=0,
        comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluation_periods=1,
        treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
    )
    alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))
    return alarm


@dataclass
class ManagedQueueProps:
    """Properties for :class:`ManagedQueue`.

    Attributes:
        name: Logical queue name, without prefix or environment. The physical names
            become ``{resource_prefix}-{environment}-{name}`` and ``…-{name}-dlq``.
        environment: Deployment environment.
        resource_prefix: Resource prefix from config.
        domain: Owning domain, recorded as a discovery tag so health is attributed
            to a service rather than to a queue name an operator has to decode.
        alarm_topic: Where the dead-letter alarm publishes. Optional only so a unit
            test can omit it; production callers always pass CoreStack's topic.
        max_receive_count: Deliveries before a message is dead-lettered.
        visibility_timeout: Main-queue visibility timeout. Must exceed the
            consumer's timeout or a slow message is delivered twice.
        retention_period: Main-queue retention. Deliberately *not* forced to a
            uniform value: some queues carry gauges that are worthless when stale
            and are correctly configured to expire in minutes.
        dlq_retention_period: Dead-letter retention. Defaults to the SQS maximum
            because a dead-letter message is evidence.
        fifo: Create FIFO queues. Both names get the required ``.fifo`` suffix.
        content_based_deduplication: FIFO deduplication from the message body.
        high_throughput_fifo: FIFO only. Deduplicate and rate-limit per message
            group instead of per queue, so many groups consume in parallel. Use it
            for queues fed with one group per aggregate; it changes in place.
        encryption: Server-side encryption. Defaults to SQS-managed; pass a
            different value only to use a customer-managed key.
        removal_policy: CDK removal policy for both queues.
        escalator_function_arn: The DLQ escalator to consume this dead-letter queue.
            Pass it and the queue gets a consumer; omit it and the queue is alarmed
            but its messages still expire unrecorded. Optional only because the
            construct's own unit tests have no escalator to point at — production
            callers always pass one, and a test pins that the mapping exists.
        extra_tags: Additional tags applied to both queues.
    """

    name: str
    environment: str
    resource_prefix: str
    domain: str
    alarm_topic: sns.ITopic | None = None
    max_receive_count: int = PlatformObservability.DEFAULT_MAX_RECEIVE_COUNT
    visibility_timeout: Duration | None = None
    retention_period: Duration | None = None
    dlq_retention_period: Duration | None = None
    fifo: bool = False
    content_based_deduplication: bool | None = None
    high_throughput_fifo: bool = False
    encryption: sqs.QueueEncryption | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    escalator_function_arn: str | None = None
    extra_tags: dict[str, str] = field(default_factory=dict)


class ManagedQueue(Construct):
    """A main queue plus its dead-letter queue, tagged for discovery and alarmed."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ManagedQueueProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        base = f"{props.resource_prefix}-{props.environment}-{props.name}"
        queue_name = _fifo_suffix(base, props.fifo)
        dlq_name = _fifo_suffix(f"{base}-dlq", props.fifo)

        dlq_retention = props.dlq_retention_period or Duration.days(
            PlatformObservability.DLQ_RETENTION_DAYS
        )

        # Encryption and TLS-only access are not options. Before this construct they
        # were set on 4 queues out of 60 — not because the other 56 were judged not
        # to need them, but because each declaration decided independently and most
        # never considered it. Same failure mode as the missing alarms, so the same
        # fix: the construct decides once.
        encryption = props.encryption or sqs.QueueEncryption.SQS_MANAGED

        dlq_kwargs: dict = {
            "queue_name": dlq_name,
            "retention_period": dlq_retention,
            "removal_policy": props.removal_policy,
            "encryption": encryption,
            "enforce_ssl": True,
            # Must be at least the escalator's function timeout or Lambda refuses the
            # event source mapping. See ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS.
            "visibility_timeout": Duration.seconds(
                PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            ),
        }
        if props.fifo:
            dlq_kwargs["fifo"] = True

        self._dlq = sqs.Queue(self, "Dlq", **dlq_kwargs)

        queue_kwargs: dict = {
            "queue_name": queue_name,
            "removal_policy": props.removal_policy,
            "encryption": encryption,
            "enforce_ssl": True,
            "dead_letter_queue": sqs.DeadLetterQueue(
                max_receive_count=props.max_receive_count,
                queue=self._dlq,
            ),
        }
        if props.visibility_timeout is not None:
            queue_kwargs["visibility_timeout"] = props.visibility_timeout
        if props.retention_period is not None:
            queue_kwargs["retention_period"] = props.retention_period
        if props.high_throughput_fifo and not props.fifo:
            raise ValueError(f"{props.name}: high_throughput_fifo needs fifo=True")
        if props.fifo:
            queue_kwargs["fifo"] = True
            if props.content_based_deduplication is not None:
                queue_kwargs["content_based_deduplication"] = props.content_based_deduplication
            if props.high_throughput_fifo:
                queue_kwargs["deduplication_scope"] = sqs.DeduplicationScope.MESSAGE_GROUP
                queue_kwargs["fifo_throughput_limit"] = sqs.FifoThroughputLimit.PER_MESSAGE_GROUP_ID

        self._queue = sqs.Queue(self, "Queue", **queue_kwargs)

        # Tags are applied per queue rather than to the construct scope so main and
        # DLQ can carry different role and replay-target values.
        _apply_common_tags(
            self._queue, role=PlatformObservability.TAG_ROLE_MAIN, domain=props.domain
        )
        _apply_common_tags(self._dlq, role=PlatformObservability.TAG_ROLE_DLQ, domain=props.domain)
        Tags.of(self._dlq).add(
            PlatformObservability.TAG_DLQ_KIND, PlatformObservability.DLQ_KIND_REDRIVE
        )
        # The DLQ records where a replayed message goes back to, so replay needs no
        # per-domain knowledge. Tag with the queue NAME, not the URL: a URL is a
        # CloudFormation Ref to the main queue, which already depends on the DLQ via
        # its redrive policy, so a URL tag makes the template undeployable with a
        # dependency cycle. The escalator resolves the name once via GetQueueUrl.
        Tags.of(self._dlq).add(PlatformObservability.TAG_REPLAY_TARGET, queue_name)

        for key, value in props.extra_tags.items():
            Tags.of(self._queue).add(key, value)
            Tags.of(self._dlq).add(key, value)

        self._alarm = _add_depth_alarm(
            self,
            "DlqDepthAlarm",
            dlq=self._dlq,
            queue_name=dlq_name,
            alarm_topic=props.alarm_topic,
        )
        self._escalation = _add_escalation(
            self,
            "DlqEscalation",
            dlq=self._dlq,
            escalator_function_arn=props.escalator_function_arn,
            fifo=props.fifo,
        )
        self._escalation_alarm = _add_escalation_alarm(
            self,
            "DlqEscalatedAlarm",
            domain=props.domain,
            dlq_name=dlq_name,
            alarm_topic=props.alarm_topic,
        )

    # -----------------------------------------------------------------
    # Properties
    # -----------------------------------------------------------------

    @property
    def queue(self) -> sqs.Queue:
        """The main queue."""
        return self._queue

    @property
    def escalation(self) -> lambda_.CfnEventSourceMapping | None:
        """The event source mapping feeding the escalator, if one was requested."""
        return self._escalation

    @property
    def dlq(self) -> sqs.Queue:
        """The dead-letter queue."""
        return self._dlq

    @property
    def alarm(self) -> cloudwatch.Alarm:
        """The dead-letter depth alarm."""
        return self._alarm

    @property
    def escalation_alarm(self) -> cloudwatch.Alarm | None:
        """The per-queue escalation-arrival alarm (``None`` without an alarm topic)."""
        return self._escalation_alarm

    @property
    def queue_url(self) -> str:
        return self._queue.queue_url

    @property
    def queue_arn(self) -> str:
        return self._queue.queue_arn

    # -----------------------------------------------------------------
    # Grants
    # -----------------------------------------------------------------

    def grant_consume(self, grantee: iam.IGrantable) -> iam.Grant:
        """Grant consume on the main queue."""
        return self._queue.grant_consume_messages(grantee)

    def grant_send(self, grantee: iam.IGrantable) -> iam.Grant:
        """Grant send on the main queue."""
        return self._queue.grant_send_messages(grantee)

    def grant_dlq_consume(self, grantee: iam.IGrantable) -> iam.Grant:
        """Grant consume on the dead-letter queue (for the escalator)."""
        return self._dlq.grant_consume_messages(grantee)


@dataclass
class ManagedDeadLetterQueueProps:
    """Properties for :class:`ManagedDeadLetterQueue`.

    Attributes:
        name: Logical name without prefix or environment. ``-dlq`` is appended if
            the name does not already end with it.
        environment: Deployment environment.
        resource_prefix: Resource prefix from config.
        domain: Owning domain, recorded as a discovery tag.
        alarm_topic: Where the depth alarm publishes.
        retention_period: Defaults to the SQS maximum.
        encryption: Server-side encryption. Defaults to SQS-managed.
        encryption_key: Customer-managed key. When set, ``encryption`` becomes
            ``KMS`` with this key (an EventBridge rule cannot deliver to a queue
            encrypted with the AWS-managed ``alias/aws/sqs`` key).
        removal_policy: CDK removal policy.
        dlq_kind: ``medialake:dlq-kind`` tag value. Defaults to ``lambda-failure``;
            an EventsV2 subscriber's queue is ``delivery-failure``. Neither has a
            partner queue, so the inbox offers inspect and discard, not replay.
        escalator_function_arn: The DLQ escalator to consume this queue. These are
            the queues that most need it — a Lambda failure destination is the
            hardest kind to notice filling up.
        extra_tags: Additional tags.
    """

    name: str
    environment: str
    resource_prefix: str
    domain: str
    alarm_topic: sns.ITopic | None = None
    retention_period: Duration | None = None
    encryption: sqs.QueueEncryption | None = None
    encryption_key: kms.IKey | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    dlq_kind: str = PlatformObservability.DLQ_KIND_LAMBDA_FAILURE
    escalator_function_arn: str | None = None
    extra_tags: dict[str, str] = field(default_factory=dict)


class ManagedDeadLetterQueue(Construct):
    """A standalone dead-letter queue for a Lambda async failure destination.

    There is no partner queue, so no replay target is tagged: a failed async
    invocation is replayed by re-invoking the function, not by re-sending to a
    queue. The escalator therefore stores these items with no ``replayTargetUrl``,
    and the inbox offers inspect and discard rather than replay.

    These were the least-watched queues in the platform before this construct,
    because they do not look like queues — a Lambda's ``dead_letter_queue=`` reads
    like configuration rather than a place work can accumulate.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ManagedDeadLetterQueueProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        stem = props.name if props.name.endswith("-dlq") else f"{props.name}-dlq"
        dlq_name = f"{props.resource_prefix}-{props.environment}-{stem}"

        self._dlq = sqs.Queue(
            self,
            "Dlq",
            queue_name=dlq_name,
            retention_period=props.retention_period
            or Duration.days(PlatformObservability.DLQ_RETENTION_DAYS),
            removal_policy=props.removal_policy,
            encryption=(
                sqs.QueueEncryption.KMS
                if props.encryption_key is not None
                else props.encryption or sqs.QueueEncryption.SQS_MANAGED
            ),
            encryption_master_key=props.encryption_key,
            enforce_ssl=True,
            # See ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS — below the escalator's own
            # timeout, Lambda refuses to create the event source mapping.
            visibility_timeout=Duration.seconds(
                PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            ),
        )

        _apply_common_tags(self._dlq, role=PlatformObservability.TAG_ROLE_DLQ, domain=props.domain)
        Tags.of(self._dlq).add(PlatformObservability.TAG_DLQ_KIND, props.dlq_kind)
        for key, value in props.extra_tags.items():
            Tags.of(self._dlq).add(key, value)

        self._alarm = _add_depth_alarm(
            self,
            "DlqDepthAlarm",
            dlq=self._dlq,
            queue_name=dlq_name,
            alarm_topic=props.alarm_topic,
        )
        self._escalation = _add_escalation(
            self,
            "DlqEscalation",
            dlq=self._dlq,
            escalator_function_arn=props.escalator_function_arn,
        )
        self._escalation_alarm = _add_escalation_alarm(
            self,
            "DlqEscalatedAlarm",
            domain=props.domain,
            dlq_name=dlq_name,
            alarm_topic=props.alarm_topic,
        )

    @property
    def dlq(self) -> sqs.Queue:
        """The dead-letter queue."""
        return self._dlq

    @property
    def queue(self) -> sqs.Queue:
        """Alias of :attr:`dlq`, for call sites that pass it as a Lambda destination."""
        return self._dlq

    @property
    def alarm(self) -> cloudwatch.Alarm:
        """The depth alarm."""
        return self._alarm

    @property
    def escalation(self) -> lambda_.CfnEventSourceMapping | None:
        """The event source mapping feeding the escalator, if one was requested."""
        return self._escalation

    def grant_dlq_consume(self, grantee: iam.IGrantable) -> iam.Grant:
        """Grant consume on the dead-letter queue (for the escalator)."""
        return self._dlq.grant_consume_messages(grantee)
