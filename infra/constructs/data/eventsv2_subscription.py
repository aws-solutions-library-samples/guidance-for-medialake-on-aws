"""EventsV2 subscriber → SQS queue: the V2 half of the Durable Event Handoff.

A consumer on the V2 bus is one ``CfnSubscriber`` whose target is the consumer's
own queue; the Lambda reads the queue exactly as it read the queue a classic rule
fed, so handlers do not change shape:

* **Payload.** The transformer is ``RAW`` (the default), which delivers ``Data``.
  For ``PutEvents`` traffic ``Data`` is the classic envelope (``id``, ``source``,
  ``detail-type``, ``time``, ``detail``), so the SQS body is what a classic rule
  delivered.
* **Filter.** One ``DATA``-scope filter written against that same envelope, so the
  classic ``EventPattern`` is reused as is (V2 filters take classic syntax).
* **FIFO.** A ``FIFO`` subscriber orders delivery per ``EventGroupId`` and must
  target a FIFO queue. ``MessageGroupId`` is the event's group and
  ``MessageDeduplicationId`` the bus's event id, so a retried send is dropped and
  no real event is. An ``UNORDERED`` subscriber targets a standard queue and sets
  no SQS parameters.
* **Failures.** A delivery that exhausts the retry policy writes a failure RECORD
  (event id, error) to the subscription's transport DLQ. It is not the event, so
  that queue has no replay target; recovery is a point-in-time subscriber over the
  bus's retention. Processing failures still go to the consumer queue's own DLQ,
  which replays.

One delivery role per stack (:func:`delivery_role_for`) carries ``SendMessage`` on
exactly the queues its stack's subscriptions target, so N subscriptions cost one
role, not N.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from aws_cdk import Aws, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_eventsv2 as eventsv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_sqs as sqs

from constants import EventsV2, PlatformObservability
from constants._event_routing import may_match_classic_produced

from .._cdk import Construct
from ..core import ManagedDeadLetterQueue, ManagedDeadLetterQueueProps, ObservabilityWiring
from .eventsv2 import (
    add_subscriber_alarms,
    envelope_transformer,
    log_configuration,
    retry_policy,
    serialise_subscriber,
)

#: Construct id of the per-stack delivery role.
DELIVERY_ROLE_ID = "EventsV2SubscriberDeliveryRole"

#: ``EventPattern`` attribute → envelope field. Only ``detail_type`` differs.
_PATTERN_FIELDS: dict[str, str] = {
    "account": "account",
    "detail": "detail",
    "detail_type": "detail-type",
    "id": "id",
    "region": "region",
    "resources": "resources",
    "source": "source",
    "time": "time",
    "version": "version",
}


def pattern_dict(scope: Construct, pattern: events.EventPattern) -> dict[str, Any]:  # noqa: ARG001 — keeps the call shape of rendered_pattern
    """The classic ``EventPattern`` as the object a ``DATA`` filter takes, UNRESOLVED.

    Values stay tokens: pass the result to ``Stack.to_json_string``, which renders
    ``Match`` helpers to pattern operators and turns a resource reference (a queue
    ARN) into an ``Fn::Join`` that CloudFormation substitutes at deploy time.
    Resolving here instead would put the literal ``{"Fn::GetAtt": ...}`` object into
    the pattern string, which the bus rejects ("Unrecognized match type").
    """
    out: dict[str, Any] = {}
    for attr, key in _PATTERN_FIELDS.items():
        value = getattr(pattern, attr, None)
        if value is not None:
            out[key] = value
    if not out:
        raise ValueError("an EventsV2 subscriber needs a non-empty event pattern")
    return out


def rendered_pattern(scope: Construct, pattern: events.EventPattern) -> dict[str, Any]:
    """``pattern_dict`` resolved to plain JSON, for decisions made at synth time."""
    return Stack.of(scope).resolve(pattern_dict(scope, pattern))


def routes_through_v2(
    pattern: events.EventPattern | Mapping[str, Any], scope: Construct | None = None
) -> bool:
    """Whether every event this pattern matches is published to the V2 bus.

    ``False`` when any producer of a matching event still publishes classic (AWS
    service events, connector and node functions, satellites, older state
    machines; see ``constants._event_routing``). Such a consumer keeps its
    classic rule: the bridge only forwards V2 to classic. ``scope`` resolves an
    ``EventPattern`` holding tokens (``Match`` helpers).
    """
    if isinstance(pattern, Mapping):
        rendered: Mapping[str, Any] = pattern
    else:
        rendered = {
            "source": pattern.source,
            "detail-type": pattern.detail_type,
        }
        if scope is not None:
            rendered = Stack.of(scope).resolve(rendered)
    return not may_match_classic_produced(rendered)


def delivery_role_for(scope: Construct) -> iam.Role:
    """The stack's one role that EventsV2 assumes to deliver to its queues."""
    stack = Stack.of(scope)
    existing = stack.node.try_find_child(DELIVERY_ROLE_ID)
    if isinstance(existing, iam.Role):
        return existing
    return iam.Role(
        stack,
        DELIVERY_ROLE_ID,
        assumed_by=iam.ServicePrincipal(
            "events.amazonaws.com",
            conditions={"StringEquals": {"aws:SourceAccount": Aws.ACCOUNT_ID}},
        ),
        description=(
            "EventsV2 subscribers in this stack: SendMessage to their own consumer "
            "queues and transport dead-letter queues, nothing else."
        ),
    )


