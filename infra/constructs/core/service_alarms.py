"""Platform-wide Lambda and API Gateway alarms.

Before this construct the repository had **no Lambda error alarm, no throttle
alarm, no API Gateway 5XX alarm and no latency alarm anywhere** — a repo-wide
search for ``metric_errors``/``metric_throttles`` returned nothing, and the only
alarms that existed were queue-depth ones plus two hand-written outliers, one of
which had no SNS action wired at all and so notified nobody.

That gap is what makes this construct load-bearing rather than decorative. The
observability timeline answers "what broke and when" — but only once somebody has
already been told to go and look. Alarms are the path that tells them. A
health page with no alarms behind it is a dashboard nobody is watching, and the
whole premise of dropping the scheduled prober was that alarms, not
polling, carry the push signal.

**What each domain alarm here watches, and what watches the rest.** One alarm per
domain, on the health gauge that domain reports — not on its Lambda error or
throttle counts. Two earlier versions of this construct tried to alarm on those counts
across a function-name prefix and both were rejected by CloudWatch at deploy time, on
the first account that created these alarms from scratch: ``SEARCH`` is not permitted
on an alarm no matter what wraps it, and Metrics Insights, the supported alternative,
has no ``LIKE`` or wildcard in its ``WHERE``. There is no third mechanism.
:mod:`constructs.core.service_metrics` documents both dead ends.

Lambda errors and throttles are therefore alarmed **per function**, by
``BaseLambdaConstruct`` at the point each Lambda is defined. That dissolves the problem
rather than working around it: there is no pattern to match because there is nothing to
enumerate, a function added tomorrow is alarmed by virtue of being defined, and the
alarm names the function rather than the domain it sits in. The two layers answer
different questions and neither substitutes for the other — this one says *a domain
reports a dependency is unhealthy*, the per-function ones say *this function is
failing*. A domain can trip either without the other.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import Duration
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_sns as sns

from constants import PlatformObservability
from constructs._cdk import Construct
from constructs.core.service_metrics import (
    api_metric,
    function_name_prefix,
    health_gauge_alarm_metric,
)

__all__ = ["ServiceAlarms", "ServiceAlarmsProps"]


@dataclass
class ServiceAlarmsProps:
    """Properties for :class:`ServiceAlarms`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Deployment resource prefix.
        domains: Domain names to alarm on. Pass
            ``LambdaLayers.DOMAIN_LAYER_NAMES`` with the ``domain-`` prefix
            stripped, so there is one source of truth for what a domain is.
        alarm_topic: Topic every alarm publishes to. Optional only so a test can
            build the construct standalone; in a real stack an alarm with no action
            is the failure mode this construct exists to remove, so leaving it unset
            in production would defeat the point.
        rest_api_name: REST API name for the edge alarms. When empty the edge
            alarms are skipped, which is correct for a stack that owns no API.
    """

    environment: str
    resource_prefix: str
    domains: list[str] = field(default_factory=list)
    alarm_topic: sns.ITopic | None = None
    rest_api_name: str = ""


class ServiceAlarms(Construct):
    """Per-domain Lambda alarms plus edge-level API Gateway alarms."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ServiceAlarmsProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._alarms: list[cloudwatch.Alarm] = []

        for domain in sorted(set(props.domains)):
            self._add_reported_health_alarm(domain)

        if props.rest_api_name:
            self._add_api_5xx_alarm()
            self._add_api_latency_alarm()

    @property
    def alarms(self) -> list[cloudwatch.Alarm]:
        """Every alarm this construct created."""
        return list(self._alarms)

    # -----------------------------------------------------------------
    # Internals
    # -----------------------------------------------------------------

    @property
    def _function_prefix(self) -> str:
        props = self._props
        return function_name_prefix(props.resource_prefix, props.environment)

    def _period(self) -> Duration:
        return Duration.seconds(PlatformObservability.SERVICE_ALARM_PERIOD_SECONDS)

    def _alarm(
        self,
        construct_id: str,
        *,
        alarm_name: str,
        description: str,
        metric: cloudwatch.IMetric,
        threshold: float,
        evaluation_periods: int,
    ) -> cloudwatch.Alarm:
        """One alarm, wired to the platform topic.

        ``treat_missing_data=NOT_BREACHING`` throughout, for two different reasons.
        The API metrics are counts, and CloudWatch publishes no datapoint for a period
        in which nothing happened, so breaching on missing data would alarm on an idle
        deployment continuously. The health gauge is published when a health route is
        called rather than on a timer, so a gap there means nobody asked — not that the
        answer was bad.

        Both are the opposite of the reasoning in the health composer, where an absent
        datapoint means "no evidence" precisely because it is being used to infer that
        a service *is* working. Here the absence is being used to infer nothing at all.
        """
        alarm = cloudwatch.Alarm(
            self,
            construct_id,
            alarm_name=alarm_name,
            alarm_description=description,
            metric=metric,
            threshold=threshold,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=evaluation_periods,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        if self._props.alarm_topic is not None:
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._props.alarm_topic))
        self._alarms.append(alarm)
        return alarm

    def _name(self, suffix: str) -> str:
        props = self._props
        return f"{props.resource_prefix}-{props.environment}-{suffix}"

    def _add_reported_health_alarm(self, domain: str) -> None:
        """Alarm when ``domain`` reports itself worse than ``unknown``.

        The threshold sits above ``unknown`` deliberately. The gauge is emitted when a
        health route is called, not on a schedule, and a domain nobody has probed
        reports ``unknown`` — so alarming at that rank would page for every un-probed
        domain on a quiet deployment, and an alarm that pages for silence gets muted.
        ``degraded`` and ``error`` are claims about a dependency somebody actually
        checked; those page.
        """
        self._alarm(
            f"ReportedHealth{_pascal(domain)}",
            alarm_name=self._name(f"{domain}-reported-health"),
            description=(
                f"The {domain} domain is reporting a degraded or failing dependency. "
                f"Open Platform > Observability and select {domain} to see which "
                "signal crossed and what changed at the same time. Note that this "
                "watches what the domain reports about its dependencies, not its "
                "Lambda error rate — a domain can be failing without tripping this."
            ),
            metric=health_gauge_alarm_metric(domain=domain),
            threshold=PlatformObservability.REPORTED_HEALTH_ALARM_THRESHOLD,
            evaluation_periods=PlatformObservability.LAMBDA_ERROR_EVALUATION_PERIODS,
        )

    def _add_api_5xx_alarm(self) -> None:
        self._alarm(
            "ApiServerErrors",
            alarm_name=self._name("api-5xx"),
            description=(
                "The REST API is returning server errors. A 5XX is the platform's "
                "own fault by definition — the caller did nothing wrong."
            ),
            metric=api_metric(
                rest_api_name=self._props.rest_api_name,
                metric_name="5XXError",
            ),
            threshold=PlatformObservability.API_5XX_THRESHOLD,
            evaluation_periods=PlatformObservability.API_5XX_EVALUATION_PERIODS,
        )

    def _add_api_latency_alarm(self) -> None:
        self._alarm(
            "ApiLatencyP95",
            alarm_name=self._name("api-latency-p95"),
            description=(
                "REST API p95 latency has exceeded its budget. This is one alarm "
                "across every route, so the slowest legitimate route sets the floor "
                "— a tighter budget belongs on a per-route alarm."
            ),
            metric=api_metric(
                rest_api_name=self._props.rest_api_name,
                metric_name="Latency",
                stat="p95",
            ),
            threshold=PlatformObservability.API_LATENCY_P95_THRESHOLD_MS,
            evaluation_periods=PlatformObservability.API_LATENCY_EVALUATION_PERIODS,
        )


def _pascal(value: str) -> str:
    """``platform_ops`` → ``PlatformOps``, for a CDK construct id.

    Construct ids must be alphanumeric to keep logical ids stable and readable;
    an underscore or hyphen would end up in the CloudFormation logical id.
    """
    return "".join(part.capitalize() for part in value.replace("-", "_").split("_") if part)
