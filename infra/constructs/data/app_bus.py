"""Consumers of the app bus: an EventsV2 subscriber per target, or the classic rule.


:func:`app_bus_rule` is a drop-in for ``events.Rule(...)`` on the app bus. It
returns an object with the same ``add_target`` method. Where the stack's Region
runs EventsV2 and every event the pattern matches is published to the V2 bus
(``routes_through_v2``), each target becomes one ``AWS::EventsV2::Subscriber``
and no classic rule is created (the V2 → classic bridge would otherwise deliver
twice). Everywhere else it is exactly the ``events.Rule`` the caller asked for.

Target mapping (each keeps what the classic target configured):

* **SQS queue** (``targets.SqsQueue``): ``UNORDERED`` subscriber to the queue. A
  FIFO queue gets a ``FIFO`` subscriber with the event's group and dedup id.
* **Lambda** (``targets.LambdaFunction``): ``UNORDERED`` subscriber invoking the
  function with ``InvocationType=EVENT`` and ``MaxBatchSize=1``, so the handler
  still receives one classic envelope per invocation, as it did from a rule.
  An ``EVENT`` invoke counts as delivered once Lambda accepts it, so the function's
  own asynchronous retries and on-failure handling apply after that, exactly as
  they did after a classic rule's invoke.

Retry and failure handling: the classic target's retry policy where it set one
(otherwise 185 / 24 h, the classic default), and a dead-letter queue for failure
RECORDS (``dlq-kind=delivery-failure``). Classic
target DLQs held the event itself; a V2 record names the event, and recovery is
a bus replay from the record's time.

Targets are :class:`AppBusTarget` (a queue or a function plus its retry and DLQ
settings). A consumer with any other target, or an input transformer, keeps a
plain ``events.Rule``. When V2 does not apply, :func:`app_bus_rule` creates the
same ``events.Rule`` at the same construct path with the same ``targets.*``
objects, so its logical id and the deployed rule do not change.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from aws_cdk import Duration, Stack, Token
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_eventsv2 as eventsv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sqs as sqs

from constants import EventsV2, PlatformObservability

from .._cdk import Construct
from ..core import ManagedDeadLetterQueue, ManagedDeadLetterQueueProps, ObservabilityWiring
from ..core.managed_queue import import_observability
from .eventsv2 import (
    add_subscriber_alarms,
    envelope_transformer,
    log_configuration,
    retry_policy,
    serialise_subscriber,
    v2_bus_arn_for,
)
from .eventsv2_subscription import delivery_role_for, pattern_dict, routes_through_v2

__all__ = ["AppBusSubscription", "AppBusTarget", "app_bus_rule", "aws_service_rule"]

#: Stack-level construct id of the shared transport DLQ for these subscribers.
_SHARED_DLQ_ID = "EventsV2DeliveryFailures"


def uses_v2(
    scope: Construct, pattern: events.EventPattern, *, resource_prefix: str, environment: str
) -> bool:
    """Whether :func:`app_bus_rule` would create V2 subscribers for ``pattern``."""
    return v2_bus_arn_for(
        scope, resource_prefix=resource_prefix, environment=environment
    ) is not None and routes_through_v2(pattern, scope)


def _shared_dlq(
    scope: Construct, *, resource_prefix: str, environment: str, domain: str
) -> ManagedDeadLetterQueue:
    """One delivery-failure queue per stack: N subscribers share it."""
    stack = Stack.of(scope)
    existing = stack.node.try_find_child(_SHARED_DLQ_ID)
    if isinstance(existing, ManagedDeadLetterQueue):
        return existing
    obs = _observability(stack, resource_prefix=resource_prefix, environment=environment)
    # One per stack, named for the stack's domain (``assets-v2-delivery-dlq``), unless
    # another stack of the same domain needs the domain stem (DELIVERY_DLQ_NAMES).
    short = PlatformObservability.DELIVERY_DLQ_NAMES.get(type(stack).__name__) or (
        domain.replace("_", "-")[:40] or "app"
    )
    return ManagedDeadLetterQueue(
        stack,
        _SHARED_DLQ_ID,
        props=ManagedDeadLetterQueueProps(
            name=f"{short}-v2-delivery",
            environment=environment,
            resource_prefix=resource_prefix,
            domain=domain,
            alarm_topic=obs.alarm_topic if obs else None,
            escalator_function_arn=obs.escalator_function_arn if obs else None,
            dlq_kind=PlatformObservability.DLQ_KIND_DELIVERY_FAILURE,
        ),
    )


def _observability(
    stack: Stack, *, resource_prefix: str, environment: str
) -> ObservabilityWiring | None:
    """The platform alarm topic and escalator, imported once per stack from SSM."""
    found = stack.node.try_find_child("EventsV2ConsumerObservability")
    if found is not None:
        return getattr(found, "_wiring", None)
    holder = Construct(stack, "EventsV2ConsumerObservability")
    wiring = import_observability(
        holder, "Wiring", resource_prefix=resource_prefix, environment=environment
    )
    holder._wiring = wiring  # type: ignore[attr-defined]
    return wiring


class AppBusSubscription(Construct):
    """Stands in for ``events.Rule`` on the app bus (see the module docstring)."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        event_pattern: events.EventPattern,
        resource_prefix: str,
        environment: str,
        domain: str,
        targets_: Sequence[events.IRuleTarget] = (),
        rule_name: str | None = None,
        description: str | None = None,
        enabled: bool | None = None,
        bus_arn: str,
    ) -> None:
        super().__init__(scope, construct_id)
        self._pattern = event_pattern
        self._prefix = f"{resource_prefix}-{environment}"
        self._resource_prefix = resource_prefix
        self._environment = environment
        self._domain = domain
        self._bus_arn = bus_arn
        self._base_name = (rule_name or f"{self._prefix}-{construct_id}").removesuffix("-rule")
        self._description = description or ""
        self._state = "STOPPED" if enabled is False else None
        self._filter = Stack.of(self).to_json_string(pattern_dict(self, event_pattern))
        self.subscribers: list[eventsv2.CfnSubscriber] = []
        for target in targets_:
            self.add_target(target)

    # ``events.Rule`` compatibility -------------------------------------------------

    def add_target(self, target: AppBusTarget | None = None) -> None:
        """Add one target: one subscriber delivering to it."""
        if target is None:
            return
        if not isinstance(target, AppBusTarget):
            raise TypeError(
                f"{self.node.path}: app_bus_rule targets are AppBusTarget.queue(...) or "
                f".function(...), got {type(target).__name__}"
            )
        index = len(self.subscribers)
        name = self._base_name if index == 0 else f"{self._base_name}-{index}"
        name = _subscriber_name(name)
        role = delivery_role_for(self)
        dlq = _shared_dlq(
            self,
            resource_prefix=self._resource_prefix,
            environment=self._environment,
            domain=self._domain,
        )
        dlq.queue.grant_send_messages(role)
        invoke, batch = _invoke_configuration(target, role)
        subscriber = eventsv2.CfnSubscriber(
            self,
            "Subscriber" if index == 0 else f"Subscriber{index}",
            name=name,
            event_bus_arn=self._bus_arn,
            description=(self._description or f"{name}: app bus consumer")[:512],
            type=EventsV2.FIFO if target.fifo else EventsV2.UNORDERED,
            filter_configuration=eventsv2.CfnSubscriber.FilterConfigurationProperty(
                filters=[eventsv2.CfnSubscriber.FilterProperty(scope="DATA", pattern=self._filter)]
            ),
            invoke_configuration=invoke,
            batch_configuration=batch,
            retry_policy=_retry_policy(target),
            on_failure_configuration=eventsv2.CfnSubscriber.OnFailureConfigurationProperty(
                arn=dlq.queue.queue_arn
            ),
            log_configuration=log_configuration(),
            transformer=_transformer(target),
            state=self._state,
        )
        subscriber.node.add_dependency(role)
        serialise_subscriber(subscriber)
        obs = _observability(
            Stack.of(self), resource_prefix=self._resource_prefix, environment=self._environment
        )
        add_subscriber_alarms(
            self,
            subscriber.node.id,
            bus_arn=self._bus_arn,
            subscriber_arn=subscriber.attr_subscriber_arn,
            alarm_name_prefix=f"{name}-v2",
            alarm_topic=obs.alarm_topic if obs else None,
            # The shared DLQ's own depth alarm sees every dead-lettered delivery,
            # and with a DLQ set EventsDropped cannot happen: loss and lag only.
            metrics=("OnFailureDestinationFailed", "ApproximateBacklogAge"),
        )
        self.subscribers.append(subscriber)