@dataclass
class V2QueueSubscriptionProps:
    """Properties for :class:`V2QueueSubscription`.

    Attributes:
        name: Subscriber and transport-DLQ logical name (``graph-sync``).
        environment: Deployment environment.
        resource_prefix: Resource prefix from config.
        domain: Owning domain, recorded as a discovery tag on the transport DLQ.
        bus_arn: The V2 app bus (``v2_bus_arn_for``).
        event_pattern: Classic pattern, applied as the ``DATA`` filter.
        queue: The consumer queue. FIFO iff ``fifo``.
        fifo: Ordered per event group. Needs a FIFO ``queue``.
        observability: Alarm topic and escalator.
        description: Subscriber description.
    """

    name: str
    environment: str
    resource_prefix: str
    domain: str
    bus_arn: str
    event_pattern: events.EventPattern
    queue: sqs.IQueue
    fifo: bool
    observability: ObservabilityWiring
    description: str = ""


class V2QueueSubscription(Construct):
    """One EventsV2 subscriber delivering to one consumer queue."""

    def __init__(
        self, scope: Construct, construct_id: str, props: V2QueueSubscriptionProps
    ) -> None:
        super().__init__(scope, construct_id)
        if props.fifo != bool(getattr(props.queue, "fifo", props.fifo)):
            raise ValueError(
                f"{props.name}: a {'FIFO' if props.fifo else 'UNORDERED'} subscriber needs a "
                f"{'FIFO' if props.fifo else 'standard'} queue"
            )
        prefix = f"{props.resource_prefix}-{props.environment}"

        self.transport_dlq = ManagedDeadLetterQueue(
            self,
            "TransportDlq",
            props=ManagedDeadLetterQueueProps(
                name=f"{props.name}-v2-delivery",
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                domain=props.domain,
                alarm_topic=props.observability.alarm_topic,
                escalator_function_arn=props.observability.escalator_function_arn,
                dlq_kind=PlatformObservability.DLQ_KIND_DELIVERY_FAILURE,
            ),
        )

        role = delivery_role_for(self)
        props.queue.grant_send_messages(role)
        self.transport_dlq.queue.grant_send_messages(role)

        sqs_parameters = (
            eventsv2.CfnSubscriber.SqsParametersProperty(
                message_group_id=EventsV2.SQS_GROUP_FROM_EVENT,
                message_deduplication_id=EventsV2.SQS_DEDUP_FROM_EVENT,
            )
            if props.fifo
            else None
        )
        self.subscriber = eventsv2.CfnSubscriber(
            self,
            "Subscriber",
            name=f"{prefix}-{props.name}",
            event_bus_arn=props.bus_arn,
            description=props.description or f"{props.name}: deliver to its consumer queue.",
            type=EventsV2.FIFO if props.fifo else EventsV2.UNORDERED,
            filter_configuration=eventsv2.CfnSubscriber.FilterConfigurationProperty(
                filters=[
                    eventsv2.CfnSubscriber.FilterProperty(
                        scope="DATA",
                        pattern=Stack.of(self).to_json_string(
                            pattern_dict(self, props.event_pattern)
                        ),
                    )
                ]
            ),
            invoke_configuration=eventsv2.CfnSubscriber.InvokeConfigurationProperty(
                target_arn=props.queue.queue_arn,
                role_arn=role.role_arn,
                sqs_parameters=sqs_parameters,
            ),
            retry_policy=retry_policy(),
            on_failure_configuration=eventsv2.CfnSubscriber.OnFailureConfigurationProperty(
                arn=self.transport_dlq.queue.queue_arn
            ),
            log_configuration=log_configuration(),
            transformer=envelope_transformer(),
        )
        # The role's grants must exist before the first delivery attempt.
        self.subscriber.node.add_dependency(role)
        serialise_subscriber(self.subscriber)

        self.alarms = add_subscriber_alarms(
            self,
            "Subscriber",
            bus_arn=props.bus_arn,
            subscriber_arn=self.subscriber.attr_subscriber_arn,
            alarm_name_prefix=f"{prefix}-{props.name}-v2",
            alarm_topic=props.observability.alarm_topic,
        )
