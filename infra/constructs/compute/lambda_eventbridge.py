"""Lambda with EventBridge integration construct.

This module provides constructs for integrating Lambda functions with
EventBridge for event-driven architectures:
- Scheduled Lambda (cron/rate)
- Event rule triggered Lambda
- Lambda as event target
"""

from dataclasses import dataclass

from aws_cdk import Duration
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_lambda as lambda_

from .._cdk import Construct
from .lambda_profiles import LambdaProfiles
from .python_lambda import PythonLambdaConstruct, PythonLambdaProps


@dataclass
class ScheduledLambdaProps(PythonLambdaProps):
    """Properties for ScheduledLambdaConstruct.

    Extends PythonLambdaProps with scheduling configuration.

    Attributes:
        schedule: EventBridge schedule expression (cron or rate)
        schedule_description: Description for the scheduled rule
        enabled: Whether the schedule is enabled (default: True)
        input: Input to pass to the Lambda when triggered
        retry_attempts: Number of retry attempts (default: 2)
    """

    schedule: events.Schedule = None  # type: ignore # Required
    schedule_description: str = ""
    enabled: bool = True
    input: dict | None = None
    retry_attempts: int = 2

    def __post_init__(self):
        """Set default profile for scheduled lambdas."""
        if self.profile is None:
            self.profile = LambdaProfiles.BACKGROUND


class ScheduledLambdaConstruct(Construct):
    """Lambda function triggered on a schedule.

    Creates:
    - Lambda function with BaseLambdaConstruct
    - EventBridge rule with schedule
    - Lambda target with retry configuration

    Usage:
        ```python
        # Run every hour
        ScheduledLambdaConstruct(
            self,
            "HourlyJob",
            props=ScheduledLambdaProps(
                function_name="hourly-cleanup",
                entry="backend/src/cleanup",
                environment="dev",
                schedule=events.Schedule.rate(Duration.hours(1)),
                schedule_description="Hourly cleanup job",
            ),
        )

        # Run at specific time (cron)
        ScheduledLambdaConstruct(
            self,
            "DailyReport",
            props=ScheduledLambdaProps(
                function_name="daily-report",
                entry="backend/src/report",
                environment="dev",
                schedule=events.Schedule.cron(hour="8", minute="0"),
                schedule_description="Daily report at 8 AM UTC",
            ),
        )
        ```
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ScheduledLambdaProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props

        # Create the base Lambda
        self._lambda = PythonLambdaConstruct(
            self,
            "Function",
            props=PythonLambdaProps(
                function_name=props.function_name,
                entry=props.entry,
                environment=props.environment,
                metrics_namespace=props.metrics_namespace,
                resource_prefix=props.resource_prefix,
                description=props.description or props.schedule_description,
                profile=props.profile or LambdaProfiles.BACKGROUND,
                handler=props.handler,
                architecture=props.architecture,
                additional_layers=props.additional_layers,
                environment_variables=props.environment_variables,
                vpc_config=props.vpc_config,
                log_retention=props.log_retention,
                reserved_concurrent_executions=props.reserved_concurrent_executions,
                enable_tracing=props.enable_tracing,
                service_name=props.service_name,
                log_level=props.log_level,
                include_shared_utilities_layer=props.include_shared_utilities_layer,
                code=props.code,
                exclude=props.exclude,
            ),
        )

        # Create the schedule rule
        self._rule = events.Rule(
            self,
            "ScheduleRule",
            rule_name=f"{props.resource_prefix}-{props.environment}-schedule-{props.function_name}",
            description=props.schedule_description,
            schedule=props.schedule,
            enabled=props.enabled,
        )

        # Add Lambda as target
        target_input = events.RuleTargetInput.from_object(props.input) if props.input else None

        self._rule.add_target(
            targets.LambdaFunction(
                self._lambda.function,
                event=target_input,
                retry_attempts=props.retry_attempts,
            )
        )

    @property
    def function(self) -> lambda_.Function:
        """Get the Lambda function."""
        return self._lambda.function

    @property
    def rule(self) -> events.Rule:
        """Get the EventBridge rule."""
        return self._rule

    @property
    def lambda_construct(self) -> PythonLambdaConstruct:
        """Get the underlying PythonLambdaConstruct."""
        return self._lambda


@dataclass
class EventRuleLambdaProps(PythonLambdaProps):
    """Properties for EventRuleLambdaConstruct.

    Extends PythonLambdaProps with event pattern configuration.

    Attributes:
        event_pattern: EventBridge event pattern to match
        event_bus: Optional custom event bus (default: default bus)
        rule_description: Description for the event rule
        retry_attempts: Number of retry attempts (default: 2)
    """

    event_pattern: events.EventPattern = None  # type: ignore # Required
    event_bus: events.IEventBus | None = None
    rule_description: str = ""
    retry_attempts: int = 2


class EventRuleLambdaConstruct(Construct):
    """Lambda function triggered by EventBridge events.

    Creates:
    - Lambda function with BaseLambdaConstruct
    - EventBridge rule with event pattern
    - Lambda target with retry configuration

    Usage:
        ```python
        # Trigger on S3 object creation
        EventRuleLambdaConstruct(
            self,
            "S3Processor",
            props=EventRuleLambdaProps(
                function_name="s3-processor",
                entry="backend/src/s3-processor",
                environment="dev",
                event_pattern=events.EventPattern(
                    source=["aws.s3"],
                    detail_type=["Object Created"],
                    detail={
                        "bucket": {"name": ["my-bucket"]},
                    },
                ),
                rule_description="Process S3 uploads",
            ),
        )

        # Trigger on custom events
        EventRuleLambdaConstruct(
            self,
            "OrderProcessor",
            props=EventRuleLambdaProps(
                function_name="order-processor",
                entry="backend/src/order-processor",
                environment="dev",
                event_pattern=events.EventPattern(
                    source=["media-lake.orders"],
                    detail_type=["OrderCreated", "OrderUpdated"],
                ),
                event_bus=custom_event_bus,
            ),
        )
        ```
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: EventRuleLambdaProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props

        # Create the base Lambda
        self._lambda = PythonLambdaConstruct(
            self,
            "Function",
            props=PythonLambdaProps(
                function_name=props.function_name,
                entry=props.entry,
                environment=props.environment,
                metrics_namespace=props.metrics_namespace,
                resource_prefix=props.resource_prefix,
                description=props.description or props.rule_description,
                profile=props.profile,
                handler=props.handler,
                architecture=props.architecture,
                additional_layers=props.additional_layers,
                environment_variables=props.environment_variables,
                vpc_config=props.vpc_config,
                log_retention=props.log_retention,
                reserved_concurrent_executions=props.reserved_concurrent_executions,
                enable_tracing=props.enable_tracing,
                service_name=props.service_name,
                log_level=props.log_level,
                include_shared_utilities_layer=props.include_shared_utilities_layer,
                code=props.code,
                exclude=props.exclude,
            ),
        )

        # Create the event rule. Name follows the {prefix}-{environment}-{name}
        # convention (environment MUST be the second segment — operational
        # tooling like the deprovision sweeper globs on "{prefix}-{env}-*").
        rule_kwargs: dict[str, str | bool | events.IEventBus | events.EventPattern | None] = {
            "rule_name": f"{props.resource_prefix}-{props.environment}-event-{props.function_name}",
            "description": props.rule_description,
            "event_pattern": props.event_pattern,
        }

        if props.event_bus:
            rule_kwargs["event_bus"] = props.event_bus

        self._rule = events.Rule(
            self,
            "EventRule",
            rule_name=str(rule_kwargs["rule_name"]),
            description=str(rule_kwargs.get("description", "")),
            event_pattern=props.event_pattern,
            event_bus=props.event_bus,
        )

        # Add Lambda as target
        self._rule.add_target(
            targets.LambdaFunction(
                self._lambda.function,
                retry_attempts=props.retry_attempts,
            )
        )

    @property
    def function(self) -> lambda_.Function:
        """Get the Lambda function."""
        return self._lambda.function

    @property
    def rule(self) -> events.Rule:
        """Get the EventBridge rule."""
        return self._rule

    @property
    def lambda_construct(self) -> PythonLambdaConstruct:
        """Get the underlying PythonLambdaConstruct."""
        return self._lambda