class _ClassicRule:
    """``events.Rule`` that also accepts :class:`AppBusTarget` in ``add_target``."""

    def __init__(self, rule: events.Rule) -> None:
        self._rule = rule

    def add_target(self, target: AppBusTarget | events.IRuleTarget | None = None) -> None:
        if isinstance(target, AppBusTarget):
            target = target.classic()
        self._rule.add_target(target)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._rule, name)


def _subscriber_name(name: str) -> str:
    """A valid subscriber name (``[A-Za-z0-9][.\\-_A-Za-z0-9]*``, at most 256)."""
    cleaned = "".join(c if c.isalnum() or c in ".-_" else "-" for c in name)
    return cleaned.lstrip(".-_")[:256] or "subscriber"


@dataclass(frozen=True)
class AppBusTarget:
    """One app-bus consumer target, described by what it is rather than how.

    Build with :meth:`queue` or :meth:`function`; the arguments are the ones the
    classic ``targets.SqsQueue`` / ``targets.LambdaFunction`` took, and
    :meth:`classic` builds exactly that object for the classic rule.

    Why not accept the ``targets.*`` objects: their settings are only readable by
    binding them to a rule, and binding writes resource policies on the queue and
    the dead-letter queue that name that rule. A rule that is then not created
    leaves those policies pointing at nothing (an undeployable template).
    """

    kind: str
    resource: Any
    retry_attempts: int | None = None
    max_event_age: Duration | None = None
    dead_letter_queue: sqs.IQueue | None = None
    message_group_id: str | None = None
    #: A classic input transformer and the same shape as a JSONata expression over
    #: ``$events`` (V2). Given together or not at all.
    message: events.RuleTargetInput | None = None
    v2_input: str | None = None

    @staticmethod
    def queue(
        queue: sqs.IQueue,
        *,
        retry_attempts: int | None = None,
        max_event_age: Duration | None = None,
        dead_letter_queue: sqs.IQueue | None = None,
        message_group_id: str | None = None,
        message: events.RuleTargetInput | None = None,
        v2_input: str | None = None,
    ) -> AppBusTarget:
        if (message is None) != (v2_input is None):
            raise ValueError("pass message (classic) and v2_input (JSONata) together")
        return AppBusTarget(
            "queue",
            queue,
            retry_attempts,
            max_event_age,
            dead_letter_queue,
            message_group_id,
            message,
            v2_input,
        )

    @staticmethod
    def function(
        function: lambda_.IFunction,
        *,
        retry_attempts: int | None = None,
        max_event_age: Duration | None = None,
        dead_letter_queue: sqs.IQueue | None = None,
    ) -> AppBusTarget:
        return AppBusTarget("function", function, retry_attempts, max_event_age, dead_letter_queue)

    def classic(self) -> events.IRuleTarget:
        """The classic rule target, exactly as the caller would have written it."""
        kwargs: dict[str, Any] = {}
        if self.retry_attempts is not None:
            kwargs["retry_attempts"] = self.retry_attempts
        if self.max_event_age is not None:
            kwargs["max_event_age"] = self.max_event_age
        if self.dead_letter_queue is not None:
            kwargs["dead_letter_queue"] = self.dead_letter_queue
        if self.kind == "queue":
            if self.message_group_id is not None:
                kwargs["message_group_id"] = self.message_group_id
            if self.message is not None:
                kwargs["message"] = self.message
            return targets.SqsQueue(self.resource, **kwargs)
        return targets.LambdaFunction(self.resource, **kwargs)

    @property
    def fifo(self) -> bool:
        return self.kind == "queue" and bool(getattr(self.resource, "fifo", False))


