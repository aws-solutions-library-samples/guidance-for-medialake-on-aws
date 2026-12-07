"""The EventsV2 (Custom Event Bus) fabric: the bus, the classic bridge, IAM mirroring.


Three pieces live here because each is needed by every other EventsV2 change:

* :class:`AppEventBusV2` — the one V2 bus per environment, owned by
  ``DataPlaneStack``. It publishes its ARN to SSM (the ARN ends in an identifier
  EventBridge generates, so nothing can compute it) and runs a **bridge**: an
  ``UNORDERED`` subscriber whose target is the classic ``{prefix}-{env}-events`` bus.
  Producers publish to V2; the bridge carries every event to classic, so every
  classic rule keeps receiving exactly what it did while consumers move to V2
  subscribers one at a time. The bridge is one-way, and nothing targets V2 from
  classic, so there is no loop.
* :class:`EventsV2PublishGrantMirror` — an Aspect that gives every principal allowed
  to ``events:PutEvents`` on the classic app bus the same right on the V2 bus. The
  ~110 publish grants across the stacks are written against the classic bus;
  mirroring them in one place keeps least privilege (only principals that could
  already publish gain V2 publish) without editing every call site, and covers the
  next grant somebody writes. ``infra/tests/test_eventsv2_publish_grants.py`` checks
  the synthesized result, so a grant the mirror cannot see fails CI.
* :func:`v2_bus_arn_for` — how ``LambdaFactory`` (and anything else) gets the V2 bus
  ARN for ``EVENT_BUS_ARN``: the owning construct's attribute inside DataPlaneStack,
  the SSM parameter everywhere else.

Nothing here is created in a Region without EventsV2 (``EventsV2.supported``): the
platform then stays entirely on the classic bus.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import jsii
from aws_cdk import Aws, Duration, Fn, IAspect, Stack, Token
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_eventsv2 as eventsv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_sns as sns
from aws_cdk import aws_ssm as ssm

from constants import EventsV2, PlatformObservability

from .._cdk import Construct
from ..core import ManagedDeadLetterQueue, ManagedDeadLetterQueueProps

#: Construct id of the bus inside its stack. :func:`v2_bus_arn_for` finds it by this.
APP_BUS_V2_ID = "AppBusV2"


def serialise_subscriber(subscriber: eventsv2.CfnSubscriber) -> None:
    """Chain a stack's subscribers so CloudFormation creates them one at a time.

    The bus accepts one subscriber create or delete at a time; parallel creates in
    one stack fail with ``ConcurrentModificationException``. Every subscriber in a
    stack, whichever construct makes it, depends on the previous one (deletes run
    in reverse, also one at a time).
    """
    stack = Stack.of(subscriber)
    previous = getattr(stack, "_eventsv2_last_subscriber", None)
    if previous is not None:
        subscriber.add_dependency(previous)
    stack._eventsv2_last_subscriber = subscriber  # type: ignore[attr-defined]


def retry_policy() -> eventsv2.CfnSubscriber.RetryPolicyProperty:
    """The platform subscriber retry policy (185 attempts / 24 h, explicit)."""
    return eventsv2.CfnSubscriber.RetryPolicyProperty(
        max_retry_attempts=EventsV2.MAX_RETRY_ATTEMPTS,
        max_event_age_in_seconds=EventsV2.MAX_EVENT_AGE_SECONDS,
        retry_strategy=EventsV2.RETRY_STRATEGY,
    )


def envelope_transformer() -> eventsv2.CfnSubscriber.TransformerProperty:
    """Deliver the classic envelope, with ``id`` and ``time`` always present."""
    return eventsv2.CfnSubscriber.TransformerProperty(
        type="JSONATA",
        jsonata_configuration=eventsv2.CfnSubscriber.JsonataConfigurationProperty(
            expression=EventsV2.ENVELOPE_JSONATA
        ),
    )


def log_configuration() -> eventsv2.CfnSubscriber.LogConfigurationProperty:
    """Failure-only delivery logging with payload only on failure."""
    return eventsv2.CfnSubscriber.LogConfigurationProperty(
        level=EventsV2.LOG_LEVEL, include_payload=EventsV2.LOG_INCLUDE_PAYLOAD
    )


def subscriber_metric_dimensions(bus_arn: str, subscriber_arn: str) -> dict[str, str]:
    """``AWS/EventsV2`` dimensions: ``name/id`` — the last two ARN segments."""

    def name_and_id(arn: str) -> str:
        parts = Fn.split("/", arn)
        return Fn.join("/", [Fn.select(1, parts), Fn.select(2, parts)])

    return {"EventBus": name_and_id(bus_arn), "Subscriber": name_and_id(subscriber_arn)}


def add_subscriber_alarms(
    scope: Construct,
    construct_id: str,
    *,
    bus_arn: str,
    subscriber_arn: str,
    alarm_name_prefix: str,
    alarm_topic: sns.ITopic | None,
    max_backlog_age: Duration = Duration.minutes(15),
    metrics: tuple[str, ...] | None = None,
) -> list[cloudwatch.Alarm]:
    """The four subscriber alarms the design mandates.

    ``OnFailureDestinationFailed`` and ``EventsDropped`` are data loss: the event
    reached neither the target nor a dead-letter queue. ``OnFailureDestinationDelivered``
    means a record is waiting in the transport DLQ. ``ApproximateBacklogAge`` is the
    lead indicator — a subscriber falling behind before anything fails.

    ``metrics`` limits the set. A subscriber whose dead-letter queue is already
    alarmed (its depth alarm sees every delivered failure) and which always has one
    (so ``EventsDropped`` cannot happen) needs only the loss and backlog alarms.
    """
    dims = subscriber_metric_dimensions(bus_arn, subscriber_arn)

    def metric(name: str, statistic: str) -> cloudwatch.Metric:
        return cloudwatch.Metric(
            namespace="AWS/EventsV2",
            metric_name=name,
            dimensions_map=dims,
            statistic=statistic,
            period=Duration.minutes(1),
        )

    specs = [
        ("OnFailureDestinationDelivered", "Sum", 0, "a delivery was dead-lettered"),
        ("OnFailureDestinationFailed", "Sum", 0, "a failure record could not be written (LOSS)"),
        ("EventsDropped", "Sum", 0, "an event was dropped with no DLQ (LOSS)"),
        (
            "ApproximateBacklogAge",
            "Maximum",
            max_backlog_age.to_milliseconds(),
            "the subscriber is falling behind",
        ),
    ]
    if metrics is not None:
        specs = [spec for spec in specs if spec[0] in metrics]
    alarms = []
    for name, stat, threshold, why in specs:
        alarm = cloudwatch.Alarm(
            scope,
            f"{construct_id}{name}",
            alarm_name=f"{alarm_name_prefix}-{name}",
            alarm_description=f"EventsV2 subscriber: {why}.",
            metric=metric(name, stat),
            threshold=threshold,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        if alarm_topic is not None:
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))
        alarms.append(alarm)
    return alarms


@dataclass
class AppEventBusV2Props:
    """Properties for :class:`AppEventBusV2`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Resource prefix.
    """

    environment: str
    resource_prefix: str


class AppEventBusV2(Construct):
    """The environment's EventsV2 bus and its SSM ARN; :meth:`add_classic_bridge` adds the bridge.

    The bridge is a separate step because its dead-letter queue is watched by the DLQ
    escalator, which DataPlaneStack builds with a ``LambdaFactory`` — and every
    factory function needs this bus's ARN, so the bus has to exist first.
    """

    def __init__(self, scope: Construct, construct_id: str, props: AppEventBusV2Props) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self.bus_name: str = EventsV2.bus_name(props.resource_prefix, props.environment)
        self._prefix = f"{props.resource_prefix}-{props.environment}"

        self.bus = eventsv2.CfnEventBus(
            self,
            "Bus",
            name=self.bus_name,
            description="Media Lake application events (EventsV2).",
            storage_configuration=eventsv2.CfnEventBus.StorageConfigurationProperty(
                retention_period_in_days=EventsV2.RETENTION_DAYS
            ),
        )
        self.bus_arn: str = self.bus.attr_event_bus_arn

        self.arn_parameter = ssm.StringParameter(
            self,
            "BusArnParameter",
            parameter_name=EventsV2.SSMPaths.bus_arn(props.resource_prefix, props.environment),
            string_value=self.bus_arn,
            description="ARN of the EventsV2 application bus (generated suffix).",
        )

        publish_failed = cloudwatch.Alarm(
            self,
            "PublishFailedEntries",
            alarm_name=f"{self._prefix}-events-v2-publish-failed-entries",
            alarm_description="EventsV2: entries rejected inside accepted PutEvents calls.",
            metric=cloudwatch.Metric(
                namespace="AWS/EventsV2",
                metric_name="PublishEventsFailedEntriesCount",
                dimensions_map={"EventBus": self.bus_name},
                statistic="Sum",
                period=Duration.minutes(5),
            ),
            threshold=0,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self._publish_failed_alarm = publish_failed
        self.bridge: eventsv2.CfnSubscriber | None = None

    def add_classic_bridge(
        self,
        *,
        classic_bus_name: str,
        alarm_topic: sns.ITopic | None,
        escalator_function_arn: str | None,
    ) -> eventsv2.CfnSubscriber:
        """Forward every V2 event to the classic app bus (the migration bridge).

        Its DLQ holds failure RECORDS (event ids, error code), not events: the redrive
        is a point-in-time subscriber over the bus's retention, so the queue has no
        replay target and the inbox offers inspect/discard only.
        """
        if alarm_topic is not None:
            self._publish_failed_alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))
        stack = Stack.of(self)
        self.bridge_dlq = ManagedDeadLetterQueue(
            self,
            "BridgeDlq",
            props=ManagedDeadLetterQueueProps(
                name="events-v2-bridge-dlq",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                domain="platform_ops",
                alarm_topic=alarm_topic,
                escalator_function_arn=escalator_function_arn,
                dlq_kind=PlatformObservability.DLQ_KIND_DELIVERY_FAILURE,
            ),
        )
        classic_bus_arn = stack.format_arn(
            service="events", resource="event-bus", resource_name=classic_bus_name
        )
        self.bridge_role = iam.Role(
            self,
            "BridgeRole",
            assumed_by=iam.ServicePrincipal(
                "events.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": Aws.ACCOUNT_ID}},
            ),
            description="EventsV2 bridge: deliver V2 app events to the classic app bus.",
        )
        self.bridge_role.add_to_policy(
            iam.PolicyStatement(actions=["events:PutEvents"], resources=[classic_bus_arn])
        )
        self.bridge_dlq.queue.grant_send_messages(self.bridge_role)

        self.bridge = eventsv2.CfnSubscriber(
            self,
            "ClassicBridge",
            name=f"{self._prefix}-bridge-to-classic",
            event_bus_arn=self.bus_arn,
            description="Forward every V2 event to the classic bus (migration bridge).",
            type=EventsV2.UNORDERED,
            filter_configuration=eventsv2.CfnSubscriber.FilterConfigurationProperty(
                filters=[
                    eventsv2.CfnSubscriber.FilterProperty(
                        scope="DATA", pattern=EventsV2.BRIDGE_FILTER
                    )
                ]
            ),
            invoke_configuration=eventsv2.CfnSubscriber.InvokeConfigurationProperty(
                target_arn=classic_bus_arn,
                role_arn=self.bridge_role.role_arn,
            ),
            retry_policy=retry_policy(),
            on_failure_configuration=eventsv2.CfnSubscriber.OnFailureConfigurationProperty(
                arn=self.bridge_dlq.queue.queue_arn
            ),
            log_configuration=log_configuration(),
        )
        # The role's grants must exist before the first delivery attempt.
        self.bridge.node.add_dependency(self.bridge_role)
        serialise_subscriber(self.bridge)

        self.bridge_alarms = add_subscriber_alarms(
            self,
            "Bridge",
            bus_arn=self.bus_arn,
            subscriber_arn=self.bridge.attr_subscriber_arn,
            alarm_name_prefix=f"{self._prefix}-events-v2-bridge",
            alarm_topic=alarm_topic,
        )
        return self.bridge


def add_aws_event_sources(
    bus: AppEventBusV2,
    *,
    alarm_topic: sns.ITopic | None,
    escalator_function_arn: str | None,
) -> list[eventsv2.CfnEventSource]:
    """One ``AWS::EventsV2::EventSource`` per service in ``EventsV2.AWS_EVENT_SOURCES``.

    Each admits only the detail types a consumer uses, so the bus does not ingest
    every event a service emits. Events that fail to reach the bus go to one
    standard queue (a FIFO one is rejected), written by the ``events`` service
    principal, not by a role.
    """
    props = bus._props  # noqa: SLF001 — same module
    stack = Stack.of(bus)
    dlq = ManagedDeadLetterQueue(
        bus,
        "AwsEventSourceDlq",
        props=ManagedDeadLetterQueueProps(
            name="events-v2-aws-sources-dlq",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
            domain="platform_ops",
            alarm_topic=alarm_topic,
            escalator_function_arn=escalator_function_arn,
            dlq_kind=PlatformObservability.DLQ_KIND_DELIVERY_FAILURE,
        ),
    )
    dlq.queue.add_to_resource_policy(
        iam.PolicyStatement(
            sid="EventSourceDeliveryFailures",
            principals=[iam.ServicePrincipal("events.amazonaws.com")],
            actions=["sqs:SendMessage"],
            resources=[dlq.queue.queue_arn],
            conditions={"StringEquals": {"aws:SourceAccount": stack.account}},
        )
    )
    sources = []
    for service, detail_types in sorted(EventsV2.AWS_EVENT_SOURCES.items()):
        short = service.removeprefix("aws.")
        source = eventsv2.CfnEventSource(
            bus,
            f"AwsEventSource{short.title()}",
            name=f"{bus._prefix}-{short}",  # noqa: SLF001
            event_bus_arn=bus.bus_arn,
            description=f"{service} {', '.join(detail_types)} onto the app bus",
            configuration=eventsv2.CfnEventSource.EventSourceConfigurationProperty(
                aws_service_events_configuration=eventsv2.CfnEventSource.AwsServiceEventsConfigurationProperty(
                    aws_service=service,
                    pattern=json.dumps({"detail-type": list(detail_types)}),
                    on_failure_configuration=eventsv2.CfnEventSource.OnFailureConfigurationProperty(
                        arn=dlq.queue.queue_arn
                    ),
                )
            ),
        )
        source.node.add_dependency(dlq)
        if sources:
            # Created one at a time, like subscribers.
            source.add_dependency(sources[-1])
        sources.append(source)
    bus.aws_event_source_dlq = dlq
    return sources


def v2_bus_arn_for(scope: Construct, *, resource_prefix: str, environment: str) -> str | None:
    """The V2 bus ARN as seen from ``scope``'s stack, or ``None`` where V2 is absent.

    Inside the owning stack it is the bus's own attribute (an SSM read there would
    fail the stack's first deploy: the parameter does not exist when its changeset is
    built). Everywhere else it is an SSM template parameter, resolved once per stack.
    """
    stack = Stack.of(scope)
    if not EventsV2.supported(stack.region):
        return None
    owner = stack.node.try_find_child(APP_BUS_V2_ID)
    if isinstance(owner, AppEventBusV2):
        return owner.bus_arn
    return ssm.StringParameter.value_for_string_parameter(
        stack, EventsV2.SSMPaths.bus_arn(resource_prefix, environment)
    )


_PUT_EVENTS = "events:PutEvents"


def _actions(statement: dict[str, Any]) -> list[str]:
    raw = statement.get("Action", [])
    return [raw] if isinstance(raw, str) else list(raw)


def _resources(statement: dict[str, Any]) -> list[Any]:
    raw = statement.get("Resource", [])
    return [raw] if not isinstance(raw, list) else list(raw)


@jsii.implements(IAspect)
class EventsV2PublishGrantMirror:
    """Mirror classic app-bus publish grants onto the V2 bus (see module docstring).

    A statement qualifies when it ``Allow``s ``events:PutEvents`` (or ``events:*``) on
    the classic app bus: a resource string ending in ``:event-bus/<app bus name>``, or
    the bus's own ``Arn`` attribute in the stack that owns it (``bus.grant_put_events_to``
    there renders ``Fn::GetAtt``, not a string). It gains a sibling statement allowing
    the same action on the name-scoped V2 pattern, in the same policy. Conditions are
    copied, so a statement scoped by ``events:source`` stays scoped. A ``*`` resource
    already covers V2 and is left alone.
    """

    def __init__(self, app_bus_names: set[str]) -> None:
        self._names = frozenset(app_bus_names)
        self._suffixes = tuple(f":event-bus/{n}" for n in sorted(app_bus_names))
        self._seen: set[str] = set()
        self._stack_buses: dict[str, dict[str, str]] = {}

    def _buses_in(self, stack: Stack) -> dict[str, str]:
        """``{logical id: name}`` of the app buses ``stack`` itself defines."""
        key = stack.node.path
        if key not in self._stack_buses:
            found: dict[str, str] = {}
            for child in stack.node.find_all():
                if not isinstance(child, events.CfnEventBus) or Stack.of(child) is not stack:
                    continue
                name = stack.resolve(child.name)
                if isinstance(name, str) and name in self._names:
                    found[stack.resolve(child.logical_id)] = name
            self._stack_buses[key] = found
        return self._stack_buses[key]

    def _bus_name(self, stack: Stack, resource: Any) -> str | None:
        """The app bus ``resource`` names, or ``None``."""
        if isinstance(resource, str):
            # An ARN string, often with partition/account tokens embedded.
            m = re.search(r":event-bus/([A-Za-z0-9._-]+)$", resource)
            if m and resource.endswith(self._suffixes):
                return m.group(1)
            if not Token.is_unresolved(resource):
                return None
        try:
            resolved = stack.resolve(resource)
        except Exception:  # noqa: BLE001 — a token this stack cannot resolve is not its bus
            return None
        get_att = resolved.get("Fn::GetAtt") if isinstance(resolved, dict) else None
        if isinstance(get_att, list) and len(get_att) == 2 and get_att[1] == "Arn":
            return self._buses_in(stack).get(get_att[0])
        return None

    def visit(self, node: Any) -> None:  # noqa: D102 — IAspect
        if not isinstance(node, (iam.Policy, iam.ManagedPolicy)):
            return
        if node.node.path in self._seen:
            return
        self._seen.add(node.node.path)
        stack = Stack.of(node)
        if not EventsV2.supported(stack.region):
            return
        doc = node.document.to_json() or {}
        additions = []
        for statement in doc.get("Statement", []):
            if statement.get("Effect") != "Allow":
                continue
            actions = [a for a in _actions(statement) if a in (_PUT_EVENTS, "events:*")]
            if not actions:
                continue
            buses = {
                name for r in _resources(statement) for name in [self._bus_name(stack, r)] if name
            }
            for bus in sorted(buses):
                additions.append(
                    iam.PolicyStatement(
                        actions=[_PUT_EVENTS],
                        resources=[
                            EventsV2.bus_arn_pattern(
                                partition=stack.partition,
                                region=stack.region,
                                account=stack.account,
                                bus_name=bus,
                            )
                        ],
                        conditions=statement.get("Condition"),
                    )
                )
        if additions:
            node.document.add_statements(*additions)


def event_bus_env(
    scope: Construct, *, resource_prefix: str, environment: str, event_bus_name: str
) -> dict[str, str]:
    """``EVENT_BUS_NAME`` plus, where EventsV2 exists, ``EVENT_BUS_ARN``.

    For functions built outside ``LambdaFactory`` (which injects both itself). A
    function with only ``EVENT_BUS_NAME`` keeps publishing classic, so its events
    never reach a V2 subscriber — ``test_eventsv2_publish_grants.py`` fails on that.
    """
    env = {"EVENT_BUS_NAME": event_bus_name}
    arn = v2_bus_arn_for(scope, resource_prefix=resource_prefix, environment=environment)
    if arn is not None:
        env[EventsV2.ENV_BUS_ARN] = arn
    return env