class ScheduleExpressions:
    """Common schedule expressions for convenience.

    Usage:
        ```python
        ScheduledLambdaConstruct(
            self,
            "Cleanup",
            props=ScheduledLambdaProps(
                function_name="cleanup",
                entry="backend/src/cleanup",
                environment="dev",
                schedule=ScheduleExpressions.every_hour(),
            ),
        )
        ```
    """

    @staticmethod
    def every_minute() -> events.Schedule:
        """Run every minute."""
        return events.Schedule.rate(Duration.minutes(1))

    @staticmethod
    def every_5_minutes() -> events.Schedule:
        """Run every 5 minutes."""
        return events.Schedule.rate(Duration.minutes(5))

    @staticmethod
    def every_15_minutes() -> events.Schedule:
        """Run every 15 minutes."""
        return events.Schedule.rate(Duration.minutes(15))

    @staticmethod
    def every_hour() -> events.Schedule:
        """Run every hour."""
        return events.Schedule.rate(Duration.hours(1))

    @staticmethod
    def every_day() -> events.Schedule:
        """Run every day at midnight UTC."""
        return events.Schedule.cron(hour="0", minute="0")

    @staticmethod
    def every_day_at(hour: int, minute: int = 0) -> events.Schedule:
        """Run every day at specified UTC time."""
        return events.Schedule.cron(hour=str(hour), minute=str(minute))

    @staticmethod
    def weekdays_at(hour: int, minute: int = 0) -> events.Schedule:
        """Run on weekdays at specified UTC time."""
        return events.Schedule.cron(hour=str(hour), minute=str(minute), week_day="MON-FRI")

    @staticmethod
    def weekly_on(day: str, hour: int = 0, minute: int = 0) -> events.Schedule:
        """Run weekly on specified day and time.

        Args:
            day: Day of week (MON, TUE, WED, THU, FRI, SAT, SUN)
            hour: Hour in UTC
            minute: Minute
        """
        return events.Schedule.cron(hour=str(hour), minute=str(minute), week_day=day)

    @staticmethod
    def monthly_on(day: int, hour: int = 0, minute: int = 0) -> events.Schedule:
        """Run monthly on specified day and time.

        Args:
            day: Day of month (1-31)
            hour: Hour in UTC
            minute: Minute
        """
        return events.Schedule.cron(hour=str(hour), minute=str(minute), day=str(day))