def _transformer(target: AppBusTarget) -> eventsv2.CfnSubscriber.TransformerProperty:
    """The target's own JSONata input, else the classic envelope."""
    if target.v2_input is None:
        return envelope_transformer()
    return eventsv2.CfnSubscriber.TransformerProperty(
        type="JSONATA",
        jsonata_configuration=eventsv2.CfnSubscriber.JsonataConfigurationProperty(
            expression=target.v2_input
        ),
    )


def _retry_policy(target: AppBusTarget) -> eventsv2.CfnSubscriber.RetryPolicyProperty:
    """The target's retry budget where it set one, else the platform default.

    A consumer that chose a small budget (``retry_attempts=2``) chose it; moving to
    V2 must not silently change it to 185 / 24 h. Classic's own defaults (185 / 24 h)
    are the platform default too, so an unset target maps to the same thing.
    """
    if target.retry_attempts is None and target.max_event_age is None:
        return retry_policy()
    return eventsv2.CfnSubscriber.RetryPolicyProperty(
        max_retry_attempts=EventsV2.MAX_RETRY_ATTEMPTS
        if target.retry_attempts is None
        else target.retry_attempts,
        max_event_age_in_seconds=EventsV2.MAX_EVENT_AGE_SECONDS
        if target.max_event_age is None
        else int(target.max_event_age.to_seconds()),
        retry_strategy=EventsV2.RETRY_STRATEGY,
    )


