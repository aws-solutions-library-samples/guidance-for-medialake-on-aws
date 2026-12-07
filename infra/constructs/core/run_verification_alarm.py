"""Alarm on a scope owner's failed run-verification calls.

A pipeline-made write names the run that made it, and the scope owner (the entities
and assets APIs) checks that run with a signed call before stamping the write as
pipeline-made. The check fails closed: a refused call still lets the write land, but
stamped unverified, with its prompt and model contributions dropped and no lineage.
The verifier logs a WARNING and nothing else notices, which is how a whole deployment
ran for a day with every verification refused (an untagged execution role, 401 on
every call).

This construct counts the verifier's failure lines in the function's log group with
a metric filter and alarms when any appear in a window.
"""

from __future__ import annotations

from aws_cdk import Duration
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns

from constants import PlatformObservability
from constructs._cdk import Construct

__all__ = ["RunVerificationAlarm"]


class RunVerificationAlarm(Construct):
    """Metric filter + alarm on one verifier Lambda's run-verification failures."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        log_group: logs.ILogGroup,
        service: str,
        resource_prefix: str,
        environment: str,
        alarm_topic: sns.ITopic | None,
    ) -> None:
        super().__init__(scope, construct_id)
        deployment = f"{resource_prefix}-{environment}"
        namespace = (
            f"{PlatformObservability.RUN_VERIFICATION_NAMESPACE_PREFIX}/{deployment}/{service}"
        )
        metric_name = PlatformObservability.RUN_VERIFICATION_FAILED_METRIC
        logs.MetricFilter(
            self,
            "Filter",
            log_group=log_group,
            metric_namespace=namespace,
            metric_name=metric_name,
            metric_value="1",
            filter_pattern=logs.FilterPattern.any(
                *(
                    logs.FilterPattern.string_value("$.message", "=", f"{message}*")
                    for message in PlatformObservability.RUN_VERIFICATION_FAILURE_MESSAGES
                )
            ),
        )
        period = Duration.minutes(PlatformObservability.RUN_VERIFICATION_ALARM_PERIOD_MINUTES)
        self.alarm = cloudwatch.Alarm(
            self,
            "Alarm",
            alarm_name=f"{deployment}-{service}-run-verification-failed",
            metric=cloudwatch.Metric(
                namespace=namespace,
                metric_name=metric_name,
                statistic="Sum",
                period=period,
            ),
            threshold=0,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluation_periods=1,
            # The filter emits only on a failure line, so silence is health.
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            alarm_description=(
                f"{service} could not verify the pipeline run behind a write (a refused "
                "or failed GET /pipelines/node-runs/{id}/verification). Those writes are "
                "stamped unverified, without contributions or lineage. Check the "
                "function's role carries medialake:service-ids and the authorizer log."
            ),
        )
        if alarm_topic is not None:
            self.alarm.add_alarm_action(cloudwatch_actions.SnsAction(alarm_topic))
