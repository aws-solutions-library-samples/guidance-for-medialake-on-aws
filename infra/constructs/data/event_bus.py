"""EventBridge rule attacher for the unified Media Lake event bus.

Originally this construct owned a dedicated notifications bus. The
notifications bus has been merged into the main ``{prefix}-{env}-events``
bus owned by ``DataPlaneStack`` so every cross-domain event lives in one
place; this construct now imports that bus by name and provides a single
helper for attaching the ``NotificationRequested`` router rule to it.

The class name and SSM paths under ``/{prefix}/{env}/notifications/
event-bus-*`` are preserved for back-compat — they now resolve to the
main bus, so any existing consumers (frontend tooling, ops scripts) keep
working without changes.

"""

from dataclasses import dataclass

from aws_cdk import aws_events as events
from aws_cdk import aws_ssm as ssm

from constants import Notifications

from .._cdk import Construct


@dataclass
class NotificationEventBusProps:
    """Properties for the NotificationEventBus rule-attacher.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
    """

    environment: str
    resource_prefix: str


class NotificationEventBus(Construct):
    """Imports the main Media Lake event bus and attaches notification rules.

    Services across the platform publish ``NotificationRequested`` events
    (and pipeline / asset / etc. domain events) to the same bus. The
    NotificationsStack uses this construct to:

    * Look up the central bus by SSM-derived name.
    * Attach the router rule that fans out ``NotificationRequested``
      events to the notifications router Lambda.
    * Re-publish the legacy ``/notifications/event-bus-{name,arn}`` SSM
      parameters pointing at the central bus, so older code paths that
      look them up keep functioning.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NotificationEventBusProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._environment = props.environment
        self._resource_prefix = props.resource_prefix

        # Import the central event bus by SSM-resolved name. We keep the
        # name lookup deterministic so this works at synth time without
        # introducing a stack dependency on DataPlaneStack — the caller
        # is responsible for ensuring DataPlaneStack has been deployed
        # at least once.
        self._event_bus_name = f"{props.resource_prefix}-{props.environment}-events"
        self._event_bus = events.EventBus.from_event_bus_name(
            self,
            "MainEventBus",
            self._event_bus_name,
        )

        self._create_ssm_parameters(props.resource_prefix, props.environment)

    def _create_ssm_parameters(self, resource_prefix: str, environment: str) -> None:
        """Re-publish the legacy notifications event-bus SSM parameters.

        These now point to the central bus. Kept for back-compat with
        any consumer (frontend env wiring, ops scripts) that resolves
        the bus by the legacy SSM path.
        """
        from aws_cdk import Aws

        ssm.StringParameter(
            self,
            "EventBusNameParameter",
            parameter_name=Notifications.SSMPaths.event_bus_name(resource_prefix, environment),
            string_value=self._event_bus_name,
            description=(
                "Central Media Lake EventBridge bus name "
                "(formerly the dedicated notifications bus; now unified)"
            ),
        )

        # Synthesize the ARN deterministically. ``from_event_bus_name``
        # doesn't materialize ``event_bus_arn`` as a usable token, but
        # the ARN format for an EventBridge bus is well-defined.
        central_bus_arn = (
            f"arn:{Aws.PARTITION}:events:{Aws.REGION}:{Aws.ACCOUNT_ID}"
            f":event-bus/{self._event_bus_name}"
        )
        ssm.StringParameter(
            self,
            "EventBusArnParameter",
            parameter_name=Notifications.SSMPaths.event_bus_arn(resource_prefix, environment),
            string_value=central_bus_arn,
            description="Central Media Lake EventBridge bus ARN (back-compat path)",
        )

    def add_notification_rule(
        self,
        rule_id: str,
        target: events.IRuleTarget,
        source_pattern: list[str] | None = None,
    ) -> events.Rule:
        """Attach a ``NotificationRequested`` routing rule to the central bus.

        Args:
            rule_id: Unique identifier for the rule
            target: The target to invoke (e.g., Lambda function)
            source_pattern: Optional list of source patterns to match
                           (default: all sources)

        Returns:
            The created EventBridge rule
        """
        if source_pattern:
            event_pattern = events.EventPattern(
                source=source_pattern,
                detail_type=["NotificationRequested"],
            )
        else:
            event_pattern = events.EventPattern(
                detail_type=["NotificationRequested"],
            )

        return events.Rule(
            self,
            rule_id,
            event_bus=self._event_bus,
            event_pattern=event_pattern,
            targets=[target],
        )

    def add_rule(
        self,
        rule_id: str,
        target: events.IRuleTarget,
        event_pattern: events.EventPattern,
    ) -> events.Rule:
        """Attach an arbitrary rule to the central bus.

        Used by the pipeline-notification bridge to subscribe to
        ``media-lake.pipelines`` lifecycle events without each
        producing service knowing the bridge exists.
        """
        return events.Rule(
            self,
            rule_id,
            event_bus=self._event_bus,
            event_pattern=event_pattern,
            targets=[target],
        )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        resource_prefix: str,
        environment: str,
    ) -> events.IEventBus:
        """Look up the central event bus by deterministic name.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier for the imported bus
            resource_prefix: Resource prefix from config (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)

        Returns:
            The imported EventBridge bus interface
        """
        event_bus_name = f"{resource_prefix}-{environment}-events"
        return events.EventBus.from_event_bus_name(scope, construct_id, event_bus_name)

    @property
    def event_bus(self) -> events.IEventBus:
        """Returns the EventBridge bus interface."""
        return self._event_bus

    @property
    def event_bus_arn(self) -> str:
        """Returns the event bus ARN."""
        return self._event_bus.event_bus_arn

    @property
    def event_bus_name(self) -> str:
        """Returns the event bus name."""
        return self._event_bus.event_bus_name