def _invoke_configuration(
    target: AppBusTarget, role: iam.IRole
) -> tuple[eventsv2.CfnSubscriber.InvokeConfigurationProperty, Any]:
    """(invoke configuration, batch configuration) for one target."""
    if target.kind == "queue":
        target.resource.grant_send_messages(role)
        return (
            eventsv2.CfnSubscriber.InvokeConfigurationProperty(
                target_arn=target.resource.queue_arn,
                role_arn=role.role_arn,
                sqs_parameters=eventsv2.CfnSubscriber.SqsParametersProperty(
                    message_group_id=EventsV2.SQS_GROUP_FROM_EVENT,
                    message_deduplication_id=EventsV2.SQS_DEDUP_FROM_EVENT,
                )
                if target.fifo
                else None,
            ),
            None,
        )
    target.resource.grant_invoke(role)
    return (
        eventsv2.CfnSubscriber.InvokeConfigurationProperty(
            target_arn=target.resource.function_arn,
            role_arn=role.role_arn,
            lambda_parameters=eventsv2.CfnSubscriber.LambdaParametersProperty(
                invocation_type="EVENT"
            ),
        ),
        # One classic envelope per invocation, as from a rule.
        eventsv2.CfnSubscriber.BatchConfigurationProperty(max_batch_size=1),
    )


def _app_bus_identity(event_bus: events.IEventBus) -> tuple[str, str] | None:
    """``(resource_prefix, environment)`` when ``event_bus`` is THE app bus, else ``None``.

    Read from the bus name (``{prefix}-{env}-events``, ``EventsV2.bus_name``), which is
    a synth-time literal for every app-bus consumer. A token name, the default bus or
    any other bus is not the app bus, and its consumer keeps its classic rule.
    """
    name = event_bus.event_bus_name
    if Token.is_unresolved(name) or not name.endswith("-events") or name == "default":
        return None
    stem = name.removesuffix("-events")
    prefix, _, environment = stem.rpartition("-")
    if not prefix or not environment:
        return None
    if EventsV2.bus_name(prefix, environment) != name:
        return None
    return prefix, environment


def app_bus_rule(
    scope: Construct,
    construct_id: str,
    *,
    event_bus: events.IEventBus,
    event_pattern: events.EventPattern,
    targets: Sequence[AppBusTarget] | None = None,
    rule_name: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
    domain: str | None = None,
) -> AppBusSubscription | _ClassicRule:
    """``events.Rule`` on the app bus, or V2 subscribers (see the module docstring).

    The resource prefix and environment come from the app bus name. ``domain`` tags
    the shared delivery-failure queue; it defaults to the stack's domain from
    ``PlatformObservability.STACK_DOMAINS``.
    """
    target_list = list(targets or [])
    identity = _app_bus_identity(event_bus)
    # Decide before resolving the ARN: resolving it adds an SSM parameter to the
    # stack, which would be left unused when the consumer stays classic.
    movable = (
        identity is not None
        and EventsV2.supported(Stack.of(scope).region)
        and routes_through_v2(event_pattern, scope)
    )
    bus_arn = (
        v2_bus_arn_for(scope, resource_prefix=identity[0], environment=identity[1])
        if movable and identity is not None
        else None
    )
    if identity is not None and bus_arn is not None:
        return AppBusSubscription(
            scope,
            construct_id,
            event_pattern=event_pattern,
            resource_prefix=identity[0],
            environment=identity[1],
            domain=domain or _default_domain(scope, identity),
            targets_=target_list,
            rule_name=rule_name,
            description=description,
            enabled=enabled,
            bus_arn=bus_arn,
        )
    kwargs: dict[str, Any] = {"event_bus": event_bus, "event_pattern": event_pattern}
    if rule_name is not None:
        kwargs["rule_name"] = rule_name
    if description is not None:
        kwargs["description"] = description
    if enabled is not None:
        kwargs["enabled"] = enabled
    if target_list:
        kwargs["targets"] = [t.classic() for t in target_list]
    return _ClassicRule(events.Rule(scope, construct_id, **kwargs))


def _admits(scope: Construct, pattern: events.EventPattern) -> bool:
    """Whether every event ``pattern`` matches crosses onto the V2 bus via an event source."""
    rendered = Stack.of(scope).resolve(
        {"source": pattern.source, "detail-type": pattern.detail_type}
    )
    sources, types = rendered.get("source"), rendered.get("detail-type")
    if not sources or not types:
        return False
    if any(not isinstance(v, str) for v in (*sources, *types)):
        return False
    admitted = {t for s in sources for t in EventsV2.AWS_EVENT_SOURCES.get(s, ())}
    return all(s in EventsV2.AWS_EVENT_SOURCES for s in sources) and set(types) <= admitted


def aws_service_rule(
    scope: Construct,
    construct_id: str,
    *,
    event_pattern: events.EventPattern,
    resource_prefix: str,
    environment: str,
    targets: Sequence[AppBusTarget] | None = None,
    rule_name: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
    domain: str | None = None,
) -> AppBusSubscription | _ClassicRule:
    """A consumer of AWS service events: a V2 subscriber, or a default-bus rule.

    Where the Region runs EventsV2 and the pattern's services and detail types are
    admitted by the bus's event sources (``EventsV2.AWS_EVENT_SOURCES``), each target
    becomes a subscriber and no default-bus rule is created. Otherwise it is the
    same default-bus ``events.Rule`` at the same construct path.
    """
    target_list = list(targets or [])
    identity = (resource_prefix, environment)
    if EventsV2.supported(Stack.of(scope).region) and _admits(scope, event_pattern):
        bus_arn = v2_bus_arn_for(scope, resource_prefix=resource_prefix, environment=environment)
        if bus_arn is not None:
            return AppBusSubscription(
                scope,
                construct_id,
                event_pattern=event_pattern,
                resource_prefix=resource_prefix,
                environment=environment,
                domain=domain or _default_domain(scope, identity),
                targets_=target_list,
                rule_name=rule_name,
                description=description,
                enabled=enabled,
                bus_arn=bus_arn,
            )
    kwargs: dict[str, Any] = {"event_pattern": event_pattern}
    if rule_name is not None:
        kwargs["rule_name"] = rule_name
    if description is not None:
        kwargs["description"] = description
    if enabled is not None:
        kwargs["enabled"] = enabled
    if target_list:
        kwargs["targets"] = [t.classic() for t in target_list]
    return _ClassicRule(events.Rule(scope, construct_id, **kwargs))


def _default_domain(scope: Construct, identity: tuple[str, str]) -> str:  # noqa: ARG001
    """The owning stack's domain, from the same table ``DomainTagAspect`` uses."""
    return PlatformObservability.STACK_DOMAINS.get(
        type(Stack.of(scope)).__name__, PlatformObservability.DOMAIN_UNATTRIBUTED
    )
